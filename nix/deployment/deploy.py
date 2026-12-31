"""Root-only systemd entry point for pulling reviewed T3OS revisions."""

import fcntl
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import activate
from approved import GitHub, require


def build(checkout, host, out):
    require(
        re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", host),
        "Invalid local hostname.",
    )
    subprocess.run(
        [
            "nix",
            "build",
            "--no-update-lock-file",
            "--option",
            "allow-import-from-derivation",
            "false",
            "--option",
            "accept-flake-config",
            "false",
            "--out-link",
            out,
            f".#nixosConfigurations.{host}.config.system.build.toplevel",
        ],
        cwd=checkout,
        check=True,
        timeout=5400,
    )
    return activate.generation(out)


def pull():
    if activate.read("pending.json"):
        activate.verify()
        return
    current = activate.generation(activate.CURRENT)
    config = activate.policy(current)
    require(
        config["mode"] in ("automatic", "next-boot"), "Manual deployment is selected."
    )
    require(
        current == activate.generation(activate.PROFILE),
        "A separate generation is already staged.",
    )
    with tempfile.TemporaryDirectory(dir=activate.STATE) as work:
        root = Path(work)
        source = GitHub(config, root)
        commit = source.tip()
        status = activate.read("status.json")
        if status.get("commit") == commit:
            print(f"{commit} already processed ({status['result']}).")
            return
        approved = source.approved(commit)
        if approved is None:
            print(f"Waiting for an SSH approval of {commit} for {config['host']}.")
            return
        if config.get("approval") == "ssh":
            require(approved.proof is not None, "Missing operator signature.")
            activate.check_approval(commit, approved.proof)
        checkout = root / "fleet"
        source.checkout(approved, checkout)
        print(
            f"Building {config['host']} from reviewed PR #{approved.number} at {commit}."
        )
        target = build(checkout, config["host"], root / "result")
        require(
            source.tip() == commit
            and source.approved(commit) == approved
            and source.tip() == commit,
            "A new revision arrived or approval changed while building. Deferring activation.",
        )
        activate.rollout(commit, current, target, proof=approved.proof)


def main(action):
    require(
        os.geteuid() == 0, "This program runs only as the fleet deployment service."
    )
    with (activate.STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another deployment transaction is in progress.")
            return
        if action == "verify":
            activate.verify()
        elif action == "pull":
            pull()
        else:
            raise ValueError("Expected pull or verify.")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except (
        ValueError,
        OSError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"t3os-deploy: {error}")
