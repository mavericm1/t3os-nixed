"""Interactive T3OS Nixed management for a workstation or installed host."""

import argparse
import http.client
import json
import os
import pwd
import shlex
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

import customize
import disks
import download_iso
import fleet_preferences
import github_access
import hardware
import install_profile as profile
import usb_writer
import wifi
from ui import UI, Cancelled

ETC = Path("/etc/t3os")
HOST = socket.gethostname()
FLEET = "t3os-fleet"
ACTION_ERRORS = (
    ValueError,
    OSError,
    KeyError,
    subprocess.CalledProcessError,
    http.client.HTTPException,
)


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def setting(name):
    path = ETC / name
    return path.read_text().strip() if path.is_file() else ""


def repository():
    config = setting("fleet.json")
    return json.loads(config)["repository"] if config else setting("enroll-repository")


def ask_repo(ui):
    return profile.ask_repository(ui, repository())


def path(text):
    if not text.strip():
        raise Cancelled()
    return Path(text.strip()).expanduser().absolute()


def review():
    input("\nReview the output above. Press Enter to return to the menu. ")


def propose(ui, action, *args):
    run(FLEET, action, *args)
    review()
    if ui.confirm(
        "Publish a proposal",
        "Recheck the latest files and open a GitHub pull request?\n\nNo machine will be deployed.",
    ):
        run(FLEET, action, *args, "--publish")
        review()


def enroll(ui):
    repo = ask_repo(ui)
    args = [repo]
    if not setting("admin-user") or not ui.confirm(
        "Enrollment", f"Enroll this machine ({HOST}) in {repo}?", default=True
    ):
        hostname = ui.ask(
            "Remote host", "Hostname selected during installation"
        ).strip()
        user = ui.ask("SSH access", "Username selected during installation").strip()
        address = ui.ask(
            "SSH access", "IP address or DNS name", hostname + ".local"
        ).strip()
        args += [hostname, "--user", user, "--address", address]
    propose(ui, "enroll", *args)


def status(ui):
    def active(unit):
        return (
            subprocess.run(
                ["systemctl", "is-active", "--quiet", unit], check=False
            ).returncode
            == 0
        )

    root = output("findmnt", "-n", "-o", "SOURCE", "/")
    encrypted = (
        output("lsblk", "-dn", "-o", "TYPE", root) == "crypt"
        if root.startswith("/dev/")
        else False
    )
    guest = "no virtio channel"
    if hardware.QEMU_PORT.exists():
        guest = "running" if active("qemu-guest-agent") else "channel present, inactive"
    ui.notice(
        HOST,
        "\n".join(
            [
                f"Administrator    {setting('admin-user')}",
                f"Agent            {setting('agent')}",
                f"Fleet            {repository() or 'Unassigned'}",
                f"Deployment       {json.loads(setting('deployment.json') or '{}').get('mode', 'manual')}",
                f"Root disk        {root}  {'(encrypted)' if encrypted else ''}",
                f"SSH server       {'active' if active('sshd') else 'inactive'}",
                f"GitHub tokens    {'loaded' if active('t3os-github') else 'inactive'}",
                f"Tailscale        {'running' if active('tailscaled') else 'off'}",
                f"QEMU guest agent {guest}",
                f"NixOS            {output('nixos-version')}",
            ]
        ),
    )


def github(ui):
    action = ui.choose(
        "GitHub access",
        "The host stores local credentials encrypted with SOPS.",
        [
            ("Configure", "Set or rotate enrollment and agent tokens"),
            ("Login", "Sign in to GitHub CLI as the current user"),
            ("Remove", "Remove both local tokens"),
        ],
    )
    if action == "Login":
        run(
            "gh",
            "auth",
            "login",
            "--hostname",
            "github.com",
            "--git-protocol",
            "https",
            "--web",
        )
        review()
    else:
        run(
            "sudo",
            "t3os-github",
            "clear" if action == "Remove" else "configure",
            *([] if ui.graphical else ["--console"]),
        )


