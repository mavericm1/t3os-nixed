# Live USB and guided installation

## Prepare

Use an x86-64 UEFI machine, Secure Boot disabled, and an internal blank disk
of at least 60 GB. Disconnect disks you need to protect. The installer
rejects known signatures, existing partitions, USB devices and active disks.
No signature check can prove a disk never contained data.

Bring a **public** OpenSSH Ed25519 key. Its private half stays on the
operator workstation. The installer accepts the single `ssh-ed25519 ...` line
or the absolute path of a mounted `.pub` file. It grants the holder SSH access
as both `operator` and `agent`. The operator also sets a local password for
sudo. SSH password login and root SSH login are disabled.

Build from this checkout on an x86-64 Linux builder.

```sh
nix build .#iso --out-link result-iso
sha256sum result-iso/iso/t3os-nixed-x86_64-linux.iso
```

Use a raw image writer to select this ISO and the intended USB drive. An
8 GB or larger USB drive is a practical choice. Writing the image erases
the selected USB. Verify the written media with the writer. See the
[NixOS installation manual](https://nixos.org/manual/nixos/stable/#sec-installation)
for media and boot guidance.

## Install

1. Boot the USB in UEFI mode. The NixOS live shell offers `t3os doctor` and
   `t3os guide`. SSH is off on the live media. The live shell's installer
   privileges are temporary.
2. Optionally connect Ethernet or use `nmtui` in the live environment for
   Tailscale login. The OS and tool profile install offline. Live Wi-Fi
   credentials are not copied. Configure Wi-Fi again on the installed host.
3. Run `sudo t3os-install` at the live console. Identify the disk by path,
   model, capacity and serial. Type the **whole** device path. There is no
   automatic largest-disk choice and no force-erase override.
4. Enter a unique lowercase hostname, your public key and optionally a
   GitHub `OWNER/REPO`. The repository name is remembered for enrollment.
   Never give the installer a GitHub token.
5. Answer the Tailscale question. The default is off. If enabled, the
   installer will offer an interactive login after installing the system.
6. Review the partition sizes and the selected disk. To proceed you must type
   the displayed phrase exactly, for example `INSTALL atlas /dev/nvme0n1`.
   Cancel before confirmation with an empty answer or Ctrl-C. The installer
   checks the disk identity and signatures again before partitioning.
7. Set the human operator's password at the target's `passwd` prompt. If
   Tailscale is enabled, open its login link on a trusted device and approve
   the correct host. Tailnet device approval may be a separate step.
8. Record the **SSH host fingerprint** and **age.pub SHA-256** from the
   console. After success, remove the USB and reboot. Verify the fingerprint
   before accepting the first SSH connection.

## What lands on disk

| Mount | Filesystem | Allocation |
| --- | --- | --- |
| `/boot` | EFI FAT | 1 GiB |
| `/` | ext4 | 32–96 GiB, including the Nix store and disk-backed `/tmp` |
| `/var/lib/t3` | XFS | 8–64 GiB, linked from the agent's `~/.t3` |
| `/home` | XFS | At least 12 GiB, with the largest share of free space |

The [partition definitions](../installer/layout.nix) drive both the preview
and [systemd-repart](https://www.freedesktop.org/software/systemd/man/latest/systemd-repart.html).
The system uses zram, systemd-boot and no disk encryption. Protect physical
access. SOPS protects repository content and cannot protect a stolen machine
that also holds its decryption identity.

An installer failure after confirmation can leave a partial installation.
Inspect `/run/t3os-install.log` on the live system before rebooting. The
installer refuses a disk that already has partitions on the next run.
Recover or deliberately prepare the disk with separate operator tooling.
There is no automatic wipe or retry.

## First connection

```sh
ssh operator@atlas.local
ssh agent@atlas.local t3os doctor
ssh -L 3773:127.0.0.1:3773 agent@atlas.local
```

Use the machine's LAN IP if mDNS is unavailable. From the agent session,
check `systemctl --user status t3os` and use `t3 pair` privately when needed.
Keep the SSH tunnel open and visit `http://127.0.0.1:3773` locally.

If the machine was offline, connect from the physical console using
`operator`. NetworkManager handles the installed network. For Wi-Fi use
`sudo nmtui`. A requested tailnet join that timed out can be completed with
`sudo tailscale up`, then checked with `tailscale status`. The installer
runs a temporary daemon with state on the target volume. It neither enrolls
the USB itself nor stores a reusable Tailscale auth key. See
[Tailscale's Linux guide](https://tailscale.com/docs/install/linux).

T3 Code retries its first download once connectivity returns. It does not
need a console login. The prebuilt OS uses partition labels until the first
reviewed fleet generation boots with the machine's own UUIDs. Continue with
[enrollment](fleet.md#enroll-a-machine).
