"""Boot a read-only USB, install to a fresh virtual disk and check the offline host."""

import argparse
import os
import secrets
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
def boot(firmware, *devices):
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
        "-device",
        "virtio-blk-pci,drive=target,serial=TEST64G,bootindex=2",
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


def install(iso, firmware, password, tailscale):
    public = Path("testkey.pub").read_text().strip()
    with boot(
        firmware,
        "-nic",
        "none",
        "-device",
        "qemu-xhci",
        "-drive",
        f"if=none,id=live,format=raw,readonly=on,file={iso}",
        "-device",
        "usb-storage,drive=live,bootindex=1",
    ) as console:

        def shell():
            console.expect_exact("]$")
            console.sendline("sudo t3os-install")

        def setup():
            shell()
            console.expect_exact("Type the full device path")
            console.sendline("/dev/vda")
            console.expect_exact("Fleet hostname:")
            console.sendline("atlas")
            console.expect_exact("Operator SSH public key")
            console.sendline(public)
            console.expect_exact("Fleet GitHub repo")
            console.sendline("example/fleet")
            console.expect_exact("Set up Tailscale")
            console.sendline("y" if tailscale else "n")
            console.expect_exact("Planned partitions")
            console.expect_exact("Type 'INSTALL atlas /dev/vda' to proceed:")

        console.expect_exact("t3os-live login: nixos")
        shell()
        console.expect_exact("Type the full device path")
        console.sendline("/dev/sda")
        console.expect_exact("no eligible disk selected")
        setup()
        console.sendline("cancel")
        console.expect_exact("confirmation did not match, disk untouched")
        print("USB rejected and canceled install left the disk blank", flush=True)
        setup()
        console.sendline("INSTALL atlas /dev/vda")
        console.expect_exact("Installing NixOS from USB")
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
        console.expect_exact("Installed atlas.")
        shell()
        console.expect_exact("no eligible internal disk")
        print("Offline install complete and reuse of the disk refused", flush=True)
        console.expect_exact("]$")
        console.sendline("sudo poweroff")
        console.expect(pexpect.EOF, timeout=120)
    return fingerprint


def verify_screen(options):
    """Use SSH stream-local forwarding. Never open a VNC port."""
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


def verify(firmware, fingerprint, tailscale):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = str(listener.getsockname()[1])
    with boot(
        firmware, "-nic", f"user,restrict=on,hostfwd=tcp:127.0.0.1:{port}-:22"
    ) as console:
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

        def ssh(user, command):
            run(
                "ssh", *options, user + "@127.0.0.1", "set -eu\n" + command, timeout=300
            )

        ssh(
            "agent",
            """
            test "$(hostname)" = atlas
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
            t3os doctor >/dev/null
            rg --version | head -1
            nix run --offline nixpkgs#ripgrep -- --version >/dev/null
            nix shell --offline nixpkgs#fd --command fd --version
            t3os screen xdpyinfo >/dev/null
        """,
        )
        ssh(
            "operator",
            """
            if sudo -n true 2>/dev/null; then exit 1; fi
            test "$(cat /etc/t3os/enroll-repository)" = example/fleet
            test -s /etc/nixos/hosts/atlas/age.pub
            test -s /etc/nixos/hosts/atlas/hardware-configuration.nix
            t3os-fleet enroll --help >/dev/null
            nix flake check --offline --no-build --no-update-lock-file /etc/nixos
        """,
        )
        if tailscale:
            ssh("operator", "systemctl is-enabled tailscaled.service")
        else:
            ssh(
                "operator",
                "if systemctl is-enabled --quiet tailscaled.service; then exit 1; fi",
            )
        verify_screen(options)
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
        "--tailscale", action="store_true", help="select the offline Tailscale path"
    )
    args = parser.parse_args()
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise SystemExit("This x86_64-linux test needs access to /dev/kvm.")
    iso, firmware = args.iso.resolve(strict=True), args.firmware.resolve(strict=True)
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
        fingerprint = install(iso, firmware, secrets.token_hex(18), args.tailscale)
        verify(firmware, fingerprint, args.tailscale)


if __name__ == "__main__":
    main()