def update_t3(ui):
    agent = setting("agent")
    uid = pwd.getpwnam(agent).pw_uid
    restart = ui.confirm(
        "Update T3 Code",
        "Restart the service after updating?\n\nRestarting interrupts active sessions. Choose No to update only.",
    )
    run(
        "sudo",
        "-H",
        "-u",
        agent,
        "env",
        f"XDG_RUNTIME_DIR=/run/user/{uid}",
        f"/etc/profiles/per-user/{agent}/bin/t3os",
        "update-t3",
        *(["--restart"] if restart else []),
    )
    review()


def streaming(ui):
    info = json.loads(setting("streaming.json"))
    unit = "t3os-sunshine"
    active = (
        output("systemctl", "show", "-p", "ActiveState", "--value", unit) == "active"
    )
    addresses = [
        addr["local"]
        for nic in json.loads(output("ip", "-j", "-4", "address", "show"))
        if nic["ifname"] in info["interfaces"]
        for addr in nic["addr_info"]
    ]
    endpoint = ", ".join(addresses) or "No trusted IPv4 address"
    if addresses:
        instructions = (
            f"TigerVNC Viewer  {addresses[0]}::5900  (TLSVnc)\n"
            f"Sunshine  https://{addresses[0]}:47990\n"
            f"Moonlight  Add {addresses[0]}, then approve its PIN in Sunshine.\n\n"
            "Use Share → Access for the passwords and certificate fingerprint."
        )
    elif "tailscale0" in info["interfaces"]:
        instructions = (
            "Join both devices to the same tailnet. If Tailscale is disabled, "
            "enable it in Fleet → Configure and deploy the change. Choose "
            "Host → Tailscale to join, then reopen Share to find the address."
        )
    else:
        instructions = (
            "No trusted network has an IPv4 address. Check the configured "
            "interfaces in Fleet → Configure. An empty list allows local access only."
        )
    items = (
        [
            ("Connect", "VNC address and Moonlight pairing"),
            ("Access", "Show desktop passwords and certificate fingerprint"),
            ("Rotate", "Replace the VNC password"),
            ("Stop", "End the desktop and its applications"),
        ]
        if active
        else [("Start", "Start the shared agent desktop")]
    )
    action = ui.choose(
        "VNC, Sunshine and Moonlight",
        f"{'Running' if active else 'Stopped'}  /  {info['resolution']}  /  {endpoint}\n"
        f"Start on boot  {'yes' if info.get('autoStart') else 'no'}\n"
        f"Trusted interfaces  {', '.join(info['interfaces']) or 'local only'}\n"
        + (
            "VA-API or software\n"
            if info.get("hardwareEncoding")
            else "Software encoding\n"
        )
        + "Apps  "
        + ", ".join(info["apps"]),
        items,
    )
    if action == "Stop":
        if ui.confirm(
            "Stop sharing",
            "Close the shared desktop and all its apps? Save your work first.",
        ):
            run("sudo", "systemctl", "stop", unit)
        return
    if action == "Start":
        if not ui.confirm(
            "Share the agent desktop",
            "Connected clients can control the agent account, including its files and GitHub access. Start the desktop now?",
        ):
            return
        run("sudo", "systemctl", "start", unit)
    if action in ("Access", "Rotate"):
        if action == "Rotate" and not ui.confirm(
            "Replace the VNC password",
            "Change the password for new VNC connections? Existing sessions stay connected. Stop the desktop to disconnect them.",
        ):
            return
        # Keep credentials out of dialog's argument list and, on a full
        # terminal, out of the normal scrollback after closing the screen.
        alternate = ui.graphical and sys.stdout.isatty()
        if alternate:
            print("\033[?1049h\033[2J\033[H", end="", flush=True)
        try:
            print(
                "Only share these credentials with people you trust with the agent account.",
                flush=True,
            )
            run(
                "sudo",
                "-H",
                "-u",
                setting("agent"),
                "/run/current-system/sw/bin/t3os-stream-access",
                "rotate" if action == "Rotate" else "show",
            )
            review()
        finally:
            if alternate:
                print("\033[?1049l", end="", flush=True)
        return
    ui.notice(
        "Connect a trusted client",
        instructions
        + "\n\nBoth clients share the agent's windows, files and GitHub access.",
    )


