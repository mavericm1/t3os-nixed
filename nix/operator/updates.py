"""Reviewed distribution updates with a lockfile-only path for managed agents."""

import json
import os
import re
import shutil
from pathlib import Path

from proposals import (
    check,
    checkout,
    configured_repo,
    is_agent,
    nix_environment,
    output,
    publish,
    run,
)

GITHUB = re.compile(
    r"github:[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_./-]+)?"
)
INPUT = re.compile(r'^(\s*inputs\.t3os\.url\s*=\s*")([^"]+)(";\s*)$', re.MULTILINE)
LOCAL = "path:./t3os-nixed"


def locked_version():
    lock = json.loads(Path("flake.lock").read_text())
    nodes = lock["nodes"]
    locked = nodes[nodes[lock["root"]]["inputs"]["t3os"]]["locked"]
    return locked.get("rev", locked.get("path", locked.get("narHash")))


def prepare(new_input=None, vendored=False, *, lock_only=False):
    flake = Path("flake.nix")
    content = flake.read_text()
    match = INPUT.search(content)
    if not match or len(INPUT.findall(content)) != 1:
        raise ValueError("Expected one literal inputs.t3os.url in the fleet flake.")
    old = match[2]
    if lock_only and (new_input or vendored or not GITHUB.fullmatch(old)):
        raise ValueError(
            "Agents may only refresh a GitHub input already chosen by an operator."
        )
    permitted = {"flake.lock"}
    before = locked_version()
    if new_input:
        if not GITHUB.fullmatch(new_input):
            raise ValueError("Supply github:OWNER/REPO or github:OWNER/REPO/BRANCH.")
        flake.write_text(
            content[: match.start(2)] + new_input + content[match.end(2) :]
        )
        run("git", "add", "--", "flake.nix")
        permitted.add("flake.nix")
    elif vendored and old != LOCAL:
        raise ValueError("This fleet already has a remote input. Omit --vendored.")
    elif old == LOCAL and not vendored:
        raise ValueError(
            "Choose --input github:OWNER/REPO to track a published flake, "
            "or run the updated distribution with --vendored."
        )
    if old == LOCAL:
        # This is a fresh proposal clone. Only its tracked distribution can be replaced.
        run("git", "rm", "-qr", "--", "t3os-nixed")
        permitted.add("t3os-nixed/")
        if vendored:
            source = Path(os.environ["T3OS_DISTRIBUTION"])
            shutil.copytree(source, "t3os-nixed")
            run("git", "add", "--", "t3os-nixed")
    run("nix", "flake", "update", "t3os", env=nix_environment())
    run("git", "add", "--", "flake.lock")
    after = locked_version()
    if not output("git", "diff", "--cached", "--name-only"):
        return None
    run("git", "--no-pager", "diff", "--cached", "--check")
    run("git", "--no-pager", "diff", "--cached", "--stat")
    run("git", "--no-pager", "diff", "--cached", "--", "flake.nix", "flake.lock")
    body = (
        f"Update T3OS Nixed from `{old}` ({before}) to `{new_input or old}` ({after}).\n\n"
        "Review upstream code, module changes and transitive inputs. Test one host before rolling "
        "out. Revert this commit to restore the previous input. No hosts were deployed."
    )
    return permitted, body


def update(args):
    managed = is_agent()
    if managed and (args.repo or args.base or args.input or args.vendored):
        raise ValueError(
            "Run t3os-fleet update without overrides to refresh the configured input."
        )
    if args.repo:
        repo, base, token = args.repo, args.base or "main", None
    else:
        repo, base, token = configured_repo()
        if not managed:
            base, token = args.base or base, None
    checkout(
        repo,
        base,
        "refresh-lock" if managed else "update-t3os",
        token,
        scope="lock" if managed else None,
    )
    result = prepare(args.input, args.vendored, lock_only=managed)
    if result is None:
        print("T3OS Nixed is already current.")
        return
    permitted, body = result
    if not args.publish:
        check(allow_empty=True)
        print("Preview only. Repeat with --publish to open an update PR.")
        return
    title = "Update the fleet's T3OS Nixed input"
    run("git", "commit", "-m", title)
    publish(
        repo,
        base,
        title,
        body,
        token,
        update_paths={"flake.lock"} if managed else permitted,
    )
