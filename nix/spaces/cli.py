"""CLI client for T3OS per-agent X11 spaces (t3os space ...)."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import secrets
import select
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any


def control_socket_path() -> Path:
    """Resolve the canonical per-user socket path, independent of $XDG_RUNTIME_DIR.

    t3os-sunshine sets XDG_RUNTIME_DIR=/run/t3os-sunshine and PrivateTmp=true,
    so resolving /run/user/<uid>/t3os-spaces/ctl.sock directly lets viewers
    inside the shared desktop talk to t3os-spaced without weakening PrivateTmp.
    """
    override = os.environ.get("T3OS_SPACES_RUNTIME_DIR")
    if override:
        return Path(override) / "ctl.sock"
    return Path(f"/run/user/{os.getuid()}/t3os-spaces/ctl.sock")


class ControlClient:
    def __init__(self, sock_path: Path | None = None, timeout: float = 30.0) -> None:
        self.sock_path = sock_path or control_socket_path()
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self.reader: Any = None

    def __enter__(self) -> "ControlClient":
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(str(self.sock_path))
        except OSError as exc:
            sock.close()
            raise RuntimeError(
                f"Cannot reach per-agent screen service at {self.sock_path} ({exc}). "
                "Check `systemctl --user status t3os-spaced.socket t3os-spaced.service`."
            ) from None
        self.sock = sock
        self.reader = sock.makefile("rb")
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.reader is not None:
            self.reader.close()
        if self.sock is not None:
            self.sock.close()

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert self.sock is not None and self.reader is not None
        try:
            self.sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            line = self.reader.readline()
        except TimeoutError:
            raise RuntimeError("Timed out waiting for the per-agent screen service") from None
        except OSError as exc:
            raise RuntimeError(f"Communication with per-agent screen service failed ({exc})") from None
        if not line:
            raise RuntimeError("The per-agent screen service closed the connection")
        reply = json.loads(line.decode("utf-8"))
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply


def parse_target(target: str) -> dict[str, Any]:
    if target.isascii() and target.isdigit():
        return {"slot": int(target)}
    return {"key": target}


def format_expiry(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins}m{secs:02d}s"


def print_space_summary(info: dict[str, Any]) -> None:
    print(f"slot={info['slot']} display={info['display']} state={info['state']}")
    print(f"xauthority={info['xauthority']}")
    print(f"view_socket={info['view_socket']}")
    print(f"profile_dir={info['profile_dir']}")
    print(f"downloads_dir={info['downloads_dir']}")


def cmd_list(args: argparse.Namespace) -> int:
    with ControlClient() as client:
        data = client.request({"op": "list"})
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    spaces = data["spaces"]
    if not spaces:
        print("No active per-agent spaces.")
        return 0
    print(f"{'SLOT':<5} {'DISPLAY':<8} {'STATE':<8} {'LEASES':<7} {'EXPIRES':<9} {'KEY':<24} LABEL")
    for item in spaces:
        print(
            f"{item['slot']:<5} {item['display']:<8} {item['state']:<8} "
            f"{item['leases']:<7} {format_expiry(item['expires_in_seconds']):<9} "
            f"{(item['key'] or '-'):<24} {item['label']}"
        )
    return 0


def cmd_ensure(args: argparse.Namespace) -> int:
    with ControlClient() as client:
        info = client.request(
            {"op": "acquire", "key": args.key or "", "label": args.label, "hold": False}
        )
    if args.json:
        print(json.dumps(info))
    else:
        print_space_summary(info)
    return 0


def cmd_hold(args: argparse.Namespace) -> int:
    stop = threading.Event()

    def on_signal(_signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    stdin_is_pipe = False
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
        stdin_is_pipe = stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)
    except OSError:
        stdin_is_pipe = False

    with ControlClient() as client:
        info = client.request(
            {"op": "acquire", "key": args.key or "", "label": args.label, "hold": True}
        )
        assert client.sock is not None
        client.sock.settimeout(None)
        if args.json:
            print(json.dumps(info), flush=True)
        else:
            print_space_summary(info)
            sys.stdout.flush()

        watch: list[Any] = [client.sock]
        if stdin_is_pipe:
            watch.append(sys.stdin)

        while not stop.is_set():
            try:
                ready, _, _ = select.select(watch, [], [], 0.2)
            except InterruptedError:
                continue
            if client.sock in ready:
                try:
                    data = client.sock.recv(1)
                except OSError:
                    data = b""
                if not data:
                    print(
                        "t3os space: lost connection to per-agent screen service",
                        file=sys.stderr,
                    )
                    return 1
            if stdin_is_pipe and sys.stdin in ready:
                try:
                    chunk = os.read(sys.stdin.fileno(), 64)
                except OSError:
                    break
                if not chunk:
                    break
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    argv = list(args.command)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print(
            "Usage: t3os space run [--key KEY | --slot N] [--label LABEL] -- COMMAND [ARG...]",
            file=sys.stderr,
        )
        return 2
    cwd = os.path.abspath(args.cwd) if args.cwd else os.getcwd()
    payload: dict[str, Any] = {
        "op": "run",
        "argv": argv,
        "label": args.label,
        "cwd": cwd,
    }
    if args.slot is not None:
        payload["slot"] = args.slot
    elif args.key:
        payload["key"] = args.key
    with ControlClient() as client:
        info = client.request(payload)
    if args.json:
        print(json.dumps(info))
    else:
        print(f"Started {info['unit']} on space {info['slot']} ({info['display']})")
    return 0


def cmd_exec(args: argparse.Namespace) -> int:
    argv = list(args.command)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print(
            "Usage: t3os space exec [--key KEY | --slot N] [--label LABEL] -- COMMAND [ARG...]",
            file=sys.stderr,
        )
        return 2
    req: dict[str, Any] = {"op": "acquire", "label": args.label, "hold": True}
    if args.slot is not None:
        req["slot"] = args.slot
    elif args.key:
        req["key"] = args.key

    with ControlClient() as client:
        info = client.request(req)
        assert client.sock is not None
        client.sock.settimeout(None)
        user_runtime = f"/run/user/{os.getuid()}"
        env = os.environ | {
            "DISPLAY": info["display"],
            "XAUTHORITY": info["xauthority"],
            "XDG_CACHE_HOME": info["xdg_cache_dir"],
            "T3OS_SPACE_ID": info["alloc_id"],
            "T3OS_SPACE_SLOT": str(info["slot"]),
        }
        if not os.environ.get("T3OS_SPACES_RUNTIME_DIR") and os.path.isdir(user_runtime):
            env["XDG_RUNTIME_DIR"] = user_runtime
            bus = f"{user_runtime}/bus"
            if os.path.exists(bus):
                env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"

        scope_unit = f"t3os-space-{info['slot']}-exec-{secrets.token_hex(4)}.scope"
        cmd = [
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            "--expand-environment=no",
            f"--slice={info['slice']}",
            f"--unit={scope_unit}",
            "--",
            *argv,
        ]
        proc = subprocess.Popen(cmd, env=env)
        received_signal: list[int] = []
        stop_requested = threading.Event()

        def forward_signal(signum: int, _frame: Any) -> None:
            received_signal.append(signum)
            stop_requested.set()
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.send_signal(signum)

        prev_term = signal.signal(signal.SIGTERM, forward_signal)
        prev_int = signal.signal(signal.SIGINT, forward_signal)
        try:
            while True:
                try:
                    rc = proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if stop_requested.is_set():
                        with contextlib.suppress(OSError, subprocess.SubprocessError):
                            subprocess.run(
                                ["systemctl", "--user", "stop", "--no-block", scope_unit],
                                env=env,
                                check=False,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=3.0,
                            )
                        try:
                            rc = proc.wait(timeout=5.0)
                        except subprocess.TimeoutExpired:
                            with contextlib.suppress(OSError):
                                proc.kill()
                            rc = proc.wait()
                        break
        except KeyboardInterrupt:
            received_signal.append(signal.SIGINT)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    rc = proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    rc = proc.wait()
            else:
                rc = proc.returncode
        finally:
            signal.signal(signal.SIGTERM, prev_term)
            signal.signal(signal.SIGINT, prev_int)
            if received_signal:
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(
                        ["systemctl", "--user", "stop", scope_unit],
                        env=env,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5.0,
                    )

        if received_signal:
            return 128 + received_signal[0]
        if rc < 0:
            return 128 + (-rc)
        return rc


def cmd_browser(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {"op": "browser", "label": args.label}
    if args.slot is not None:
        payload["slot"] = args.slot
    elif args.key:
        payload["key"] = args.key
    if args.url:
        payload["url"] = args.url
    with ControlClient() as client:
        info = client.request(payload)
    if args.json:
        print(json.dumps(info))
    else:
        print(f"Started browser ({info['unit']}) on space {info['slot']} ({info['display']})")
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    with ControlClient() as client:
        info = client.request({"op": "info", **parse_target(args.target)})
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        print_space_summary(info)
    return 0


def ssh_forward_instructions(view_socket: str, *, view_only: bool = False) -> str:
    user = getpass.getuser()
    host = socket.gethostname()
    quoted_sock = shlex.quote(view_socket)
    view_flag = " -ViewOnly" if view_only else ""
    return "\n".join(
        [
            "viewer_dir=$(mktemp -d)",
            'trap \'kill "${forward:-}" 2>/dev/null || true; rm -rf "$viewer_dir"\' EXIT',
            f'ssh -N -o ExitOnForwardFailure=yes -L "$viewer_dir/view":{quoted_sock} {shlex.quote(f"{user}@{host}")} &',
            "forward=$!",
            'for _ in $(seq 1 100); do [ -S "$viewer_dir/view" ] && break; kill -0 "$forward" 2>/dev/null || break; sleep 0.1; done',
            f'nix shell nixpkgs#tigervnc --command vncviewer -Shared -SecurityTypes None -RemoteResize=0{view_flag} "$viewer_dir/view"',
        ]
    )


def cmd_view(args: argparse.Namespace) -> int:
    with ControlClient() as client:
        info = client.request({"op": "info", **parse_target(args.target)})
    view_socket = info["view_socket"]
    viewer = shutil.which("vncviewer")
    if args.print_ssh or not os.environ.get("DISPLAY") or not viewer:
        print(ssh_forward_instructions(view_socket, view_only=args.view_only))
        return 0
    cmd = [
        viewer,
        "-Shared",
        "-SecurityTypes",
        "None",
        "-RemoteResize=0",
        *(["-ViewOnly"] if args.view_only else []),
        view_socket,
    ]
    os.execvp(viewer, cmd)
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    if args.all and args.target:
        print("Usage: t3os space stop <SLOT|KEY> | --all (not both)", file=sys.stderr)
        return 2
    if args.all:
        req: dict[str, Any] = {"op": "stop", "all": True}
    elif args.target:
        req = {"op": "stop", **parse_target(args.target)}
    else:
        print("Usage: t3os space stop <SLOT|KEY> | --all", file=sys.stderr)
        return 2
    with ControlClient() as client:
        reply = client.request(req)
    clean = reply.get("clean", True)
    if args.json:
        print(json.dumps(reply))
    else:
        stopped = reply.get("stopped", [])
        if stopped and clean:
            print("Stopped space(s):", ", ".join(str(s) for s in stopped))
        elif stopped:
            print(
                "Cleanup pending for space(s):",
                ", ".join(str(s) for s in stopped),
                file=sys.stderr,
            )
        else:
            print("No spaces stopped.")
    return 0 if clean else 1


def _add_selector_group(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--key", help="Session key")
    group.add_argument("--slot", type=int, help="Existing space slot")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="t3os space",
        description="Manage private per-agent X11 screens with automatic post-use cleanup.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_list = sub.add_parser("list", aliases=["status"], help="List live per-agent spaces")
    p_list.add_argument("--json", action="store_true", help="Output JSON")
    p_list.set_defaults(func=cmd_list)

    p_ensure = sub.add_parser("ensure", help="Create or reuse a space and print its details")
    p_ensure.add_argument("--key", help="Session key for reuse across reconnects")
    p_ensure.add_argument("--label", default="agent", help="Human-readable label")
    p_ensure.add_argument("--json", action="store_true", help="Output JSON")
    p_ensure.set_defaults(func=cmd_ensure)

    p_hold = sub.add_parser(
        "hold",
        help="Keep a space active until signal (or pipe/socket stdin EOF), then start grace timer",
    )
    p_hold.add_argument("--key", help="Session key for reuse across reconnects")
    p_hold.add_argument("--label", default="agent", help="Human-readable label")
    p_hold.add_argument("--json", action="store_true", help="Output JSON")
    p_hold.set_defaults(func=cmd_hold)

    p_run = sub.add_parser("run", help="Launch a detached GUI app inside a space's cgroup slice")
    _add_selector_group(p_run)
    p_run.add_argument("--label", default="agent", help="Human-readable label")
    p_run.add_argument("--cwd", help="Working directory for the command")
    p_run.add_argument("--json", action="store_true", help="Output JSON")
    p_run.add_argument("command", nargs=argparse.REMAINDER, help="Command and arguments")
    p_run.set_defaults(func=cmd_run)

    p_exec = sub.add_parser("exec", help="Run a foreground command inside a space's cgroup slice")
    _add_selector_group(p_exec)
    p_exec.add_argument("--label", default="agent", help="Human-readable label")
    p_exec.add_argument("command", nargs=argparse.REMAINDER, help="Command and arguments")
    p_exec.set_defaults(func=cmd_exec)

    p_browser = sub.add_parser("browser", help="Launch an isolated Chromium window inside a space")
    _add_selector_group(p_browser)
    p_browser.add_argument("--label", default="agent", help="Human-readable label")
    p_browser.add_argument("--json", action="store_true", help="Output JSON")
    p_browser.add_argument("url", nargs="?", help="Optional URL to open (http/https/file/about)")
    p_browser.set_defaults(func=cmd_browser)

    p_info = sub.add_parser("info", help="Show details for one space")
    p_info.add_argument("target", help="Space slot number or session key")
    p_info.add_argument("--json", action="store_true", help="Output JSON")
    p_info.set_defaults(func=cmd_info)

    p_view = sub.add_parser("view", help="View a space locally or print SSH tunnel instructions")
    p_view.add_argument("target", help="Space slot number or session key")
    p_view.add_argument("--print-ssh", action="store_true", help="Always print SSH tunnel instructions")
    p_view.add_argument("--view-only", action="store_true", help="Open viewer in view-only mode")
    p_view.set_defaults(func=cmd_view)

    p_stop = sub.add_parser("stop", help="Immediately stop and clean up a space")
    p_stop.add_argument("target", nargs="?", help="Space slot number or session key")
    p_stop.add_argument("--all", action="store_true", help="Stop all live spaces")
    p_stop.add_argument("--json", action="store_true", help="Output JSON")
    p_stop.set_defaults(func=cmd_stop)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"t3os space: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
