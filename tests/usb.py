"""Boot live media, install to a disposable virtual disk and check the offline host."""

import argparse
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pexpect


def run(*cmd, **kwargs):
    return subprocess.run(cmd, text=True, check=True, **kwargs)


@contextmanager
def boot(firmware, *devices, scsi=False):
    target = (
        [
            "-device",
            "virtio-scsi-pci,id=controller0",
            "-device",
            "scsi-hd,bus=controller0.0,drive=target,serial=drive-scsi0,bootindex=2",
            "-device",
            "virtio-gpu-pci",
            "-device",
            "virtio-serial-pci",
            "-chardev",
            "socket,path=qga.sock,server=on,wait=off,id=qga",
            "-device",
            "virtserialport,chardev=qga,name=org.qemu.guest_agent.0",
        ]
        if scsi
        else ["-device", "virtio-blk-pci,drive=target,serial=TEST64G,bootindex=2"]
    )
    args = [
        "-machine",
        "q35,accel=kvm",
        "-cpu",
        "host",
        "-m",
        "8192",
        "-smp",
        "4",
        "-drive",
        f"if=pflash,format=raw,readonly=on,file={firmware}/OVMF_CODE.fd",
        "-drive",
        "if=pflash,format=raw,file=vars",
        "-drive",
        "if=none,id=target,file=target.qcow2,format=qcow2,discard=unmap",
        *target,
        "-display",
        "none",
        "-serial",
        "mon:stdio",
        "-no-reboot",
        *devices,
    ]
    child = pexpect.spawn(
        "qemu-system-x86_64",
        args,
        encoding="utf-8",
        codec_errors="replace",
        timeout=180,
    )
    try:
        yield child
    finally:
        child.close(force=True)


def private_image(iso, username, tailscale, unlock, wifi):
    child = pexpect.spawn(
        "t3os-custom-iso",
        [
            "--iso",
            str(iso),
            "--username",
            username,
            "--hostname",
            "atlas",
            "--repo",
            "https://github.com/example/fleet.git",
            "--ssh-key",
            Path("testkey.pub").read_text().strip(),
            "--github",
            *(["--wifi", "Test:T3 Wi-Fi"] if wifi else []),
            "--encrypt",
            "--tailscale" if tailscale else "--no-tailscale",
        ],
        encoding="utf-8",
        timeout=180,
    )
    try:
        child.expect_exact("GitHub token for enrollment and agents:")
        child.sendline(secrets.token_hex(22))  # Synthetic, never sent to GitHub.
        if wifi:
            child.expect_exact("Wi-Fi password:")
            child.sendline(wifi)
            child.expect_exact("Confirm Wi-Fi password:")
            assert wifi not in child.before
            child.sendline(wifi)
        child.expect_exact("Enter passphrase")
        if wifi:
            assert wifi not in child.before
        child.sendline(unlock)
        child.expect_exact("Confirm passphrase")
        child.sendline(unlock)
        child.expect_exact("Private ISO ready")
        child.expect(pexpect.EOF)
    finally:
        child.close(force=True)
    if child.exitstatus != 0:
        raise RuntimeError("Could not personalize the USB image")
    return Path("t3os-nixed-private.iso").resolve(strict=True)


