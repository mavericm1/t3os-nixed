"""Optional NetworkManager setup on the live USB."""

import os
import re
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from ui import Cancelled

CONNECTIONS = Path("/etc/NetworkManager/system-connections")


def check_ssid(ssid):
    if (
        not isinstance(ssid, str)
        or not ssid.isprintable()
        or not 1 <= len(ssid.encode()) <= 32
    ):
        raise ValueError("Use a Wi-Fi network name of 1–32 printable UTF-8 bytes.")


def check_password(password):
    if not isinstance(password, str) or not re.fullmatch(
        r"[ -~]{8,63}|[0-9a-fA-F]{64}", password
    ):
        raise ValueError(
            "Use 8–63 printable ASCII characters or a 64-digit hexadecimal Wi-Fi key."
        )


def validate(network):
    if (
        not isinstance(network, dict)
        or set(network) != {"ssid", "password", "hidden"}
        or not isinstance(network["hidden"], bool)
    ):
        raise ValueError("Invalid Wi-Fi settings in the install profile.")
    check_ssid(network["ssid"])
    if network["password"] is not None:
        check_password(network["password"])


def prompt_password(ui):
    if not sys.stdin.isatty():
        raise ValueError("Enter the Wi-Fi password at a private terminal.")
    while True:
        password = ui.ask("Wi-Fi", "Wi-Fi password", secret=True)
        try:
            check_password(password)
        except ValueError as error:
            ui.notice("Invalid Wi-Fi password", str(error))
            continue
        if password == ui.ask("Wi-Fi", "Confirm Wi-Fi password", secret=True):
            return password
        ui.notice("Try again", "Wi-Fi passwords did not match.")


def prompt(ui):
    while True:
        ssid = ui.ask("Wi-Fi", "Wi-Fi network name (SSID)")
        try:
            check_ssid(ssid)
            break
        except ValueError as error:
            ui.notice("Invalid Wi-Fi network name", str(error))
    security = ui.choose(
        "Wi-Fi security",
        "Choose how this network authenticates.",
        [("Personal", "WPA2 or WPA3 password"), ("Open", "No password")],
    )
    password = prompt_password(ui) if security == "Personal" else None
    hidden = ui.confirm(
        "Wi-Fi", "Is this a hidden network? Choose No if it appears in scans."
    )
    return {"ssid": ssid, "password": password, "hidden": hidden}


@dataclass(frozen=True)
class Profile:
    name: str
    keyfile: bytes = field(repr=False)

    def install(self, root):
        self.write(root / CONNECTIONS.relative_to("/") / "t3os-wifi.nmconnection")

    def write(self, path):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Publish a complete 0600 file without overwriting any existing profile.
        with tempfile.NamedTemporaryFile(dir=path.parent) as output:
            output.write(self.keyfile)
            output.flush()
            os.link(output.name, path)


def values(fields, *args):
    return subprocess.run(
        ["nmcli", "--colors", "no", "--escape", "no", "--get-values", fields, *args],
        env={**os.environ, "LC_ALL": "C.UTF-8"},
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
    ).stdout


def connected():
    rows = values("UUID,TYPE,STATE,FILENAME", "connection", "show", "--active")
    networks = {}
    for row in rows.splitlines():
        uuid, kind, state, filename = row.split(":", 3)
        if kind != "802-11-wireless" or state != "activated":
            continue
        info = values(
            "802-11-wireless.mode,802-11-wireless.ssid",
            "connection",
            "show",
            "uuid",
            uuid,
        )
        mode, _, name = info.partition("\n")
        if mode in ("", "infrastructure"):
            label = "".join(c for c in name if c.isprintable())
            networks[uuid] = (label, Path(filename))
    return networks


def for_boot(uuid, name, path):
    # Capture the approved connection now. Other profiles may become active
    # while the system is being installed. Keep secrets out of argv and logs.
    if path.parent != CONNECTIONS or path.is_symlink() or not path.is_file():
        raise ValueError("No saved NetworkManager profile")
    with path.open("rb") as source:
        data = subprocess.run(
            [
                "nmcli",
                "--offline",
                "connection",
                "modify",
                "connection.autoconnect",
                "yes",
                "connection.permissions",
                "",
            ],
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        ).stdout
    lines = data.splitlines()
    if f"uuid={uuid}".encode() not in lines or b"type=wifi" not in lines:
        raise ValueError("Wi-Fi profile changed")
    uses_psk = b"key-mgmt=wpa-psk" in lines or b"key-mgmt=sae" in lines
    if uses_psk and not any(line.startswith(b"psk=") for line in lines):
        raise ValueError("Wi-Fi password is not saved in the profile")
    return Profile(name, data)


