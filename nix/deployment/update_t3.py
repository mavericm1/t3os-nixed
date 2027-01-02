"""Fleet check for the managed, per-user T3 Code installation (Linux)."""

import http.client
import json
import os
import pwd
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

POLICY = Path("/etc/t3os/server.json")
PROC = Path("/proc")
UNIT = "t3os.service"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?")

# T3's KeepAwake and ProjectionStore ignore stale work after deletion or
# rollback. Require explicit evidence of either, even for orphaned records.
LIVE_THREAD = """NOT EXISTS (
    SELECT 1 FROM orchestration_v2_projection_threads AS owner
    WHERE owner.thread_id = item.thread_id AND owner.deleted_at IS NOT NULL
)"""
LIVE_RUN = f"""{LIVE_THREAD} AND NOT EXISTS (
    SELECT 1 FROM orchestration_v2_projection_runs AS run
    WHERE run.run_id = item.run_id AND run.thread_id = item.thread_id
      AND run.status = 'rolled_back'
)"""

# T3 Code 0.1.18, packages/contracts/src/orchestrationV2.ts and workflow.ts.
# Allow only known settled states. This includes every project and child thread,
# even when the last browser has gone away. New states must defer the restart.
FINISHED = ("completed", "interrupted", "failed", "cancelled")
SETTLED = (
    ("orchestration_v2_projection_runs", (*FINISHED, "rolled_back"), LIVE_THREAD),
    ("orchestration_v2_projection_nodes", (*FINISHED, "rolled_back", "idle"), LIVE_RUN),
    ("orchestration_v2_projection_provider_turns", FINISHED, LIVE_THREAD),
    (
        "orchestration_v2_projection_runtime_requests",
        ("resolved", "expired", "cancelled"),
        LIVE_THREAD,
    ),
    # Shared sessions, queued effects and workflows can outlive their owner.
    (
        "orchestration_v2_projection_provider_sessions",
        ("ready", "stopped", "error"),
        "1",
    ),
    ("orchestration_v2_effect_outbox", ("succeeded", "cancelled", "failed"), "1"),
    ("workflow_runs", ("completed", "stopped", "skipped", "cancelled"), "1"),
)


