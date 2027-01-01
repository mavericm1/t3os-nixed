"""Per-agent X11 screen manager (t3os-spaced) and per-space session supervisor.

Each agent session can acquire a private Xvnc display inside its own systemd
user slice (t3os-space-<N>.slice). While at least one client holds a control
connection (e.g. `t3os space hold` or `t3os space exec`), the space stays
active. When the last connection closes—or after a one-shot CLI call such as
`t3os space ensure`, `run`, or `browser`—the space enters a waiting grace
period (default 30 minutes). Reconnecting with the same session key cancels
the timer and reuses the live display and Chromium profile. When the grace
period expires (or a waiting space is evicted once `maxWaiting` is exceeded),
the supervisor stops the entire slice and deletes its runtime directory and
ephemeral Chromium profile while preserving ~/Downloads/screen-<N>.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import secrets
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

DEFAULT_CONFIG_PATH = Path("/etc/t3os/spaces.json")
MAX_LINE_BYTES = 65536
MAX_ARGV = 256
MAX_CONNECTIONS = 64
INITIAL_REQUEST_TIMEOUT = 10.0
KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
DIGITS_RE = re.compile(r"^[0-9]+$")
ALLOC_DIR_RE = re.compile(r"^s[1-9][0-9]*-[0-9a-f]{12}$")
RESOLUTION_RE = re.compile(r"^[1-9][0-9]{2,3}x[1-9][0-9]{2,3}$")
ALLOWED_URL_SCHEMES = ("http://", "https://", "file://", "about:")
SD_LISTEN_FDS_START = 3
SO_PEERCRED = getattr(socket, "SO_PEERCRED", 17)


def canonical_runtime_root() -> Path:
    override = os.environ.get("T3OS_SPACES_RUNTIME_DIR")
    if override:
        return Path(override)
    return Path(f"/run/user/{os.getuid()}/t3os-spaces")


def canonical_cache_root() -> Path:
    override = os.environ.get("T3OS_SPACES_CACHE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".cache/t3os/spaces"


def canonical_downloads_root() -> Path:
    override = os.environ.get("T3OS_SPACES_DOWNLOADS_DIR")
    if override:
        return Path(override)
    return Path.home() / "Downloads"


def load_config() -> dict[str, Any]:
    path = Path(os.environ.get("T3OS_SPACES_CONFIG", str(DEFAULT_CONFIG_PATH)))
    data: dict[str, Any] = {
        "resolution": "1440x900",
        "graceSeconds": 1800,
        "maxSpaces": 40,
        "maxWaiting": 3,
        "displayBase": 101,
        "memoryMax": "6G",
        "memorySwapMax": "1G",
        "tasksMax": 512,
        "browser": "chromium",
    }
    if path.exists():
        data.update(json.loads(path.read_text()))
    browser_override = os.environ.get("T3OS_SPACE_BROWSER")
    if browser_override:
        data["browser"] = browser_override
    grace_override = os.environ.get("T3OS_SPACES_GRACE_SECONDS")
    if grace_override is not None:
        grace_val = int(grace_override)
        if grace_val <= 0:
            raise ValueError("T3OS_SPACES_GRACE_SECONDS must be positive")
        data["graceSeconds"] = grace_val
    return data


def sanitize_label(value: Any) -> str:
    if not isinstance(value, str):
        return "agent"
    cleaned = "".join(ch for ch in value if ch.isprintable() and ch not in "\r\n\t")
    cleaned = cleaned.strip()[:80]
    return cleaned or "agent"


def validate_key(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not KEY_RE.fullmatch(value):
        raise ValueError("Invalid session key (allowed: 1-64 of A-Za-z0-9_.:-)")
    if DIGITS_RE.fullmatch(value):
        raise ValueError("Session key cannot be entirely numeric (conflicts with slot numbers)")
    return value


def validate_slot(value: Any, max_spaces: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= max_spaces):
        raise ValueError(f"Slot must be an integer between 1 and {max_spaces}")
    return value


def validate_argv(argv: Any) -> list[str]:
    if (
        not isinstance(argv, list)
        or not argv
        or len(argv) > MAX_ARGV
        or not all(isinstance(arg, str) and "\x00" not in arg for arg in argv)
    ):
        raise ValueError("argv must be a non-empty list of strings without NUL bytes")
    return argv


def validate_cwd(cwd: Any) -> str:
    if cwd is None or cwd == "":
        return str(Path.home())
    if not isinstance(cwd, str) or "\x00" in cwd:
        raise ValueError("Invalid working directory")
    if not os.path.isabs(cwd):
        raise ValueError(f"Working directory must be an absolute path: {cwd!r}")
    if not os.path.isdir(cwd):
        raise ValueError(f"Working directory does not exist: {cwd!r}")
    return cwd


def validate_browser_url(url: Any) -> str | None:
    if url is None or url == "":
        return None
    if not isinstance(url, str):
        raise ValueError("URL must be a string")
    if (
        url.startswith("-")
        or "\x00" in url
        or any(ch.isspace() or ord(ch) < 32 for ch in url)
    ):
        raise ValueError(f"Invalid browser URL: {url!r}")
    if not any(url.startswith(scheme) for scheme in ALLOWED_URL_SCHEMES):
        raise ValueError(
            "Browser URL must start with one of: " + ", ".join(ALLOWED_URL_SCHEMES)
        )
    return url


def ensure_owned_directory(path: Path, mode: int = 0o700) -> Path:
    """Create or verify a non-symlink directory owned by the current user."""
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid():
            raise PermissionError(f"Directory {path} is owned by UID {st.st_uid}, expected {os.getuid()}")
        os.fchmod(fd, mode)
    finally:
        os.close(fd)
    return path


def safe_rmtree(path: Path, expected_parent: Path) -> None:
    """Remove a direct, non-symlink child directory via a validated parent dir_fd."""
    if not path.exists() and not path.is_symlink():
        return
    if expected_parent.is_symlink():
        raise ValueError(f"Refusing cleanup inside symlink parent: {expected_parent}")
    parent_fd = os.open(expected_parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent_st = os.fstat(parent_fd)
        if parent_st.st_uid != os.getuid():
            raise PermissionError(f"Parent directory {expected_parent} is not owned by current user")
        if path.parent.resolve() != expected_parent.resolve():
            raise ValueError(f"Refusing to remove path outside {expected_parent}: {path}")
        child_st = os.lstat(path.name, dir_fd=parent_fd)
        if stat.S_ISLNK(child_st.st_mode):
            raise ValueError(f"Refusing to remove symlink: {path}")
        if not stat.S_ISDIR(child_st.st_mode):
            raise ValueError(f"Refusing to rmtree non-directory: {path}")
        shutil.rmtree(path.name, ignore_errors=False, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def display_number(display_base: int, slot: int) -> int:
    return display_base + slot - 1


def _read_lock_pid_nonblocking(lock_path: Path) -> tuple[bool, int | None]:
    """Safely inspect an X11 lock file in /tmp without following symlinks or blocking on FIFOs.

    Returns `(occupied_without_pid, pid)`. If `occupied_without_pid` is True,
    the caller must treat the display as occupied (foreign owner, symlink, FIFO, or unreadable).
    """
    try:
        st = os.lstat(lock_path)
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return True, None
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(lock_path, flags)
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_uid != os.getuid():
            return True, None
        raw = os.read(fd, 64)
    except OSError:
        return True, None
    finally:
        os.close(fd)
    try:
        pid = int(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return True, None
    return False, pid


def display_occupied(disp_num: int, tmp_dir: Path = Path("/tmp")) -> bool:
    """Return True if an X server or conflicting entry already occupies display :disp_num."""
    sock_path = str(tmp_dir / ".X11-unix" / f"X{disp_num}")
    if sys.platform == "linux" and tmp_dir == Path("/tmp"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.bind("\0" + sock_path)
            except OSError:
                return True
    try:
        st = os.lstat(sock_path)
        if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(1.0)
                try:
                    probe.connect(sock_path)
                    return True
                except ConnectionRefusedError:
                    with contextlib.suppress(OSError):
                        os.unlink(sock_path)
                except OSError:
                    return True
        else:
            return True
    except FileNotFoundError:
        pass
    except OSError:
        return True

    lock_path = tmp_dir / f".X{disp_num}-lock"
    blocked, pid = _read_lock_pid_nonblocking(lock_path)
    if blocked:
        return True
    if pid is not None and pid > 0 and Path(f"/proc/{pid}").exists():
        return True
    return False


@dataclass
class Space:
    slot: int
    alloc_id: str
    display: str
    display_num: int
    key: str
    label: str
    slice_name: str
    session_unit: str
    runtime_dir: Path
    xauthority: Path
    view_socket: Path
    cache_dir: Path
    profile_dir: Path
    xdg_cache_dir: Path
    downloads_dir: Path
    created_at: float
    last_used_at: float
    leases: int = 0
    in_flight_ops: int = 0
    tearing_down: bool = False
    expires_at: float | None = None

    def to_dict(self, now: float) -> dict[str, Any]:
        state = "active" if self.leases > 0 else "waiting"
        expires_in = (
            max(0.0, round(self.expires_at - now, 1))
            if self.expires_at is not None and self.leases == 0
            else None
        )
        return {
            "slot": self.slot,
            "alloc_id": self.alloc_id,
            "display": self.display,
            "key": self.key,
            "label": self.label,
            "state": state,
            "leases": self.leases,
            "slice": self.slice_name,
            "session_unit": self.session_unit,
            "xauthority": str(self.xauthority),
            "view_socket": str(self.view_socket),
            "profile_dir": str(self.profile_dir),
            "xdg_cache_dir": str(self.xdg_cache_dir),
            "downloads_dir": str(self.downloads_dir),
            "expires_in_seconds": expires_in,
        }


class SystemdBackend:
    """Real systemd --user backend for starting, checking and stopping spaces."""

    def __init__(self, self_script: Path, session_timeout: float = 20.0) -> None:
        self.self_script = self_script
        self.session_timeout = session_timeout

    def _systemctl_is_active(self, unit: str, timeout: float = 5.0) -> bool | None:
        """Return True if active, False if confirmed terminal inactive, None if transitional/unknown."""
        if timeout <= 0:
            return None
        try:
            res = subprocess.run(
                ["systemctl", "--user", "is-active", unit],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        state = res.stdout.strip()
        if res.returncode == 0 and state in {"active", "reloading"}:
            return True
        if state in {"inactive", "failed", "dead"}:
            return False
        return None

    def is_slot_busy(self, slot: int, disp_num: int) -> bool:
        if display_occupied(disp_num):
            return True
        active = self._systemctl_is_active(f"t3os-space-{slot}.slice")
        return active is not False

    def start_session(self, space: Space, resolution: str) -> None:
        ready_file = space.runtime_dir / "ready"
        session_bin = os.environ.get("T3OS_SPACE_SESSION")
        if session_bin:
            exec_cmd = [session_bin]
        else:
            exec_cmd = [
                "dbus-run-session",
                "--",
                sys.executable,
                "-BEsu",
                str(self.self_script),
                "session",
            ]
        cmd = [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--expand-environment=no",
            f"--slice={space.slice_name}",
            f"--unit={space.session_unit}",
            "--property=KillMode=control-group",
            "--property=TimeoutStopSec=8s",
            "--property=UMask=0077",
            "--",
            *exec_cmd,
            str(space.slot),
            space.display,
            resolution,
            str(space.xauthority),
            str(space.view_socket),
            str(ready_file),
        ]
        subprocess.run(cmd, check=True, timeout=10.0)
        deadline = time.monotonic() + self.session_timeout
        while time.monotonic() < deadline:
            if ready_file.exists() and space.view_socket.is_socket():
                return
            if self.is_unit_active(space) is False:
                raise RuntimeError(
                    f"Space {space.slot} session unit {space.session_unit} exited before becoming ready"
                )
            time.sleep(0.1)
        raise RuntimeError(f"Space {space.slot} did not become ready within {self.session_timeout}s")

    def is_unit_active(self, space: Space) -> bool | None:
        return self._systemctl_is_active(space.session_unit)

    def is_alive(self, space: Space) -> bool | None:
        active = self.is_unit_active(space)
        if active is None:
            return None
        if active is False:
            return False
        return space.view_socket.is_socket()

    def run_app(self, space: Space, argv: list[str], cwd: str) -> str:
        unit = f"t3os-space-{space.slot}-app-{secrets.token_hex(4)}.service"
        app_path = os.environ.get("T3OS_SPACE_APP_PATH")
        path_args = ["-E", f"PATH={app_path}"] if app_path else []
        launch_argv = list(argv)
        if app_path and "/" not in launch_argv[0]:
            resolved = shutil.which(launch_argv[0], path=app_path)
            if resolved:
                launch_argv[0] = resolved
        cmd = [
            "systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--expand-environment=no",
            f"--slice={space.slice_name}",
            f"--unit={unit}",
            "--property=ExitType=cgroup",
            "--property=KillMode=control-group",
            "--property=TimeoutStopSec=5s",
            f"--property=After={space.session_unit}",
            f"--working-directory={cwd}",
            *path_args,
            "-E",
            f"DISPLAY={space.display}",
            "-E",
            f"XAUTHORITY={space.xauthority}",
            "-E",
            f"XDG_CACHE_HOME={space.xdg_cache_dir}",
            "-E",
            f"T3OS_SPACE_ID={space.alloc_id}",
            "-E",
            f"T3OS_SPACE_SLOT={space.slot}",
            "--",
            *launch_argv,
        ]
        subprocess.run(cmd, check=True, timeout=10.0)
        return unit

    def stop_slices(self, slice_names: list[str], timeout: float = 12.0) -> dict[str, bool]:
        """Stop one or more slices in parallel under one shared deadline."""
        if not slice_names:
            return {}
        unique = list(dict.fromkeys(slice_names))
        deadline = time.monotonic() + timeout
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {name: False for name in unique}
            subprocess.run(
                ["systemctl", "--user", "stop", "--no-block", *unique],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=min(10.0, remaining),
            )
        except (OSError, subprocess.SubprocessError):
            return {name: False for name in unique}

        remaining_units = set(unique)
        while remaining_units:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            for name in list(remaining_units):
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                if self._systemctl_is_active(name, timeout=min(3.0, left)) is False:
                    remaining_units.remove(name)
            if remaining_units:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                time.sleep(min(0.1, left))
        return {name: (name not in remaining_units) for name in unique}

    def stop_slice(self, slice_name: str) -> bool:
        return self.stop_slices([slice_name]).get(slice_name, False)

    def stop_all_slices(self) -> dict[str, bool] | None:
        try:
            res = subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "list-units",
                    "--type=slice",
                    "--all",
                    "--no-legend",
                    "--plain",
                    "t3os-space-*.slice",
                ],
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=10.0,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        names = [
            parts[0]
            for line in res.stdout.splitlines()
            if (parts := line.split())
            and parts[0].startswith("t3os-space-")
            and parts[0].endswith(".slice")
        ]
        return self.stop_slices(names)


class SpaceManager:
    """Thread-safe lifecycle manager for per-agent X11 spaces."""

    def __init__(
        self,
        config: dict[str, Any],
        runtime_root: Path,
        cache_root: Path,
        downloads_root: Path,
        backend: Any,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.resolution: str = config["resolution"]
        self.grace_seconds: int = int(config["graceSeconds"])
        self.max_spaces: int = int(config["maxSpaces"])
        self.max_waiting: int = int(config["maxWaiting"])
        self.display_base: int = int(config["displayBase"])
        self.browser: str = str(config.get("browser", "chromium"))

        if self.grace_seconds <= 0:
            raise ValueError("graceSeconds must be positive")
        if self.max_spaces < 1:
            raise ValueError("maxSpaces must be at least 1")
        if self.max_waiting < 1 or self.max_waiting > self.max_spaces:
            raise ValueError("maxWaiting must be between 1 and maxSpaces")

        self.runtime_root = runtime_root
        self.spaces_runtime = runtime_root / "spaces"
        self.cache_root = cache_root
        self.downloads_root = downloads_root
        self.backend = backend
        self.clock = clock

        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.stopping = False

        self.live: dict[int, Space] = {}
        self.by_key: dict[str, int] = {}
        self.waiting: list[int] = []  # slots ordered oldest-waiting first
        self.free: list[int] = list(range(1, self.max_spaces + 1))
        self.probing_slots: set[int] = set()
        self.starting_slots: set[int] = set()
        self.inflight_keys: dict[str, threading.Event] = {}
        self.cleanup_pending: dict[int, Space] = {}

    def reconcile_startup(self) -> None:
        """Stop leftover slices and remove recognized abandoned dirs only for confirmed-stopped slices."""
        ensure_owned_directory(self.runtime_root, 0o700)
        ensure_owned_directory(self.spaces_runtime, 0o700)
        ensure_owned_directory(self.cache_root, 0o700)

        stopped = self.backend.stop_all_slices()
        discovery_failed = stopped is None
        unconfirmed_slots: set[int] = set()
        if stopped is not None:
            for slice_name, is_stopped in stopped.items():
                if not is_stopped:
                    m = re.fullmatch(r"t3os-space-([1-9][0-9]*)\.slice", slice_name)
                    if m:
                        unconfirmed_slots.add(int(m.group(1)))

        pending_by_slot: dict[int, str] = {}
        for parent in (self.spaces_runtime, self.cache_root):
            for entry in list(parent.iterdir()):
                if not ALLOC_DIR_RE.fullmatch(entry.name):
                    print(
                        f"t3os-spaced startup: leaving unexpected entry untouched: {entry}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
                if entry.is_symlink() or not entry.is_dir():
                    print(
                        f"t3os-spaced startup: leaving non-directory entry untouched: {entry}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
                slot = int(entry.name.split("-", 1)[0][1:])
                if discovery_failed or slot in unconfirmed_slots:
                    print(
                        f"t3os-spaced startup: deferring cleanup for {entry} "
                        "(slice state unconfirmed)",
                        file=sys.stderr,
                        flush=True,
                    )
                    pending_by_slot.setdefault(slot, entry.name)
                    continue
                try:
                    safe_rmtree(entry, parent)
                except (OSError, ValueError) as exc:
                    print(
                        f"t3os-spaced startup: failed to remove stale dir {entry}: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )
                    pending_by_slot.setdefault(slot, entry.name)

        now = self.clock()
        with self.lock:
            for slot in sorted(unconfirmed_slots | set(pending_by_slot)):
                if not (1 <= slot <= self.max_spaces):
                    continue
                alloc_id = pending_by_slot.get(slot, f"s{slot}-000000000000")
                disp_num = display_number(self.display_base, slot)
                rt_dir = self.spaces_runtime / alloc_id
                c_dir = self.cache_root / alloc_id
                if slot in self.free:
                    self.free.remove(slot)
                self.cleanup_pending[slot] = Space(
                    slot=slot,
                    alloc_id=alloc_id,
                    display=f":{disp_num}",
                    display_num=disp_num,
                    key="",
                    label="stale",
                    slice_name=f"t3os-space-{slot}.slice",
                    session_unit=f"t3os-space-{slot}-session-{alloc_id}.service",
                    runtime_dir=rt_dir,
                    xauthority=rt_dir / "Xauthority",
                    view_socket=rt_dir / "view.sock",
                    cache_dir=c_dir,
                    profile_dir=c_dir / "chromium",
                    xdg_cache_dir=c_dir / "cache",
                    downloads_dir=self.downloads_root / f"screen-{slot}",
                    created_at=now,
                    last_used_at=now,
                    tearing_down=True,
                )

    def _prepare_dirs(self, space: Space) -> None:
        ensure_owned_directory(self.spaces_runtime, 0o700)
        ensure_owned_directory(self.cache_root, 0o700)
        space.runtime_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        os.chmod(space.runtime_dir, 0o700)
        space.cache_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        os.chmod(space.cache_dir, 0o700)
        space.profile_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        (space.profile_dir / "Default").mkdir(mode=0o700, parents=False, exist_ok=False)
        space.xdg_cache_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
        space.downloads_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        prefs = {"download": {"default_directory": str(space.downloads_dir)}}
        atomic_write(
            space.profile_dir / "Default" / "Preferences",
            json.dumps(prefs).encode(),
            mode=0o600,
        )
        atomic_write(
            space.runtime_dir / "metadata.json",
            json.dumps(space.to_dict(self.clock()), indent=2).encode(),
            mode=0o600,
        )

    def _remove_space_dirs(self, space: Space) -> bool:
        ok = True
        for target, parent in (
            (space.runtime_dir, self.spaces_runtime),
            (space.cache_dir, self.cache_root),
        ):
            if not target.exists() and not target.is_symlink():
                continue
            try:
                safe_rmtree(target, parent)
            except (OSError, ValueError) as exc:
                print(
                    f"t3os-spaced cleanup: failed to remove {target}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                ok = False
        return ok

    def _wait_in_flight_ops(
        self, spaces: list[Space], timeout: float = 15.0
    ) -> tuple[list[Space], list[Space]]:
        deadline = time.monotonic() + timeout
        with self.lock:
            for sp in spaces:
                sp.tearing_down = True
            while any(sp.in_flight_ops > 0 for sp in spaces):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cond.wait(timeout=remaining)
            ready = [sp for sp in spaces if sp.in_flight_ops == 0]
            busy = [sp for sp in spaces if sp.in_flight_ops > 0]
        return ready, busy

    def _detach_locked(self, slot: int) -> Space | None:
        space = self.live.pop(slot, None)
        if space is None:
            return None
        space.tearing_down = True
        if space.key and self.by_key.get(space.key) == slot:
            del self.by_key[space.key]
        if slot in self.waiting:
            self.waiting.remove(slot)
        return space

    def _release_slot_locked(self, slot: int) -> None:
        self.cleanup_pending.pop(slot, None)
        if slot in self.free:
            self.free.remove(slot)
        self.free.append(slot)
        self.cond.notify_all()

    def _destroy_many(
        self,
        spaces: list[Space],
        wait_timeout: float = 15.0,
        *,
        clear_starting: bool = False,
    ) -> dict[int, bool]:
        """Stop slices in parallel, remove directories, and only free confirmed-clean slots."""
        if not spaces:
            return {}
        ready, still_busy = self._wait_in_flight_ops(spaces, timeout=wait_timeout)
        results: dict[int, bool] = {}

        for sp in still_busy:
            results[sp.slot] = False
            with self.lock:
                if clear_starting:
                    self.starting_slots.discard(sp.slot)
                print(
                    f"t3os-spaced cleanup: deferring slot {sp.slot} ({sp.alloc_id}) "
                    f"with {sp.in_flight_ops} in-flight op(s)",
                    file=sys.stderr,
                    flush=True,
                )
                self.cleanup_pending[sp.slot] = sp
                self.cond.notify_all()

        if not ready:
            return results

        slice_names = [sp.slice_name for sp in ready]
        if hasattr(self.backend, "stop_slices"):
            stopped_map = self.backend.stop_slices(slice_names)
        else:
            stopped_map = {
                sp.slice_name: bool(self.backend.stop_slice(sp.slice_name)) for sp in ready
            }

        for sp in ready:
            slice_clean = bool(stopped_map.get(sp.slice_name, False))
            dirs_clean = self._remove_space_dirs(sp) if slice_clean else False
            clean = slice_clean and dirs_clean
            results[sp.slot] = clean
            with self.lock:
                # Atomically clear starting reservation before releasing slot to free.
                if clear_starting:
                    self.starting_slots.discard(sp.slot)
                if clean:
                    self._release_slot_locked(sp.slot)
                else:
                    print(
                        f"t3os-spaced cleanup: slot {sp.slot} ({sp.alloc_id}) pending retry "
                        f"(slice_clean={slice_clean}, dirs_clean={dirs_clean})",
                        file=sys.stderr,
                        flush=True,
                    )
                    self.cleanup_pending[sp.slot] = sp
                    self.cond.notify_all()
        return results

    def _destroy_detached(self, space: Space, *, clear_starting: bool = False) -> bool:
        return self._destroy_many([space], clear_starting=clear_starting).get(space.slot, False)

    def _enter_waiting_locked(self, space: Space, now: float) -> list[Space]:
        space.last_used_at = now
        space.expires_at = now + self.grace_seconds
        if space.slot in self.waiting:
            self.waiting.remove(space.slot)
        self.waiting.append(space.slot)
        evicted: list[Space] = []
        while len(self.waiting) > self.max_waiting:
            oldest_slot = self.waiting.pop(0)
            victim = self._detach_locked(oldest_slot)
            if victim is not None:
                evicted.append(victim)
        self.cond.notify_all()
        return evicted

    def _resolve_existing_locked(self, key: str, slot: int | None) -> Space | None:
        if slot is not None:
            return self.live.get(slot)
        if key:
            mapped = self.by_key.get(key)
            if mapped is not None:
                return self.live.get(mapped)
        return None

    def _reserve_slot_for_start(self) -> int:
        """Select and probe a free slot outside self.lock, evicting waiting spaces if full."""
        while True:
            skipped: list[int] = []
            while True:
                with self.lock:
                    if self.stopping:
                        for s in skipped:
                            if s not in self.free:
                                self.free.append(s)
                        raise RuntimeError("Service is shutting down")
                    candidate = next(
                        (s for s in self.free if s not in self.probing_slots and s not in skipped),
                        None,
                    )
                    if candidate is None:
                        break
                    self.free.remove(candidate)
                    self.probing_slots.add(candidate)

                disp_num = display_number(self.display_base, candidate)
                try:
                    busy = self.backend.is_slot_busy(candidate, disp_num)
                except Exception:
                    with self.lock:
                        self.probing_slots.discard(candidate)
                        if candidate not in self.free:
                            self.free.append(candidate)
                        for s in skipped:
                            if s not in self.free:
                                self.free.append(s)
                        self.cond.notify_all()
                    raise
                with self.lock:
                    self.probing_slots.discard(candidate)
                    if self.stopping:
                        self.free.append(candidate)
                        for s in skipped:
                            if s not in self.free:
                                self.free.append(s)
                        self.cond.notify_all()
                        raise RuntimeError("Service is shutting down")
                    if not busy:
                        for s in skipped:
                            if s not in self.free:
                                self.free.append(s)
                        self.starting_slots.add(candidate)
                        self.cond.notify_all()
                        return candidate
                    skipped.append(candidate)

            # No immediately free non-busy slot; restore skipped slots and try evicting a waiting space.
            victim: Space | None = None
            with self.lock:
                for s in skipped:
                    if s not in self.free:
                        self.free.append(s)
                if self.waiting:
                    oldest_slot = self.waiting.pop(0)
                    victim = self._detach_locked(oldest_slot)
            if victim is None:
                raise RuntimeError(f"All {self.max_spaces} spaces are in use")
            clean = self._destroy_detached(victim)
            if not clean:
                # Could not clean the evicted slot; loop to try another waiting slot if any.
                continue

    def acquire(
        self,
        *,
        key: str = "",
        label: str = "agent",
        hold: bool = False,
        slot: int | None = None,
    ) -> tuple[dict[str, Any], tuple[int, str] | None]:
        """Acquire an existing or newly allocated space.

        Returns `(reply_dict, lease)` where `lease` is `(slot, alloc_id)` iff `hold=True`.
        """
        key = validate_key(key)
        label = sanitize_label(label)
        slot = validate_slot(slot, self.max_spaces)
        recovered = False

        while True:
            evicted: list[Space] = []
            wait_event: threading.Event | None = None
            candidate: Space | None = None

            with self.lock:
                if self.stopping:
                    raise RuntimeError("Service is shutting down")
                existing = self._resolve_existing_locked(key, slot)
                if existing is not None:
                    candidate = existing
                elif slot is not None:
                    raise KeyError(f"Space {slot} is not running")
                elif key and key in self.inflight_keys:
                    wait_event = self.inflight_keys[key]
                else:
                    if key:
                        wait_event = threading.Event()
                        self.inflight_keys[key] = wait_event
                    break

            if wait_event is not None:
                wait_event.wait(timeout=30.0)
                continue

            assert candidate is not None
            alive = self.backend.is_alive(candidate)
            dead: Space | None = None
            with self.lock:
                if self.stopping:
                    raise RuntimeError("Service is shutting down")
                current = self.live.get(candidate.slot)
                if current is not candidate or current.tearing_down:
                    continue
                if alive is False:
                    dead = self._detach_locked(candidate.slot)
                    recovered = True
                else:
                    now = self.clock()
                    current.last_used_at = now
                    if hold:
                        current.leases += 1
                        current.expires_at = None
                        if current.slot in self.waiting:
                            self.waiting.remove(current.slot)
                        self.cond.notify_all()
                        reply = current.to_dict(now)
                        reply["reused"] = True
                        return reply, (current.slot, current.alloc_id)
                    if current.leases == 0:
                        evicted = self._enter_waiting_locked(current, now)
                    reply = current.to_dict(now)
                    reply["reused"] = True
                    break
            if dead is not None:
                self._destroy_detached(dead)
                if slot is not None:
                    raise RuntimeError(f"Space {slot} died and was cleaned up")
                continue

        if "reply" in locals():
            self._destroy_many(evicted)
            return reply, None

        # We own the single-flight key reservation (if key != ""); ensure we always release it.
        chosen_slot: int | None = None
        space: Space | None = None
        evicted_waiting: list[Space] = []
        try:
            chosen_slot = self._reserve_slot_for_start()
            disp_num = display_number(self.display_base, chosen_slot)
            alloc_id = f"s{chosen_slot}-{secrets.token_hex(6)}"
            now = self.clock()
            runtime_dir = self.spaces_runtime / alloc_id
            cache_dir = self.cache_root / alloc_id
            space = Space(
                slot=chosen_slot,
                alloc_id=alloc_id,
                display=f":{disp_num}",
                display_num=disp_num,
                key=key,
                label=label,
                slice_name=f"t3os-space-{chosen_slot}.slice",
                session_unit=f"t3os-space-{chosen_slot}-session-{alloc_id}.service",
                runtime_dir=runtime_dir,
                xauthority=runtime_dir / "Xauthority",
                view_socket=runtime_dir / "view.sock",
                cache_dir=cache_dir,
                profile_dir=cache_dir / "chromium",
                xdg_cache_dir=cache_dir / "cache",
                downloads_dir=self.downloads_root / f"screen-{chosen_slot}",
                created_at=now,
                last_used_at=now,
                leases=1 if hold else 0,
            )
            self._prepare_dirs(space)
            self.backend.start_session(space, self.resolution)

            published = False
            with self.lock:
                if not self.stopping:
                    self.live[chosen_slot] = space
                    if key:
                        self.by_key[key] = chosen_slot
                    self.starting_slots.discard(chosen_slot)
                    published = True
                    if not hold:
                        evicted_waiting = self._enter_waiting_locked(space, self.clock())
                    reply = space.to_dict(self.clock())
                    reply["reused"] = False
                    if recovered:
                        reply["recovered"] = True
                    lease = (chosen_slot, alloc_id) if hold else None
                    self.cond.notify_all()
            if not published:
                raise RuntimeError("Service is shutting down")
        except Exception:
            if space is not None:
                # Atomically clear starting_slots and release the slot inside _destroy_many.
                self._destroy_detached(space, clear_starting=True)
            elif chosen_slot is not None:
                with self.lock:
                    self.starting_slots.discard(chosen_slot)
                    self._release_slot_locked(chosen_slot)
            raise
        finally:
            if key:
                with self.lock:
                    ev = self.inflight_keys.pop(key, None)
                    if ev is not None:
                        ev.set()
                    self.cond.notify_all()

        self._destroy_many(evicted_waiting)
        return reply, lease

    def release(self, slot: int, alloc_id: str) -> None:
        evicted: list[Space] = []
        with self.lock:
            space = self.live.get(slot)
            if space is None or space.alloc_id != alloc_id or space.tearing_down:
                return
            if space.leases > 0:
                space.leases -= 1
            if space.leases == 0:
                evicted = self._enter_waiting_locked(space, self.clock())
        self._destroy_many(evicted)

    def _run_with_op_guard(
        self,
        *,
        key: str,
        slot: int | None,
        label: str,
        action: Callable[[Space], str],
    ) -> dict[str, Any]:
        """Acquire with a temporary lease + in-flight op guard so teardown cannot race launch."""
        info, lease = self.acquire(key=key, label=label, hold=True, slot=slot)
        assert lease is not None
        held_slot, alloc_id = lease
        space: Space | None = None
        try:
            with self.lock:
                candidate = self.live.get(held_slot)
                if candidate is None or candidate.alloc_id != alloc_id or candidate.tearing_down:
                    raise RuntimeError("Space closed before command could start")
                candidate.in_flight_ops += 1
                space = candidate
            unit = action(space)
        finally:
            if space is not None:
                with self.lock:
                    space.in_flight_ops -= 1
                    self.cond.notify_all()
            self.release(held_slot, alloc_id)
        with self.lock:
            current = self.live.get(held_slot)
            if current is not None and current.alloc_id == alloc_id:
                info = current.to_dict(self.clock())
        return info | {"unit": unit}

    def run(
        self,
        *,
        argv: list[str],
        key: str = "",
        slot: int | None = None,
        label: str = "agent",
        cwd: str | None = None,
    ) -> dict[str, Any]:
        argv = validate_argv(argv)
        cwd_valid = validate_cwd(cwd)
        return self._run_with_op_guard(
            key=key,
            slot=slot,
            label=label,
            action=lambda sp: self.backend.run_app(sp, argv, cwd_valid),
        )

    def launch_browser(
        self,
        *,
        key: str = "",
        slot: int | None = None,
        label: str = "agent",
        url: str | None = None,
    ) -> dict[str, Any]:
        validated_url = validate_browser_url(url)

        def start_chromium(sp: Space) -> str:
            argv = [
                self.browser,
                "--no-first-run",
                "--no-default-browser-check",
                "--password-store=basic",
                f"--user-data-dir={sp.profile_dir}",
                *(["--", validated_url] if validated_url else []),
            ]
            return self.backend.run_app(sp, argv, str(Path.home()))

        return self._run_with_op_guard(
            key=key,
            slot=slot,
            label=label,
            action=start_chromium,
        )

    def touch(self, *, key: str = "", slot: int | None = None) -> dict[str, Any]:
        key = validate_key(key)
        slot = validate_slot(slot, self.max_spaces)
        evicted: list[Space] = []
        with self.lock:
            space = self._resolve_existing_locked(key, slot)
            if space is None:
                raise KeyError("Space not found")
            now = self.clock()
            space.last_used_at = now
            if space.leases == 0:
                evicted = self._enter_waiting_locked(space, now)
            reply = space.to_dict(now)
        self._destroy_many(evicted)
        return reply

    def info(self, *, key: str = "", slot: int | None = None) -> dict[str, Any]:
        key = validate_key(key)
        slot = validate_slot(slot, self.max_spaces)
        with self.lock:
            space = self._resolve_existing_locked(key, slot)
            if space is None:
                raise KeyError("Space not found")
            return space.to_dict(self.clock())

    def list_spaces(self) -> dict[str, Any]:
        with self.lock:
            now = self.clock()
            return {
                "spaces": [self.live[slot].to_dict(now) for slot in sorted(self.live)],
                "cleanup_pending": sorted(self.cleanup_pending),
                "config": {
                    "resolution": self.resolution,
                    "grace_seconds": self.grace_seconds,
                    "max_spaces": self.max_spaces,
                    "max_waiting": self.max_waiting,
                    "memory_max": self.config.get("memoryMax"),
                    "memory_swap_max": self.config.get("memorySwapMax"),
                },
            }

    def stop(
        self, *, key: str = "", slot: int | None = None, stop_all: bool = False
    ) -> dict[str, Any]:
        if stop_all:
            with self.lock:
                victims = [
                    v
                    for s in sorted(list(self.live))
                    if (v := self._detach_locked(s)) is not None
                ]
            results = self._destroy_many(victims)
            return {
                "stopped": [v.slot for v in victims],
                "clean": all(results.values()) if results else True,
            }
        key = validate_key(key)
        slot = validate_slot(slot, self.max_spaces)
        with self.lock:
            space = self._resolve_existing_locked(key, slot)
            if space is None:
                raise KeyError("Space not found")
            victim = self._detach_locked(space.slot)
        if victim is not None:
            clean = self._destroy_detached(victim)
            return {"stopped": [victim.slot], "clean": clean}
        return {"stopped": [], "clean": True}

    def sweep_once(self, check_liveness: bool = True) -> list[int]:
        """Reap expired waiting spaces, retry pending cleanups, and optionally probe live spaces."""
        now = self.clock()
        expired: list[Space] = []
        check_candidates: list[Space] = []
        pending_retries: list[Space] = []
        with self.lock:
            for slot in list(self.waiting):
                space = self.live.get(slot)
                if space is not None and space.expires_at is not None and now >= space.expires_at:
                    victim = self._detach_locked(slot)
                    if victim is not None:
                        expired.append(victim)
            if check_liveness:
                check_candidates = list(self.live.values())
            pending_retries = list(self.cleanup_pending.values())

        dead: list[Space] = []
        for candidate in check_candidates:
            if self.backend.is_alive(candidate) is False:
                with self.lock:
                    if self.live.get(candidate.slot) is candidate and not candidate.tearing_down:
                        victim = self._detach_locked(candidate.slot)
                        if victim is not None:
                            dead.append(victim)

        to_destroy = expired + dead
        if to_destroy:
            self._destroy_many(to_destroy)
        if pending_retries:
            self._destroy_many(pending_retries)
        return [sp.slot for sp in to_destroy]

    def _next_wait_seconds_locked(self, poll_interval: float = 5.0) -> float:
        now = self.clock()
        deadlines = [
            space.expires_at - now
            for slot in self.waiting
            if (space := self.live.get(slot)) is not None and space.expires_at is not None
        ]
        if not deadlines:
            return poll_interval
        return max(0.05, min(poll_interval, min(deadlines)))

    def next_wait_seconds(self, poll_interval: float = 5.0) -> float:
        with self.lock:
            return self._next_wait_seconds_locked(poll_interval)

    def reaper_loop(self, poll_interval: float = 5.0) -> None:
        last_liveness = self.clock()
        while True:
            with self.lock:
                if self.stopping:
                    return
                timeout = self._next_wait_seconds_locked(poll_interval)
                self.cond.wait(timeout=timeout)
                if self.stopping:
                    return
            now = self.clock()
            do_liveness = (now - last_liveness) >= poll_interval
            if do_liveness:
                last_liveness = now
            try:
                self.sweep_once(check_liveness=do_liveness)
            except Exception as exc:
                print(f"t3os-spaced reaper error: {exc}", file=sys.stderr, flush=True)

    def shutdown(self, drain_timeout: float = 22.0) -> None:
        deadline = time.monotonic() + drain_timeout
        with self.lock:
            self.stopping = True
            self.cond.notify_all()
            while self.starting_slots or self.probing_slots:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.cond.wait(timeout=remaining)
        self.stop(stop_all=True)
        with self.lock:
            pending = list(self.cleanup_pending.values())
        if pending:
            self._destroy_many(pending)
        self.backend.stop_all_slices()


def check_peer_uid(conn: socket.socket) -> None:
    if sys.platform != "linux":
        return
    creds = conn.getsockopt(socket.SOL_SOCKET, SO_PEERCRED, struct.calcsize("iII"))
    _pid, uid, _gid = struct.unpack("iII", creds)
    if uid != os.getuid():
        raise PermissionError(f"Rejected peer UID {uid}")


class ControlHandler(socketserver.StreamRequestHandler):
    manager: SpaceManager
    conn_semaphore: threading.Semaphore

    def handle(self) -> None:
        if not self.conn_semaphore.acquire(blocking=False):
            return
        held_leases: set[tuple[int, str]] = set()
        try:
            check_peer_uid(self.connection)
            self.connection.settimeout(INITIAL_REQUEST_TIMEOUT)
            while True:
                raw = self.rfile.readline(MAX_LINE_BYTES + 1)
                if not raw:
                    break
                if len(raw) > MAX_LINE_BYTES:
                    self._send({"error": "request exceeds maximum line size"})
                    break
                try:
                    req = json.loads(raw.decode("utf-8"))
                    if not isinstance(req, dict):
                        raise ValueError("request must be a JSON object")
                    reply, lease = self._dispatch(req, held_leases)
                    if lease is not None:
                        held_leases.add(lease)
                        # Once a connection holds a lease, allow it to remain open indefinitely.
                        self.connection.settimeout(None)
                except Exception as exc:
                    reply = {"error": str(exc)}
                self._send(reply)
        except (TimeoutError, OSError):
            pass
        finally:
            for slot, alloc_id in held_leases:
                self.manager.release(slot, alloc_id)
            self.conn_semaphore.release()

    def _send(self, payload: dict[str, Any]) -> None:
        self.wfile.write((json.dumps(payload) + "\n").encode("utf-8"))
        self.wfile.flush()

    def _dispatch(
        self, req: dict[str, Any], held_leases: set[tuple[int, str]]
    ) -> tuple[dict[str, Any], tuple[int, str] | None]:
        op = req.get("op")
        if op == "acquire":
            hold = bool(req.get("hold", False))
            if hold and len(held_leases) >= self.manager.max_spaces:
                raise ValueError("Connection lease limit reached")
            reply, lease = self.manager.acquire(
                key=req.get("key", ""),
                label=req.get("label", "agent"),
                hold=hold,
                slot=req.get("slot"),
            )
            # Deduplicate repeated hold requests for the same allocation on one connection.
            if lease is not None and lease in held_leases:
                self.manager.release(*lease)
                with contextlib.suppress(KeyError):
                    reply = self.manager.info(slot=lease[0]) | {"reused": reply.get("reused", True)}
                return reply, None
            return reply, lease
        if op == "run":
            return (
                self.manager.run(
                    argv=req.get("argv"),
                    key=req.get("key", ""),
                    slot=req.get("slot"),
                    label=req.get("label", "agent"),
                    cwd=req.get("cwd"),
                ),
                None,
            )
        if op == "browser":
            if "args" in req and req["args"] is not None:
                raise ValueError("Custom browser flags are not supported")
            return (
                self.manager.launch_browser(
                    key=req.get("key", ""),
                    slot=req.get("slot"),
                    label=req.get("label", "agent"),
                    url=req.get("url"),
                ),
                None,
            )
        if op == "touch":
            return (
                self.manager.touch(key=req.get("key", ""), slot=req.get("slot")),
                None,
            )
        if op == "info":
            return (
                self.manager.info(key=req.get("key", ""), slot=req.get("slot")),
                None,
            )
        if op == "list":
            return self.manager.list_spaces(), None
        if op == "stop":
            return (
                self.manager.stop(
                    key=req.get("key", ""),
                    slot=req.get("slot"),
                    stop_all=bool(req.get("all", False)),
                ),
                None,
            )
        raise ValueError(f"Unknown operation: {op!r}")


class ControlServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        socket_path: Path,
        manager: SpaceManager,
        inherited_fd: int | None = None,
        max_connections: int = MAX_CONNECTIONS,
    ) -> None:
        class BoundHandler(ControlHandler):
            pass

        BoundHandler.manager = manager
        BoundHandler.conn_semaphore = threading.Semaphore(max_connections)
        if inherited_fd is not None:
            super().__init__(str(socket_path), BoundHandler, bind_and_activate=False)
            self.socket.close()
            self.socket = socket.fromfd(inherited_fd, socket.AF_UNIX, socket.SOCK_STREAM)
            os.close(inherited_fd)
        else:
            with contextlib.suppress(FileNotFoundError):
                socket_path.unlink()
            super().__init__(str(socket_path), BoundHandler, bind_and_activate=True)
            os.chmod(socket_path, 0o600)


def inherited_listen_fd() -> int | None:
    try:
        listen_pid = int(os.environ.get("LISTEN_PID", "0"))
        listen_fds = int(os.environ.get("LISTEN_FDS", "0"))
    except ValueError:
        return None
    if listen_pid == os.getpid() and listen_fds >= 1:
        os.set_inheritable(SD_LISTEN_FDS_START, False)
        return SD_LISTEN_FDS_START
    return None


def run_daemon() -> None:
    os.umask(0o077)
    config = load_config()
    runtime_root = canonical_runtime_root()
    cache_root = canonical_cache_root()
    downloads_root = canonical_downloads_root()
    backend = SystemdBackend(Path(__file__).resolve())
    manager = SpaceManager(config, runtime_root, cache_root, downloads_root, backend)
    manager.reconcile_startup()

    reaper = threading.Thread(target=manager.reaper_loop, daemon=True)
    reaper.start()

    sock_path = runtime_root / "ctl.sock"
    fd = inherited_listen_fd()
    server = ControlServer(sock_path, manager, inherited_fd=fd)

    def handle_signal(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    try:
        server.serve_forever()
    finally:
        server.server_close()
        manager.shutdown()
        reaper.join(timeout=5.0)


def _succeeds(cmd: list[str], env: dict[str, str]) -> bool:
    try:
        return (
            subprocess.run(
                cmd,
                check=False,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def _has_openbox(env: dict[str, str]) -> bool:
    try:
        prop = subprocess.check_output(
            ["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"],
            env=env,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    parts = prop.split()
    if not parts:
        return False
    window = parts[-1]
    if not window.startswith(b"0x"):
        return False
    try:
        out = subprocess.run(
            ["xprop", "-id", window, "_NET_WM_NAME"],
            check=False,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return b'"Openbox"' in out


def _wait_for(
    process: subprocess.Popen[Any],
    name: str,
    check: Callable[[], bool],
    timeout: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise RuntimeError(f"{name} did not become ready (exit {process.poll()})")


def run_session(argv: list[str]) -> None:
    """Supervise Xvnc + Openbox inside a single space's systemd slice."""
    if len(argv) != 6:
        raise SystemExit(
            "Usage: daemon.py session SLOT DISPLAY RESOLUTION XAUTH VIEW_SOCK READY_FILE"
        )
    slot_str, screen, resolution, xauth_path, view_sock_path, ready_path = argv
    if not RESOLUTION_RE.fullmatch(resolution):
        raise ValueError(f"Invalid resolution: {resolution}")

    os.umask(0o077)
    xauth = Path(xauth_path)
    view_sock = Path(view_sock_path)
    ready = Path(ready_path)

    xauth.touch(mode=0o600, exist_ok=True)
    os.chmod(xauth, 0o600)
    env = os.environ | {"DISPLAY": screen, "XAUTHORITY": str(xauth)}
    subprocess.run(
        ["xauth", "-q", "source", "-"],
        input=f"add {screen} . {secrets.token_hex(16)}\n",
        text=True,
        check=True,
        env=env,
    )

    stop_event = threading.Event()

    def on_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    xvnc = subprocess.Popen(
        [
            "Xvnc",
            screen,
            "-geometry",
            resolution,
            "-depth",
            "24",
            "-nolisten",
            "tcp",
            "-noreset",
            "-auth",
            str(xauth),
            "-desktop",
            f"{socket.gethostname()} space {slot_str}",
            "-rfbport",
            "-1",
            "-rfbunixpath",
            str(view_sock),
            "-rfbunixmode",
            "0600",
            "-SecurityTypes",
            "None",
            "-AlwaysShared=1",
            "-DisconnectClients=0",
            "-AcceptSetDesktopSize=0",
            "-AcceptCutText=0",
            "-SendCutText=0",
        ],
        env=env,
    )
    wm: subprocess.Popen[Any] | None = None
    try:
        _wait_for(
            xvnc,
            "Xvnc",
            lambda: view_sock.is_socket() and _succeeds(["xdpyinfo"], env),
            timeout=15.0,
        )
        subprocess.run(["xsetroot", "-solid", "#101722"], check=True, env=env)
        wm = subprocess.Popen(["openbox", "--sm-disable"], env=env)
        _wait_for(wm, "Openbox", lambda: _has_openbox(env), timeout=10.0)
        atomic_write(ready, b"ready\n", mode=0o600)

        while not stop_event.is_set() and xvnc.poll() is None:
            if wm.poll() is not None:
                print(f"Restarting Openbox on space {slot_str}", file=sys.stderr, flush=True)
                wm = subprocess.Popen(["openbox", "--sm-disable"], env=env)
                _wait_for(wm, "Openbox", lambda: _has_openbox(env), timeout=10.0)
            stop_event.wait(0.5)

        if not stop_event.is_set():
            raise RuntimeError(f"Xvnc exited unexpectedly with code {xvnc.poll()}")
    finally:
        for proc in (wm, xvnc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (wm, xvnc):
            if proc is not None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=5)
                if proc.poll() is None:
                    proc.kill()


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: daemon.py daemon | session ...")
    mode = sys.argv[1]
    if mode == "daemon":
        run_daemon()
    elif mode == "session":
        run_session(sys.argv[2:])
    else:
        raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    main()