def tailscale_up():
    # A bare root 'up' on an unregistered node resets the non-root operator.
    # A bare 'up' on an existing profile preserves its non-default options.
    flags = []
    state = json.loads(output("tailscale", "status", "--json"))["BackendState"]
    if state in ("NeedsLogin", "NoState"):
        for key in ("operator", "hostname"):
            value = output("tailscale", "get", key)
            if value:
                flags.append(f"--{key}={value}")
    run("sudo", "tailscale", "up", *flags)


def deployments(ui):
    config = json.loads(setting("deployment.json") or "{}")
    mode = config.get("mode", "manual")
    if mode == "manual":
        ui.notice(
            "Manual deployment",
            "Use Fleet → Deploy to stage a reviewed checkout. On your trusted "
            "workstation, use Fleet → Signing to set up SSH-approved deployments "
            "or Fleet → Configure for independent GitHub reviews.",
        )
        return
    method = (
        f"SSH approval · {len(config['signingKeys'])} trusted signing key(s)"
        if config.get("approval") == "ssh"
        else f"GitHub reviewers · {', '.join(config['approvers'])}"
    )
    action = ui.choose(
        "Reviewed deployments",
        f"{config['repository']}  /  {config['baseBranch']}  /  {mode}\n"
        f"{method}\n"
        "A staged version waits for you to reboot.",
        [
            ("Status", "Read deployment and health check logs"),
            ("Check", "Check for a reviewed merge now"),
        ],
    )
    if action == "Check":
        if not ui.confirm(
            "Check for an update",
            "Run the deployment service now? Automatic mode may switch the live system. "
            "The host may also update T3 Code and restart it when idle.",
        ):
            return
        run("sudo", "systemctl", "start", "t3os-deploy.service")
    run(
        "sudo",
        "journalctl",
        "--no-pager",
        "-n",
        "30",
        "-u",
        "t3os-deploy.service",
        "-u",
        "t3os-deploy-verify.service",
        "-u",
        "t3os-update.service",
    )
    review()


def host(ui):
    action = ui.choose(
        "Host settings",
        f"{HOST}   /   {setting('admin-user')}",
        [
            ("Status", "Accounts, disk, network and credentials"),
            ("GitHub", "Sign in, configure or remove tokens"),
            ("Network", "Wi-Fi and Ethernet connections"),
            ("Tailscale", "Join or reauthenticate this device"),
            ("T3Code", "Update T3 Code and optionally restart"),
            ("Graphics", "Inspect GPUs and test VA-API hardware encoding"),
            ("Deployments", "Review fleet rollout status or check now"),
        ],
    )
    if action == "Status":
        status(ui)
    elif action == "GitHub":
        github(ui)
    elif action == "Network":
        run("sudo", "nmtui")
    elif action == "Tailscale":
        if not Path("/run/current-system/sw/bin/tailscale").is_file():
            ui.notice(
                "Tailscale is off",
                "Enable services.tailscale.enable in the fleet host configuration and deploy it before joining.",
            )
            return
        tailscale_up()
        review()
    elif action == "Graphics":
        run("t3os-hardware", "--check")
        review()
    elif action == "Deployments":
        deployments(ui)
    else:
        update_t3(ui)


def enrolled_hosts(checkout):
    return [
        (d.name, "Enrolled host")
        for d in sorted((checkout / "hosts").iterdir())
        if d.is_dir() and not d.is_symlink() and profile.HOST.fullmatch(d.name)
    ]


