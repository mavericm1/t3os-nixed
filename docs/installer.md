# Live USB and guided installation

## Prepare

Use an x86-64 UEFI machine with Secure Boot disabled and a writable disk of
at least 60 GB. **Confirming the installation erases the entire selected
disk, including all existing partitions and operating systems.** Back up
anything you need and disconnect other disks where practical. This is a
whole-disk installation. It does not preserve a dual-boot layout or perform
a secure data sanitization procedure.

You can select a blank or previously used disk. Hotplug, removable media
and missing transport information do not prevent selection. A separate
writable USB drive can appear in the list. The installer excludes read-only
disks, mounted filesystems (including live media), active swap and devices
in use by other storage layers. Unmount only a target you intend to erase.

Bring a **public** OpenSSH Ed25519 key. Its private half stays on your
workstation. The installer accepts one `ssh-ed25519 ...` line or the
absolute path of a mounted `.pub` file. You can also [prepare a private
ISO](custom-iso.md) with one or more keys and optional GitHub credentials.
Each authorized key grants SSH access as both your chosen account and
`agent`. Your account requires a local password for sudo. The agent has no
sudo access. SSH password login and root SSH login are disabled.

## Write or update a USB stick on Linux

Run the wizard as your regular user on a Linux workstation with Nix and
sudo. **The selected USB drive will be overwritten.** An 8 GB or larger stick
is a practical choice. Unmount all its partitions but leave it plugged in.
Disconnect other external drives if you can. Writing replaces the partition
layout. It does not securely erase unused space.

From this checkout, start directly with one of these commands. Add
`--console` for numbered menus.

| Goal | Command |
| --- | --- |
| Make a bootable installer | `nix run .#manage -- --usb` |
| Update an existing private stick | `nix run .#manage -- --update-usb` |

Both are also available under **ISO** in `t3os-manage`.

1. Choose the stick by device path, model, serial and size. The wizard
   only lists idle, writable whole disks Linux reports as both USB and
   removable. It skips mounted filesystems, active swap and disks used by
   other storage layers. It never unmounts anything for you.
2. Choose **Latest** to download the most recently published T3OS Nixed
   installer, including prereleases. **Tag** selects a specific release.
   Both check every part and the complete image against the release
   checksums, then remove the temporary download when finished. Allow
   space for one generic ISO in your temporary directory. **Build** uses
   the locked flake and requires an x86-64 Linux builder. **File** uses
   a trusted, complete local T3OS Nixed ISO.
3. With **Write USB**, choose **Yes** to personalize a generic base.
   Set the login, hostname, fleet repository, SSH public keys, LUKS2 and
   Tailscale defaults. You can include [Wi-Fi and GitHub credentials](custom-iso.md)
   in a passphrase-encrypted profile. Enter a fleet repository to see the
   GitHub token options. Tailscale login, local passwords and the installation
   disk choice stay at the live console. Choose **No** for a generic stick.
   A local ISO that already has a profile is copied as-is.
4. Check the drive and base again. Type the exact `ERASE` phrase shown for
   your USB path. The wizard uses sudo for device access and checks that
   the drive has not changed. A personalized image streams straight to the
   stick without saving a private ISO. Wait for the image and profile
   verification to finish before removing the drive.

### Keep your profile on a newer installer

Choose **Update USB** to read the profile from the selected stick with
sudo. Choose a newer **generic** base. You don't need the old ISO, a new
passphrase or the original credentials. The wizard copies the profile
byte for byte and checks it again after writing. The installer will still
ask for the original passphrase when you use the stick. An encrypted
profile needs a base that supports Wi-Fi presets. **Other files and
partitions on the USB are lost.** Use **Write USB** for a generic stick
or to change your presets.

**Latest** checks the release tag recorded on personalized sticks created
with **Latest** or **Tag**. If the tag matches, it skips the download and
leaves the stick alone. Choose **Tag** to reinstall that release. Older
sticks and local images may have no release tag. In that case, check the
proposed base before confirming the rewrite.

Before overwriting the stick, Update USB saves a private recovery file in
`$XDG_STATE_HOME/t3os/usb` (default `~/.local/state/t3os/usb`). It contains
only the existing profile, with any secrets still encrypted. Success removes
this temporary copy. If writing or verification fails, keep the file and
use the path printed by the wizard to recover onto a suitable stick.

