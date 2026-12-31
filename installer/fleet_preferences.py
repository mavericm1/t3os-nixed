"""Prepare and review a single host's administrator-owned fleet preferences."""

import json
import re
import sys
from contextlib import chdir
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nix/operator"))
import proposals

TOGGLES = {
    "tailscale": "Tailscale service",
    "t3Code": "T3 Code server",
    "streaming": "Shared VNC and Moonlight desktop",
    "autoStart": "Start the shared desktop on boot",
    "hardwareEncoding": "Prefer hardware video encoding",
}
RESOLUTIONS = ["1280x720", "1600x900", "1920x1080", "2560x1440"]


def current(host):
    return json.loads(
        proposals.output(
            "nix",
            "eval",
            "--json",
            "--no-update-lock-file",
            "--option",
            "allow-import-from-derivation",
            "false",
            f".#nixosConfigurations.{host}.config",
            "--apply",
            """c: {
            tailscale = c.services.tailscale.enable;
            t3Code = c.t3os.server.enable;
            streaming = c.t3os.streaming.enable;
            inherit (c.t3os.streaming) autoStart resolution interfaces;
            hardwareEncoding = c.t3os.streaming.hardwareEncoding or null;
            deployment = c.t3os.deployment.mode or null;
            approval = c.t3os.deployment.approval or "github";
            approvers = c.t3os.deployment.approvers or [];
            reader = c.t3os.deployment.tokenFile or null;
        }""",
            env=proposals.nix_environment(),
        )
    )


def interfaces(value):
    names = list(dict.fromkeys(value.split()))
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", name) or name in (".", ".."):
            raise ValueError("Enter exact interface names separated with spaces.")
    return names


def edit(ui, host, config, saved):
    changes = {}
    while True:
        values = config | changes
        items = [
            (k, f"{v}   [{'on' if values[k] else 'off'}]")
            for k, v in TOGGLES.items()
            if values.get(k) is not None
        ]
        items.extend(
            [
                ("resolution", "Desktop size   " + values["resolution"]),
                (
                    "interfaces",
                    "Trusted networks   "
                    + (" ".join(values["interfaces"]) or "local only"),
                ),
                ("Review", "Check changes and preview the PR"),
            ]
        )
        if values.get("deployment"):
            items.insert(-1, ("deployment", "Deployment   " + values["deployment"]))
        if saved:
            items.append(("Reset", "Remove these overrides and inherit fleet settings"))
        action = ui.choose(
            f"Configure {host}",
            "Select a setting to change it. Only changed values become overrides.",
            items,
        )
        if action in TOGGLES:
            if action in changes:
                del changes[action]
            else:
                changes[action] = not values[action]
        elif action == "interfaces":
            names = interfaces(
                ui.ask(
                    "Trusted interfaces",
                    "Space-separated device names, e.g. tailscale0 enp1s0.\nEach network gets VNC, Moonlight and the Sunshine web console.",
                    " ".join(values[action]),
                    clearable=True,
                )
            )
            changes[action] = names
        elif action == "resolution":
            changes[action] = ui.choose(
                "Desktop size",
                "Fixed size for both VNC and Moonlight",
                [(r, f"{r.replace('x', ' × ')} pixels") for r in RESOLUTIONS],
            )
        elif action == "deployment":
            signed = values.get("approval") == "ssh"
            approval = (
                "the installed SSH signing key"
                if signed
                else "a protected branch and independent GitHub approval"
            )
            mode = ui.choose(
                "Reviewed deployment",
                f"Automatic modes need {approval}, "
                f"passing fleet checks and a root-only reader token at {values['reader']}.",
                [
                    ("manual", "Administrator stages each deployment"),
                    ("automatic", "Test live when safe, stage boot changes"),
                    ("next-boot", "Stage only, never reboot automatically"),
                ],
            )
            if mode != "manual" and not signed and not values["approvers"]:
                logins = ui.ask(
                    "Trusted reviewers",
                    "GitHub usernames allowed to approve system changes. "
                    "Separate with spaces. Use human accounts independent of the agent.",
                ).split()
                if not logins or not all(
                    re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}", login)
                    for login in logins
                ):
                    raise ValueError(
                        "Enter at least one GitHub username without an @ prefix."
                    )
                changes["approvers"] = list(dict.fromkeys(logins))
            if mode == "manual":
                changes.pop("approvers", None)
            changes["deployment"] = mode
        elif action == "Reset":
            return {}
        elif action == "Review":
            return saved | {k: v for k, v in changes.items() if v != config[k]}


def configure(ui, repo, base):
    proposals.require_operator()
    with chdir(Path.cwd()):
        proposals.checkout(repo, base, "configure-host")
        hosts = [
            (d.name, "Host preferences")
            for d in sorted(Path("hosts").iterdir())
            if proposals.HOST.fullmatch(d.name)
            and d.is_dir()
            and not d.is_symlink()
            and any(
                (d / record).is_file() for record in ("default.nix", "enrollment.json")
            )
        ]
        host = ui.choose("Select host", repo, hosts)
        file = Path("hosts", host, "preferences.json")
        if file.is_symlink():
            raise ValueError("Expected a regular host preferences file.")
        live = current(host)
        saved = json.loads(file.read_text()) if file.exists() else {}
        updated = edit(ui, host, live, saved)
        if updated == saved:
            ui.notice("Fleet", "No preferences changed.")
            return
        if updated:
            file.write_text(json.dumps(updated, indent=2, sort_keys=True) + "\n")
        else:
            file.unlink()
        proposals.run("git", "add", "--", file)
        if host not in proposals.check():
            raise ValueError("The fleet check could not find the requested machine.")
        effective = current(host)
        if any(effective[k] != v for k, v in updated.items()):
            raise ValueError(
                "The fleet configuration did not apply the requested values."
            )
        proposals.run("git", "--no-pager", "diff", "--cached", "--", file)
        input("\nReview the configuration diff. Press Enter to continue. ")
        if not ui.confirm(
            "Publish preferences",
            f"Open a pull request for {host} in {repo}?\nThis does not activate the changes.",
        ):
            return
        title = f"Update {host} preferences"
        proposals.run("git", "commit", "-m", title, "--", file)
        proposals.publish(
            repo,
            base,
            title,
            f"Update the administrator-controlled preferences for `{host}`.\n\n"
            "Review connectivity and streaming access before deployment. Revert this change to restore the previous preferences.",
            update_paths={str(file)},
        )
        input("\nPress Enter to return to the menu. ")
