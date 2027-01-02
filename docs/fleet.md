# A fleet with reviewed changes

Keep the OS distribution and the private fleet in separate repositories.
The OS flake supplies modules and trusted tools. Your fleet pins a version
and owns the inventory, roles, network policy, encrypted secrets and review
rules. GitHub is the review point. Deployment is manual by default.
Opted-in machines [pull approved merges](deployment.md) on their own schedule.
For a private fleet with a single GitHub identity, start with
[SSH-signed approvals](signed-deployments.md) from a trusted workstation.

If you have a running VM and an empty repository, follow the
[first fleet walkthrough](first-fleet.md) from that VM. It covers the
initial push, enrollment, first reboot and a reversible example change.

## Use the management menu

Run `nix run github:mavericm1/t3os-nixed#manage` on your workstation or
`t3os-manage` as your administrator on an installed host. Use arrow keys
and Enter to choose an item and Esc to go back. Add `--console` for numbered
menus. The workstation menu includes **Enroll**, **Fleet** and **ISO**.
The host adds **Host** for local settings and **Share** when streaming is
enabled. Privileged actions ask for sudo individually.

## Create the private fleet

Start with an empty private GitHub repository you control. Choose
**Fleet → Create** and paste its URL, such as `https://github.com/example-org/my-fleet`.
Fleet creation, configuration, enrollment, updates and ISO customization
accept the repository's HTTPS URL, its SSH clone address or `OWNER/REPO`.
Use the repository root without credentials, branch names or file paths.
Fleet records store `OWNER/REPO` and Git uses an HTTPS remote.

### What the initializer arguments mean

From this OS checkout, run the following command with your private
repository URL in place of `https://github.com/example-org/my-fleet`.

```sh
nix run .#init-fleet -- \
  ../my-fleet \
  https://github.com/example-org/my-fleet \
  github:mavericm1/t3os-nixed
```

| Part | What it does |
| --- | --- |
| `nix run .#init-fleet` | `.` selects the flake in the current directory. `#init-fleet` selects its fleet initializer. |
| `--` | Ends the Nix options. The initializer receives the arguments that follow, in order. |
| `../my-fleet` | **Local directory to create.** From `~/Code/t3os-nixed` this creates `~/Code/my-fleet`. Choose an unused path with an existing parent. |
| `https://github.com/example-org/my-fleet` | **Your private fleet.** Use the URL or `example-org/my-fleet`. This sets Git's `origin` and the destination for enrollment and configuration PRs. |
| `github:mavericm1/t3os-nixed` | **Optional OS source.** Keep this to use the published OS. The fleet's `flake.lock` pins the revision until you [update it](updates.md). Use `github:OWNER/REPO/REF` to select a particular branch or tag. |

The local directory and private GitHub repository can have different names.
If you omit the final argument, the initializer copies its OS source into
`my-fleet/t3os-nixed/`. This is useful for a self-contained fleet checkout.

Without a local OS checkout, run the initializer from GitHub. The first
flake reference selects the tool to run now. The last one selects the OS
your fleet will use.

```sh
nix run github:mavericm1/t3os-nixed#init-fleet -- \
  ../my-fleet https://github.com/example-org/my-fleet github:mavericm1/t3os-nixed
```

Use `nix run .#init-fleet -- --help` in the OS checkout for a quick reference.

### Review and publish your fleet

