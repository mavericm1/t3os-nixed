"""Allowlisted data for personalizing a generic live ISO outside the Nix store."""

import json
import re
import subprocess
from pathlib import Path

from github_access import validate_tokens

PROFILE = "t3os-profile"
DEFAULT = {"version": 1}
HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
USERNAME = re.compile(r"[a-z][a-z0-9_-]{0,30}")
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*")


def check_username(value, reserved):
    if not USERNAME.fullmatch(value):
        raise ValueError(
            "Start with a lowercase letter. Use 1–31 lowercase letters, digits, '-' or '_'."
        )
    if (
        value in reserved
        or value in ("root", "agent", "nobody")
        or value.startswith("nixbld")
    ):
        raise ValueError("That username is reserved by the system. Choose another.")


def public_key(line):
    if not isinstance(line, str) or not re.fullmatch(
        r"ssh-ed25519 [A-Za-z0-9+/]+=*(?: .*)?", line.strip()
    ):
        raise ValueError("Expected one OpenSSH Ed25519 public key.")
    key = " ".join(line.split()[:2])
    check = subprocess.run(
        ["ssh-keygen", "-lf", "-"],
        text=True,
        input=key + "\n",
        capture_output=True,
        check=False,
    )
    if check.returncode or len(check.stdout.split()) < 2:
        raise ValueError("Invalid Ed25519 public key.")
    return key, check.stdout.split()[1]


def validate(data, *, encrypted):
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
    ):
        raise ValueError("Unsupported install profile version.")
    if set(data) - {
        "version",
        "username",
        "hostname",
        "repository",
        "sshKeys",
        "tailscale",
        "encrypt",
        "github",
    }:
        raise ValueError(
            "Unknown install setting. Only installer defaults and GitHub credentials are supported."
        )
    for name, pattern in (
        ("username", USERNAME),
        ("hostname", HOST),
        ("repository", REPO),
    ):
        if name in data and (
            not isinstance(data[name], str) or not pattern.fullmatch(data[name])
        ):
            raise ValueError(f"Invalid {name} in the install profile.")
    if "username" in data:
        check_username(data["username"], [])
    for name in ("tailscale", "encrypt"):
        if name in data and not isinstance(data[name], bool):
            raise ValueError(f"Expected a boolean for {name}.")
    if "sshKeys" in data:
        keys = data["sshKeys"]
        if not isinstance(keys, list) or not 1 <= len(keys) <= 16:
            raise ValueError("Supply 1 to 16 public keys.")
        data["sshKeys"] = list(dict.fromkeys(public_key(k)[0] for k in keys))
    if "github" in data:
        if not encrypted or not data.get("repository"):
            raise ValueError(
                "GitHub credentials require a passphrase-encrypted profile bound to a fleet repository."
            )
        validate_tokens(data["github"])
    return data


def load(ui, path=Path("/iso") / PROFILE):
    if path.stat().st_size > 64 * 1024:
        raise ValueError("Install profile too large.")
    raw = path.read_bytes()
    encrypted = raw.startswith(b"age-encryption.org/v1\n")
    if encrypted:
        ui.notice(
            "Private installer",
            "Unlock the install profile with the USB passphrase at the console. Your disk and login passwords are separate.",
        )
        raw = subprocess.check_output(["age", "--decrypt", path])
    return validate(json.loads(raw), encrypted=encrypted)


def save(data, destination):
    private = "github" in data
    validate(data, encrypted=private)
    raw = json.dumps(data).encode()
    if private:
        print(
            "Choose a strong, unique passphrase to unlock this USB at installation.",
            flush=True,
        )
        subprocess.run(
            ["age", "--passphrase", "--output", destination], input=raw, check=True
        )
    else:
        destination.write_bytes(raw)
