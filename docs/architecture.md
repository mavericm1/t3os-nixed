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
  │     └── appliance module ── operator, networking and workstation policy
  │           ├── live image ── two prebuilt first-boot systems
  │           └── mkFleet ── sops-nix + common modules + each host module
  └── fleet tools ── public enrollment, settings PRs, updates and SOPS

Machine ── public hardware and recipients ──> enrollment PR
Agent ── restricted settings or input refresh ──> review PR
Operator ── reviewed fleet commit ──> one NixOS generation per target
```

* [The flake](../flake.nix) pins Nixpkgs 26.11 and sops-nix. Both use the
  same Nixpkgs revision. The appliance config and fleet operator tooling
  consume the same [tool definitions](../nix/tools/default.nix).
* A [source allowlist](../nix/source.nix) makes a small local input for
  air-gapped installation and unpublished fleets. Do not put secrets or
  private inventory inside the distribution source directories.
* The [live system](../installer/live.nix) contains two closures from the
  same appliance configuration, with Tailscale off and on. Most store
  paths are shared. No network build, credential or hardware-specific
  target derivation is required to install.
* The [installer](../installer/install.py) uses the chosen closure for a
  generic first boot. It records hardware and public identity locally.
  The fleet receives that record through a PR. A reviewed rebuild takes
  over from the bootstrap, including declarative SSH access.
* The [fleet library](../nix/fleet.nix) is usable without the template.
  Pass modules in `common`, a hostname-to-module attribute set in `hosts`
  and optional `specialArgs`. The [starter](../templates/fleet/flake.nix)
  adds directory discovery and restricted JSON settings for agent proposals.

## What replaces Ubuntu

| Upstream responsibility | NixOS implementation and scope |
| --- | --- |
| Ubuntu Server download, squashfs package layer and custom GRUB entry | NixOS minimal installer module, Nix store closures and a hybrid ISO built by `nix build .#iso`. The install path requires UEFI. |
| Subiquity autoinstall, cloud-init, early and late scripts | A console wizard with exact confirmation, `systemd-repart`, `nixos-install --system` and `nixos-generate-config`. No unattended wipe path. |
| Custom ISO per user, password hash, keys and network credentials | Reusable media. Keys and local credentials are generated or entered on the target. Public records can be reviewed after installation. |
| APT sources, dpkg, PPAs, release layer, snap removal, kdump exclusions | Pinned Nixpkgs packages and NixOS options. No APT, snapd or Ubuntu service cleanup. GitHub CLI and Tailscale come from Nixpkgs. |
| Kernel repository, firmware, GRUB maintenance, needrestart and unattended app upgrades | NixOS kernel and redistributable firmware, systemd-boot, limited boot entries, reviewed input refreshes and generation rollback. Hardware-specific quirks belong in host modules. |
| Privileged first-boot package downloads and passwordless sudo | Prebuilt tools, direct commands, `nix run`, `nix shell` and project `nix develop`. A separate human operator supplies the sudo password. |
| Agent setup and Bash hooks | Bash, Codex and OpenCode, a systemd user service, root-maintained guidance and per-session display commands. Claude Code is an opt-in unfree package. |
| T3 Code and update timers | Checksum-verified upstream installer, `nix-ld` on Linux and native `t3 update` with optional version pin. A restart is explicit for manual updates. |
| Node managers, pnpm, Bun, Vite+, Python, pip, Go, Rust and build-essential | Node, pnpm, Python and uv in the portable set. Bun, Go, Rust, Cargo, GCC, Make and pkg-config on the appliance. Use a project flake or lockfile for alternate runtimes, Vite+, Pillow and other dependencies. |
| Git, git-lfs, gh, fd-find, ripgrep, jq, tmux and developer utilities | Portable CLI tools plus appliance packages for profiling, media, DNS, Git inspection and usage reporting. See the actual [package lists](../nix/tools/default.nix). |
| Chrome apt repo, Playwright library lists, fonts and Ubuntu sandbox exceptions | Nixpkgs Chromium and its dependency closure. Keep sandboxing on. Pin Playwright and compatible browser builds in the project dev shell. |
| Per-agent desktops, screen sharing and GUI hooks | `t3os screen` creates an isolated Xvfb display. `--share` adds Openbox and TigerVNC through an account-private Unix socket. Upstream persistent spaces, desktop MCP tools and themed panel remain future work. |
| Netplan, networkd dispatcher, Avahi, chrony and Wi-Fi hooks | NetworkManager with Wi-Fi power saving disabled on the appliance, Avahi discovery and NixOS time synchronization. Hardware-specific Wi-Fi fixes stay local to each host. |
| SSH drop-ins, nftables rules and Tailscale join scripts | Key-only SSH, NixOS firewall and optional target-specific Tailscale login. T3 binds loopback. LAN and tailnet clients use explicit forwarding or reviewed firewall rules. |
| XFS workspace and separate T3 data, disk-backed temporary space | XFS home and T3 volumes, ext4 root, disk-backed `/tmp` and compressed zram swap. Worktrees and caches on home can share blocks. |
| Login limits, inotify, sleep prevention, panic and watchdog units | PAM and systemd file descriptor limits, NixOS watcher and map-count defaults, logind and sleep settings, panic reboot and systemd watchdog when hardware supports it. No custom connectivity reboot loop. |
| Desktop installer, laptop battery cap, CPU policy, vendor drivers and console artwork | Portable Nix for existing desktops. Use explicit hardware roles for battery, CPU and vendor workarounds. The live console uses standard NixOS tools. |
| Installation ping and remote access helpers | No project install ping. Managed T3 Code telemetry is disabled through its environment. Third-party tools and network services have their own behavior. |

The hosted GitHub Actions runner uses Ubuntu to run Nix checks. The boot
media and installed operating system are built entirely from NixOS modules.

## Private and shared screens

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
| Larger rollouts | Use a trusted deployment controller with canary groups, explicit health checks and rollback. Prefer pull-based activation for machines behind NAT. |
| Stronger protection against physical theft | Add a separately tested LUKS layout and choose between attended unlock and hardware-backed unlock. Design recovery before enabling unattended boots. |
| Higher availability on unreliable networks | Monitor network health first. Bound retries and test recovery per hardware model before enabling automatic resets. |
| Long-lived agent desktops | Add per-session systemd user scopes, bounded memory and idle cleanup around the current private display backend. |
| Strict isolation between agents | Run separate accounts, VMs or separate machines. A shared account gives its projects access to the same files and credentials. |
