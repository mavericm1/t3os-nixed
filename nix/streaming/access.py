"""Per-host desktop credentials. Run as the desktop user, never as root."""

import hashlib
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

STATE = Path("/var/lib/t3os-streaming")
SUNSHINE = Path.home() / ".config/sunshine"
CERT = SUNSHINE / "credentials/cacert.pem"
VNC_PASSWORD = STATE / "vnc"
VNC_FILE = STATE / "vnc.passwd"
INITIAL = STATE / "sunshine.json"


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False) as f:
        f.write(data)
        f.flush()
        os.replace(f.name, path)


def prepare_vnc(rotate=False):
    # TigerVNC accepts at most eight bytes. Never reuse a login password.
    if rotate or not VNC_PASSWORD.exists():
        save(VNC_PASSWORD, secrets.token_urlsafe(6).encode())
    password = VNC_PASSWORD.read_bytes()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{8}", password):
        raise ValueError("Invalid VNC credential. Use Share → Rotate to replace it.")
    data = subprocess.check_output(["vncpasswd", "-f"], input=password + b"\n")
    if len(data) != 8:
        raise ValueError("Could not create the TigerVNC password file")
    save(VNC_FILE, data)


def account():
    path = SUNSHINE / "sunshine_state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    fields = ("username", "password", "salt")
    if not any(key in state for key in fields):
        return None
    if not all(isinstance(state.get(key), str) and state[key] for key in fields):
        raise ValueError(
            "Incomplete Sunshine login. Check the existing Sunshine state."
        )
    return state


def initial_password(current):
    if INITIAL.exists():
        initial = json.loads(INITIAL.read_text())
        if initial.get("salt") == current["salt"]:
            return initial["password"]
        # The operator changed their web login in Sunshine.
        INITIAL.unlink(missing_ok=True)
    return None


def show():
    print("VNC password:", VNC_PASSWORD.read_text())
    current = account()
    password = initial_password(current) if current else None
    if password:
        print("Sunshine username:", current["username"])
        print("Sunshine password:", password)
    else:
        print("Use your existing Sunshine web login.")
    der = ssl.PEM_cert_to_DER_cert(CERT.read_text())
    print(
        "Sunshine certificate SHA-256:", hashlib.sha256(der).digest().hex(":").upper()
    )


if __name__ == "__main__":
    if os.getuid() != STATE.stat().st_uid or os.getuid() == 0:
        sys.exit("Use t3os-manage → Share as the machine administrator.")
    if sys.argv[1:] == ["rotate"]:
        prepare_vnc(rotate=True)
    elif sys.argv[1:] != ["show"]:
        sys.exit("Usage: t3os-stream-access show|rotate")
    show()