The helper creates the `main` branch,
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
instructions/fleet.md             optional agent instructions for every machine
instructions/hosts/atlas.md       optional agent instructions for atlas only
hosts/atlas/enrollment.json       machine data for self-enrolled hosts
hosts/atlas/default.nix           host policy and imports, optional with enrollment.json
hosts/atlas/hardware-configuration.nix
hosts/atlas/facter.json           filtered hardware data on newer installs
hosts/atlas/machine.nix           boot and storage policy
hosts/atlas/admin.pub             public SSH access
hosts/atlas/age.pub               public host recipient
hosts/atlas/deployment.nix        optional SSH approval and reader policy
hosts/atlas/deployment.yaml       optional host-only encrypted reader
hosts/atlas/secrets.yaml          optional SOPS ciphertext
hosts/atlas/preferences.json      optional settings from the administrator
operators.age                     optional public recovery recipients
preferences.nix                   interpreter for administrator preferences
settings.nix                      operator-owned interpreter for agent settings
settings/fleet.json               fleet-wide settings proposed by agents
settings/hosts/atlas.json         optional per-host overrides
t3os-nixed/                       only for a locally copied distribution
```

Self-enrollment uses `enrollment.json` in place of the three generated Nix
files. The OS input supplies the [trusted host module](../nix/enrolled-host.nix).
An administrator can add a `default.nix` beside that record for secrets and
local overrides. Every direct child directory of `hosts/` becomes one machine. Keep reusable
role modules outside that directory, for example `roles/builder.nix`.
Import a role in the relevant host's `imports` list or use `common.nix`
for the whole fleet. Retain the original `system.stateVersion` when updating.

### Account ownership

Starting with `v0.1.0-alpha.3`, fresh appliance installs assign UID 1000 to
`t3os.adminUser` and UID 1001 to the separate agent. Fleet configurations
declare the same IDs. The standalone host module leaves UID allocation to
the host. An update does not migrate older accounts or change the ownership
of their files. Check `id -u` and `id -u agent` before moving files or
sharing storage between machines installed with different versions.

## Agent instructions

Edit ordinary Markdown in your **private fleet checkout**. Each host reads
the T3OS guide from the pinned OS revision, then `instructions/fleet.md`,
then `instructions/hosts/<hostname>.md`. Use the inventory name, for example
`atlas` for `hosts/atlas/`. Missing or blank files add nothing. Either file
can be used alone. Keep the shared rules and host notes consistent.

For example, start with two new files and preview the combined guide.

```sh
mkdir -p instructions/hosts
printf '## Fleet\n\nRecord test results in every pull request.\n' > instructions/fleet.md
printf '## Atlas\n\nReserve GPU 0 for the desktop.\n' > instructions/hosts/atlas.md
git add -- instructions/fleet.md instructions/hosts/atlas.md
nix eval --raw --apply builtins.readFile \
  '.#nixosConfigurations.atlas.config.environment.etc."t3os/AGENTS.md".source'
