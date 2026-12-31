# Live USB and guided installation

## Prepare

Use an x86-64 UEFI machine, Secure Boot disabled, and an internal blank disk
of at least 60 GB. Disconnect disks you need to protect. The installer
rejects known signatures, existing partitions, USB devices and active disks.
No signature check can prove a disk never contained data.

Bring a **public** OpenSSH Ed25519 key. Its private half stays on your
workstation. The installer accepts one `ssh-ed25519 ...` line or the
absolute path of a mounted `.pub` file. You can also [prepare a private
ISO](custom-iso.md) with one or more keys and optional GitHub credentials.
Each authorized key grants SSH access as both your chosen account and
`agent`. Your account requires a local password for sudo. The agent has no
sudo access. SSH password login and root SSH login are disabled.

## Download or build the ISO

Use `nix run github:mavericm1/t3os-nixed#manage` and select **ISO →
Download**. Choose a tag from [Releases](https://github.com/mavericm1/t3os-nixed/releases).
You can also use the following command in a new directory.

```sh
nix run github:mavericm1/t3os-nixed/v0.1.0-alpha.1#download-iso -- v0.1.0-alpha.1
```

Without Nix, download `download-iso.py` from the same release, inspect it
and run `python3 download-iso.py v0.1.0-alpha.1` with Python 3.8 or newer.
On Windows use `py -3` in place of `python3`. Substitute the release tag
you want. The helper streams the numbered parts into a single file and
checks both the individual hashes and the complete ISO against `SHA256SUMS`.
Use a local directory on a filesystem that supports hard links.

The parts fit [GitHub's per-file limit](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases).
**Only the assembled ISO is bootable.** To assemble manually on Linux,
download all numbered parts and `SHA256SUMS` from one release to an empty
directory and run these commands.

```sh
cat t3os-nixed-x86_64-linux.iso.part??? > t3os-nixed-x86_64-linux.iso
sha256sum --check --strict SHA256SUMS
```

To build locally, choose **ISO → Build** with an x86-64 Linux builder,
or run these commands from the distribution checkout.

```sh
nix build .#iso --out-link result-iso
sha256sum result-iso/iso/t3os-nixed-x86_64-linux.iso
```

Use a raw image writer to select the complete ISO and the intended USB drive. An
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
3. Run `sudo t3os-install` at the live console. Select the blank disk by path,
   model, capacity and serial. For line prompts use `sudo t3os-install --console`
   and type the **whole** device path. There is no automatic largest-disk
   choice or force-erase override. A protected USB asks for its own passphrase.
4. Enter a unique lowercase hostname and choose your login username.
   Start with a lowercase letter and use up to 31 lowercase letters, digits,
   hyphens or underscores. Generic media has no default. Reserved names
   including `root` and `agent` prompt you to try again. Enter your public
   key or check the preset fingerprints. Supply the optional GitHub
   `OWNER/REPO` for enrollment. A private image asks separately before
   granting GitHub access to enrollment and agent processes.
5. Choose whether to enable Tailscale. If enabled, the installer offers an
   interactive login after installing the system.
6. Choose whether to encrypt the system, home and T3 data with LUKS2. If
   enabled, enter and repeat a long, unique disk passphrase using 12–256
   printable ASCII characters. The early boot keyboard uses a US layout.
   The generic installer defaults both encryption and Tailscale to off.
7. Review your username, access, encryption, partition sizes and selected
   disk. Type the displayed phrase exactly, for example
   `INSTALL atlas /dev/nvme0n1`. Esc or Ctrl-C cancels before confirmation.
   The installer checks disk identity and signatures again before writing.
8. Set your account password at the target's `passwd` prompt. If
   Tailscale is enabled, open its login link on a trusted device and approve
   the correct host. Tailnet device approval may be a separate step.
9. Record the **SSH host fingerprint** and **age.pub SHA-256** from the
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
The system uses zram and systemd-boot. With encryption enabled,
`systemd-repart` creates three separate LUKS2 containers sharing a passphrase.
The table shows partition sizes before encryption and filesystem overhead.
The EFI partition at `/boot` stays unencrypted.

**Encrypted machines require console access on every boot before SSH or
Tailscale comes up.** Keep the passphrase in a separate, recoverable place.
The installer sets up no TPM unlock, network unlock or recovery key. Losing
the passphrase can mean losing all data. Arrange console access before
rebooting a remote machine. Without disk encryption, someone with physical
access can obtain both the SOPS age identity and the local ciphertext.

An installer failure after confirmation can leave a partial installation.
Inspect `/run/t3os-install.log` on the live system before rebooting. The
installer refuses a disk that already has partitions on the next run.
Recover or deliberately prepare the disk with separate operator tooling.
There is no automatic wipe or retry.

## First connection

For a machine named `atlas` and a username of `mira`, use these commands.
Substitute your own choices. The `agent` login stays separate.

```sh
ssh mira@atlas.local
ssh agent@atlas.local t3os doctor
ssh -L 3773:127.0.0.1:3773 agent@atlas.local
```

Use the machine's LAN IP if mDNS is unavailable. From the agent session,
check `systemctl --user status t3os` and use `t3 pair` privately when needed.
Keep the SSH tunnel open and visit `http://127.0.0.1:3773` locally.

If the machine was offline, sign in at the console with your username and
password. Run `t3os-manage` and choose **Host → Status** to inspect the
machine, **Host → Network** for Wi-Fi or **Host → Tailscale** to finish
login. The equivalent network commands are `sudo nmtui` and
`sudo tailscale up`. Check the connection with `tailscale status`. The installer
runs a temporary daemon with state on the target volume. It neither enrolls
the USB itself nor stores a reusable Tailscale auth key. See
[Tailscale's Linux guide](https://tailscale.com/docs/install/linux).

T3 Code retries its first download once connectivity returns. It does not
need a console login. The installer creates your account locally and records the
same username in `hosts/<hostname>/default.nix` as `t3os.adminUser`. Your
password stays on disk. The prebuilt OS uses partition labels until the first
reviewed fleet generation boots with the machine's own UUIDs. Continue with
[enrollment](fleet.md#enroll-a-machine) or open **Share** to set up
[Moonlight](streaming.md).
