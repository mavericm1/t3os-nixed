"""Interactive, offline NixOS installation from the T3OS live image."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/mnt")
GIB = 1024**3


def run(*args, **kwargs):
    return subprocess.run(args, text=True, check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE).stdout.strip()


def devices():
    run("udevadm", "settle", "--timeout=15")
    columns = (
        "PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,HOTPLUG,MOUNTPOINTS,DISK-SEQ,MAJ:MIN"
    )
    return json.loads(output("lsblk", "--json", "--bytes", "--tree", "-o", columns))[
        "blockdevices"
    ]


def ineligible(d):
    if d["type"] != "disk" or not re.fullmatch(
        r"/dev/(sd[a-z]+|vd[a-z]+|nvme\d+n\d+)", d["path"]
    ):
        return "not a supported whole disk"
    if (
        d["ro"]
        or d["rm"]
        or d["hotplug"]
        or d["tran"] not in ("sata", "ata", "sas", "nvme", "virtio")
    ):
        return "removable, hotplug, read-only or unsupported transport"
    if d.get("children") or any(d["mountpoints"]):
        return "partitioned, mounted or in use"
    if not d["disk-seq"] or d["size"] < 60_000_000_000:
        return "missing disk identity or smaller than 60 GB"
    return None


def check_blank(disk):
    path = disk["path"]
    sysfs = Path("/sys/dev/block", disk["maj:min"]).resolve(strict=True)
    if any(p.startswith("usb") for p in sysfs.parts) or any(
        (sysfs / "holders").iterdir()
    ):
        raise ValueError("USB or in-use device refused")
    if output("wipefs", "--no-act", "--noheadings", "--output", "TYPE", path):
        raise ValueError("disk contains a partition table or storage signature")
    # blkid -p returns 2 for no signature. Fail closed on ambiguous or failed probes.
    if subprocess.run(["blkid", "-p", path], check=False).returncode != 2:
        raise ValueError("the disk did not pass the blank-device probe")


def select_disk():
    candidates = {}
    for d in devices():
        if d["type"] != "disk":
            continue
        problem = ineligible(d)
        print(
            f"  {d['path']}  {d['size'] / GIB:.1f} GiB  {d['model']!r}  {d['serial']!r}"
            f"  {problem or 'candidate'}"
        )
        if not problem:
            candidates[d["path"]] = d
    if not candidates:
        raise ValueError("no eligible internal disk")
    choice = input("Type the full device path (blank cancels): ").strip()
    if choice not in candidates:
        raise ValueError("no eligible disk selected")
    disk = candidates[choice]
    check_blank(disk)
    return disk


def verify_disk(disk, layout):
    current = next((d for d in devices() if d["path"] == disk["path"]), None)
    if current != disk or ineligible(current):
        raise ValueError("disk changed since selection")
    check_blank(current)
    for part in layout:
        label = part["label"]
        if os.path.lexists(f"/dev/disk/by-partlabel/{label}"):
            raise ValueError(f"another disk already has a {label} partition")
    if ROOT.is_mount() or (ROOT.exists() and any(ROOT.iterdir())):
        raise ValueError("/mnt must be empty and unmounted")


def read_public_key():
    line = input(
        "Operator SSH public key (ssh-ed25519 ... or absolute .pub path): "
    ).strip()
    if line.startswith("/") and line.endswith(".pub"):
        line = Path(line).read_text().strip()
    if "\n" in line or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+=*(?: .*)?", line):
        raise ValueError("expected one OpenSSH Ed25519 public key")
    key = " ".join(line.split()[:2]) + "\n"
    run("ssh-keygen", "-lf", "-", input=key)
    return key


def mount_target(disk, layout):
    run("udevadm", "settle", "--timeout=30")
    for part in sorted(layout, key=lambda item: len(item["mount"])):
        path = Path("/dev/disk/by-partlabel", part["label"]).resolve(strict=True)
        if output("lsblk", "-dnpo", "PKNAME", path) != disk["path"]:
            raise ValueError(f"{path} does not belong to the selected disk")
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
        print("Tailnet login pending. After boot, run 'sudo tailscale up' as operator.")


def personalize(source, name, key, repository, tailscale):
    etc = ROOT / "etc"
    (etc / "hostname").write_text(name + "\n")
    keys = etc / "t3os/first-boot"
    keys.mkdir(parents=True, exist_ok=True)
    for user in ("operator", "agent"):
        (keys / user).write_text(key)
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
    record = (source / "installer/record.nix.in").read_text()
    record = record.replace("@tailscale@", json.dumps(tailscale))
    (host / "default.nix").write_text(
        record.replace("@repository@", json.dumps(repository))
    )
    if repository:
        (etc / "t3os/enroll-repository").write_text(repository + "\n")
    shutil.copyfile(source / "installer/machine.nix", host / "machine.nix")
    (host / "operator.pub").write_text(key)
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
    run("nix", "flake", "lock", "--offline", str(config), "--quiet")
    print("Set a local password for the human operator. SSH uses keys only.")
    while subprocess.run(
        ["nixos-enter", "--root", ROOT, "-c", "passwd operator"], check=False
    ).returncode:
        if input("Password setup failed. Retry? [Y/n] ").lower() in ("n", "no"):
            raise ValueError("operator password has not been configured")
    if tailscale:
        join_tailnet(name)
    print("Compare the SSH host fingerprint before enrolling this machine:")
    run("ssh-keygen", "-lf", ssh_key.with_suffix(".pub"))
    print("Check this public recipient fingerprint on the enrollment PR:")
    run("sha256sum", host / "age.pub")


def install(target, tailnet_target, source, definitions, layout):
    if (
        os.geteuid()
        or not sys.stdin.isatty()
        or not Path("/iso/nix-store.squashfs").is_file()
    ):
        raise ValueError("run sudo t3os-install from the live USB console")
    if not Path("/sys/firmware/efi").is_dir():
        raise ValueError("restart the USB in UEFI mode")
    print("T3OS Nixed | Blank-disk installation | Ctrl-C cancels before confirmation")
    disk = select_disk()
    name = input("Fleet hostname: ").strip()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]", name):
        raise ValueError("use a lowercase DNS label starting with a letter")
    key = read_public_key()
    repository = input("Fleet GitHub repo (OWNER/REPO, optional): ").strip() or None
    if repository and not re.fullmatch(
        r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository
    ):
        raise ValueError("expected a GitHub OWNER/REPO without a URL or credentials")
    choice = input("Set up Tailscale and join your tailnet? [y/N] ").strip().lower()
    if choice not in ("y", "yes", "n", "no", ""):
        raise ValueError("expected yes or no")
    tailscale = choice in ("y", "yes")
    path = disk["path"]
    repart = [
        "systemd-repart",
        "--no-pager",
        "--empty=require",
        "--seed=random",
        f"--definitions={definitions}",
    ]
    preview = run(
        *repart,
        "--dry-run=yes",
        "--json=short",
        path,
        stdout=subprocess.PIPE,
        env={**os.environ, "SYSTEMD_LOG_LEVEL": "err"},
    )
    sizes = {p["label"]: p["raw_size"] for p in json.loads(preview.stdout)}
    print("\nPlanned partitions")
    for p in layout:
        print(f"  {p['mount']:15} {p['fs']:5} {sizes[p['label']] / GIB:6.1f} GiB")
    print(
        f"\nInstall {name} on {path}, {disk['model'] or 'unknown model'!r}, serial {disk['serial']!r}."
    )
    print(
        "The entire disk will be repartitioned without encryption. All data will be lost."
    )
    print("The operator's public key will allow SSH as operator and agent.")
    print(
        f"Fleet: {repository or 'unset'}  |  Tailscale: {'enabled' if tailscale else 'off'}"
    )
    phrase = f"INSTALL {name} {path}"
    if input(f"Type '{phrase}' to proceed: ") != phrase:
        raise ValueError("confirmation did not match, disk untouched")
    verify_disk(disk, layout)
    print("Creating GPT partitions and filesystems…", flush=True)
    run(
        *repart,
        "--dry-run=no",
        path,
        stdout=subprocess.DEVNULL,
        env={**os.environ, "SYSTEMD_LOG_LEVEL": "warning"},
    )
    try:
        mount_target(disk, layout)
        install_system(tailnet_target if tailscale else target)
        personalize(source, name, key, repository, tailscale)
    finally:
        if ROOT.is_mount():
            run("umount", "-R", ROOT)
    print(
        f"Installed {name}. Remove the USB and reboot. Connect with ssh operator@{name}.local"
    )
    if repository:
        print(
            f"After GitHub login, preview enrollment in {repository} with t3os-fleet enroll."
        )
        print("Run t3os-fleet enroll --publish to open a PR.")


if __name__ == "__main__":
    try:
        install(*map(Path, sys.argv[1:5]), json.loads(Path(sys.argv[5]).read_text()))
    except (
        ValueError,
        subprocess.CalledProcessError,
        OSError,
        EOFError,
        KeyboardInterrupt,
    ) as exc:
        sys.exit(f"Installation stopped. {exc}")