def work_idle(database):
    # Read a single snapshot including the live WAL. Never create or migrate a DB.
    with closing(
        sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        before = db.execute("PRAGMA data_version").fetchone()
        db.execute("BEGIN")
        for table, states, scope in SETTLED:
            marks = ",".join("?" for _ in states)
            if db.execute(
                f"""SELECT 1 FROM {table} AS item
                    WHERE (status IS NULL OR status NOT IN ({marks}))
                      AND {scope} LIMIT 1""",
                states,
            ).fetchone():
                return False
        if db.execute("SELECT 1 FROM pending_settle_scripts LIMIT 1").fetchone():
            return False
        if db.execute(
            """SELECT 1 FROM orchestration_v2_projection_threads
               WHERE deleted_at IS NULL AND (
                   json_type(payload_json) IS NOT 'object'
                   OR (json_type(payload_json,'$.handoff') IS NOT NULL
                       AND coalesce(json_extract(payload_json,'$.handoff.state'),'')
                           NOT IN ('departed','failed')))
               LIMIT 1"""
        ).fetchone():
            return False
        # A native worker parked on swarm_wait still has status 'idle'.
        if db.execute(
            f"""SELECT 1 FROM orchestration_v2_projection_subagents AS item
                WHERE (status IS NULL OR status NOT IN ('idle','completed','interrupted','failed','cancelled')
                       OR json_type(payload_json) IS NOT 'object'
                       OR json_type(payload_json,'$.parked') IS NOT NULL)
                  AND {LIVE_THREAD} LIMIT 1"""
        ).fetchone():
            return False
        # A provider can keep background commands running after a turn ends.
        if db.execute(
            f"""SELECT 1 FROM orchestration_v2_projection_turn_items AS item
                WHERE type IN ('command_execution', 'dynamic_tool', 'subagent')
                  AND (status IS NULL OR status NOT IN ('idle','completed','interrupted','failed','cancelled'))
                  AND {LIVE_RUN} LIMIT 1"""
        ).fetchone():
            return False
        if db.execute(
            f"""SELECT 1 FROM orchestration_v2_projection_provider_threads AS item
                WHERE (status IS NULL OR status NOT IN ('idle','closed','archived','error','not_loaded')
                       OR json_type(payload_json) IS NOT 'object'
                       OR coalesce(json_type(payload_json,'$.pendingBackgroundTasks'), 'array') != 'array'
                       OR json_array_length(payload_json,'$.pendingBackgroundTasks') > 0)
                  AND {LIVE_THREAD} LIMIT 1"""
        ).fetchone():
            return False
        db.commit()
        # If another writer committed during the scan, this snapshot is stale.
        return db.execute("PRAGMA data_version").fetchone() == before


def idle(data, pid, port):
    # "t3 auth session list" reads a process-local connection map. Check the
    # actual IPv4 listener used by serve --host 127.0.0.1, including tunnels.
    proc = PROC / str(pid)
    files = set()
    for fd in (proc / "fd").iterdir():
        # A short-lived descriptor can close between readdir and readlink.
        # The listener and database must still be positively identified.
        with suppress(FileNotFoundError):
            files.add(os.readlink(fd))
    database = data / "statev2.sqlite"
    if str(database.resolve(strict=True)) not in files:
        raise ValueError("The server's open database could not be identified.")
    if files.intersection({"/dev/ptmx", "/dev/pts/ptmx"}) or not work_idle(database):
        return False

    listening = False
    rows = (proc / "net/tcp").read_text().splitlines()
    if not rows or rows[0].split()[1:4] != ["local_address", "rem_address", "st"]:
        raise ValueError("Unknown TCP table.")
    for row in rows[1:]:
        fields = row.split()
        if len(fields) < 10:
            raise ValueError("Incomplete TCP table.")
        address, local_port = fields[1].split(":")
        if int(local_port, 16) != port or fields[3] == "06":  # TIME_WAIT
            continue
        if fields[3] != "0A":  # Anything other than LISTEN could be a client.
            return False
        if address != "0100007F" or f"socket:[{fields[9]}]" not in files:
            raise ValueError("Unexpected listener on the managed port.")
        listening = True
    if not listening:
        raise ValueError("Managed listener missing.")
    return True


def version_key(version):
    # Upstream refuses downgrades against the CLI it runs. Also compare with
    # the live server, which can be newer than a replaced launcher.
    core, _, suffix = version.partition("-")
    prerelease = tuple(
        (0, int(s)) if s.isdigit() else (1, s) for s in suffix.split(".")
    )
    return tuple(map(int, core.split("."))), not suffix, prerelease


def installed(launcher):
    result = subprocess.check_output(
        [launcher, "--version"],
        env=os.environ | {"NO_COLOR": "1"},
        text=True,
        timeout=15,
    ).strip()
    if not result.startswith("t3 v") or not VERSION.fullmatch(result[4:]):
        raise ValueError("Unknown installed version.")
    return result[4:]


def running(data, port):
    properties = subprocess.check_output(
        ["systemctl", "--user", "show", UNIT, "-p", "MainPID", "-p", "ActiveState"],
        text=True,
        timeout=10,
    )
    unit = dict(line.split("=", 1) for line in properties.splitlines())
    pid = int(unit["MainPID"])
    if unit["ActiveState"] == "inactive" and pid == 0:
        return None
    state = json.loads((data / "server-runtime.json").read_text())
    if (
        unit["ActiveState"] != "active"
        or pid <= 0
        or state["version"] != 1
        or state["pid"] != pid
        or state["port"] != port
        or state["origin"] != f"http://127.0.0.1:{port}"
        or state.get("serviceManaged", False) is not False
        or not VERSION.fullmatch(state["serverVersion"])
    ):
        raise ValueError("Cannot confirm the managed T3 Code process.")
    return pid, state["serverVersion"]


def healthy(data, port, old_pid, target):
    until = time.monotonic() + 120
    while True:
        try:
            server = running(data, port)
            if server and server[0] != old_pid and server[1] == target:
                with closing(
                    http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                ) as conn:
                    conn.request("GET", "/")
                    if conn.getresponse().status == 200:
                        return
        except (
            OSError,
            ValueError,
            KeyError,
            subprocess.SubprocessError,
            http.client.HTTPException,
        ):
            pass  # Runtime state and the loopback UI can appear after systemd returns.
        if time.monotonic() >= until:
            raise RuntimeError(
                f"T3 Code {target} failed its post-restart health check."
            )
        time.sleep(1)


def check(wrapper):
    policy = json.loads(POLICY.read_text())
    if os.geteuid() == 0 or policy["user"] != pwd.getpwuid(os.geteuid()).pw_name:
        raise ValueError("Run only as the managed T3 Code account.")
    if policy["autoUpdate"] is not True:
        return
    port, pin = policy["port"], policy["version"]
    data = Path.home() / ".t3/userdata"
    launcher = Path.home() / ".local/bin/t3"
    server = running(data, port)
    if server is None:
        print("T3 Code is stopped. Skipping update.")
        return
    pid, current = server
    target = installed(launcher)
    # Retry an already staged release without another network download. Leave
    # first install and recovery of a stopped service to its normal startup.
    needs_update = target != pin if pin else target == current or "-" in target
    if needs_update:
        subprocess.run(
            [wrapper, "update"],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            timeout=900,
        )
        target = installed(launcher)
    if (pin and target != pin) or (not pin and "-" in target):
        raise ValueError("Installed version does not match the managed policy.")
    if target == current:
        print(f"T3 Code {current} is current.")
        return

    if version_key(target) <= version_key(current):
        raise ValueError("Refusing to switch to an older T3 Code release.")
    print(f"T3 Code {current} -> {target} pending.")
    if not idle(data, pid, port):
        print("T3 Code is busy. Deferring restart.")
        return
    time.sleep(3)
    if (
        json.loads(POLICY.read_text()) != policy
        or installed(launcher) != target
        or running(data, port) != (pid, current)
        or not idle(data, pid, port)
    ):
        print("T3 Code activity or configuration changed. Deferring restart.")
        return
    subprocess.run(
        ["systemctl", "--user", "--job-mode=fail", "try-restart", UNIT],
        check=True,
        timeout=120,
    )
    healthy(data, port, pid, target)
    print(f"T3 Code {target} is responding on 127.0.0.1:{port}.")


if __name__ == "__main__":
    try:
        check(sys.argv[1])
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"T3 Code check failed. Will retry on the next fleet check. {error}")