```

Stage new files before previewing so the Git flake can see them. Keep
`instructions/` operator-owned. Agents cannot propose changes there through
the fleet helper. Anyone with repository or Nix store access may read these
files, so keep credentials and private keys out.

Review, merge and [deploy](deployment.md) the fleet change as usual. On
activation, `t3os guide` and all five managed home links use the new
`/etc/t3os/AGENTS.md`. Start a fresh session for agents that cache instructions.
To remove a section, delete its file and deploy the change. A system rollback
restores the previous guide along with the rest of that generation.

Existing starter fleets pick this up once their [OS input](updates.md)
includes the feature. No template replacement is needed. `mkFleet` looks for
`instructions/` beside the first path named `common.nix` in `common`.
For a custom layout, pass `instructionsDir = ./my-instructions;` to
`mkFleet`, or set it to `null` to disable discovery. Standalone NixOS
hosts can set `t3os.agentInstructionFiles` to an ordered list of paths.

## Protect the repository before granting agent access

* Require PRs, human review, stale-review dismissal and the **Fleet ready** check
  on `main`. Block direct pushes, force pushes, deletion and bypass by agent
  accounts. Use [branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
  and require operator approval for sensitive paths with
  [CODEOWNERS](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners).
* On plans that support [push rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets),
  restrict changes to `.github/`, `t3os-nixed/`, `roles/`, Nix
  modules, scripts, instructions and operator recipients to operators.
  Protect existing host records and administrator preferences. If enabling
  agent enrollment, allow the four new public files described below.
  Limit other agent work to JSON settings and reviewed lock updates.
  Allow the human enrollment and distribution maintenance identities to
  write their required paths.
* Give each machine a distinct, revocable identity. For automated proposals,
  use a fine-grained repository credential scoped to the fleet alone with
  contents and pull requests read/write. Keep administration, Actions,
  workflow editing, approvals, SSH deployment and operator credentials off
  the agent account. [Provision the token at runtime](secrets.md#proposal-credential).
* The starter uses read-only `pull_request` CI, a non-persistent checkout,
  pinned actions and no deployment secrets. It evaluates the locked fleet
  with import-from-derivation disabled, builds each changed host and
  reports selected settings and closure differences in the job summaries.
  Set the Actions repository variable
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
with the operator where possible and review changes locally.
[SSH approvals](signed-deployments.md) let you control deployment independently
of GitHub write access. They cannot prevent a writer from changing the
repository or deleting a branch. Keep a trusted backup of your fleet.

## Enroll a machine

### Self-enrollment as agent

On alpha.5 or newer media, enter the fleet repository URL during install.
Use the current fleet starter. An older private fleet needs the
[template updates](deployment.md#existing-fleet-repositories).
Arrange access using the agent's GitHub account or proposal credential.
From the installed `agent` account, run the preview, inspect it and then
publish when authorized.

```sh
t3os-fleet enroll
t3os-fleet enroll --publish
```

The helper reads the root-owned `/etc/t3os/enrollment` directory. It
can add exactly `enrollment.json`, `admin.pub`, `age.pub` and `facter.json`
under the local hostname, in one commit. It refuses existing entries,
alternate repos, remote hosts, branch overrides and `--prepare`. No
administrator token, SSH connection or sudo is required. The configured
repository is available before the first fleet rebuild. No PR opens
without `--publish`.

The helper cannot establish the machine's identity to GitHub on its own.
Compare the proposed SSH keys, age fingerprint, disk identifiers and
hardware against independent installation records. A host customized
after installation needs the administrator path below.

### Administrator enrollment

Choose **Enroll** and paste the private fleet repository URL. Run the menu
locally on the new machine or enter its hostname, username and address on
your workstation. Review the preview, then confirm to open a PR. A
[provisioned enrollment token](secrets.md#local-github-access) is used
only for a local enrollment matching the repository chosen at install time.

Prefer running from an operator workstation with a trusted clone of the
fleet. Authenticate the GitHub CLI there, ensure the machine is reachable,
and verify its SSH fingerprint against the installation console.

```sh
gh auth login --hostname github.com --git-protocol https --web
nix run .#fleet -- enroll example-org/my-fleet atlas --user mira
nix run .#fleet -- enroll example-org/my-fleet atlas --user mira --publish
```

Use the login chosen during installation in place of `mira`. The helper
connects to `atlas.local` and uses your SSH configuration or local username
if you omit `--user`.
Use `--address 192.0.2.10` or a tailnet hostname if discovery is unavailable.
For a non-default branch, use `--base BRANCH` and set `t3os.fleet.baseBranch`
in `common.nix`.

Alternatively, use your own login on the new machine. If you did not
provision GitHub access, first run `gh auth login`. The repository comes
from the installer prompt.

```sh
t3os-fleet enroll
t3os-fleet enroll --publish
```

Each invocation uses a fresh clone under `~/Code/fleet-changes`. The first
is a preview. The second re-reads the machine and opens the enrollment PR
with [GitHub CLI](https://cli.github.com/manual/gh_pr_create). It refuses an
existing host name. It stages only `default.nix`, `machine.nix`,
`hardware-configuration.nix`, `admin.pub`, `age.pub` and the filtered
`facter.json` when referenced by the record. It never copies
the private age identity, SSH host keys, Tailscale state or a full `/etc`.
If a host imports local modules, use
[`enroll --prepare`](hardware.md#enroll-a-customized-machine) to review
and adjust the staged copy before the first evaluation.

Read the actual PR. Match the SSH public key, age fingerprint, disk UUIDs,
hostname, `t3os.adminUser`, disk encryption and Tailscale choice to the
machine. Review imported Nix code as privileged configuration. After
merging, the fleet checkout becomes
the source for further rebuilds. The installed `/etc/nixos` remains an
offline recovery snapshot.

## Configure a host

Use **Fleet → Configure** with your administrator GitHub CLI login. Pick
the machine in the trusted fleet. The menu reads the evaluated configuration
and lets you change Tailscale, T3 Code, [streaming](streaming.md), startup,
hardware encoding, display size, trusted interfaces for VNC, Moonlight
and the Sunshine web console, and
[deployment mode](deployment.md). **Review** evaluates the
fleet and shows the diff. Confirm separately to publish the PR.

Only modified values are written to `hosts/<name>/preferences.json`.
**Reset** removes the host's saved overrides through the same review
process. An agent cannot submit this file through the proposal helper.
Define shared settings with `lib.mkDefault` in `common.nix` where hosts
may override them. Conflicting fixed assignments can fail evaluation.
Check that you will still have a working SSH route before changing the
tailnet or firewall.

## Agent workflow

1. Try the intended command in the current environment, e.g. `rg pattern src`.
   For side effects, check availability first. Debug ordinary failures in place.
2. For a missing or unsuitable tool use `nix run nixpkgs#ripgrep -- pattern src`,
   `nix shell nixpkgs#ripgrep nixpkgs#fd` or `nix develop` in a trusted project.
   Pin dependencies used by the project in its own development environment.
3. Only propose a fleet change if those approaches cannot satisfy the
   requirement. Use a host-specific setting first. A missing executable is
   insufficient grounds for a PR.

For example, suppose a project on `atlas` exhausted the kernel's inotify
watches. As the agent on the enrolled host, check the current per-user
limit. Only propose an increase if the measured limit is too low.