def write_stick(iso, previous, firmware, username, tailscale, unlock, wifi):
    """Run the packaged writer inside a guest with only a disposable USB disk."""
    Path("bases").mkdir()
    shutil.copyfile(previous, "bases/previous.iso")
    shutil.copyfile(iso, "bases/new.iso")
    with Path("stick.img").open("xb") as stick:
        stick.truncate(8 * 1024**3)
    with boot(
        firmware,
        "-nic",
        "none",
        "-drive",
        f"if=none,id=live,media=cdrom,format=raw,readonly=on,file={iso}",
        "-device",
        "ide-cd,bus=ide.1,drive=live,bootindex=1",
        "-virtfs",
        "local,path=bases,mount_tag=bases,security_model=none,readonly=on",
        "-device",
        "qemu-xhci",
        "-drive",
        "if=none,id=stick,file=stick.img,format=raw",
        "-device",
        "usb-storage,drive=stick,removable=on,serial=T3OS-TEST",
    ) as console:
        console.expect_exact("t3os-live login: nixos")
        console.expect_exact("]$")
        console.sendline(
            "stty cols 160; writer=(/nix/store/*-t3os-manage/bin/t3os-manage); "
            'test "$(lsblk -dno SERIAL /dev/sda)" = T3OS-TEST && '
            "mkdir bases && sudo mount -t 9p -o ro,trans=virtio,version=9p2000.L bases bases && "
            "printf 'label: gpt\\nsize=64M\\n' | sudo sfdisk --quiet /dev/sda && "
            "sudo udevadm settle && sudo mkfs.ext4 -q /dev/sda1 && "
            'sudo mount -t ext4 /dev/sda1 /mnt && "$writer" --usb --console'
        )
        if console.expect_exact(["mounted or active swap", "]$"]):
            raise RuntimeError(f"USB writer setup failed: {console.before[-500:]}")
        console.expect_exact("]$")
        console.sendline(
            "sudo umount /mnt && before=$(sudo head -c 68M /dev/sda | sha256sum) && "
            '"$writer" --usb --console'
        )

        def answer(prompt, reply):
            if console.expect_exact([prompt, "USB setup stopped.", "Traceback", "]$"]):
                raise RuntimeError(f"USB wizard stopped before {prompt}")
            console.sendline(reply)

        def select(filename):
            answer("1. /dev/sda", "1")
            answer("3. Use a local", "3")
            answer("Path to the complete ISO", f"bases/{filename}.iso")

        def write():
            answer("Type 'ERASE /dev/sda'", "ERASE /dev/sda")
            if console.expect_exact(
                [
                    "Verified the bootable installer and profile",
                    "USB setup stopped.",
                    "Traceback",
                    "]$",
                ],
                timeout=600,
            ):
                raise RuntimeError(f"USB write failed: {console.before[-900:]}")
            console.expect_exact("]$")

        select("previous")
        answer("Personalize this USB", "n")
        answer("Type 'ERASE /dev/sda'", "cancel")
        console.expect_exact("USB stick untouched")
        console.expect_exact("]$")
        console.sendline(
            'test "$before" = "$(sudo head -c 68M /dev/sda | sha256sum)" && '
            '"$writer" --usb --console'
        )
        select("previous")
        answer("Personalize this USB", "y")
        answer("Your login username", username)
        answer("Fleet hostname", "atlas")
        answer("Fleet GitHub repository URL", "example/fleet")
        answer("Paste an ssh-ed25519", Path("testkey.pub").read_text().strip())
        answer("Add another public key?", "n")
        answer("Suggest LUKS2", "y")
        answer("Suggest joining the tailnet", "y" if tailscale else "n")
        answer("Add GitHub access", "y")
        answer("Use one token", "2")
        answer("GitHub token for enrollment and agents:", secrets.token_hex(22))
        answer("Include a Wi-Fi network", "y" if wifi else "n")
        if wifi:
            answer("Wi-Fi network name", "Test:T3 Wi-Fi")
            answer("WPA2 or WPA3 password", "1")
            answer("Wi-Fi password:", wifi)
            answer("Confirm Wi-Fi password:", wifi)
            answer("Is this a hidden network?", "n")
        answer("Use these settings?", "y")
        answer("Enter passphrase", unlock)
        answer("Confirm passphrase", unlock)
        write()
        print(
            "Mounted stick refused, cancellation preserved data and encrypted write passed",
            flush=True,
        )
        console.sendline(
            "sudo mount -t iso9660 -o ro /dev/sda /mnt && "
            "grep -aq '^age-encryption.org/v1' /mnt/t3os-profile && "
            "saved=$(sha256sum /mnt/t3os-profile) && sudo umount /mnt && "
            '"$writer" --update-usb --console'
        )
        select("new")
        write()
        console.sendline(
            "sudo mount -t iso9660 -o ro /dev/sda /mnt && "
            'test "$saved" = "$(sha256sum /mnt/t3os-profile)" && '
            "cmp /mnt/nix-store.squashfs /iso/nix-store.squashfs && "
            "sudo umount /mnt && test ! -e t3os-nixed-private.iso && "
            'echo update-"passed" && sudo poweroff'
        )
        if console.expect_exact(["update-passed", "]$"], timeout=300):
            raise RuntimeError(
                "USB update did not keep the profile and replace the base"
            )
        console.expect(pexpect.EOF, timeout=120)
    print("New installer verified with byte-identical encrypted profile", flush=True)
    return Path("stick.img").resolve(strict=True)


def access_point(secret, *, dhcp):
    # Two simulated radios, with no access to the host's network or hardware.
    # The simulated router and client run in the same isolated VM. Permit
    # DHCP requests to NetworkManager's hotspot for a fresh client profile.
    allow_dhcp = "nixos-firewall-tool open udp 67 && " if dhcp else ""
    return allow_dhcp + (
        "modprobe mac80211_hwsim radios=2 && udevadm settle && "
        "timeout 15 bash -c 'until nmcli -g GENERAL.STATE dev show wlan0 | "
        'grep -q "^30 "; do sleep 0.2; done\' && '
        "nmcli --wait 15 device wifi hotspot ifname wlan0 con-name laboratory "
        f"ssid 'Test:T3 Wi-Fi' password {shlex.quote(secret)}"
    )


def prepare_wifi(console, secret, *, preset):
    # Use a static address so the synthetic access point needs no DHCP traffic.
    # Leave the client password unset for the real NetworkManager picker.
    client = (
        " && sudo nmcli con add type wifi ifname wlan1 con-name 'Lab client' "
        "ssid 'Test:T3 Wi-Fi' wifi-sec.key-mgmt wpa-psk ipv4.method manual "
        "ipv4.addresses 10.42.0.8/24 ipv6.method disabled connection.autoconnect no "
    )
    console.expect_exact("]$")
    console.sendline(
        "stty rows 24 cols 80; export TERM=xterm-256color; sudo bash -c "
        + shlex.quote(access_point(secret, dhcp=preset))
        + ("" if preset else client)
        + " && sudo nmcli -e no -g SSID dev wifi list ifname wlan1 --rescan yes "
        "| grep -qF 'Test:T3 Wi-Fi' && echo wifi-\"ready\""
    )
    if console.expect_exact(["wifi-ready", "]$"], timeout=45):
        raise RuntimeError("The virtual access point did not start")


