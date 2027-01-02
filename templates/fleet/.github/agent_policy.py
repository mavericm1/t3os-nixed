"""History checks shared by the local CLI and the fleet's trusted base revision."""

import json
import os
import re
import subprocess
from pathlib import Path

from facts import public_report

HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
PUBLIC_FILES = {"admin.pub", "age.pub", "enrollment.json", "facter.json"}
SETTINGS = {
    "services",
    "sysctl",
    "tcpPorts",
    "udpPorts",
    "graphics",
    "hardware",
    "networking",
    "streaming",
}


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def pinned_readme():
    # Resolve the exact locked input, even if the upstream branch has advanced.
    archive = json.loads(
        subprocess.check_output(
            [
                "nix",
                "flake",
                "archive",
                "--json",
                "--no-update-lock-file",
                "--option",
                "accept-flake-config",
                "false",
                "--option",
                "allow-import-from-derivation",
                "false",
            ]
        )
    )
    source = Path(archive["inputs"]["t3os"]["path"])
    guide = source / "templates/fleet/README.md"
    if not guide.resolve().is_relative_to(source) or not guide.is_file():
        raise ValueError("Expected templates/fleet/README.md inside the locked OS.")
    return guide.read_bytes()


def guide_bounds(text):
    begin = b"<!-- BEGIN T3OS FLEET GUIDE -->"
    end = b"<!-- END T3OS FLEET GUIDE -->"
    if begin not in text and end not in text:
        return None
    if text.count(begin) != 1 or text.count(end) != 1:
        raise ValueError("Expected one pair of T3OS fleet guide markers in README.md.")
    start, stop = text.index(begin) + len(begin), text.index(end)
    if not text[start:stop].strip():
        raise ValueError("Empty or reversed T3OS fleet guide in README.md.")
    return start, stop


def synced_readme(local):
    # Keep operator text byte-for-byte, including its original line endings.
    bounds = guide_bounds(local)
    if not bounds:
        return local
    upstream = pinned_readme()
    section = guide_bounds(upstream)
    if not section:  # OS revisions before managed README sections.
        return local
    start, stop = bounds
    return local[:start] + upstream[section[0] : section[1]] + local[stop:]


def validate_public(name, files):
    if files.keys() != PUBLIC_FILES or not HOST.fullmatch(name):
        raise ValueError(
            "Expected the four installer-generated public enrollment files."
        )
    for value in files.values():
        if (
            not value.strip()
            or len(value) > 65536
            or "PRIVATE KEY" in value
            or "AGE-SECRET-KEY-" in value
        ):
            raise ValueError("Invalid public enrollment data.")
    data = json.loads(files["enrollment.json"])
    if (
        not isinstance(data, dict)
        or data.get("host") != name
        or data.get("version") != 1
    ):
        raise ValueError("The installer record does not match this hostname.")
    keys = files["admin.pub"].splitlines()
    if not 1 <= len(keys) <= 16 or not all(
        re.fullmatch(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}", key)
        for key in keys
    ):
        raise ValueError("Expected public Ed25519 keys without options or comments.")
    if not re.fullmatch(r"age1[a-z0-9]+\n?", files["age.pub"]):
        raise ValueError("Expected one public age recipient.")
    public_report(files["facter.json"])


