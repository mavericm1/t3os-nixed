"""Fleet workflows for T3OS Nixed."""

import argparse
import subprocess
import sys

import proposals
import secret_files
import updates
from github_repo import parse_repository


def main():
    parser = argparse.ArgumentParser(prog="t3os-fleet", description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)

    enroll = cmds.add_parser(
        "enroll",
        help="prepare a public machine record for a fleet PR",
        description="As agent, run enroll with no overrides to preview this machine's public installer record. Add --publish to submit it. Administrators can also enroll remote hosts or customize records.",
    )
    enroll.add_argument(
        "repo",
        nargs="?",
        help="GitHub repository URL or OWNER/REPO, defaults to the one given at installation",
    )
    enroll.add_argument(
        "host", nargs="?", help="remote hostname, omit on the newly installed box"
    )
    enroll.add_argument("--address", help="SSH destination instead of HOST.local")
    enroll.add_argument(
        "--user", help="login chosen during install, defaults to your SSH configuration"
    )
    enroll.add_argument("--base", help="fleet branch, default main")
    mode = enroll.add_mutually_exclusive_group()
    mode.add_argument(
        "--prepare",
        action="store_true",
        help="stage a record for manual operator edits before evaluation, without publishing",
    )
    mode.add_argument(
        "--publish",
        action="store_true",
        help="push a new branch and open the enrollment PR",
    )

    update = cmds.add_parser(
        "update", help="refresh the T3OS Nixed flake input in a review PR"
    )
    update.add_argument(
        "repo",
        nargs="?",
        help="GitHub repository URL or OWNER/REPO, omit for the configured fleet",
    )
    update.add_argument(
        "--base", help="fleet branch, default main or the configured branch"
    )
    source = update.add_mutually_exclusive_group()
    source.add_argument(
        "--input", help="set or migrate to github:OWNER/REPO[/REF] as the t3os input"
    )
    source.add_argument(
        "--vendored",
        action="store_true",
        help="refresh t3os-nixed/ using this command's source snapshot",
    )
    update.add_argument(
        "--publish",
        action="store_true",
        help="push a new branch and open a fleet update PR",
    )

    start = cmds.add_parser(
        "start", help="clone the configured fleet on an isolated proposal branch"
    )
    start.add_argument("topic", help="short lowercase topic, e.g. enable-bluetooth")
    cmds.add_parser("check", help="evaluate the current fleet with locked inputs")
    submit = cmds.add_parser(
        "submit",
        help="publish a committed OS change for review",
        description="Only for an OS requirement that nix run, nix shell and nix develop cannot meet. "
        "A missing package alone does not qualify. The last commit subject becomes the PR title.",
    )
    submit.add_argument(
        "--why", required=True, help="why user-space Nix cannot meet this requirement"
    )
    submit.add_argument(
        "--scope", required=True, help="affected hosts, behavior and test evidence"
    )
    submit.add_argument("--rollback", required=True, help="how to back out safely")

    sops = cmds.add_parser(
        "secrets", help="manage a host's encrypted SOPS file as an operator"
    )
    sops.add_argument("action", choices=("init", "edit", "rekey"))
    sops.add_argument("host", nargs="?", help="required for edit and rekey")
    args = parser.parse_args()
    if getattr(args, "repo", None) is not None:
        args.repo = parse_repository(args.repo)
    if args.command == "secrets":
        proposals.require_operator()
    if args.command == "enroll":
        proposals.enroll(args)
    elif args.command == "update":
        updates.update(args)
    elif args.command == "start":
        repo, base, token = proposals.configured_repo()
        proposals.checkout(repo, base, args.topic, token, scope="settings")
    elif args.command == "check":
        proposals.check()
    elif args.command == "submit":
        proposals.submit(args)
    elif args.command == "secrets":
        secret_files.manage(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"t3os-fleet: {error}")