def select_wifi(console, secret):
    if console.expect_exact(["Set up Wi-Fi", "Planned partitions", "Disk passphrase"]):
        raise RuntimeError("Installer skipped the Wi-Fi picker")
    console.send("y\r")
    console.expect_exact("Lab client")
    console.send("\x1b[B\r")
    console.expect_exact("Show password")
    console.send(secret + "\r")
    console.expect_exact("* Lab client", timeout=45)
    assert secret not in console.before
    console.send("\x1b")
    console.expect_exact('Keep Wi-Fi "Test:T3 Wi-Fi" after reboot?')
    console.send("y\r")
    print("Connected through the Wi-Fi picker and opted in to saving", flush=True)


def guided_setup(console, unlock, passphrase, target, *, cancel=False, wifi=None):
    """Exercise the full-screen installer at a conventional serial terminal size."""
    console.expect_exact("]$")
    console.sendline("stty rows 24 cols 80; TERM=xterm-256color sudo t3os-install")
    for prompt, answer in [
        ("Only eligible disks", "\r"),
        ("Unlock the install profile", "\r"),
        ("Enter passphrase", unlock + "\r"),
        ("Fleet hostname", "\r"),
        ("Your username", "\r"),
        ("Authorize these keys", "\r"),
        ("Fleet GitHub repo", "\r"),
        ("Install the same token", "y"),
        ("Set up Tailscale", "\r"),
        ("Encrypt the system", "\r"),
        ("Disk passphrase", passphrase + "\r"),
        ("Confirm disk passphrase", passphrase + "\r"),
        ("LUKS2 except /boot", "\r"),
        (f"ERASE {target}", "cancel\r" if cancel else f"ERASE {target}\r"),
    ]:
        if console.expect_exact(
            [prompt, "Installation stopped.", "Traceback"], timeout=90
        ):
            raise RuntimeError(f"Full-screen installer stopped before {prompt}")
        console.send(answer)
        if prompt == "Encrypt the system" and wifi:
            console.expect_exact('Connect to Wi-Fi "Test:T3 Wi-Fi"')
            console.send("y")
            if console.expect_exact(
                [
                    'Keep Wi-Fi "Test:T3 Wi-Fi" after reboot?',
                    "Wi-Fi connection failed",
                    "Wi-Fi settings not saved",
                ],
                timeout=60,
            ):
                raise RuntimeError("The encrypted Wi-Fi preset could not connect")
            assert wifi not in console.before
            console.send("y")
            print(
                "Connected using the encrypted Wi-Fi preset without retyping the password",
                flush=True,
            )
    print("Encrypted install profile and full-screen review passed", flush=True)


def prepare_used_disk(console):
    """Make an old GPT and filesystem in the offline SCSI guest only."""
    console.expect_exact("]$")
    console.sendline(
        'test "$(lsblk -dno SERIAL /dev/sda)" = drive-scsi0 && '
        "printf 'label: gpt\\nsize=128M, name=t3os-root\\n' | sudo sfdisk --quiet /dev/sda && "
        "sudo udevadm settle && sudo mkfs.ext4 -q -L PREVIOUS /dev/sda1 && "
        "sudo mount -t ext4 /dev/sda1 /mnt && sudo t3os-install --console"
    )
    if console.expect_exact(["mounted or active swap", "]$"]):
        raise RuntimeError(
            f"Could not test the mounted SCSI disk: {console.before[-900:]}"
        )
    console.expect_exact("no eligible disk.")
    console.expect_exact("]$")
    console.sendline(
        "sudo umount /mnt && "
        "fingerprint() { { sudo head -c 140M /dev/sda; "
        "sudo dd if=/dev/sda bs=1M skip=65535 count=1 status=none; } | sha256sum; } && "
        "before=$(fingerprint)"
    )


