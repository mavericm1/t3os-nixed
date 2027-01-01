"""Fleet workflows for T3OS Nixed."""

import argparse
import subprocess
import sys

import check_now
import proposals
import secret_files
import signing
import signing_setup
import updates
from github_repo import parse_repository


def approve(args):
    result = signing.approve(args)
    if result:
        signer, hosts = result
        try:
            check_now.offer(signer, hosts)
        except (EOFError, KeyboardInterrupt):
            raise ValueError(
                "SSH checks interrupted. The approval remains published."
            ) from None
        except (ValueError, OSError) as error:
            raise ValueError(f"The approval remains published. {error}") from None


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

    def operator_command(name, help_text, action):
        command = cmds.add_parser(name, help=help_text, description=help_text)
        command.set_defaults(operator_action=action)
        if name in ("approve", "check-now"):
            scope = command.add_mutually_exclusive_group(required=True)
            scope.add_argument("host", nargs="?", help="one enrolled host")
            scope.add_argument(
                "--all", action="store_true", help="all enrolled hosts at this revision"
            )
        else:
            command.add_argument("host", help="one enrolled host")
        command.add_argument(
            "--repo",
            help="fleet URL or OWNER/REPO, inferred from checkout or saved setup",
        )
        command.add_argument("--base", help="fleet branch, default main")
        if name in ("setup-signing", "bootstrap", "rotate-reader"):
            command.add_argument(
                "--target", help="SSH login or alias, default ADMIN@HOST"
            )
        return command

    setup = operator_command(
        "setup-signing",
        "prepare a signing key, encrypt a host reader and propose setup in one PR",
        signing_setup.setup,
    )
    setup.add_argument(
        "--mode",
        choices=["automatic", "next-boot"],
        default="automatic",
        help="automatic trials when safe (default) or stage only for the next boot",
    )
    operator_command(
        "bootstrap",
        "stage the exact merged setup PR over SSH without rebooting",
        signing_setup.bootstrap,
    )
    operator_command(
        "rotate-reader",
        "propose a replacement host-only SOPS deployment reader",
        signing_setup.setup,
    )
    canary = operator_command(
        "canary",
        "propose a harmless /etc/t3os/deployment-test marker",
        signing_setup.canary,
    )
    canary.add_argument(
        "--remove", action="store_true", help="propose removing the test marker"
    )
    approval = operator_command(
        "approve",
        "SSH-sign a merged revision, then optionally ask those hosts to check now",
        approve,
    )
    approval.add_argument(
        "--preview", action="store_true", help="show changes without signing"
    )
    immediate = operator_command(
        "check-now",
        "ask one host or the fleet over SSH to check for an approved deployment immediately",
        check_now.check,
    )
    immediate.add_argument(
        "--target", help="SSH login or alias for one host, overriding the saved target"
    )
    immediate.add_argument(
        "--ask-sudo-password",
        action="store_true",
        help="use interactive sudo for hosts without the passwordless check helper",
    )
    immediate.add_argument(
        "--preview",
        action="store_true",
        help="list destinations without opening SSH connections",
    )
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
    elif hasattr(args, "operator_action"):
        proposals.require_operator()
        if not getattr(args, "preview", False) and not sys.stdin.isatty():
            raise ValueError(
                "Use an interactive terminal for deployment changes. Use --preview with approve or check-now."
            )
        args.operator_action(args)


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("Cancelled.")
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"t3os-fleet: {error}")
