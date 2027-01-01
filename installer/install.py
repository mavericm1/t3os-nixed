"""Interactive, offline NixOS installation from the T3OS live image."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import github_access
import hardware
import install_profile as profile
import wifi
from ui import UI, Cancelled

ROOT = Path("/mnt")
SYS_BLOCK = Path("/sys/dev/block")
SOURCE = Path(__file__).resolve().parents[1]
GIB = 1024**3
ui = UI("T3OS Nixed  /  Install", console=True)


def run(*args, **kwargs):
    return subprocess.run(args, text=True, check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE).stdout.strip()


def devices():
    run("udevadm", "settle", "--timeout=15")
    columns = (
        "PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,HOTPLUG,MOUNTPOINTS,DISK-SEQ,MAJ:MIN,"
        "FSTYPE,PTTYPE,PARTLABEL,PARTUUID,UUID"
    )
    return json.loads(output("lsblk", "--json", "--bytes", "--tree", "-o", columns))[
        "blockdevices"
    ]


def ineligible(d):
    if d["type"] != "disk" or not re.fullmatch(
        r"/dev/(sd[a-z]+|vd[a-z]+|nvme\d+n\d+)", d["path"]
    ):
        return "not a supported whole disk"
    # VirtIO SCSI may report no TRAN. Transport and hotplug describe how a
    # device is attached, not whether it is safe to replace its contents.
    if d["ro"]:
        return "read-only"
    if not d["disk-seq"]:
        return "missing disk identity"
    if d["size"] < 60_000_000_000:
        return "smaller than 60 GB"
    parts = d.get("children", [])
    if any(p.get("type") != "part" or p.get("children") for p in parts):
        return "in use by another block device"
    if any(any(node["mountpoints"]) for node in [d, *parts]):
        return "mounted or active swap"
    return None


def check_idle(disk):
    for node in [disk, *disk.get("children", [])]:
        if any((SYS_BLOCK / node["maj:min"] / "holders").iterdir()):
            raise ValueError(f"{disk['path']} is in use by another block device")


def describe_disk(disk):
    fields = [
        f"{disk['size'] / GIB:.1f} GiB",
        disk["model"] or "Unknown model",
        disk["serial"] or "No serial",
    ]
    if disk["tran"]:
        fields.append(disk["tran"])
    if disk["rm"]:
        fields.append("removable")
    if disk["hotplug"]:
        fields.append("hotplug")
    return "  ".join("".join(c for c in field if c.isprintable()) for field in fields)


def contents(disk):
    count = len(disk.get("children", []))
    if count:
        return f"{count} partition{'s' if count != 1 else ''}"
    return disk.get("fstype") or disk.get("pttype") or "no partitions detected"


def select_disk():
    candidates = {}
    for d in devices():
        if d["type"] != "disk":
            continue
        problem = ineligible(d)
        print(f"  {d['path']}  {describe_disk(d)}  {problem or contents(d)}")
        if not problem:
            candidates[d["path"]] = d
    if not candidates:
        raise ValueError(
            "no eligible disk. Choose a writable, unmounted disk of at least 60 GB."
        )
    if ui.graphical:
        choice = ui.choose(
            "Select a disk to erase",
            "Only eligible disks are listed. Installation erases the entire disk.\n"
            "Check the size and serial. You will confirm before any writes.",
            [(path, describe_disk(d)) for path, d in candidates.items()],
            back="Cancel",
        )
    else:
        choice = input("Type the full device path (blank cancels): ").strip()
    if choice not in candidates:
        raise ValueError("no eligible disk selected")
    disk = candidates[choice]
    check_idle(disk)
    return disk


def verify_disk(disk, layout):
    inventory = devices()
    current = next((d for d in inventory if d["path"] == disk["path"]), None)
    if current != disk or ineligible(current):
        raise ValueError("disk changed since selection")
    check_idle(current)

    # A reinstall can replace its own GPT labels. The first boot resolves
    # these names globally, so duplicates on a different disk are unsafe.
    def labels(device):
        yield device.get("partlabel")
        for child in device.get("children", []):
            yield from labels(child)

    other_labels = {
        label
        for device in inventory
        if device["path"] != disk["path"]
        for label in labels(device)
    }
    for part in layout:
        label = part["label"]
        if label in other_labels or os.path.lexists(f"/dev/mapper/{label}"):
            raise ValueError(f"another device already uses the name {label}")
    if ROOT.is_mount() or (ROOT.exists() and any(ROOT.iterdir())):
        raise ValueError("/mnt must be empty and unmounted")


def read_username(reserved_users, default=""):
    while True:
        username = ui.ask("Administrator login", "Your username", default).strip()
        try:
            profile.check_username(username, reserved_users)
            return username
        except ValueError as exc:
            ui.notice("Choose another username", str(exc))
            default = ""


def read_public_key():
    line = ui.ask(
        "SSH access",
        "Your SSH public key\nPaste an ssh-ed25519 key or enter an absolute .pub path.",
    )
    return profile.public_key_input(line, live=True)


def read_passphrase():
    while True:
        first = ui.ask("LUKS2 disk encryption", "Disk passphrase", secret=True)
        if (
            len(first) < 12
            or len(first.encode()) > 256
            or not first.isascii()
            or not first.isprintable()
        ):
            ui.notice(
                "Choose a disk passphrase",
                "Use 12–256 printable ASCII characters. The early boot keyboard uses the US layout.",
            )
            continue
        if first == ui.ask(
            "LUKS2 disk encryption", "Confirm disk passphrase", secret=True
        ):
            return first.encode()
        ui.notice("Try again", "Disk passphrases did not match.")


@contextmanager
def mounted_target(disk, layout, password):
    opened = []
    try:
        mount_target(disk, layout, password, opened)
        yield
    finally:
        if ROOT.is_mount():
            run("umount", "-R", ROOT)
        for label in reversed(opened):
            run("cryptsetup", "close", label)


def mount_target(disk, layout, password, opened):
    run("udevadm", "settle", "--timeout=30")
    for part in sorted(layout, key=lambda item: len(item["mount"])):
        path = Path("/dev/disk/by-partlabel", part["label"]).resolve(strict=True)
        if output("lsblk", "-dnpo", "PKNAME", path) != disk["path"]:
            raise ValueError(f"{path} does not belong to the selected disk")
        if password and part["mount"] != "/boot":
            label = part["label"]
            subprocess.run(
                [
                    "cryptsetup",
                    "open",
                    "--type",
                    "luks2",
                    "--key-file",
                    "-",
                    path,
                    label,
                ],
                input=password,
                check=True,
            )
            opened.append(label)
            path = Path("/dev/mapper", label)
        location = ROOT / part["mount"].lstrip("/")
        location.mkdir(exist_ok=True, parents=True)
        opts = ["-o", "umask=0077"] if part["fs"] == "vfat" else []
        run("mount", "-t", part["fs"], *opts, path, location)


def install_system(target):
    log = Path("/run/t3os-install.log")
    print(f"Installing NixOS from USB. Full output goes to {log}.", flush=True)
    cmd = [
        "nixos-install",
        "--system",
        target,
        "--no-channel-copy",
        "--no-root-password",
        "--option",
        "substituters",
        "",
    ]
    with (
        log.open("w") as out,
        subprocess.Popen(
            cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        ) as proc,
    ):
        copied = 0
        for line in proc.stdout:
            out.write(line)
            if line.startswith("copying path "):
                copied += 1
                if copied % 50 == 0:
                    print(f"  Copied {copied} store paths", flush=True)
            elif "boot loader" in line:
                print(line.strip(), flush=True)
        if proc.wait():
            raise ValueError(f"nixos-install failed. See {log} on this live system.")


def join_tailnet(name):
    """Use a private daemon only for this target. Its state stays on the target disk."""
    print("Tailscale enabled. Approve the link on another device if prompted.")
    try:
        if not any(
            output("ip", family, "route", "show", "default") for family in ("-4", "-6")
        ):
            raise ValueError("no default route")
        state = ROOT / "var/lib/tailscale"
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir="/run") as work:
            sock = Path(work, "tailscaled.sock")
            daemon = subprocess.Popen(
                [
                    "tailscaled",
                    f"--statedir={state}",
                    f"--state={state / 'tailscaled.state'}",
                    f"--socket={sock}",
                    "--tun=userspace-networking",
                    "--no-logs-no-support",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(100):
                    if sock.exists() or daemon.poll() is not None:
                        break
                    time.sleep(0.1)
                if not sock.exists():
                    raise ValueError("the temporary Tailscale daemon did not start")
                run(
                    "tailscale",
                    f"--socket={sock}",
                    "up",
                    f"--hostname={name}",
                    "--operator=agent",
                    "--timeout=2m",
                    timeout=130,
                )
                print("Tailnet login complete. Check device approval in Tailscale.")
            finally:
                daemon.terminate()
                try:
                    daemon.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    daemon.kill()
                    daemon.wait()
    except (ValueError, OSError, subprocess.SubprocessError, KeyboardInterrupt):
        print(
            "Tailnet login pending. After boot use Host → Tailscale in t3os-manage "
            "or run 'sudo tailscale up --operator=agent' from your account."
        )


def create_admin(username, uid):
    # Use the target's shadow tools. Pass the name as a separate argument.
    enter = ["nixos-enter", "--root", ROOT, "--"]
    bin_dir = "/nix/var/nix/profiles/system/sw/bin"
    run(
        *enter,
        f"{bin_dir}/useradd",
        "--uid",
        str(uid),
        "-m",
        "-d",
        f"/home/{username}",
        "-g",
        "users",
        "-G",
        "wheel,render",
        "-s",
        "/run/current-system/sw/bin/bash",
        username,
    )
    print(
        f"Set a local password for {username} to use sudo. SSH uses keys only.",
        flush=True,
    )
    while subprocess.run(
        [*enter, f"{bin_dir}/passwd", username], check=False
    ).returncode:
        if input("Password setup failed. Retry? [Y/n] ").lower() in ("n", "no"):
            raise ValueError(f"password for {username} has not been configured")


def enrollment_record(host, username, tailscale, xe_ids, directory):
    """Write only public data in a root-owned directory for local self-enrollment."""
    hardware = json.loads(
        output(
            "nix",
            "eval",
            "--offline",
            "--json",
            "--file",
            host / "hardware-configuration.nix",
            "--apply",
            (SOURCE / "installer/public-hardware.nix").read_text(),
        )
    )
    data = {
        "version": 1,
        "host": host.name,
        "adminUser": username,
        "tailscale": tailscale,
        "xeDeviceIds": xe_ids,
        "hardware": hardware,
    }
    directory.mkdir()
    for filename in ("admin.pub", "age.pub", "facter.json"):
        shutil.copyfile(host / filename, directory / filename)
    (directory / "enrollment.json").write_text(
        json.dumps(data, sort_keys=True, indent=2) + "\n"
    )
    # The installer's umask must not hide the public record from the agent.
    directory.chmod(0o755)
    for path in directory.iterdir():
        path.chmod(0o644)


def personalize(name, username, key, repository, tailscale, tokens, report, xe_ids):
    source = SOURCE
    etc = ROOT / "etc"
    (etc / "hostname").write_text(name + "\n")
    keys = etc / "t3os/first-boot"
    keys.mkdir(parents=True, exist_ok=True)
    (etc / "t3os/admin-user").write_text(username + "\n")
    for user in (username, "agent"):
        (keys / user).write_text(key)
    (keys / "graphics.conf").write_text(hardware.modprobe_options(xe_ids))
    (keys / "modules.conf").write_text("xe\n" if xe_ids else "")
    ssh = etc / "ssh"
    ssh.mkdir(exist_ok=True)
    ssh_key = ssh / "ssh_host_ed25519_key"
    if not ssh_key.exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", ssh_key)

    config = etc / "nixos"
    shutil.copytree(source / "templates/fleet", config, dirs_exist_ok=True)
    shutil.copytree(source, config / "t3os-nixed")
    host = config / "hosts" / name
    host.mkdir()
    (host / "facter.json").write_text(
        json.dumps(report, sort_keys=True, indent=2) + "\n"
    )
    record = (source / "installer/record.nix.in").read_text()
    record = record.replace("# @graphics-profile@", hardware.nix_profile(xe_ids))
    record = record.replace("@tailscale@", json.dumps(tailscale))
    record = record.replace("@username@", json.dumps(username))
    (host / "default.nix").write_text(
        record.replace("@repository@", json.dumps(repository))
    )
    if repository:
        (etc / "t3os/enroll-repository").write_text(repository + "\n")
    shutil.copyfile(source / "installer/machine.nix", host / "machine.nix")
    (host / "admin.pub").write_text(key)
    with (host / "hardware-configuration.nix").open("w") as out:
        run(
            "nixos-generate-config",
            "--root",
            ROOT,
            "--show-hardware-config",
            stdout=out,
        )

    secret = ROOT / "var/lib/sops-nix/key.txt"
    secret.parent.mkdir(mode=0o700)
    run("age-keygen", "-o", secret, stderr=subprocess.PIPE)
    (host / "age.pub").write_text(output("age-keygen", "-y", secret) + "\n")
    if repository:
        enrollment_record(host, username, tailscale, xe_ids, etc / "t3os/enrollment")
    if tokens:
        github_access.seal(ROOT, tokens)
    run("nix", "flake", "lock", "--offline", str(config), "--quiet")
    return (
        "Compare the SSH host fingerprint before enrolling this machine:\n"
        + output("ssh-keygen", "-lf", ssh_key.with_suffix(".pub")).split()[1]
        + "\nCheck this public recipient fingerprint on the enrollment PR:\n"
        + output("sha256sum", host / "age.pub").split()[0]
    )


def identity(defaults, reserved):
    while True:
        name = ui.ask(
            "Machine identity", "Fleet hostname", defaults.get("hostname", "")
        ).strip()
        if profile.HOST.fullmatch(name):
            break
        ui.notice(
            "Invalid hostname", "Use a lowercase DNS label starting with a letter."
        )
    username = read_username(reserved, defaults.get("username", ""))
    keys = defaults.get("sshKeys", [])
    if keys:
        fingerprints = "\n".join(profile.public_key(k)[1] for k in keys)
        if len(keys) > 8:
            ui.notice("Review SSH fingerprints", fingerprints)
            fingerprints = f"{len(keys)} keys on the preceding screen(s)."
        if not ui.confirm(
            "Review SSH access",
            f"Authorize these keys for {username} and agent?\n{fingerprints}",
            default=True,
        ):
            keys = []
    while not keys:
        try:
            key, fingerprint = read_public_key()
            if not ui.graphical or ui.confirm(
                "Review SSH access",
                f"Authorize this key for {username} and agent?\n{fingerprint}",
                default=True,
            ):
                keys = [key]
                print(f"SSH key {fingerprint}")
        except (OSError, ValueError) as exc:
            ui.notice("Invalid SSH public key", str(exc))
    return name, username, "\n".join(keys) + "\n"


def fleet_settings(defaults):
    repository = profile.ask_repository(
        ui, defaults.get("repository", ""), optional=True
    )
    tokens = defaults.get("github")
    if tokens:
        if defaults["repository"] != repository:
            ui.notice(
                "GitHub access skipped",
                "The repository changed. GitHub credentials will not be installed.",
            )
            tokens = None
        else:
            shared = tokens["agent"] == tokens["enrollment"]
            mode = (
                "the same token for enrollment and agents"
                if shared
                else "separate enrollment and agent tokens"
            )
            if not ui.confirm(
                "GitHub access",
                f"Install {mode} for {repository}?\n\n{github_access.WARNING}",
            ):
                tokens = None
    tailscale = ui.confirm(
        "Network access",
        "Set up Tailscale and join your tailnet?\n\n"
        "The agent can manage this device's Tailscale connection, including "
        "disconnecting it. Your administrator uses sudo with a password.",
        default=defaults.get("tailscale", False),
    )
    return repository, tokens, tailscale


def confirm_plan(
    disk,
    layout,
    repart,
    name,
    username,
    repository,
    tokens,
    tailscale,
    encrypted,
    cards=(),
    xe_ids=(),
    network=None,
):
    path = disk["path"]
    preview = run(
        *repart,
        "--dry-run=yes",
        "--json=short",
        path,
        stdout=subprocess.PIPE,
        env={**os.environ, "SYSTEMD_LOG_LEVEL": "err"},
    )
    sizes = {p["label"]: p["raw_size"] for p in json.loads(preview.stdout)}
    plan = ["Planned partitions"]
    for p in layout:
        protection = "  LUKS2" if encrypted and p["mount"] != "/boot" else ""
        plan.append(
            f"  {p['mount']:15} {p['fs']:5} {sizes[p['label']] / GIB:6.1f} GiB{protection}"
        )
    plan += [
        f"\nInstall {name} on {path}  {describe_disk(disk)}",
        f"Current contents: {contents(disk)}. All data will be lost.",
        "LUKS2 except /boot. Unlock at each boot."
        if encrypted
        else "Disk encryption is OFF.",
        f"SSH as {username} (sudo with password) and agent.",
        f"Fleet: {repository or 'unset'}  |  Tailscale: {'agent operator' if tailscale else 'off'}",
        "GitHub access for enrollment and agents: " + ("yes" if tokens else "no"),
    ]
    if cards:
        plan.append(
            "Graphics: "
            + ", ".join(
                f"{card['vendor']}:{card['device']} {card['driver']}" for card in cards
            )
        )
    if xe_ids:
        plan.append("Intel Xe override: " + ", ".join(xe_ids))
    if network:
        plan.append(f"Wi-Fi after reboot: {network.name}")
    ui.notice("Review the installation", "\n".join(plan))
    phrase = f"ERASE {path}"
    prompt = (
        f"{path}  {describe_disk(disk)}\n"
        f"Current contents: {contents(disk)}\n\n"
        f"Installing {name} will erase this entire disk. All data will be lost.\n"
        f"Type '{phrase}' to proceed"
    )
    if ui.ask("Confirm disk erasure", prompt) != phrase:
        raise ValueError("confirmation did not match, disk untouched")


def partition(disk, layout, repart, password):
    # The passphrase never appears in arguments or regular storage. /run on
    # the live image is tmpfs, and NamedTemporaryFile creates a 0600 file.
    with tempfile.NamedTemporaryFile(dir="/run") as secret:
        if password:
            secret.write(password)
            secret.flush()
            repart = [*repart, f"--key-file={secret.name}"]
        verify_disk(disk, layout)
        print("Creating GPT partitions and filesystems…", flush=True)
        run(
            *repart,
            "--dry-run=no",
            disk["path"],
            stdout=subprocess.DEVNULL,
            env={**os.environ, "SYSTEMD_LOG_LEVEL": "warning"},
        )


def install(manifest):
    if (
        os.geteuid()
        or not sys.stdin.isatty()
        or not Path("/iso/nix-store.squashfs").is_file()
    ):
        raise ValueError("run sudo t3os-install from the live USB console")
    if not Path("/sys/firmware/efi").is_dir():
        raise ValueError("restart the USB in UEFI mode")
    print(
        "T3OS Nixed | Installation erases the selected disk. Ctrl-C cancels before confirmation."
    )
    disk = select_disk()
    defaults = profile.load(ui)
    name, username, key = identity(defaults, manifest["reservedUsers"])
    repository, tokens, tailscale = fleet_settings(defaults)
    encrypted = ui.confirm(
        "Disk encryption",
        "Encrypt the system, home and T3 data with LUKS2?\n"
        "The EFI partition stays unencrypted. You must unlock at the console "
        "on every boot before SSH works. A lost passphrase cannot be recovered.",
        default=defaults.get("encrypt", False),
    )
    network = wifi.setup(ui, encrypted=encrypted, preset=defaults.get("wifi"))
    cards = hardware.adapters()
    report = hardware.facter_report(cards)
    xe_ids = hardware.choose_xe(ui, cards, report)
    layout = manifest["layout"]
    mode = "encrypted" if encrypted else "plain"
    target = manifest["systems"][mode + ("-tailnet" if tailscale else "")]
    repart = [
        "systemd-repart",
        "--no-pager",
        "--empty=force",
        "--seed=random",
        "--definitions=" + manifest["definitions"][mode],
    ]
    password = read_passphrase() if encrypted else None
    confirm_plan(
        disk,
        layout,
        repart,
        name,
        username,
        repository,
        tokens,
        tailscale,
        encrypted,
        cards,
        xe_ids,
        network,
    )
    partition(disk, layout, repart, password)
    with mounted_target(disk, layout, password):
        del password
        install_system(target)
        fingerprints = personalize(
            name, username, key, repository, tailscale, tokens, report, xe_ids
        )
        create_admin(username, manifest["adminUid"])
        if network:
            try:
                network.install(ROOT)
            except OSError:
                ui.notice(
                    "Wi-Fi settings not saved",
                    "Use t3os-manage → Host → Network to reconnect after reboot.",
                )
        if tailscale:
            join_tailnet(name)
    message = f"{fingerprints}\n\nInstalled {name}. Remove the USB and reboot.\nConnect with ssh {username}@{name}.local\nRun t3os-manage for host settings."
    if repository:
        message += f"\nAs agent or {username}, preview enrollment in {repository} with t3os-fleet enroll.\nRun t3os-fleet enroll --publish to open a PR."
    ui.notice("Installation complete", message)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="t3os-install", description=__doc__)
    parser.add_argument("manifest", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--console",
        action="store_true",
        help="use line prompts instead of full-screen menus",
    )
    args = parser.parse_args()
    ui = UI(
        "T3OS Nixed  /  Install  /  Esc to cancel before confirmation",
        console=args.console,
    )
    try:
        install(json.loads(args.manifest.read_text()))
    except (Cancelled, EOFError, KeyboardInterrupt):
        sys.exit("Installation stopped.")
    except (ValueError, subprocess.CalledProcessError, OSError) as exc:
        sys.exit(f"Installation stopped. {exc}")