def install(
    iso, firmware, username, password, tailscale, unlock, passphrase, scsi, wifi
):
    public = Path("testkey.pub").read_text().strip()
    target = "/dev/sda" if scsi else "/dev/vda"
    live = (
        [
            "-drive",
            f"if=none,id=live,media=cdrom,format=raw,readonly=on,file={iso}",
            "-device",
            "ide-cd,bus=ide.1,drive=live,bootindex=1",
        ]
        if scsi
        else [
            # OVMF intermittently loses reads from QEMU's xHCI controller
            # before it starts the EFI loader. Keep a real USB mass-storage
            # boot and use the more reliable emulated EHCI controller.
            "-device",
            "usb-ehci",
            "-drive",
            f"if=none,id=live,format=raw,readonly=on,file={iso}",
            "-device",
            "usb-storage,drive=live,bootindex=1",
        ]
    )
    with boot(
        firmware,
        "-nic",
        "none",
        *live,
        scsi=scsi,
    ) as console:

        def shell():
            console.expect_exact("]$")
            console.sendline("sudo t3os-install --console")

        def setup(*, cancel=False, network=None):
            if unlock:
                return guided_setup(
                    console, unlock, passphrase, target, cancel=cancel, wifi=network
                )
            shell()
            console.expect_exact("Type the full device path")
            console.sendline(target)
            console.expect_exact("Fleet hostname:")
            console.sendline("atlas")
            for reserved in ("root", "agent"):
                console.expect_exact("Your username:")
                console.sendline(reserved)
                console.expect_exact("That username is reserved")
            console.expect_exact("Your username:")
            console.sendline(username)
            console.expect_exact("Your SSH public key")
            console.sendline(public)
            console.expect_exact("Fleet GitHub repo")
            console.sendline("https://github.com/example/fleet/")
            console.expect_exact("Set up Tailscale")
            console.sendline("y" if tailscale else "n")
            console.expect_exact("Encrypt the system")
            console.sendline("n")
            if network:
                select_wifi(console, network)
            console.expect_exact("Planned partitions")
            console.expect_exact(f"SSH as {username} (sudo with password) and agent")
            console.expect_exact(f"Type 'ERASE {target}' to proceed:")
            console.sendline("cancel" if cancel else f"ERASE {target}")

        if console.expect_exact(
            ["t3os-live login: nixos", "BdsDxe: No bootable option or device was found"]
        ):
            raise RuntimeError(
                f"UEFI found no bootable installer media: {console.before[-800:]}"
            )
        if scsi:
            prepare_used_disk(console)
            guest_agent_ping()
        shell()
        if scsi:
            console.expect_exact("drive-scsi0")
            console.expect_exact("1 partition")
        console.expect_exact("Type the full device path")
        console.sendline("/dev/sr0" if scsi else "/dev/sda")
        console.expect_exact("no eligible disk selected")
        setup(cancel=True)
        console.expect_exact("confirmation did not match, disk untouched")
        console.expect_exact("]$")
        probe = (
            'test "$before" = "$(fingerprint)"'
            if scsi
            else 'test -z "$(sudo wipefs -n /dev/vda)"'
        )
        console.sendline(probe + ' && echo disk-"unchanged"')
        console.expect_exact("disk-unchanged")
        print("Live media refused and cancellation preserved the disk", flush=True)
        if wifi:
            prepare_wifi(console, wifi, preset=bool(unlock))
        setup(network=wifi)
        console.expect_exact("Installing NixOS from USB", timeout=300)
        result = console.expect(
            ["New password:", "Installation stopped.", "Traceback"], timeout=900
        )
        if result:
            console.expect_exact("]$")
            raise RuntimeError(f"Installer failed: {console.before[-1200:]}")
        console.sendline(password)
        console.expect_exact("Retype new password:")
        console.sendline(password)
        if tailscale:
            console.expect_exact("Tailnet login pending")
        console.expect_exact("Compare the SSH host fingerprint")
        console.expect(r"SHA256:[A-Za-z0-9+/]{43}")
        fingerprint = console.after
        console.expect_exact(f"Connect with ssh {username}@atlas.local")
        if unlock:
            console.send("\r")
        shell()
        console.expect_exact("4 partitions")
        console.expect_exact("Type the full device path")
        console.sendline("")
        console.expect_exact("no eligible disk selected")
        print(
            "Offline install complete, partitioned disk offered for reinstall",
            flush=True,
        )
        console.expect_exact("]$")
        console.sendline("sudo poweroff")
        console.expect(pexpect.EOF, timeout=120)
    return fingerprint


def verify_screen(options):
    """The separate, temporary screen must still use SSH stream-local forwarding."""
    agent = "agent@127.0.0.1"
    with pexpect.spawn(
        "ssh",
        [*options, "-T", agent, "t3os screen --share bash -c 'read -r -t 60 done'"],
        encoding="utf-8",
        timeout=45,
    ) as screen:
        screen.expect(r"/tmp/t3os-screen\.[A-Za-z0-9]+/view")
        remote = screen.after
        local = str(Path.cwd() / "view")
        tunnel = [
            "ssh",
            *options,
            "-N",
            "-o",
            "ExitOnForwardFailure=yes",
            "-L",
            f"{local}:{remote}",
            agent,
        ]
        with subprocess.Popen(tunnel) as forward:
            try:
                for _ in range(100):
                    if Path(local).is_socket() or forward.poll() is not None:
                        break
                    time.sleep(0.1)
                with socket.socket(socket.AF_UNIX) as viewer:
                    viewer.settimeout(10)
                    viewer.connect(local)
                    if viewer.recv(12, socket.MSG_WAITALL) != b"RFB 003.008\n":
                        raise RuntimeError("No TigerVNC handshake over SSH")
                run(
                    "ssh",
                    *options,
                    agent,
                    f'test "$(stat -c %a {remote})" = 600 && ! ss -Hltpn | grep x0vncserver',
                )
            finally:
                forward.terminate()
        screen.sendline("done")
        screen.expect(pexpect.EOF)
        run("ssh", *options, agent, "test ! -e " + remote)
        print("Temporary screen worked through SSH and cleaned up", flush=True)