```sh
nix run .#manage -- --restore-usb /path/to/saved.profile
```

Verify the recovered stick before deleting the saved profile. If you
have a private ISO instead, you can [refresh its profile](custom-iso.md#update-an-existing-private-iso).

## Download or build the ISO

Use `nix run github:mavericm1/t3os-nixed#manage` and select **ISO →
Download**. Choose a tag from [Releases](https://github.com/mavericm1/t3os-nixed/releases).
You can also use the following command in a new directory.

```sh
nix run github:mavericm1/t3os-nixed/v0.1.0-alpha.7#download-iso -- v0.1.0-alpha.7
```

Without Nix, download `download-iso.py` from the same release, inspect it
and run `python3 download-iso.py v0.1.0-alpha.7` with Python 3.8 or newer.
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

## Proxmox and other QEMU guests

Use UEFI (OVMF), a virtual disk of at least 60 GB and the assembled ISO
as a virtual CD-ROM. A 64 GiB VirtIO SCSI disk works. A disk such as
`drive-scsi0` may have an empty `TRAN` field even when `HOTPLUG=0`.
The installer accepts either hotplug setting. To inspect the disk from
the live console, run `lsblk -o PATH,SIZE,MODEL,SERIAL,TRAN,RM,RO,HOTPLUG,MOUNTPOINTS`.

In [Proxmox](https://github.com/proxmox/pve-docs/blob/master/qm.adoc#L1398-L1432),
enable **VM → Options → QEMU Guest Agent** before starting the VM.
For a running VM, shut down the guest and start it again after changing
this option. The live image and installed system start the guest agent
when the port appears. Verify with `systemctl is-active qemu-guest-agent`
or **Host → Status** after installation. This is independent of disk
hotplug and Tailscale.

If the VM enters network boot or the UEFI shell after installation, eject
the ISO and check the disk's boot order. The firmware needs its own driver
for the disk controller. Our QEMU tests booted directly from VirtIO SCSI
on both Q35 and i440FX. The same OVMF build skipped emulated LSI, MegaRAID
and VMware PVSCSI disks at boot.

The older `removable, hotplug, read-only or unsupported transport` message
combined several checks. If you see it, boot the updated image. For a
private ISO, [refresh the existing profile](custom-iso.md#update-an-existing-private-iso)
using a new generic base. Changing the VM hotplug option will not supply a
missing transport value.

## Install

1. Boot the USB in UEFI mode. The NixOS live shell offers `t3os doctor` and
   `t3os guide`. SSH is off on the live media. The live shell's installer
   privileges are temporary.
2. Optionally connect Ethernet. The installer offers
   [Wi-Fi setup](#wi-fi-during-installation) on machines with a wireless
   adapter. The OS and tool profile install offline.
3. Run `sudo t3os-install` at the live console. Select the target disk by path,
   model, capacity and serial. For line prompts use `sudo t3os-install --console`
   and type the **whole** device path. A protected USB asks for its own passphrase.
4. Enter a unique lowercase hostname and choose your login username.
   The administrator gets UID 1000 and `agent` gets UID 1001.
   Start with a lowercase letter and use up to 31 lowercase letters, digits,
   hyphens or underscores. Generic media has no default. Reserved names
   including `root` and `agent` prompt you to try again. Enter your public
   key or check the preset fingerprints. Paste the optional GitHub repository
   URL for enrollment. A private image asks separately before
   granting GitHub access to enrollment and agent processes.
5. Choose whether to enable Tailscale. Enabling it makes `agent` the
   device's local operator. Every process under that account can change
   the connection or disconnect it. The installer offers an interactive
   login after installing the system.
6. Choose whether to encrypt the system, home and T3 data with LUKS2.
   If prompted, set up Wi-Fi and decide whether to keep the connection.
   The installer scans [graphics and VM hardware](hardware.md). In a VM
   it may offer Xe for a compatible Intel GPU. Leave the default **No**
   unless the passed-through virtual function needs it. With encryption
   enabled, enter and repeat a long, unique disk passphrase using 12–256
   printable ASCII characters. The early boot keyboard uses a US layout.
   The generic installer defaults both encryption and Tailscale to off.
7. Review your username, access, encryption, Wi-Fi, graphics, partition sizes and selected
   disk. Check the model, serial, size and existing partition count again
   before typing the exact phrase, such as `ERASE /dev/nvme0n1`. An empty
   or mismatched answer cancels. The installer checks disk identity, layout
   and active users again immediately before writing. A different disk
   with a conflicting T3OS partition label must be disconnected first.
8. Set your account password at the target's `passwd` prompt. If
   Tailscale is enabled, open its login link on a trusted device and approve
   the correct host. Tailnet device approval may be a separate step.
9. Record the **SSH host fingerprint** and **age.pub SHA-256** from the
   console. After success, remove the USB and reboot. Verify the fingerprint
   before accepting the first SSH connection.

### Wi-Fi during installation

After the disk encryption question, a [private USB with a Wi-Fi preset](custom-iso.md#preset-wi-fi)
offers to connect to the named network using its saved settings. Choose
**No** to skip it. If you decline or the connection fails, you can still
pick a network or install offline. Machines without a detected Wi-Fi adapter
skip these prompts.

For manual setup, choose **Yes** at **Set up Wi-Fi now?** to open
NetworkManager. The picker uses a full-screen menu even with
`--console`. Select your network with the arrow keys, choose
**Activate** and enter its password. Wait for a star beside the connection,
then choose **Quit** to return. If you already connected from the live
shell with `nmtui`, you can skip choosing another network.

The installer asks **Keep Wi-Fi "…" after reboot?** Press Enter for
**No** to use Wi-Fi only during installation, including for Tailscale
login. Choose **Yes** to enable automatic reconnection. If more than
one wireless adapter is connected, pick the one network to save.

Only the connection you approve is saved after disk confirmation. Its
NetworkManager profile, including any stored password, goes into
`/etc/NetworkManager/system-connections/t3os-wifi.nmconnection` on the
installed system. Only root can read that file. Without disk encryption,
someone with physical access can read it offline. Manually entered passwords
stay off the USB. A preset stays encrypted on the USB even if you decline
to save it on the machine. Neither method puts the password in the Nix
configuration or fleet record.

You can retry if nothing connected, use Ethernet or install offline.
Networks that need separate certificate files or a password kept only
in memory may need setup again. To connect later, sign in at the console
and choose **t3os-manage → Host → Network**.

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
Inspect `/run/t3os-install.log` on the live system before rebooting. If you
want to reinstall, select the same idle disk and confirm erasure again.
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
`sudo tailscale up --operator=agent` for a new offline install. Check the
connection with `tailscale status`. The installer
runs a temporary daemon with state on the target volume. It neither enrolls
the USB itself nor stores a reusable Tailscale auth key. See
[Tailscale's Linux guide](https://tailscale.com/docs/install/linux).

### Local Tailscale access

Linux Tailscale supports [one non-root operator](https://tailscale.com/docs/reference/troubleshooting/linux/linux-operator-permission).
Setting `--operator` twice replaces the first username. On new installs the
[machine module](../installer/machine.nix) reapplies the agent account at
daemon startup. Check it with `tailscale get operator`. Run `tailscale`
directly as `agent` and use password-protected `sudo tailscale` as the
administrator. Neither account receives a tailnet administrator role.
Avoid disconnecting the device while using your only remote access path.

For an older installation such as Atlas, `sudo tailscale set --operator=agent`
applies the choice now. To retain it on an older fleet record, add the
following inside `hosts/atlas/default.nix` if `machine.nix` does not
already set it. Replace any existing operator flag instead of adding two.

```nix
services.tailscale.extraSetFlags = [ "--operator=agent" ];
```

### First fleet setup

T3 Code retries its first download once connectivity returns. It does not
need a console login. The installer creates your account locally and records the
same username in `hosts/<hostname>/default.nix` as `t3os.adminUser`. Your
password stays on disk. The prebuilt OS uses partition labels until the first
reviewed fleet generation boots with the machine's own UUIDs. A new install
with a repository can [self-enroll as agent](fleet.md#self-enrollment-as-agent).
For customized systems, use [administrator enrollment](fleet.md#enroll-a-machine).
The [shared VNC and Moonlight desktop](streaming.md) starts automatically.
On a joined machine, use **Share → Connect** and **Share → Access** for
direct Tailscale addresses and login details.
