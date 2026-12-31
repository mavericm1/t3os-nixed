# A fleet with reviewed changes

Keep the OS distribution and the private fleet in separate repositories.
The OS flake supplies modules and trusted tools. Your fleet pins a version
and owns the inventory, roles, network policy, encrypted secrets and review
rules. GitHub is the review point. A merge does not contact any machine.

## Create the private fleet

Start with an empty private GitHub repository you control. Replace
`example-org/my-fleet` with its name. Choose one of these commands.

```sh
# Track the published distribution with a reviewed lockfile.
nix run github:mavericm1/t3os-nixed#init-fleet -- ../my-fleet example-org/my-fleet github:mavericm1/t3os-nixed

# Alternatively, include a source snapshot from a local OS checkout.
nix run .#init-fleet -- ../my-fleet example-org/my-fleet
```

The helper requires a new local directory. It creates the `main` branch,
sets the HTTPS origin, writes shared policy, generates the lock and stages
the files. It performs no GitHub write. Review the staged content, especially
the registry of maintainers and repository settings you choose to add.

```sh
cd ../my-fleet
git diff --cached --stat
git commit -m "Initialize the private NixOS fleet"
git push -u origin main
```

The starter uses the following structure.

```text
flake.nix                         automatic inventory and OS input
flake.lock                        selected OS and transitive input revisions
common.nix                        shared operator policy
hosts/atlas/default.nix           host policy and imports
hosts/atlas/hardware-configuration.nix
hosts/atlas/machine.nix           boot and storage policy
hosts/atlas/operator.pub          public SSH access
hosts/atlas/age.pub               public host recipient
hosts/atlas/secrets.yaml          optional SOPS ciphertext
operators.age                     optional public recovery recipients
settings.nix                      operator-owned interpreter for agent settings
settings/fleet.json               fleet-wide settings proposed by agents
settings/hosts/atlas.json         optional per-host overrides
t3os-nixed/                       only for a locally copied distribution
```

Every direct child directory of `hosts/` becomes one machine. Keep reusable
role modules outside that directory, for example `roles/builder.nix`.
Import a role in the relevant host's `imports` list or use `common.nix`
for the whole fleet. Retain the original `system.stateVersion` when updating.

## Protect the repository before granting agent access

