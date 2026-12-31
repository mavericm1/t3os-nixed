"""Operator-side SOPS editing. Only public recipients and ciphertext belong in Git."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from proposals import HOST, output, run


def identity():
    config = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config"))
    key = (
        Path(os.getenv("SOPS_AGE_KEY_FILE", config / "sops/age/keys.txt"))
        .expanduser()
        .resolve()
    )
    if key.is_relative_to(Path.cwd()):
        raise ValueError("Keep the operator's identity outside the fleet checkout.")
    return key


def manage(args):
    if not Path("hosts").is_dir() or not Path("flake.nix").is_file():
        raise ValueError("Run this from your fleet repository.")
    os.umask(0o077)
    key = identity()
    operators = Path("operators.age")
    if args.action == "init":
        if not key.exists():
            key.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            run("age-keygen", "-o", key, stderr=subprocess.PIPE)
        public = output("age-keygen", "-y", key)
        if not operators.exists():
            with operators.open("x") as out:
                out.write(public + "\n")
        if not set(public.splitlines()).intersection(
            operators.read_text().splitlines()
        ):
            raise ValueError(
                "operators.age already exists. Have an operator add your recipient."
            )
        print(f"Back up {key} privately. Review and commit only operators.age.")
        return

    if not args.host or not HOST.fullmatch(args.host):
        raise ValueError("Specify one enrolled hostname.")
    if not key.is_file() or not operators.is_file():
        raise ValueError("Run t3os-fleet secrets init on the operator's machine first.")
    root = Path("hosts", args.host)
    recipients = operators.read_text().splitlines()
    if not recipients or not set(
        output("age-keygen", "-y", key).splitlines()
    ).intersection(recipients):
        raise ValueError("This operator is not listed in operators.age.")
    recipients.append((root / "age.pub").read_text().strip())
    if any(not r.startswith("age1") or not r.isalnum() for r in recipients):
        raise ValueError("Expected one public age recipient per line.")
    config = {"creation_rules": [{"age": ",".join(recipients)}]}
    path = root / "secrets.yaml"
    env = dict(os.environ, SOPS_AGE_KEY_FILE=str(key))
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as rules:
        json.dump(config, rules)
        rules.flush()
        action = "updatekeys" if args.action == "rekey" else "edit"
        run("sops", "--config", rules.name, action, path, env=env)
    if not json.loads(output("sops", "filestatus", path))["encrypted"]:
        raise ValueError("SOPS did not produce an encrypted file. Do not commit it.")
    print(f"Review {path} and declare the required sops.secrets in {root}/default.nix.")