def check_now_menu(ui, checkout):
    host = ui.choose(
        "Check for approved updates now",
        "Use administrator SSH access. You can review the destinations before "
        "connecting. Automatic hosts may activate live.",
        [*enrolled_hosts(checkout), ("--all", "All hosts on the remote fleet branch")],
    )
    args = []
    if host != "--all":
        target = ui.ask(
            "SSH destination",
            f"SSH alias or USER@HOST for {host}. Leave blank to use the saved "
            "destination or the hostname.",
        ).strip()
        if target:
            args = ["--target", target]
    run(FLEET, "check-now", host, *args, cwd=checkout)


def signing_menu(ui, checkout):
    command = ui.choose(
        "SSH deployment approvals",
        "Use a trusted workstation. After signing, you can ask the selected "
        "hosts to check now over SSH. An approval can trigger a live update.",
        [
            ("setup-signing", "Create a signing key and encrypted reader PR"),
            ("bootstrap", "Stage the merged setup PR over SSH once"),
            ("canary", "Propose a test marker or remove it"),
            ("approve", "Review and sign for one machine"),
            ("all", "Review and sign for all enrolled machines"),
            ("rotate-reader", "Replace a host's encrypted reader token"),
        ],
    )
    if command == "all":
        run(FLEET, "approve", "--all", cwd=checkout)
        return
    hosts = enrolled_hosts(checkout)
    if not hosts:
        raise ValueError("Enroll a machine and update your fleet checkout first.")
    host = ui.choose("Select host", str(checkout), hosts)
    args = []
    if command == "setup-signing":
        mode = ui.choose(
            "Deployment mode",
            "The system never reboots itself. An operator must approve every revision.",
            [
                ("automatic", "Try live changes and stage boot changes"),
                ("next-boot", "Always wait for a planned reboot"),
            ],
        )
        args = ["--mode", mode]
    elif command == "canary":
        operation = ui.choose(
            "Test deployment",
            "After review and merge, sign the change for this machine.",
            [("add", "Add /etc/t3os/deployment-test"), ("remove", "Remove the marker")],
        )
        if operation == "remove":
            args = ["--remove"]
    run(FLEET, command, host, *args, cwd=checkout)


def fleet(ui):
    action = ui.choose(
        "Fleet configuration",
        "Use your trusted private checkout for configuration and secrets.",
        [
            ("Create", "Initialize a local fleet repository"),
            ("Configure", "Change a host's settings in a reviewed PR"),
            ("Check", "Evaluate a fleet checkout"),
            ("Secrets", "Set up SOPS, edit or rekey a host"),
            ("Update", "Preview a distribution update and open a PR"),
            ("Deploy", "Stage a reviewed generation for this host"),
            ("Signing", "Set up, test or authorize SSH deployments"),
            ("Check now", "Check for approved OS changes and T3 Code updates"),
        ],
    )
    if action == "Create":
        repo = ask_repo(ui)
        dest = path(
            ui.ask(
                "New fleet",
                "New local directory",
                str(Path.home() / "Code" / repo.split("/")[1]),
            )
        )
        run("t3os-init-fleet", dest, repo, "github:mavericm1/t3os-nixed")
    elif action == "Configure":
        base = json.loads(setting("fleet.json") or "{}").get("baseBranch", "main")
        return fleet_preferences.configure(ui, ask_repo(ui), base)
    elif action == "Update":
        return propose(ui, "update", ask_repo(ui))
    else:
        checkout = path(
            ui.ask(
                "Fleet checkout",
                "Path to the private fleet repository",
                str(Path.cwd()),
            )
        )
        if not (checkout / "flake.nix").is_file() or not (checkout / "hosts").is_dir():
            raise ValueError(
                "This directory does not contain a fleet flake and hosts directory."
            )
        if action == "Check":
            run(FLEET, "check", cwd=checkout)
        elif action == "Signing":
            signing_menu(ui, checkout)
        elif action == "Check now":
            check_now_menu(ui, checkout)
        elif action == "Secrets":
            command = ui.choose(
                "SOPS",
                "Only ciphertext and public recipients belong in Git.",
                [
                    ("init", "Set up an operator identity"),
                    ("edit", "Edit a host's encrypted secrets"),
                    ("rekey", "Refresh the host's recipients"),
                ],
            )
            hosts = sorted(
                d.name
                for d in (checkout / "hosts").iterdir()
                if d.is_dir() and profile.HOST.fullmatch(d.name)
            )
            target = (
                []
                if command == "init"
                else [
                    ui.choose(
                        "Host",
                        "Choose a machine.",
                        [(h, "Host secrets") for h in hosts],
                    )
                ]
            )
            run(FLEET, "secrets", command, *target, cwd=checkout)
        else:
            if not setting("admin-user") or not (checkout / "hosts" / HOST).is_dir():
                raise ValueError(
                    "Run on the installed machine using a fleet checkout containing this host."
                )
            branch = json.loads(setting("fleet.json") or "{}").get("baseBranch", "main")
            commit = output("git", "rev-parse", "HEAD", cwd=checkout)
            if output("git", "status", "--porcelain", cwd=checkout) or commit != output(
                "git", "rev-parse", f"refs/remotes/origin/{branch}", cwd=checkout
            ):
                raise ValueError(f"Use a clean reviewed checkout at origin/{branch}.")
            run(FLEET, "check", cwd=checkout)
            if not ui.confirm(
                "Stage this generation",
                f"Build {HOST} from the reviewed commit below and select it for the next boot?\n\n{commit}\n\nThe running system will stay active.",
            ):
                return
            run(
                "sudo",
                "nixos-rebuild",
                "boot",
                "--flake",
                f".#{HOST}",
                "--no-update-lock-file",
                cwd=checkout,
            )
    review()


