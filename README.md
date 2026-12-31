# T3OS Nixed

A NixOS agent workstation and a portable Nix toolset, inspired by
[pingdotgg/t3os](https://github.com/pingdotgg/t3os). This is an independent
implementation. The live image installs NixOS. The portable package works
inside an existing Nix environment.

An agent tries the command already on the machine first. If the tool is
missing or the version is wrong, it can call Nixpkgs, open a temporary
shell or use the project's dev shell. A system requirement can become a
reviewed fleet PR. The agent account has no sudo access.

## Pick a starting point

Try the published flake without cloning the repository.

```sh
nix run github:mavericm1/t3os-nixed -- doctor
nix shell github:mavericm1/t3os-nixed#portable
```

| Goal | From this checkout |
| --- | --- |
| Try the tools without a persistent installation | `nix shell .#portable` |
| Inspect the profile | `nix run .# -- doctor` and `nix run .# -- guide` |
| Enter a dev shell | `nix develop` |
| Generate a private fleet repository locally | `nix run .#init-fleet -- ../my-fleet example-org/my-fleet github:mavericm1/t3os-nixed` |
| Build the live USB image | `nix build .#iso --out-link result-iso` |
| Test an offline install in a disposable UEFI VM | `nix run .#test-iso -- --tailscale` |

Use a recent [Nix with flakes and nix-command enabled](https://nix.dev/manual/nix/stable/command-ref/new-cli/nix3-flake).
The portable outputs target x86-64 and ARM64 Linux and Apple Silicon macOS.
Windows users can use a Linux distribution under WSL2. Native Windows and
Intel macOS are outside this flake's supported platforms. Building the ISO
requires an x86-64 Linux builder.

The installer supports UEFI and a blank internal disk of at least 60 GB.
**Installation repartitions the entire confirmed disk and leaves it
unencrypted.** Booting the image does not start an installation. Read the
[USB guide](docs/installer.md) before writing anything.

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
`system.stateVersion` and operator SSH public key. The installer generates
these files. The [fleet starter](templates/fleet/flake.nix) discovers host
directories automatically.

| Output | What it changes |
| --- | --- |
| `packages.<system>.portable` | Commands on PATH. `nix profile add .#portable` makes the profile persistent for the current user. |
| `homeModules.default` | Import in Home Manager and enable `programs.t3os.enable` to add the tools and a guide in `$XDG_CONFIG_HOME/t3os`. |
| `nixosModules.default` | Import into an existing Linux host and set `t3os.enable = true` to create a dedicated account, managed instructions and a loopback T3 Code service. |
| `nixosModules.appliance` | Enables that module and adds the operator account, SSH policy, network, firewall, workstation tools and power settings. |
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

## Operating the fleet

1. [Build and install](docs/installer.md) from a reusable, credential-free USB.
2. [Create a fleet and enroll the host](docs/fleet.md) with a review PR.
3. [Add secrets](docs/secrets.md) using per-machine age identities and SOPS.
4. [Review and deploy](docs/fleet.md#deploy-one-reviewed-host) a single machine before rolling out further.

The [architecture and Ubuntu conversion map](docs/architecture.md) records
the design choices, coverage and open work. See [verification](docs/verification.md)
for the tests and the boundaries of the VM results.
