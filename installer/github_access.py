"""Local GitHub provisioning. Secrets travel over pipes and live outside the flake."""

import argparse
import json
import os
import pwd
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from ui import UI, Cancelled

SEALED = Path("var/lib/t3os/github.sops.json")
IDENTITY = Path("var/lib/sops-nix/key.txt")
RUNTIME = Path("/run/t3os-github")
WARNING = (
    "Every process running as agent can use its GitHub token. Choose short-lived, "
    "fine-grained access to the intended repositories. Keep administration, "
    "workflow editing and approval permissions separate."
)


def validate_tokens(tokens):
    if not isinstance(tokens, dict) or set(tokens) != {"enrollment", "agent"}:
        raise ValueError("Expected enrollment and agent credentials.")
    for token in tokens.values():
        if not isinstance(token, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,1024}", token
        ):
            raise ValueError("Expected one GitHub token per field.")


def prompt_tokens(ui, separate=None):
    if not sys.stdin.isatty():
        raise ValueError("Enter GitHub tokens at a private terminal.")
    if separate is None:
        mode = ui.choose(
            "GitHub access",
            WARNING,
            [
                ("Separate", "Use different enrollment and agent tokens"),
                ("Shared", "Use one token for enrollment and agents"),
            ],
        )
        separate = mode == "Separate"
    else:
        print(WARNING)
    label = (
        "Fleet enrollment token"
        if separate
        else "GitHub token for enrollment and agents"
    )
    enrollment = ui.ask("GitHub access", label, secret=True)
    agent = (
        ui.ask("GitHub access", "Agent GitHub token", secret=True)
        if separate
        else enrollment
    )
    tokens = {"enrollment": enrollment, "agent": agent}
    validate_tokens(tokens)
    return tokens


def seal(root, tokens):
    """Encrypt before writing. Keep this local file out of /etc/nixos and Git."""
    validate_tokens(tokens)
    destination = root / SEALED
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    recipient = subprocess.check_output(
        ["age-keygen", "-y", root / IDENTITY], text=True
    ).strip()
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        sealed = Path(work, "encrypted.json")
        with sealed.open("xb") as out:
            os.fchmod(out.fileno(), 0o600)
            subprocess.run(
                [
                    "sops",
                    "encrypt",
                    "--age",
                    recipient,
                    "--input-type",
                    "json",
                    "--output-type",
                    "json",
                    "/dev/stdin",
                ],
                cwd="/",
                input=json.dumps(tokens).encode(),
                stdout=out,
                check=True,
            )
        sealed.replace(destination)


def materialize():
    root = Path("/")
    result = subprocess.check_output(
        ["sops", "decrypt", "--output-type", "json", root / SEALED],
        cwd="/",
        env={**os.environ, "SOPS_AGE_KEY_FILE": str(root / IDENTITY)},
    )
    tokens = json.loads(result)
    validate_tokens(tokens)
    for role, account in (("agent", "agent"), ("enrollment", "admin-user")):
        name = Path("/etc/t3os", account).read_text().strip()
        user = pwd.getpwnam(name)
        if user.pw_uid == 0:
            raise ValueError("A dedicated non-root account is required.")
        with (RUNTIME / role).open("x") as out:
            os.fchmod(out.fileno(), 0o400)
            out.write(tokens[role] + "\n")
            out.flush()
            os.fchown(out.fileno(), user.pw_uid, user.pw_gid)


def main():
    parser = argparse.ArgumentParser(prog="t3os-github", description=__doc__)
    parser.add_argument("action", choices=["configure", "clear", "materialize"])
    parser.add_argument("--console", action="store_true")
    args = parser.parse_args()
    if os.geteuid():
        sys.exit(
            "Manage host GitHub credentials with sudo from your administrator login."
        )
    ui = UI("T3OS Nixed  /  GitHub", console=args.console)
    if args.action == "materialize":
        materialize()
    elif args.action == "configure":
        seal(Path("/"), prompt_tokens(ui))
        subprocess.run(["systemctl", "restart", "t3os-github.service"], check=True)
        ui.notice(
            "GitHub",
            "The host now uses the new credentials. Revoke any superseded tokens on GitHub.",
        )
    elif ui.confirm(
        "Remove GitHub access",
        "Remove both local credentials? Revoke the tokens on GitHub as well.",
    ):
        subprocess.run(["systemctl", "stop", "t3os-github.service"], check=True)
        (Path("/") / SEALED).unlink(missing_ok=True)
        ui.notice(
            "GitHub",
            "Local credentials removed. Rotate or revoke the tokens on GitHub.",
        )


if __name__ == "__main__":
    try:
        main()
    except (Cancelled, EOFError, KeyboardInterrupt):
        sys.exit("Canceled.")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"GitHub access setup failed. {exc}")