def private_iso(ui, *, refresh=False):
    old = (
        path(ui.ask("Refresh installer", "Existing private ISO to copy settings from"))
        if refresh
        else None
    )
    base = ui.ask(
        "Private ISO",
        "Generic ISO path, or leave blank to build from the locked flake.\nThe base image supplies the installer. Choose an updated image.",
    ).strip()
    default = (
        old.with_name(old.stem + "-refreshed.iso")
        if old
        else Path.cwd() / customize.PERSONAL
    )
    output_path = path(ui.ask("Private ISO", "New private ISO path", str(default)))
    if old:
        if ui.confirm(
            "Keep existing settings",
            f"Create {output_path} from the new base?\n\nOnly the install profile is copied from {old}. Any encrypted credentials keep their original passphrase. Keep both images private.",
        ):
            customize.personalize(
                dict(profile.DEFAULT),
                output_path,
                path(base) if base else None,
                profile_from=old,
            )
            review()
        return
    data = installer_defaults(ui)
    summary = f"Create {output_path}?\n\n{profile_summary(data)}"
    if not ui.confirm("Build private ISO", summary):
        return
    customize.personalize(data, output_path, path(base) if base else None)
    review()


def installer_defaults(ui, *, supports_wifi=True):
    data = dict(profile.DEFAULT)
    for name, label in (
        ("username", "Your login username"),
        ("hostname", "Fleet hostname"),
    ):
        while True:
            response = ui.ask(
                "Installer defaults", label + " (blank to ask at install time)"
            ).strip()
            if not response:
                break
            try:
                profile.validate({**profile.DEFAULT, name: response}, encrypted=False)
            except ValueError as error:
                ui.notice(f"Choose another {name}", str(error))
                continue
            data[name] = response
            break
    repo = profile.ask_repository(ui, optional=True)
    if repo:
        data["repository"] = repo
    keys = []
    while len(keys) < 16:
        value = ui.ask(
            "SSH access",
            "Paste an ssh-ed25519 public key or enter a .pub file path.\nLeave blank to finish.",
        ).strip()
        if not value:
            break
        try:
            key, fingerprint = profile.public_key_input(value)
        except ValueError as error:
            ui.notice("Invalid SSH public key", str(error))
            continue
        if key not in keys:
            keys.append(key)
        if len(keys) == 16 or not ui.confirm(
            "SSH access", f"{fingerprint}\n\nAdd another public key?"
        ):
            break
    if keys:
        data["sshKeys"] = keys
    data["encrypt"] = ui.confirm(
        "Disk encryption",
        "Suggest LUKS2 at install time?\nUnlocking requires console access on every boot.",
        default=True,
    )
    data["tailscale"] = ui.confirm(
        "Tailscale",
        "Suggest joining the tailnet during installation?\n"
        "You will approve the device at install time. No Tailscale key is saved.",
    )
    profile.validate(data, encrypted=False)
    if "repository" in data and ui.confirm(
        "Private credentials",
        "Add GitHub access for enrollment and agents?\nA passphrase will protect the USB profile.",
    ):
        data["github"] = github_access.prompt_tokens(ui)
    if supports_wifi and ui.confirm(
        "Wi-Fi",
        "Include a Wi-Fi network in the encrypted USB profile?\n"
        "The installer will ask before connecting and before saving it on disk.",
    ):
        data["wifi"] = wifi.prompt(ui)
    return data


