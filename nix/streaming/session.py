"""Run the shared agent desktop inside a single systemd service cgroup."""

import http.client
import json
import os
import secrets
import select
import socket
import ssl
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import access

RUNTIME = Path(os.environ["XDG_RUNTIME_DIR"])
INFO = json.loads(Path("/etc/t3os/streaming.json").read_text())
PANEL, TERMINAL, *SUNSHINE = sys.argv[1:]


def wait_for(process, name, check, timeout=15):
    deadline = time.monotonic() + timeout
    while process.poll() is None and time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise RuntimeError(f"{name} did not become ready (exit {process.poll()})")


def start(name, cmd, check):
    process = subprocess.Popen(cmd)
    wait_for(process, name, check)
    return process


def succeeds(*cmd):
    return (
        subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).returncode
        == 0
    )


def display():
    access.prepare_vnc()
    auth = os.environ["XAUTHORITY"]
    screen = os.environ["DISPLAY"]
    Path(auth).touch()
    subprocess.run(
        ["xauth", "-q", "source", "-"],
        input=f"add {screen} . {secrets.token_hex(16)}\n",
        text=True,
        check=True,
    )
    return start(
        "Xvnc",
        [
            "Xvnc",
            screen,
            "-geometry",
            INFO["resolution"],
            "-depth",
            "24",
            "-nolisten",
            "tcp",
            "-noreset",
            "-auth",
            auth,
            "-desktop",
            f"T3OS on {socket.gethostname()}",
            "-rfbport",
            "5900",
            "-SecurityTypes",
            "TLSVnc",
            "-PasswordFile",
            str(access.VNC_FILE),
            "-AlwaysShared=1",
            "-DisconnectClients=0",
            "-AcceptSetDesktopSize=0",
            "-localhost=0" if INFO["interfaces"] else "-localhost=1",
        ],
        lambda: succeeds("xdpyinfo"),
    )


def has_openbox():
    prop = subprocess.check_output(["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"])
    window = prop.split()[-1]
    return (
        window.startswith(b"0x")
        and b'"Openbox"'
        in subprocess.run(
            ["xprop", "-id", window, "_NET_WM_NAME"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout
    )


def openbox():
    return start("Openbox", ["openbox", "--sm-disable"], has_openbox)


def panel():
    return start(
        "tint2",
        ["tint2", "-c", PANEL],
        lambda: succeeds("xdotool", "search", "--onlyvisible", "--class", "^tint2$"),
    )


def console():
    ctx = ssl.create_default_context(cafile=str(access.CERT))
    ctx.check_hostname = False
    return http.client.HTTPSConnection("127.0.0.1", 47990, context=ctx, timeout=3)


def web(status, path="/api/clients/list"):
    try:
        with closing(console()) as connection:
            connection.request("GET", path)
            return connection.getresponse().status == status
    except (OSError, http.client.HTTPException):
        return False


def initialize():
    # Sunshine accepts a first login without authentication. Restrict this
    # phase to loopback, then bring up the network listener with a login.
    current = access.account()
    if current:
        access.initial_password(current)
        return
    bootstrap = subprocess.Popen(
        [*SUNSHINE, "bind_address=127.0.0.1", "origin_web_ui_allowed=pc"]
    )
    try:
        wait_for(bootstrap, "Sunshine setup", lambda: web(200, "/welcome"), 25)
        password = secrets.token_urlsafe(24)
        data = {
            "newUsername": "sunshine",
            "newPassword": password,
            "confirmNewPassword": password,
        }
        with closing(console()) as connection:
            connection.request(
                "POST",
                "/api/password",
                json.dumps(data),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200 or not json.load(response)["status"]:
                raise RuntimeError("Sunshine did not initialize a web login")
        access.save(
            access.INITIAL,
            json.dumps(
                {"password": password, "salt": access.account()["salt"]}
            ).encode(),
        )
    finally:
        bootstrap.terminate()
        bootstrap.wait(timeout=12)


def origins():
    # Sunshine checks the browser Origin on PIN submission. Only trust the
    # actual addresses on configured interfaces, including a late tailnet join.
    links = json.loads(subprocess.check_output(["ip", "-j", "-4", "address", "show"]))
    return sorted(
        {
            "https://" + addr["local"] + ":47990"
            for link in links
            if link["ifname"] in INFO["interfaces"]
            for addr in link["addr_info"]
        }
    )


def sunshine(allowed):
    if not access.account():
        raise RuntimeError("Refusing to expose Sunshine without a web login")
    args = ["origin_web_ui_allowed=lan"]
    if allowed:
        args.append("csrf_allowed_origins=" + ",".join(allowed))
    if not INFO["interfaces"]:
        args = ["bind_address=127.0.0.1", "origin_web_ui_allowed=pc"]
    return start("Sunshine", [*SUNSHINE, *args], lambda: web(401))


def main():
    # Only this supervisor announces readiness, never a child daemon.
    notify_socket = os.environ.pop("T3OS_NOTIFY_SOCKET")
    server = display()
    pulse = start(
        "PulseAudio",
        [
            "pulseaudio",
            "-n",
            "--daemonize=no",
            "--exit-idle-time=-1",
            "--load=module-null-sink sink_name=t3os",
            "--load=module-native-protocol-unix",
        ],
        lambda: (RUNTIME / "pulse/native").is_socket() and succeeds("pactl", "info"),
    )
    subprocess.run(["pactl", "set-default-sink", "t3os"], check=True)
    subprocess.run(["xsetroot", "-solid", "#101722"], check=True)
    wm = openbox()
    dock = panel()
    terminal = subprocess.Popen([TERMINAL])
    initialize()

    # An address change must never tear down Xvnc, the panel or open apps.
    changes = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE)
    changes.bind((0, 0x10))  # RTMGRP_IPV4_IFADDR
    allowed = origins()
    host = sunshine(allowed)
    subprocess.run(
        ["systemd-notify", "--ready", "--status=Shared desktop ready"],
        check=True,
        env=os.environ | {"NOTIFY_SOCKET": notify_socket},
    )
    while server.poll() is None and pulse.poll() is None:
        terminal.poll()
        if wm.poll() is not None:
            print("Restarting Openbox on the existing display")
            wm = openbox()
        if dock.poll() is not None:
            print("Restarting tint2 on the existing display")
            dock = panel()
        if host.poll() is not None:
            print("Restarting Sunshine on the existing display")
            host = sunshine(allowed)
        if select.select([changes], [], [], 1)[0]:
            changes.recv(65536)
            updated = origins()
            if allowed != updated:
                allowed = updated
                host.terminate()
                host.wait(timeout=12)
    raise RuntimeError("The desktop display or audio server exited")


if __name__ == "__main__":
    main()
