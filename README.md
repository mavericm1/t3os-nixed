# T3OS Nixed

A NixOS agent workstation and a portable Nix toolset, inspired by
[pingdotgg/t3os](https://github.com/pingdotgg/t3os). This is an independent
implementation. The live image installs NixOS. The portable package works
inside an existing Nix environment.

An agent tries the command already on the machine first. If the tool is
missing or the version is wrong, it can call Nixpkgs, open a temporary
shell or use the project's dev shell. A system requirement can become a
reviewed fleet PR. The agent account has no sudo access.

With a fleet URL and GitHub access, `agent` can [propose its own
enrollment](docs/fleet.md#self-enrollment-as-agent) using `t3os-fleet enroll`
and `t3os-fleet enroll --publish`. GitHub builds changed hosts and shows
configuration differences. Deployments start in manual mode. After one
trusted setup, individual machines can [pull approved merges](docs/deployment.md)
for a live trial or their next boot.

**Running a private fleet on one GitHub account?** See the
[SSH deployment diagram](docs/signed-deployments.md#how-a-change-reaches-a-host).
Choose **Fleet → Signing** on a trusted workstation to set up a public key
and a SOPS-encrypted reader for each host. Keep the private key on that
workstation. After setup, [preview and sign a checked merge](docs/signed-deployments.md#approve-a-merged-change)
for one host, then extend the same revision to the fleet with `--all`.
After signing, answer **y** to check those hosts over SSH immediately.
Updated hosts accept one confirmation without per-host sudo passwords.
For a later check, use [Fleet → Check now](docs/deployment.md#check-now-from-a-workstation).

## Pick a starting point

Open the terminal menu from a workstation with Nix. No checkout is required.

```sh
nix run github:mavericm1/t3os-nixed#manage
```

* On Linux, **ISO → Write USB** [writes a bootable stick](docs/installer.md#write-or-update-a-usb-stick-on-linux)
  and verifies it. Answer the setup questions now or use a generic installer.
  **ISO → Update USB** puts your existing profile on a new T3OS Nixed base
  without retyping credentials. **Both actions erase the selected USB drive.**
* **ISO → Download** fetches and verifies a [release](https://github.com/mavericm1/t3os-nixed/releases).
  **Build** compiles the generic live image. **Customize** prepares a
  [private installer](docs/custom-iso.md) with your login, fleet repository URL,
  SSH public keys, Tailscale and encryption choices. You can also include
  [Wi-Fi settings](docs/custom-iso.md#preset-wi-fi) and GitHub access in an
  encrypted profile. **Refresh** keeps your profile on a newer installer.
* Boot the stick or assembled ISO and run `sudo t3os-install` for the guided install.
  **Confirmation erases the entire selected disk, including existing partitions.**
  Use x86-64 UEFI and a writable, unmounted disk of at least 60 GB.
  You can [join Wi-Fi](docs/installer.md#wi-fi-during-installation) and
  choose whether the machine should reconnect after reboot.
  VirtIO SCSI works with hotplug enabled. Optional LUKS2
  requires a console unlock before SSH works on each boot. See the
  [USB guide](docs/installer.md) before flashing.
* On the installed machine, run `t3os-manage` as your chosen administrator.
  Use **Host** for network settings, GitHub access and T3 Code updates,
  **Share** for [VNC and Moonlight](docs/streaming.md), and **Enroll**
  or **Fleet** for [reviewed changes](docs/fleet.md). Add `--console` to
  either menu command for line-based prompts.

Already booted your first VM? [Create a fleet, enroll the VM and deploy
your first update](docs/first-fleet.md). Leave `/etc/nixos` owned by root.
For Proxmox, enable **Options → QEMU Guest Agent** and fully shut down and
start the VM. The installed service starts when it sees the guest channel.
[Hardware detection](docs/hardware.md) covers secondary GPUs, Intel virtual
functions and bringing an existing machine into the fleet.

For just the portable tools, run either of these commands.

```sh
nix run github:mavericm1/t3os-nixed -- doctor
nix shell github:mavericm1/t3os-nixed#portable
```

| Goal | From this checkout |
| --- | --- |
| Try the tools without a persistent installation | `nix shell .#portable` |
| Inspect the profile | `nix run .# -- doctor` and `nix run .# -- guide` |
| Enter a dev shell | `nix develop` |
| [Create a private fleet and understand the arguments](docs/fleet.md#what-the-initializer-arguments-mean) | `nix run .#init-fleet -- ../my-fleet https://github.com/example-org/my-fleet github:mavericm1/t3os-nixed` |
| [Prepare signed deployments](docs/signed-deployments.md) | `nix run .#fleet -- setup-signing atlas --repo example-org/my-fleet` |
| [Preview an approval](docs/signed-deployments.md#approve-a-merged-change) after setup | `nix run .#fleet -- approve atlas --preview` or `nix run .#fleet -- approve --all --preview` |
| [Check for approved updates now](docs/deployment.md#check-now-from-a-workstation) | `nix run .#fleet -- check-now atlas` or `nix run .#fleet -- check-now --all` |
| Write a bootable USB stick on Linux | `nix run .#manage -- --usb` |
| Update a stick and keep its installer profile | `nix run .#manage -- --update-usb` |
| Build the generic ISO for a VM or other writer | `nix build .#iso --out-link result-iso` |
| Launch TigerVNC Viewer or Moonlight | `nix run .#vncviewer` or `nix run .#moonlight` |
| List Linux display adapters and test VA-API encoding | `nix run .#hardware -- --check` |
| Test an encrypted offline install in a disposable UEFI VM | `nix run .#test-iso -- --personalized --scsi --tailscale` |
| Test activation, rollback and a real reboot | `nix build --no-link .#test-deployment` |

Use a recent [Nix with flakes and nix-command enabled](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-flake).
The portable outputs target x86-64 and ARM64 Linux and Apple Silicon macOS.
Windows users can use a Linux distribution under WSL2. Native Windows and
Intel macOS are outside this flake's supported platforms. Building the ISO
requires an x86-64 Linux builder.

New appliance installs give your chosen administrator **UID 1000** and
password-protected sudo. Enabling automatic or next-boot deployments
adds a [narrow exception for update checks](docs/deployment.md#check-now-from-a-workstation).
The separate `agent` account uses **UID 1001** and
can run project tools, T3 Code and a shared desktop without sudo. The fleet
configuration keeps these IDs on rebuilds.

## Share a desktop or app

The appliance starts a shared Openbox desktop at boot. **TigerVNC and
Moonlight can view and control the same session at once.** Closing a
viewer leaves your work open. As the administrator, run `t3os-manage`
and choose **Share → Connect** for direct Tailscale addresses and
**Share → Access** for credentials. No SSH forwarding is required.

The default firewall allows remote desktop access only on `tailscale0`.
Connect both devices to your tailnet. Replace the example IP below with
the host's Tailscale IPv4 address. For Moonlight, open
`https://100.101.102.103:47990` and approve the client's PIN in Sunshine.

```sh
nix run github:mavericm1/t3os-nixed#vncviewer -- 100.101.102.103::5900
nix run github:mavericm1/t3os-nixed#moonlight
```

Both clients have the agent's privileges. Moonlight offers Desktop,
Terminal, Chromium and, when enabled, T3 Code. Sunshine tries hardware
H.264 encoding on render devices, preferring Intel, then falls back to
software. Use **Host → Graphics** to check the encoder. See
[access, reconnects and custom apps](docs/streaming.md).

## Use this repository as a flake input

Use `github:mavericm1/t3os-nixed` and commit the consuming `flake.lock`
to pin the selected revision. For a local snapshot, use `path:./t3os-nixed`
and include the distribution in that directory.

```nix
{
  inputs.t3os.url = "github:mavericm1/t3os-nixed";

  outputs = { t3os, ... }: {
    nixosConfigurations = t3os.lib.mkFleet {
      common = [ ./common.nix ];
      hosts = {
        atlas = ./hosts/atlas;
        nova = ./hosts/nova;
      };
    };
  };
}
```

Each host module supplies its hardware, boot loader, filesystems, initial
`system.stateVersion`, `t3os.adminUser` and the SSH public key for that login.
The installer generates these files. The [fleet starter](templates/fleet/flake.nix) discovers host
directories automatically.

Operators can [extend the managed agent guide](docs/fleet.md#agent-instructions)
in the private fleet. Put shared Markdown in `instructions/fleet.md` and
machine-specific notes in `instructions/hosts/<hostname>.md`. Each deployment
combines the pinned OS guide with the applicable files.

| Output | What it changes |
| --- | --- |
| `packages.<system>.portable` | Commands on PATH. `nix profile add .#portable` makes the profile persistent for the current user. |
| `homeModules.default` | Import in Home Manager and enable `programs.t3os.enable` to add the tools and a guide in `$XDG_CONFIG_HOME/t3os`. |
| `nixosModules.default` | Import into an existing Linux host and set `t3os.enable = true` to create a dedicated account, managed instructions and a loopback T3 Code service. |
| `nixosModules.appliance` | Set `t3os.adminUser` to the human login. Adds that account, the agent module, SSH policy, network, firewall, workstation tools, management menu and the shared desktop. |
| `lib.mkFleet` | Composes the appliance and sops-nix with the inventory and shared modules. |
| `nixosModules.sops` | Exposes the same sops-nix module for an independently managed NixOS host. |

Use a **fresh, dedicated account** for the NixOS module. It manages the
ownership and permissions of the agent's home and instruction directories.
Keep existing personal accounts on the portable or Home Manager path.

For example, add the following module to an existing NixOS flake with
`t3os` in scope. The appliance's networking, operator and disk choices are
separate from this module.

```nix
{
  imports = [ t3os.nixosModules.default ];
  t3os = {
    enable = true;
    user = "agent";
    fleet.repository = "example-org/my-fleet";
    server.enable = true;
  };
}
```

For a user-only configuration, import `t3os.homeModules.default` in Home
Manager and set `programs.t3os.enable = true;`. Neither the Home Manager
module nor the portable shell creates system accounts, SSH listeners or
system services. The portable guide has a read-only store target. A host
administrator must enforce any policy on a user-controlled home directory.

## T3 Code

Nix provides the commands and Linux compatibility libraries. The upstream
[installer](https://github.com/pingdotgg/t3code/blob/05565107229ae43017a12f14cdb3efe22280bfb9/scripts/install.sh)
installs the actual T3 Code CLI under the current user's home. The appliance
starts it on `127.0.0.1:3773` when online. An offline install still boots.

In `automatic` and `next-boot` deployment modes, scheduled fleet checks
and **Fleet → Check now** also update T3 Code by default. The server
only switches versions when idle. Connected clients and work still
running after disconnect block the restart. [Configure updates or opt
out](docs/updates.md#automatic-t3-code-updates).

```sh
# On a portable profile, opt in as your regular user.
t3os install-t3

# Update the installed CLI without restarting the managed server.
t3os update-t3

# On an appliance, schedule an interruption and run this from another session.
ssh agent@atlas.local t3os update-t3 --restart
```

The OS distribution has its own update path. For a published flake input,
`nix run .#fleet -- update example-org/my-fleet --publish` evaluates the
fleet and proposes a lockfile update. It never deploys a machine.
See [updates and rollback](docs/updates.md) for local snapshots, version pins
and how to avoid interrupting sessions.

Installed appliances run [Nix garbage collection](docs/updates.md#automatic-nix-garbage-collection)
every 15 days by default. Each run keeps eight system generations including
the current one, then reclaims unreferenced store paths.

## Operating the fleet

1. [Download or build](docs/installer.md) a reusable, credential-free USB, or [personalize a private copy](docs/custom-iso.md).
2. [Create a fleet and enroll the host](docs/fleet.md) with a review PR.
3. [Add secrets](docs/secrets.md) using per-machine age identities and SOPS.
4. [Review and deploy](docs/fleet.md#deploy-one-reviewed-host) a single machine before rolling out further.
5. Optionally [enable reviewed deployment](docs/deployment.md) on each machine that should follow approved merges.

The [architecture and Ubuntu conversion map](docs/architecture.md) records
the design choices, coverage and open work. See [verification](docs/verification.md)
for the tests and the boundaries of the VM results.