def profile_summary(data):
    summary = (
        f"Login: {data.get('username', 'ask at install')}  /  Host: {data.get('hostname', 'ask at install')}\n"
        f"{len(data.get('sshKeys', []))} SSH keys  /  {data.get('repository', 'No preset fleet')}\n"
        f"LUKS2: {'yes' if data['encrypt'] else 'no'}  /  Tailscale: {'yes' if data['tailscale'] else 'no'}\n"
    )
    if "github" in data:
        tokens = data["github"]
        summary += (
            "Shared GitHub token for enrollment and agents.\n"
            if tokens["enrollment"] == tokens["agent"]
            else "Separate GitHub tokens for enrollment and agents.\n"
        )
    if "wifi" in data:
        network = data["wifi"]
        security = "Open" if network["password"] is None else "Personal"
        visibility = ", hidden" if network["hidden"] else ""
        summary += f'Wi-Fi "{network["ssid"]}" ({security}{visibility})\n'
    summary += (
        "One USB passphrase protects the entire profile."
        if profile.requires_encryption(data)
        else "Public defaults only."
    )
    return summary


def release_tag(ui):
    return ui.ask(
        "Download release",
        "Release tag from github.com/mavericm1/t3os-nixed/releases",
    ).strip()


def usb_base(ui, work, installed):
    source = ui.choose(
        "T3OS Nixed installer",
        "Choose the base for this bootable USB stick.",
        [
            ("Latest", "Latest verified release (includes prereleases)"),
            ("Build", "Build from this flake (x86-64 Linux builder)"),
            ("File", "Use a local T3OS Nixed ISO"),
            ("Tag", "Download and verify a specific release"),
        ],
    )
    if source == "Build":
        return customize.build(work / "base"), "T3OS Nixed from this flake", None
    if source in ("Latest", "Tag"):
        tag = download_iso.latest_tag() if source == "Latest" else release_tag(ui)
        label = f"T3OS Nixed {tag}"
        if source == "Latest" and installed == label.encode():
            ui.notice(
                "USB up to date",
                f"This stick is already marked {label}. Nothing was written. "
                "Choose Tag to reinstall the same release.",
            )
            return None
        print(f"Downloading T3OS Nixed {tag}", flush=True)
        return download_iso.fetch(tag, directory=work), label, tag
    base = path(ui.ask("T3OS Nixed installer", "Path to the complete ISO")).resolve(
        strict=True
    )
    return base, f"T3OS Nixed from {base.name}", None