def connect_preset(preset):
    validate(preset)
    # A fresh UUID lets us select just this connection even if another adapter
    # is online or a live profile already has the same name.
    uuid = str(uuid4())
    ssid = preset["ssid"]
    password = preset["password"]
    path = CONNECTIONS / f"t3os-live-{uuid}.nmconnection"
    add = [
        "nmcli",
        "--offline",
        "connection",
        "add",
        "type",
        "wifi",
        "ifname",
        "*",
        "con-name",
        ssid,
        "connection.uuid",
        uuid,
        "connection.autoconnect",
        "no",
        "wifi.ssid",
        ssid,
        "wifi.hidden",
        "yes" if preset["hidden"] else "no",
    ]
    print("Connecting to Wi-Fi using the USB profile…", flush=True)
    data = subprocess.run(add, check=True, capture_output=True, timeout=10).stdout
    if password is not None:
        # nmcli's passwd-file strips whitespace. Escape the validated printable
        # password as a GLib keyfile string, keeping it out of command arguments.
        psk = password.replace("\\", "\\\\").replace(" ", "\\s")
        data += f"\n[wifi-security]\nkey-mgmt=wpa-psk\npsk={psk}\n".encode()
    Profile(ssid, data).write(path)
    try:
        subprocess.run(
            ["nmcli", "connection", "load", path],
            check=True,
            capture_output=True,
            timeout=10,
        )
        subprocess.run(
            ["nmcli", "--wait", "30", "connection", "up", "uuid", uuid],
            check=True,
            capture_output=True,
            timeout=35,
        )
        return {uuid: (ssid, path)}
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        # A failed preset must not shadow a manual retry for the same SSID.
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["nmcli", "connection", "delete", "uuid", uuid],
                capture_output=True,
                timeout=10,
                check=False,
            )
        path.unlink(missing_ok=True)
        raise


def select_networks(ui, preset):
    if preset:
        security = (
            "Open network, no password"
            if preset["password"] is None
            else "WPA2/WPA3 Personal"
        )
        if ui.confirm(
            "Wi-Fi from USB",
            f'Connect to Wi-Fi "{preset["ssid"]}" using this USB?\n'
            f"{security}. Choose No to use another network or install offline.",
            default=preset["password"] is not None,
        ):
            try:
                return connect_preset(preset)
            except (OSError, ValueError, subprocess.SubprocessError):
                ui.notice(
                    "Wi-Fi connection failed",
                    "Could not join using the USB settings. Choose a network manually or continue offline.",
                )

    networks = connected()
    question = "Set up Wi-Fi now?"
    if networks:
        current = ", ".join(name for name, _ in networks.values())
        question = f"Connected to {current}. Choose another Wi-Fi network?"
    if ui.confirm(
        "Wi-Fi",
        f"{question} Installation works offline.\n\n"
        "Select a network, choose Activate and enter its password if asked. "
        "Choose Quit when connected.",
    ):
        while True:
            subprocess.run(["nmtui-connect"], check=True)
            networks = connected()
            if networks or not ui.confirm(
                "Wi-Fi",
                "No Wi-Fi connection yet. Try again? Choose No to continue offline.",
            ):
                break
    return networks


def setup(ui, *, encrypted, preset=None):
    try:
        if "wifi" not in values("TYPE", "device", "status").splitlines():
            return None
        networks = select_networks(ui, preset)
        if not networks:
            return None
        uuid = next(iter(networks))
        if len(networks) > 1:
            options = {str(i): key for i, key in enumerate(networks, 1)}
            try:
                selected = ui.choose(
                    "Wi-Fi at startup",
                    "Which connected network would you like to keep?",
                    [(i, networks[key][0]) for i, key in options.items()],
                    back="Skip",
                )
            except Cancelled:
                return None
            uuid = options[selected]
        name, path = networks[uuid]
        disk = "encrypted" if encrypted else "unencrypted"
        if ui.confirm(
            "Wi-Fi after reboot",
            f'Keep Wi-Fi "{name}" after reboot?\n\n'
            "Save this connection and its password in a root-only file on the "
            f"{disk} system disk. Choose No to use it only for this live session.",
        ):
            return for_boot(uuid, name, path)
    except (OSError, ValueError, subprocess.SubprocessError):
        ui.notice(
            "Wi-Fi settings not saved",
            "You can install offline. Use t3os-manage → Host → Network after reboot.",
        )
    return None
