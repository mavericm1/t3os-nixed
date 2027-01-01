# Architecture and Ubuntu conversion map

The reference is [T3OS at 2b17de3](https://github.com/pingdotgg/t3os/tree/2b17de38f45af57be3c2e8f70dbcfa25ea952628),
especially its [design rationale](https://github.com/pingdotgg/t3os/blob/2b17de38f45af57be3c2e8f70dbcfa25ea952628/docs/why.md),
[USB builder](https://github.com/pingdotgg/t3os/blob/2b17de38f45af57be3c2e8f70dbcfa25ea952628/stick/README.md)
and [package lists](https://github.com/pingdotgg/t3os/blob/2b17de38f45af57be3c2e8f70dbcfa25ea952628/stick/root/usr/local/lib/t3os/packages.sh).
The aim is an always-available machine where an agent can get the right
tool, run parallel work and show the operator what's happening. The machine
can be rebuilt from a reviewed repository.

## System boundaries

```text
T3OS Nixed flake
  ├── portable package ── Nix shell, profile or Home Manager
  ├── host module ── agent account, instructions and T3 Code user unit
  │     └── appliance module ── administrator, network, desktop and host policy
  │           ├── live image ── four prebuilt first-boot systems
  │           └── mkFleet ── sops-nix + common modules + each host module
  └── management menu ── media, enrollment, settings PRs, updates and SOPS

Machine ── public hardware and recipients ──> enrollment PR
Agent ── restricted settings or input refresh ──> review PR
GitHub ── evaluate, build affected hosts and show diffs ──> human review
Approved merge ── administrator or opted-in host ──> checked generation
```

* [The flake](../flake.nix) pins Nixpkgs 26.11 and sops-nix. Both use the
  same Nixpkgs revision. The appliance config and fleet operator tooling
  consume the same [tool definitions](../nix/tools/default.nix).
* A [source allowlist](../nix/source.nix) makes a small local input for
  air-gapped installation and unpublished fleets. Do not put secrets or
  private inventory inside the distribution source directories.
* The [live system](../installer/live.nix) contains all four combinations
  of Tailscale and LUKS2, sharing common Nix store paths. No network build,
  GitHub credential or hardware-specific target derivation is required to
  install. The [release workflow](../.github/workflows/release.yml)
  publishes the generic ISO in verified parts.
* The [private image builder](../installer/customize.py) adds an allowlisted
  profile outside the Nix store. A Wi-Fi preset or GitHub access requires a
  passphrase-encrypted profile. The installed host stores accepted GitHub
  tokens as local SOPS ciphertext under its own age identity. Only public
  records go to the fleet.
* The [installer](../installer/install.py) uses the chosen closure for a
  generic first boot. It records hardware and public identity locally.
  The fleet receives that record through a PR. A reviewed rebuild takes
  over from the bootstrap, including declarative SSH access. The optional
  [Wi-Fi setup](installer.md#wi-fi-during-installation) saves one approved
  NetworkManager profile locally, outside the fleet record and Nix store.
* [Hardware detection](hardware.md) keeps disk UUIDs in the NixOS-generated
  hardware module and a small set of CPU, GPU and virtualization facts in
  `facter.json`. Guest tools and graphics defaults live in the appliance.
  Driver exceptions can use reviewed host data or role modules. The portable
  package and standalone agent module leave the host hardware alone.
* The [fleet library](../nix/fleet.nix) is usable without the template.
  Pass modules in `common`, a hostname-to-module attribute set in `hosts`
  and optional `specialArgs`. The [starter](../templates/fleet/flake.nix)
  adds directory discovery, administrator preferences and restricted JSON
  settings for agent proposals. The [menu](../installer/manage.py) calls the
  same installer media and fleet tools as the command line.
* [Self-enrollment](fleet.md#self-enrollment-as-agent) sends a fixed public
  record. The locked [host module](../nix/enrolled-host.nix) interprets it.
  Only administrators can change the interpreter, review policy and scripts.
* The [deployment service](deployment.md) gets its own read-only GitHub
  identity and root-owned state. The installed configuration chooses between
  an independent GitHub review and [SSH approval](signed-deployments.md)
  of a merged PR with passing checks. It verifies the approved tree, builds
  locally and uses NixOS generations for trials, boot staging and recovery.
  The administrator can [queue a check](deployment.md#check-now-from-a-workstation)
  over SSH through a no-argument helper while the timer is active.

## What replaces Ubuntu

| Upstream responsibility | NixOS implementation and scope |
| --- | --- |
| Ubuntu Server download, squashfs package layer and custom GRUB entry | NixOS minimal installer module, Nix store closures and a hybrid ISO built by `nix build .#iso`. The install path requires UEFI. |
| Subiquity autoinstall, cloud-init, early and late scripts | A terminal wizard with exact confirmation, `systemd-repart`, `nixos-install --system` and `nixos-generate-config`. No unattended wipe path. |
| Custom ISO per user, password hash, keys and network credentials | Reusable generic media or [private presets](custom-iso.md). Choose the login and local password at install time. GitHub access and tailnet login are separate choices. |
| APT sources, dpkg, PPAs, release layer, snap removal, kdump exclusions | Pinned Nixpkgs packages and NixOS options. No APT, snapd or Ubuntu service cleanup. GitHub CLI and Tailscale come from Nixpkgs. |
| Kernel repository, firmware, GRUB maintenance, needrestart and unattended app upgrades | NixOS kernel and redistributable firmware, systemd-boot, limited boot entries, reviewed input refreshes and generation rollback. Hardware-specific quirks belong in host modules. |
| Privileged first-boot package downloads and passwordless sudo | Prebuilt tools, direct commands, `nix run`, `nix shell` and project `nix develop`. A separate human operator supplies the sudo password except for the deployment check above. |
| Agent setup and Bash hooks | Bash, Codex and OpenCode, a systemd user service, root-maintained guidance and per-session display commands. Claude Code is an opt-in unfree package. |
| T3 Code and update timers | Checksum-verified upstream installer, `nix-ld` on Linux and native `t3 update` with optional version pin. A restart is explicit for manual updates. |
| Node managers, pnpm, Bun, Vite+, Python, pip, Go, Rust and build-essential | Node, pnpm, Python and uv in the portable set. Bun, Go, Rust, Cargo, GCC, Make and pkg-config on the appliance. Use a project flake or lockfile for alternate runtimes, Vite+, Pillow and other dependencies. |
| Git, git-lfs, gh, fd-find, ripgrep, jq, tmux and developer utilities | Portable CLI tools plus appliance packages for profiling, media, DNS, Git inspection and usage reporting. See the actual [package lists](../nix/tools/default.nix). |
| Chrome apt repo, Playwright library lists, fonts and Ubuntu sandbox exceptions | Nixpkgs Chromium and its dependency closure. Keep sandboxing on. Pin Playwright and compatible browser builds in the project dev shell. |
| Per-agent desktops, screen sharing and GUI hooks | `t3os screen` creates a temporary Xvfb display. `--share` adds Openbox and TigerVNC through an account-private Unix socket. [The persistent desktop](streaming.md) runs Xvnc for VNC and shares it with Sunshine for Moonlight video, audio and app shortcuts. |
| Netplan, networkd dispatcher, Avahi, chrony and Wi-Fi hooks | NetworkManager with Wi-Fi power saving disabled on the appliance, Avahi discovery and NixOS time synchronization. Hardware-specific Wi-Fi fixes stay local to each host. |
| SSH drop-ins, nftables rules and Tailscale join scripts | Key-only SSH, NixOS firewall and optional target-specific Tailscale login. T3 binds loopback. LAN and tailnet clients use explicit forwarding or reviewed firewall rules. |
| XFS workspace and separate T3 data, disk-backed temporary space | XFS home and T3 volumes, ext4 root, disk-backed `/tmp` and compressed zram swap. LUKS2 is optional for all three data volumes. |
| Login limits, inotify, sleep prevention, panic and watchdog units | PAM and systemd file descriptor limits, NixOS watcher and map-count defaults, logind and sleep settings, panic reboot and systemd watchdog when hardware supports it. No custom connectivity reboot loop. |
| Desktop installer, laptop battery cap, CPU policy, vendor drivers and console artwork | Portable Nix for existing desktops. Use explicit hardware roles for battery, CPU and vendor workarounds. The live console uses standard NixOS tools. |
| Installation ping and remote access helpers | No project install ping. Managed T3 Code telemetry is disabled through its environment. Third-party tools and network services have their own behavior. |

The hosted GitHub Actions runner uses Ubuntu to run Nix checks. The boot
media and installed operating system are built entirely from NixOS modules.

## Private and shared screens

The [shared workspace](streaming.md) starts at boot. VNC and Moonlight
control the same Xvnc display over Tailscale. `t3os desktop COMMAND` opens
an app there. The service runs as the agent and can be stopped independently
of T3 Code. It checks that Openbox owns the display, tint2 is visible and
Sunshine requires authentication before reporting ready.

On Linux, `t3os screen COMMAND` creates a private 1440×900 display for the
lifetime of a command. There is no global `DISPLAY`. For several commands
on the same display use `t3os screen bash`. Displays separate sessions
within one account. Processes sharing the same UID still share trust.

To let an operator watch or interact, run the following in an agent session.

```sh
t3os screen --share xterm
```

Use the printed socket path while the command runs. On a Linux workstation
with SSH and TigerVNC, create a private local directory and forward the remote
socket. Replace the sample socket path with the one from this session.

```sh
viewer_dir=$(mktemp -d)
ssh -N -o ExitOnForwardFailure=yes \
  -L "$viewer_dir/view:/tmp/t3os-screen.EXAMPLE1/view" agent@atlas.local &
forward=$!
# Once the socket exists, open the viewer.
nix shell nixpkgs#tigervnc --command vncviewer "$viewer_dir/view"
kill "$forward"
rm -f "$viewer_dir/view"
rmdir "$viewer_dir"
```

[OpenSSH stream forwarding](https://man.openbsd.org/ssh.1) and Unix socket
permissions provide access control. [TigerVNC](https://tigervnc.org/doc/x0vncserver.html)
listens on the private socket only, with clipboard synchronization disabled
and no separate VNC password. Never publish this socket to TCP. Closing the
application ends sharing and removes the remote socket.

## Where to extend this design

| Need | Next design choice |
| --- | --- |
| Several machine types | Add small role modules for builders, GPU machines or laptops. Keep generated hardware and state versions host-specific. |
| Larger rollouts | Coordinate the existing per-machine deployment policies in waves with application-level health monitoring. |
| Unattended encrypted reboots | Evaluate hardware-backed unlock, boot integrity and recovery on the target hardware. Current LUKS2 installs require console access. |
| Higher availability on unreliable networks | Monitor network health first. Bound retries and test recovery per hardware model before enabling automatic resets. |
| Several simultaneous desktops | Add separate systemd scopes and displays, memory limits and idle cleanup. The current Sunshine host has one shared agent display. |
| Strict isolation between agents | Run separate accounts, VMs or separate machines. A shared account gives its projects access to the same files and credentials. |