@contextmanager
def usb_recovery(raw):
    # Keep a durable copy off the device until the whole write and profile
    # read-back succeed. Never decrypt the profile on this workstation.
    state = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state.is_absolute():
        state = Path.home() / ".local/state"
    directory = state / "t3os" / "usb"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=directory, suffix=".profile", delete=False
    ) as out:
        backup = Path(out.name)
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if profile.read_payload(backup) != raw:
        raise ValueError("USB recovery copy did not verify. USB stick untouched.")
    print(f"Recovery copy until verification: {backup}", flush=True)
    recovery = f"Profile kept. To recover, run t3os-manage --restore-usb {shlex.quote(str(backup))}"
    try:
        yield backup
    except KeyboardInterrupt as error:
        # The menu pauses for action errors but redraws immediately on Ctrl-C.
        raise ValueError(f"Update interrupted. {recovery}") from error
    except BaseException:
        print(recovery, file=sys.stderr)
        raise
    else:
        try:
            backup.unlink(missing_ok=True)
        except OSError as error:
            print(f"USB verified. Could not remove {backup}. {error}", file=sys.stderr)


def private_profile(raw):
    if raw.startswith(profile.AGE_HEADER):
        # Check the age envelope without asking for the USB passphrase.
        # Authentication of the contents still happens at installation.
        result = subprocess.run(
            ["age-inspect", "--json"], input=raw, capture_output=True, check=False
        )
        if result.returncode or json.loads(result.stdout)["stanza_types"] != ["scrypt"]:
            raise ValueError("Invalid passphrase-encrypted USB profile.")
        return True
    return profile.validate(json.loads(raw), encrypted=False) != profile.DEFAULT


def write_usb(ui, *, update=False, restore=None):
    if sys.platform != "linux" or not sys.stdin.isatty():
        raise ValueError("Write USB requires an interactive Linux terminal.")
    previous = None
    installed = None
    if update:
        disk = disks.select_usb(ui, update=True)
        previous, installed = usb_writer.read_installer(disk)
    elif restore:
        previous = profile.read_payload(restore)
    if previous is not None and not private_profile(previous):
        raise ValueError(
            "No presets to preserve. Use Write USB for a generic installer."
        )
    if not update:
        disk = disks.select_usb(ui)
    with tempfile.TemporaryDirectory(prefix="t3os-usb-") as tmp:
        work = Path(tmp).resolve()
        selected = usb_base(ui, work, installed)
        if selected is None:
            return
        base, source, release = selected
        usb_writer.check_image(base, disk["size"])
        raw, supports_wifi = customize.extract_profile(base, work / "original")
        payload = None
        if previous is not None:
            if private_profile(raw):
                raise ValueError(
                    "Choose a generic T3OS Nixed base without a private profile."
                )
            if previous.startswith(profile.AGE_HEADER) and not supports_wifi:
                raise ValueError(
                    "This base cannot read Wi-Fi presets. Choose a newer base for encrypted profiles."
                )
            payload = work / "profile"
            payload.write_bytes(previous)
            ui.notice(
                "Keep installer settings",
                "The existing install profile will be copied unchanged. "
                "Encrypted credentials keep their original USB passphrase. "
                "No other files or partitions will be preserved.",
            )
        elif private_profile(raw):
            ui.notice(
                "Private installer",
                "This ISO already has a profile. It will be copied unchanged. "
                "Keep the stick private and use the original passphrase if prompted.",
            )
        elif ui.confirm(
            "Installer options",
            "Personalize this USB stick?\n\n"
            "Choose login, hostname, SSH keys, fleet, LUKS2 and Tailscale. "
            "Optionally include encrypted GitHub tokens for your fleet.\n"
            + (
                "Wi-Fi presets are available."
                if supports_wifi
                else "This older base cannot include Wi-Fi presets."
            )
            + "\n\n"
            "Choose No for the generic installer.",
            default=True,
        ):
            data = installer_defaults(ui, supports_wifi=supports_wifi)
            if not ui.confirm(
                "Prepare private USB", profile_summary(data) + "\n\nUse these settings?"
            ):
                return
            payload = work / "profile"
            profile.save(data, payload)
        expected = profile.read_payload(payload) if payload else raw
        disks.confirm_usb(ui, disk, source=source, update=update)
        with (
            usb_recovery(previous) if update else nullcontext(),
            customize.usb_stream(base, payload, release=release) as image,
        ):
            usb_writer.write(disk, image, expected, update=update)
    ui.notice(
        "USB ready",
        f"Verified the bootable installer and profile on {disk['path']}.\n"
        "Boot the stick in UEFI mode and run sudo t3os-install.",
    )