```sh
before=$(cat /proc/sys/fs/inotify/max_user_watches)
echo "$before"
```

With GitHub access configured, start a proposal.

```sh
t3os-fleet start watch-limit
```

In the same terminal, change into the directory printed after
`Isolated checkout`. Add this setting to `settings/hosts/atlas.json`,
preserving any existing keys.

```json
{ "sysctl": { "fs.inotify.max_user_watches": 1048576 } }
```

Review the staged change before committing.

```sh
git add -- settings/hosts/atlas.json
git diff --cached
```

Commit only the intended change and check the fleet.

```sh
git commit -m "Raise the file watcher limit on atlas"
t3os-fleet check
```

If the check passes, submit the proposal with the observed failure,
the affected host and a rollback plan.

```sh
t3os-fleet submit \
  --why "The project exhausted inotify watches. A dev shell cannot raise this kernel limit." \
  --scope "Only atlas, from $before to 1048576 watches per user. Fleet evaluation passed." \
  --rollback "Revert this PR and deploy the reviewed revert to atlas."
```

The agent hands the PR to the operator for review. For SSH deployments,
wait for checks, merge, then [preview and sign for Atlas](signed-deployments.md#approve-a-merged-change)
on the trusted workstation. Hosts configured for [GitHub reviews](deployment.md)
require independent approval before the merge. For a host in manual mode,
[deploy the reviewed revision](#deploy-one-reviewed-host).

After activation, the agent can confirm that the command below prints
`1048576` on Atlas and retry the operation that exhausted the watches.

```sh
cat /proc/sys/fs/inotify/max_user_watches
```

Only `settings/fleet.json` and `settings/hosts/<enrolled-name>.json` are
accepted by `submit`. The [settings guide](../templates/fleet/settings/hosts/README.md)
lists approved services, numeric sysctls, graphics and hardware choices,
streaming and network settings. For an Intel virtual function confirmed
to need Xe, an agent can propose `{"graphics":{"xeDeviceIds":["46a6"]}}`.
Check the selected driver in the PR and plan a reboot.
Local values override matching fleet keys. Opening a firewall port can expose
a service to every reachable interface. Request only the required scope.
Operators handle other settings, instructions, role definitions and scripts.

The agent account reads `/etc/t3os/fleet.json`, falling back to the
installer's `/etc/t3os/enroll-repository` before first deployment.
A portable user can supply
`~/.config/t3os/fleet.json` with `{"repository":"example-org/my-fleet","baseBranch":"main"}`
and authenticate `gh`.

`t3os-fleet check` evaluates each host's complete NixOS system output without
building it. This catches invalid options, including mount settings, before
the PR is opened. The submit helper repeats that check and verifies the
remote, branch ancestry, committed paths and clean tree. It pushes the
checked commit to a proposal branch. It never approves, merges or deploys.

## Deploy one reviewed host

On the target machine, **Fleet → Deploy** checks your trusted local
checkout, shows the commit and asks before staging it for the next boot.
Fetch the reviewed merge first. The menu requires a clean tree at the
local `origin/main` reference or the configured base branch. It leaves
the running generation active. Reboot when ready, with console access
for any LUKS2 unlock.

From the private checkout on the target, run `git switch main`, then
`git pull --ff-only` and `t3os-manage`. Choose **Fleet → Deploy** and
accept the current directory. The [first fleet walkthrough](first-fleet.md#4-deploy-on-the-vm)
shows the exact local rebuild command and how to verify the result.

### Deploy from a workstation

Use a clean, trusted checkout of the merged fleet on an operator workstation.
This keeps the private Git checkout and your GitHub login on the workstation.
The target builds its system and asks for its administrator's sudo password.
Check its SSH fingerprint and replace `atlas` and `atlas.local` with the
inventory name and reachable address. Run the following in the private
fleet checkout with a recent `nixos-rebuild`.

```sh
git switch main
git pull --ff-only
git status -sb
git log -1 --oneline
nix run .#fleet -- check
admin=$(nix eval --raw .#nixosConfigurations.atlas.config.t3os.adminUser)
nixos-rebuild boot --flake .#atlas --no-update-lock-file \
  --build-host "$admin@atlas.local" --target-host "$admin@atlas.local" \
  --sudo --ask-sudo-password
```

After the build succeeds, reboot when ready with
`ssh -t "$admin@atlas.local" sudo systemctl reboot`. Use the same reviewed
commit for subsequent hosts and select each by its own flake name.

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
