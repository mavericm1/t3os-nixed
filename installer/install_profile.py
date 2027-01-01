"""Allowlisted data for personalizing a generic live ISO outside the Nix store."""

import json
import re
import subprocess
import sys
from pathlib import Path

import wifi
from github_access import validate_tokens

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nix/operator"))
from github_repo import REPO, parse_repository

PROFILE = "t3os-profile"
AGE_HEADER = b"age-encryption.org/v1\n"
DEFAULT = {"version": 1}
HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
USERNAME = re.compile(r"[a-z][a-z0-9_-]{0,30}")


def ask_repository(ui, default="", *, optional=False):
    label = "Fleet GitHub repository URL"
    if optional:
        label += " (optional)"
    label += "\nUse a link like https://github.com/OWNER/REPO"
    while True:
        value = ui.ask(
            "Fleet repository",
            label,
            f"https://github.com/{default}" if default else "",
            clearable=optional,
        ).strip()
        if not value and optional:
            return None
        try:
            return parse_repository(value)
        except ValueError as error:
            ui.notice("Invalid repository", str(error))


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
        r"ssh-ed25519[ \t]+[A-Za-z0-9+/]+=*(?:[ \t]+[^\r\n]*)?", line.strip()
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


def public_key_input(value, *, live=False):
    """Read a single public key. Stored profiles always contain keys, never paths."""
    value = value.strip()
    if (
        value.startswith("-----")
        or re.match(r"(?:ssh-|ecdsa-|sk-)\S+[ \t]", value)
        or "\n" in value
        or "\r" in value
    ):
        return public_key(value)
    if live and not (value.startswith("/") and value.endswith(".pub")):
        raise ValueError(
            "Paste one ssh-ed25519 public key or enter an absolute .pub path."
        )
    try:
        path = Path(value).expanduser()
        if not path.is_file() or path.stat().st_size > 64 * 1024:
            raise ValueError(
                "Choose a public key file up to 64 KiB or paste one ssh-ed25519 key."
            )
        line = path.read_text()
    except (OSError, RuntimeError, UnicodeError) as error:
        raise ValueError(
            "Could not read the public key file. Check the path or paste the key."
        ) from error
    return public_key(line)


def requires_encryption(data):
    return "github" in data or "wifi" in data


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
        "wifi",
    }:
        raise ValueError("Unknown install setting.")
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
    if "wifi" in data:
        if not encrypted:
            raise ValueError("Wi-Fi settings require a passphrase-encrypted profile.")
        wifi.validate(data["wifi"])
    return data


def read_payload(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular install profile file.")
    if path.stat().st_size > 64 * 1024:
        raise ValueError("Install profile too large.")
    return path.read_bytes()


def load(ui, path=Path("/iso") / PROFILE):
    raw = read_payload(path)
    encrypted = raw.startswith(AGE_HEADER)
    if encrypted:
        ui.notice(
            "Private installer",
            "Unlock the install profile with the USB passphrase at the console. Your disk and login passwords are separate.",
        )
        raw = subprocess.check_output(["age", "--decrypt", path])
    return validate(json.loads(raw), encrypted=encrypted)


def save(data, destination):
    private = requires_encryption(data)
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