def media(ui):
    items = [
        ("Download", "Get a release and verify SHA-256"),
        ("Build", "Build the generic offline ISO"),
        ("Customize", "Create a private ISO with install defaults"),
        ("Refresh", "Move a private profile onto an updated installer"),
    ]
    if sys.platform == "linux":
        items.append(("Write USB", "Write a bootable USB stick with optional presets"))
        items.append(("Update USB", "Update an installer and keep its profile"))
    action = ui.choose(
        "Installer media",
        "Prepare a T3OS Nixed installer.",
        items,
    )
    if action in ("Write USB", "Update USB"):
        return write_usb(ui, update=action == "Update USB")
    if action in ("Customize", "Refresh"):
        return private_iso(ui, refresh=action == "Refresh")
    if action == "Download":
        download_iso.fetch(release_tag(ui))
    else:
        link = path(
            ui.ask("Build installer", "New output link", str(Path.cwd() / "result-iso"))
        )
        if link.exists() or link.is_symlink():
            raise ValueError("Choose an unused output path.")
        print("Built", customize.build(link))
    review()


def main():
    parser = argparse.ArgumentParser(prog="t3os-manage", description=__doc__)
    parser.add_argument("--console", action="store_true", help="use numbered menus")
    usb = parser.add_mutually_exclusive_group()
    usb.add_argument(
        "--usb", action="store_true", help="open the bootable USB wizard on Linux"
    )
    usb.add_argument(
        "--update-usb",
        action="store_true",
        help="update a USB installer and preserve its injected settings",
    )
    usb.add_argument(
        "--restore-usb",
        type=Path,
        metavar="PROFILE",
        help="write a USB installer using a recovery profile",
    )
    args = parser.parse_args()
    if os.geteuid() == 0 or setting("agent") == pwd.getpwuid(os.getuid()).pw_name:
        sys.exit(
            "Run t3os-manage as your human login. Specific host operations will ask for sudo."
        )
    ui = UI("T3OS Nixed  /  Management", console=args.console)
    if args.usb or args.update_usb or args.restore_usb:
        try:
            return write_usb(ui, update=args.update_usb, restore=args.restore_usb)
        except (Cancelled, KeyboardInterrupt, EOFError):
            sys.exit("Canceled.")
        except ACTION_ERRORS as error:
            sys.exit(f"USB setup stopped. {error}")
    actions = {
        "Enroll": ("Enroll a machine in a fleet", enroll),
        "Fleet": ("Configuration, secrets and updates", fleet),
        "ISO": (
            "Build or customize ISOs, write or update USB sticks"
            if sys.platform == "linux"
            else "Download, build or personalize installer media",
            media,
        ),
    }
    if setting("admin-user"):
        actions = {
            "Host": ("Status, network, GitHub access, T3 Code and graphics", host),
            **(
                {"Share": ("Shared VNC desktop and Moonlight apps", streaming)}
                if setting("streaming.json")
                else {}
            ),
            **actions,
        }
    while True:
        try:
            item = ui.choose(
                "T3OS Nixed",
                f"{HOST}   /   {repository() or 'No fleet configured'}",
                [(name, label) for name, (label, _) in actions.items()],
                back="Exit",
            )
        except (Cancelled, KeyboardInterrupt, EOFError):
            return
        try:
            actions[item][1](ui)
        except (Cancelled, KeyboardInterrupt, EOFError):
            continue
        except ACTION_ERRORS as error:
            print(f"\nAction stopped. {error}", file=sys.stderr)
            review()


if __name__ == "__main__":
    main()