* Require PRs, human review, stale-review dismissal and the evaluation check
  on `main`. Block direct pushes, force pushes, deletion and bypass by agent
  accounts. Use [branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
  and require operator approval for sensitive paths with
  [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners).
* On plans that support [push rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets),
  restrict changes to `.github/`, `t3os-nixed/`, `hosts/`, `roles/`, Nix
  modules, scripts, instructions and operator recipients to operators.
  Allow agent branches only for the JSON settings and reviewed lock updates.
  Allow the human enrollment and distribution maintenance identities to
  write their required paths.
* Give each machine a distinct, revocable identity. For automated proposals,
  use a fine-grained repository credential scoped to the fleet alone with
  contents and pull requests read/write. Keep administration, Actions,
  workflow editing, approvals, SSH deployment and operator credentials off
  the agent account. [Provision the token at runtime](secrets.md#proposal-credential).
* The starter uses read-only `pull_request` CI, a non-persistent checkout,
  pinned actions and no deployment secrets. It evaluates the locked fleet
  with import-from-derivation disabled. Set the Actions repository variable
  `T3OS_AGENT_LOGINS` to a JSON array such as `["atlas-bot","nova-bot"]`
  so the commit scope check also applies when those authors use other branch
  names. The check always covers `t3os/agent-*` and `t3os/refresh-lock-*`.
  Avoid privileged self-hosted runners
  for untrusted PRs. A successful evaluation cannot establish that code is
  safe. Read the diff before approving it.

The CLI makes frozen files read-only in agent checkouts and checks every
commit being submitted. An account that owns a local clone can still use
other Git commands. Server-side rules are required to constrain that
account. If those controls are unavailable, keep repository write credentials
with the operator and review changes locally.

## Enroll a machine

Prefer running from an operator workstation with a trusted clone of the
fleet. Authenticate the GitHub CLI there, ensure the machine is reachable,
and verify its SSH fingerprint against the installation console.

```sh
gh auth login --hostname github.com --git-protocol https --web
nix run .#fleet -- enroll example-org/my-fleet atlas
nix run .#fleet -- enroll example-org/my-fleet atlas --publish
```

By default, the helper reads the record over SSH as `operator@atlas.local`.
Use `--address 192.0.2.10` or a tailnet hostname if discovery is unavailable.
For a non-default branch, use `--base BRANCH` and set `t3os.fleet.baseBranch`
in `common.nix`.

Alternatively, run this as `operator` on the new machine after GitHub login.
The repository comes from the installer prompt.

```sh
t3os-fleet enroll
t3os-fleet enroll --publish
```

Each invocation uses a fresh clone under `~/Code/fleet-changes`. The first
is a preview. The second re-reads the machine and opens the enrollment PR
with [GitHub CLI](https://cli.github.com/manual/gh_pr_create). It refuses an
existing host name. It stages only `default.nix`, `machine.nix`,
`hardware-configuration.nix`, `operator.pub` and `age.pub`. It never copies
the private age identity, SSH host keys, Tailscale state or a full `/etc`.

Read the actual PR. Match the SSH public key, age fingerprint, disk UUIDs,
hostname and Tailscale choice to the machine. Review all imported Nix code
as privileged configuration. After merging, the fleet checkout becomes
the source for further rebuilds. The installed `/etc/nixos` remains an
offline recovery snapshot.

## Agent workflow

1. Try the intended command in the current environment, e.g. `rg pattern src`.
   For side effects, check availability first. Debug ordinary failures in place.
2. For a missing or unsuitable tool use `nix run nixpkgs#ripgrep -- pattern src`,
   `nix shell nixpkgs#ripgrep nixpkgs#fd` or `nix develop` in a trusted project.
   Pin dependencies used by the project in its own development environment.
3. Only propose a fleet change if those approaches cannot satisfy the
   requirement. Use a host-specific setting first. A missing executable is
   insufficient grounds for a PR.

Example for a diagnosed host-wide file watcher limit, as the agent on an
enrolled machine with GitHub access.

```sh
t3os-fleet start watch-limit
# Enter the isolated checkout printed by the command.
# Edit settings/hosts/atlas.json, preserving any other keys.
git add -- settings/hosts/atlas.json
git diff --cached
git commit -m "Raise the file watcher limit on atlas"
t3os-fleet check
t3os-fleet submit \
  --why "The running kernel limits watchers across processes. A dev shell cannot raise it." \
  --scope "Only atlas. Include the measured limit, failure and evaluation result here." \
  --rollback "Revert this change and switch atlas to its prior generation."
```

The example file could contain the following after verifying the machine's
current limit.

```json
{ "sysctl": { "fs.inotify.max_user_watches": 1048576 } }
```

Only `settings/fleet.json` and `settings/hosts/<enrolled-name>.json` are
accepted by `submit`. [The schema](../templates/fleet/settings.nix) permits
service enable flags, numeric sysctls and TCP/UDP port lists. The local
values override the matching fleet keys. Opening a firewall port can expose
a service to every reachable interface. Request only the required scope.
Operators handle other settings, instructions, role definitions and scripts.

The agent account reads `/etc/t3os/fleet.json`. A portable user can supply
`~/.config/t3os/fleet.json` with `{"repository":"example-org/my-fleet","baseBranch":"main"}`
and authenticate `gh`. The local helper checks the remote, branch ancestry,
committed paths, clean tree and evaluated inventory. It pushes the checked
commit to a proposal branch. It never approves, merges or deploys.

## Deploy one reviewed host

Use a clean, trusted checkout of the merged fleet on an operator workstation.
Check the target's SSH fingerprint. Verify the desired hostname and generation
before continuing. These commands use recent `nixos-rebuild` with the NixOS
machine as both builder and target, so the operator does not need to be a
trusted Nix user.

```sh
git switch main
git pull --ff-only
nix run .#fleet -- check
nixos-rebuild boot --flake .#atlas \
  --build-host operator@atlas.local --target-host operator@atlas.local \
  --sudo --ask-sudo-password
ssh -t operator@atlas.local sudo systemctl reboot
```

Use `boot` for first adoption. The bootstrap uses GPT partition labels.
The reviewed hardware configuration uses UUIDs. Switching live between
these two descriptions can attempt to remount a busy filesystem. Retain
physical console access for the first reboot.

After boot, check SSH, `systemctl --failed`, the agent's `t3os doctor` and
the expected secret owners. For later changes run the same rebuild command
using `test` for temporary activation, then `switch` to persist if healthy.
Use `boot` again for kernel or filesystem changes. Roll out to one canary,
then advance the rest in small batches. Never rebuild a production host
straight from a PR branch.