def unlock_console(console, passphrase):
    # The boot prompt belongs to the virtual keyboard. Wait for the firmware
    # and boot menu, then type a disposable hex passphrase exactly once.
    console.expect_exact("BdsDxe: starting Boot", timeout=90)
    time.sleep(15)
    console.sendcontrol("a")
    console.send("c")
    console.expect_exact("(qemu)")
    for key in [*passphrase, "ret"]:
        console.sendline(f"sendkey {key} 25")
        console.expect_exact("(qemu)")
    console.sendcontrol("a")
    console.send("c")


def guest_agent_ping():
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(10)
        channel.connect("qga.sock")
        channel.sendall(b'{"execute":"guest-ping"}\n')
        with channel.makefile("rb") as replies:
            reply = json.loads(replies.readline(4096))
        if reply != {"return": {}}:
            raise RuntimeError(f"Unexpected QEMU guest agent reply: {reply}")
        print("QEMU guest agent answered guest-ping on the virtio port", flush=True)


def verify(
    firmware, fingerprint, username, password, tailscale, passphrase, stream, scsi, wifi
):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])
    with boot(
        firmware,
        "-nic",
        f"user,restrict=on,hostfwd=tcp:127.0.0.1:{port}-:22",
        scsi=scsi,
    ) as console:
        if passphrase:
            unlock_console(console, passphrase)
        # Installed hosts start sshd without a serial console.
        for _ in range(60):
            scan = subprocess.run(
                ["ssh-keyscan", "-T", "2", "-p", port, "-t", "ed25519", "127.0.0.1"],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if scan.returncode == 0 and scan.stdout:
                break
            time.sleep(1)
        else:
            raise RuntimeError("sshd never became ready")
        Path("known_hosts").write_text(scan.stdout)
        actual = run(
            "ssh-keygen", "-lf", "known_hosts", stdout=subprocess.PIPE
        ).stdout.split()[1]
        if fingerprint != actual:
            raise RuntimeError(
                f"SSH key mismatch, console {fingerprint} and sshd {actual}"
            )

        options = [
            "-F",
            "/dev/null",
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "UserKnownHostsFile=known_hosts",
            "-o",
            "StrictHostKeyChecking=yes",
            "-i",
            "testkey",
            "-p",
            port,
        ]

        def ssh(user, command, **kwargs):
            run(
                "ssh",
                *options,
                user + "@127.0.0.1",
                "set -eu\n" + command,
                timeout=300,
                **kwargs,
            )

        # Exercise collection on a fresh system with fewer than eight
        # generations. The following offline commands still need its inputs.
        ssh(
            username,
            """
            systemctl is-active --quiet nix-gc.timer
            sudo -S -k -p '' systemctl start nix-gc.service
            test "$(readlink -e /run/current-system)" = "$(readlink -e /nix/var/nix/profiles/system)"
            """,
            input=password + "\n",
        )
        ssh(
            "agent",
            """
            test "$(hostname)" = atlas
            test "$(id -u)" = 1001
            id -nG | grep -qw render
            if id -nG | grep -qw video; then exit 1; fi
            test "$(stat -c %u /var/lib/t3)" = 1001
            test "$(readlink -f ~/.t3)" = /var/lib/t3
            test "$(findmnt -n -o FSTYPE /var/lib/t3)" = xfs
            test "$(findmnt -n -o FSTYPE /home)" = xfs
            test -w /var/lib/t3
            for file in ~/AGENTS.md ~/.codex/AGENTS{,.override}.md ~/.claude/CLAUDE.md ~/.config/opencode/AGENTS.md; do
                test -r "$file"
                test ! -w "$file"
                if unlink "$file" 2>/dev/null || ln -sfn /dev/null "$file" 2>/dev/null; then exit 1; fi
                cmp "$file" /etc/t3os/AGENTS.md
            done
            if mv ~/.codex ~/.codex-backup 2>/dev/null; then exit 1; fi
            test ! -w "$(readlink -f "$(command -v t3os)")"
            test ! -w "$(readlink -f "$(command -v t3os-fleet)")"
            touch ~/.codex/local-state ~/Code/project.sh
            rm ~/.codex/local-state ~/Code/project.sh
            test ! -r /var/lib/sops-nix/key.txt
            if sudo -n true 2>/dev/null; then exit 1; fi
            test ! -w /etc/t3os/enrollment
            for f in admin.pub age.pub enrollment.json facter.json; do
                test -r "/etc/t3os/enrollment/$f"
                test ! -w "/etc/t3os/enrollment/$f"
            done
            if t3os-fleet enroll --prepare 2>/dev/null; then exit 1; fi
            for action in setup-signing bootstrap rotate-reader canary approve check-now; do
                if error=$(t3os-fleet "$action" atlas --repo example/fleet 2>&1); then exit 1; fi
                echo "$error" | grep -q 'Operator action'
            done
            test ! -d ~/.config/t3os/signing
            t3os doctor >/dev/null
            rg --version | head -1
            nix run --offline nixpkgs#ripgrep -- --version >/dev/null
            nix shell --offline nixpkgs#fd --command fd --version
            t3os screen xdpyinfo >/dev/null
        """,
        )
        ssh(
            username,
            """
            test "$(id -un)" = "$(nix eval --offline --raw /etc/nixos#nixosConfigurations.atlas.config.t3os.adminUser)"
            test "$(id -u)" = 1000
            test "$(stat -c %u "$HOME")" = 1000
            test "$(nix eval --offline --json /etc/nixos#nixosConfigurations.atlas.config --apply 'c: [ c.users.users.${c.t3os.adminUser}.uid c.users.users.${c.t3os.user}.uid ]')" = '[1000,1001]'
            test "$HOME" = "/home/$(id -un)" && test -w "$HOME"
            id -nG | grep -qw wheel
            id -nG | grep -qw render
            test -e /run/opengl-driver/lib/dri/iHD_drv_video.so
            test -e /run/opengl-driver/lib/dri/i965_drv_video.so
            command -v vainfo lspci
            t3os-hardware --check | grep -F 'Sunshine fallback: software'
            grep -q '"1234"' /etc/nixos/hosts/atlas/facter.json
            grep -Eq '"virtualisation": "(kvm|qemu|bochs)"' /etc/nixos/hosts/atlas/facter.json
            test -r /etc/modprobe.d/t3os-bootstrap.conf
            test -r /etc/modules-load.d/t3os-bootstrap.conf
            test ! -s /etc/modprobe.d/t3os-bootstrap.conf
            if getent passwd operator; then exit 1; fi
            if sudo -n true 2>/dev/null; then exit 1; fi
            test "$(sudo -S -k -p '' id -u)" = 0
            test "$(cat /etc/t3os/enroll-repository)" = example/fleet
            test -s /etc/nixos/hosts/atlas/admin.pub
            test -s /etc/nixos/hosts/atlas/age.pub
            test -s /etc/nixos/hosts/atlas/hardware-configuration.nix
            t3os-fleet enroll --help >/dev/null
            nix flake check --offline --no-build --no-update-lock-file /etc/nixos
        """,
            input=password + "\n",
        )
        if wifi:
            profile = "/etc/NetworkManager/system-connections/t3os-wifi.nmconnection"
            expected_name = "Test:T3 Wi-Fi" if passphrase else "Lab client"
            ssh("agent", f"test ! -r {profile}")
            verify_wifi = f"""
                set -eu
                test "$(stat -c %U:%a {profile})" = root:600
                if nmcli -g NAME con show | grep -Fxq laboratory; then exit 1; fi
                if grep -rFq -- {shlex.quote(wifi)} /etc/nixos/hosts /etc/t3os/enrollment; then exit 1; fi
                {access_point(wifi, dhcp=bool(passphrase))}
                timeout 60 bash -c 'until nmcli -g GENERAL.STATE dev show wlan1 | grep -q "^100 "; do sleep 1; done'
                test "$(nmcli -e no -g GENERAL.CONNECTION dev show wlan1)" = "{expected_name}"
            """
            ssh(
                username,
                "sudo -S -k -p '' bash -c " + shlex.quote(verify_wifi),
                input=password + "\n",
            )
            print(
                "Only the chosen Wi-Fi profile survived and reconnected automatically",
                flush=True,
            )
        # Re-create the fleet that would result from the agent's four-file
        # proposal. This exercises real generated UUIDs without contacting GitHub.
        ssh(
            "agent",
            """
            work=$(mktemp -d)
            trap 'rm -rf -- "$work"' EXIT
            cp -R /etc/nixos/. "$work/"
            chmod -R u+w "$work"
            mv "$work/hosts/atlas" "$work/operator-record"
            cp -R /etc/t3os/enrollment "$work/hosts/atlas"
            compare='c: {
                inherit (c.t3os) adminUser;
                inherit (c.t3os.graphics) xeDeviceIds;
                inherit (c.services.tailscale) enable extraSetFlags;
                mounts = builtins.mapAttrs (_: v: {
                    inherit (v) device fsType;
                    hasOptions = v.options != [];
                }) c.fileSystems;
                luks = builtins.mapAttrs (_: v: v.device) c.boot.initrd.luks.devices;
                kernel = c.boot.kernelModules;
                initrd = c.boot.initrd.availableKernelModules;
            }'
            expected=$(nix eval --offline --json /etc/nixos#nixosConfigurations.atlas.config --apply "$compare")
            actual=$(nix eval --offline --json "$work#nixosConfigurations.atlas.config" --apply "$compare")
            test "$expected" = "$actual" || { echo "$expected"; echo "$actual"; exit 1; }
            nix flake check --offline --no-build --no-update-lock-file "$work"
            echo "Public agent record matches the installed hardware and accounts"
        """,
        )
        if scsi:
            ssh(
                username,
                """
                grep -q '"1af4"' /etc/nixos/hosts/atlas/facter.json
                systemctl is-active --quiet qemu-guest-agent
                printf '1\\n1\\n\\n' | t3os-manage --console | grep -F 'QEMU guest agent running'
            """,
            )
            guest_agent_ping()
        else:
            ssh(
                username,
                """
                if systemctl is-active --quiet qemu-guest-agent; then exit 1; fi
                printf '1\\n1\\n\\n' | t3os-manage --console | grep -F 'QEMU guest agent no virtio channel'
            """,
            )
            print("No guest agent running without the virtio port", flush=True)
        if tailscale:
            ssh(
                "agent",
                """
                systemctl is-enabled tailscaled.service
                test "$(tailscale get operator)" = agent
                tailscale set --shields-up=true
                test "$(tailscale get shields-up)" = true
                test "$(nix eval --offline --json /etc/nixos#nixosConfigurations.atlas.config.services.tailscale.extraSetFlags)" = '["--operator=agent"]'
            """,
            )
            ssh(
                username,
                """
                if sudo -n -k tailscale set --shields-up=false 2>/dev/null; then exit 1; fi
                sudo -S -k -p '' tailscale set --shields-up=false
                test "$(tailscale get shields-up)" = false
                sudo -S -k -p '' systemctl restart tailscaled.service
            """,
                input=(password + "\n") * 2,
            )
            ssh(
                "agent",
                """
                for i in {1..20}; do
                    if [ "$(tailscale get operator)" = agent ]; then break; fi
                    sleep 1
                done
                test "$(tailscale get operator)" = agent
                tailscale set --shields-up=true
            """,
            )
            print("Tailscale operator and administrator access passed", flush=True)
        else:
            ssh(
                username,
                "if systemctl is-enabled --quiet tailscaled.service; then exit 1; fi",
            )
        print(
            "Administrator UID 1000 and agent UID 1001 match ownership and fleet policy",
            flush=True,
        )
        if passphrase:
            ssh(
                username,
                """
                for target in root home data; do
                    test "$(lsblk -dno TYPE /dev/mapper/t3os-$target)" = crypt
                    grep -q "boot.initrd.luks.devices.*t3os-$target.*by-uuid" /etc/nixos/hosts/atlas/hardware-configuration.nix
                done
                test "$(findmnt -no FSTYPE /boot)" = vfat
                systemctl is-active --quiet t3os-github
                test -r /run/t3os-github/enrollment
                test ! -r /run/t3os-github/agent
                test "$(stat -c %a /run/t3os-github/enrollment)" = 400
                test ! -r /var/lib/t3os/github.sops.json
                t3os-manage --help >/dev/null
            """,
            )
            ssh(
                "agent",
                """
                test ! -r /run/t3os-github/enrollment
                test "$(stat -c %a /run/t3os-github/agent)" = 400
                test -z "${GH_TOKEN-}"
                gh auth token >/dev/null
                git config --get credential.https://github.com.helper | grep -q 'gh auth git-credential'
            """,
            )
            print(
                "One unlock, three encrypted volumes and scoped GitHub access passed",
                flush=True,
            )
        ssh(
            username,
            """
            t3os-manage --help >/dev/null
            test "$(systemctl show -p User --value t3os-sunshine)" = agent
            systemctl is-enabled --quiet t3os-sunshine
            for _ in {1..90}; do
                if systemctl is-active --quiet t3os-sunshine; then exit 0; fi
                sleep 1
            done
            journalctl -b -u t3os-sunshine --no-pager -n 45
            exit 1
        """,
        )
        ssh(
            "agent",
            """
            systemctl is-active --quiet t3os-sunshine
            test "$(systemctl show -p StatusText --value t3os-sunshine)" = "Shared desktop ready"
            test -S /run/t3os-sunshine/pulse/native
            test "$(stat -c '%a:%U' /var/lib/t3os-streaming)" = 700:agent
            for file in vnc vnc.passwd sunshine.json; do
                test "$(stat -c '%a' /var/lib/t3os-streaming/$file)" = 600
            done
            test "$(t3os-stream-access show | wc -l)" = 4
            t3os-stream-access show | sha256sum > "$HOME/.initial-access.sha256"
            root="/proc/$(systemctl show -p MainPID --value t3os-sunshine)/root"
            test ! -e "$root/dev/dri/card0"
            test ! -e "$root/dev/input"
            test ! -e "$root/dev/uinput"
            if test -c /dev/dri/renderD128; then
                test -c "$root/dev/dri/renderD128"
            fi
            test "$(curl -ksS --max-time 5 -o /dev/null -w '%{http_code}' https://127.0.0.1:47990/api/clients/list)" = 401
            t3os desktop xdpyinfo | grep -F '1920x1080 pixels'
            t3os desktop xdotool search --onlyvisible --class '^tint2$' >/dev/null
            QT_QPA_PLATFORM=offscreen moonlight --help | grep -q 'List the available apps'
        """,
        )
        verify_screen(options)
        ssh(
            username,
            "sudo -S -k -p '' systemctl restart t3os-sunshine",
            input=password + "\n",
        )
        ssh(
            "agent",
            """
            test -S /run/t3os-sunshine/pulse/native
            t3os desktop xdpyinfo >/dev/null
            test "$(systemctl show -p StatusText --value t3os-sunshine)" = "Shared desktop ready"
            t3os-stream-access show | sha256sum --check "$HOME/.initial-access.sha256"
            """,
        )
        if stream:
            # Both clients and both networks live only inside this offline VM.
            ssh(
                "agent",
                "cat > streaming-test.py",
                input=Path(__file__).with_name("streaming.py").read_text(),
            )
            network = Path(__file__).with_name("stream-network.sh").read_text()
            ssh(
                username,
                "sudo -S -k -p '' env T3OS_USB_GUEST=1 bash -c " + shlex.quote(network),
                input=password + "\n",
            )
            ssh(
                username,
                "sudo -S -k -p '' systemctl restart t3os-sunshine",
                input=password + "\n",
            )
            ssh(
                "agent",
                """
                test ! -e /var/lib/t3os-streaming/sunshine.json
                jq -e '.username == "vm-owner"' ~/.config/sunshine/sunshine_state.json >/dev/null
                t3os-stream-access show | grep -q 'existing Sunshine web login'
                """,
            )
        ssh(
            username,
            "sudo -S -k -p '' systemctl stop t3os-sunshine",
            input=password + "\n",
        )
        ssh("agent", "test ! -e /run/t3os-sunshine/Xauthority")
        print(
            "Automatic shared desktop, separate temporary display, restart and clean stop passed",
            flush=True,
        )
        print(
            "Installed machine passed SSH, tool, storage, privilege and flake checks",
            flush=True,
        )
        console.sendcontrol("a")
        console.send("c")
        console.expect_exact("(qemu)")
        console.sendline("system_powerdown")
        console.expect(pexpect.EOF, timeout=120)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--firmware", type=Path, required=True)
    parser.add_argument(
        "--scsi",
        action="store_true",
        help="boot a CD-ROM and overwrite a used VirtIO SCSI disk named drive-scsi0",
    )
    parser.add_argument(
        "--tailscale", action="store_true", help="select the offline Tailscale path"
    )
    parser.add_argument(
        "--personalized",
        action="store_true",
        help="create a private ISO and use the full-screen LUKS2 and GitHub setup",
    )
    parser.add_argument(
        "--write-usb",
        type=Path,
        metavar="PREVIOUS_ISO",
        help="write a personal USB from a previous generic ISO, update it and boot it",
    )
    parser.add_argument(
        "--wifi", action="store_true", help="join and save a simulated Wi-Fi network"
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="exercise VNC and Moonlight together, including network scope, input, reconnects, video and audio",
    )
    args = parser.parse_args()
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise SystemExit("This x86_64-linux test needs access to /dev/kvm.")
    iso, firmware = args.iso.resolve(strict=True), args.firmware.resolve(strict=True)
    if args.write_usb:
        if args.scsi or not args.write_usb.is_file():
            parser.error(
                "--write-usb needs a regular base ISO and USB boot (omit --scsi)"
            )
        args.write_usb = args.write_usb.resolve(strict=True)
        args.personalized = True
    if not iso.is_file() or "," in str(iso):
        raise SystemExit("Pass a regular ISO file at a path without commas.")
    with tempfile.TemporaryDirectory(prefix="t3os-vm-") as work:
        os.chdir(work)
        shutil.copyfile(firmware / "OVMF_VARS.fd", "vars")
        run("qemu-img", "create", "-f", "qcow2", "target.qcow2", "64G")
        run(
            "ssh-keygen",
            "-q",
            "-t",
            "ed25519",
            "-f",
            "testkey",
            "-N",
            "",
            "-C",
            "vm-only",
        )
        username = "dev-user" if args.tailscale else "mira"
        password = secrets.token_hex(18)
        wifi = secrets.token_hex(12) if args.wifi else None
        unlock = secrets.token_hex(16) if args.personalized else None
        passphrase = secrets.token_hex(10) if args.personalized else None
        if args.personalized:
            if wifi:
                wifi = f" T3:{wifi}! "
            if args.write_usb:
                iso = write_stick(
                    iso,
                    args.write_usb,
                    firmware,
                    username,
                    args.tailscale,
                    unlock,
                    wifi,
                )
                shutil.copyfile(firmware / "OVMF_VARS.fd", "vars")
            else:
                iso = private_image(iso, username, args.tailscale, unlock, wifi)
        fingerprint = install(
            iso,
            firmware,
            username,
            password,
            args.tailscale,
            unlock,
            passphrase,
            args.scsi,
            wifi,
        )
        verify(
            firmware,
            fingerprint,
            username,
            password,
            args.tailscale,
            passphrase,
            args.stream,
            args.scsi,
            wifi,
        )


if __name__ == "__main__":
    main()