def check_history(parent, head, *, enrollment=None, refresh=False, scheduled=False):
    """Validate each commit before any proposed Nix is evaluated."""
    rows = git("rev-list", "--reverse", "--parents", f"{parent}..{head}").splitlines()
    if enrollment and (
        not HOST.fullmatch(enrollment)
        or len(rows) != 1
        or git("ls-tree", parent, "--", f"hosts/{enrollment}")
    ):
        raise ValueError("Self-enrollment must add one new host in one commit.")
    settings = set()
    for row in rows:
        commit, *parents = row.split()
        if parents != [parent]:
            raise ValueError("Use a linear proposal based on the current fleet branch.")
        changed = git("diff", "--no-renames", "--name-only", "-z", parent, commit)
        paths = set(filter(None, changed.split("\0")))
        if enrollment and paths != {f"hosts/{enrollment}/{f}" for f in PUBLIC_FILES}:
            raise ValueError(
                "Self-enrollment may only add the public installer record."
            )
        for path in paths:
            host = Path(path).stem
            local = HOST.fullmatch(host) and path == f"settings/hosts/{host}.json"
            if not enrollment and not (
                path == "flake.lock" or (scheduled and path == "README.md")
                if refresh
                else path == "settings/fleet.json" or local
            ):
                raise ValueError(
                    f"Protected fleet file {path!r}. Only operators maintain instructions and scripts."
                )
            entry = git("ls-tree", commit, "--", path)
            if (entry or enrollment or refresh) and not entry.startswith(
                "100644 blob "
            ):
                raise ValueError(f"Expected a regular non-executable file: {path!r}")
            if local:
                settings.add(host)
            if entry and not enrollment and not refresh:
                data = json.loads(git("show", f"{commit}:{path}"))
                if not isinstance(data, dict) or set(data) - SETTINGS:
                    raise ValueError(
                        f"Unsupported settings in {path}. See settings/hosts/README.md."
                    )
        if enrollment:
            validate_public(
                enrollment,
                {
                    f: git("show", f"{commit}:hosts/{enrollment}/{f}")
                    for f in PUBLIC_FILES
                },
            )
        if refresh:

            def source(rev):
                lock = json.loads(git("show", f"{rev}:flake.lock"))
                nodes = lock["nodes"]
                entry = nodes[nodes[lock["root"]]["inputs"]["t3os"]]
                original, locked = entry["original"], entry["locked"]
                if original["type"] != "github" or any(
                    original.get(k) != locked.get(k)
                    for k in ("type", "owner", "repo", "host", "dir")
                ):
                    raise ValueError(
                        "A refresh must keep the configured GitHub source."
                    )
                return original

            if source(parent) != source(commit):
                raise ValueError("A refresh cannot change the configured OS input.")
            if "README.md" in paths:
                if len(rows) != 1:
                    raise ValueError(
                        "A scheduled README.md refresh must use one commit."
                    )

                # CI has checked out the merge tree. Verify its pin before
                # reading the template through Nix, after validating the paths.
                def blob(rev, name):
                    return subprocess.check_output(["git", "show", f"{rev}:{name}"])

                if Path("flake.lock").read_bytes() != blob(commit, "flake.lock"):
                    raise ValueError("Checked-out lock differs from the proposed pin.")
                if blob(commit, "README.md") != synced_readme(
                    blob(parent, "README.md")
                ):
                    raise ValueError(
                        "README.md must match the pinned guide and preserve local notes."
                    )
        parent = commit
    return settings


def check_request(base, head, branch, login, agents):
    if not isinstance(agents, list) or not all(isinstance(a, str) for a in agents):
        raise ValueError("T3OS_AGENT_LOGINS must be a JSON array of logins.")
    refresh = branch.startswith("t3os/refresh-lock-")
    agent = login.lower() in {a.lower() for a in agents}
    if not (refresh or branch.startswith("t3os/agent-") or agent):
        return
    match = re.fullmatch(r"t3os/agent-enroll-(.+)-[a-z0-9_]{8}", branch)
    hosts = check_history(
        base,
        head,
        enrollment=match[1] if match else None,
        refresh=refresh,
        scheduled=not agent
        and bool(re.fullmatch(r"t3os/refresh-lock-[0-9]+-[0-9]+", branch)),
    )
    for host in hosts:
        if not git("ls-tree", base, "--", f"hosts/{host}").startswith("040000 tree "):
            raise ValueError("Settings refer to an unknown host.")


if __name__ == "__main__":
    check_request(
        os.environ["BASE"],
        os.environ["HEAD"],
        os.environ["BRANCH"],
        os.environ["AUTHOR"],
        json.loads(os.getenv("AGENTS") or "[]"),
    )
