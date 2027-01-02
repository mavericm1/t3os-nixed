# Deploying reviewed fleet changes

Every opted-in host pulls its own approved configuration. The agent has
no sudo access and the GitHub runner has no deployment credential.
Choose the approval method separately from the activation mode.

| Fleet | What authorizes a checked, merged PR |
| --- | --- |
| [SSH approvals](signed-deployments.md) | A trusted operator signs the exact merged tree for a host or the fleet from a separate workstation. Works with a single GitHub login and an unprotected private branch. |
| [GitHub reviews](#one-time-setup-for-atlas) | A trusted GitHub reviewer other than the PR author approves the current PR head on a protected branch. This is the default approval method for existing configurations. |

**Start with one test machine and keep a working console.** A NixOS
configuration can run code as root. Review every changed file, including
the lockfile. The checks below complement repository protections.

| Mode | After an approved merge |
| --- | --- |
| `manual` (default) | No host polling. Use [Fleet → Deploy](fleet.md#deploy-one-reviewed-host) or deploy from a workstation. |
| `next-boot` | The host builds and selects a generation for the next boot. The running system stays active. |
| `automatic` | The host tries a live activation when boot settings match and makes it persistent after health checks. Boot-sensitive changes wait for the next reboot. |

No mode automatically reboots a machine. A LUKS2 install needs a console
unlock on every boot. The installer and the portable profile never start
polling GitHub.

Both polling modes also check for [T3 Code updates](updates.md#automatic-t3-code-updates)
by default. This applies to the timer and **Fleet → Check now**. Even in
`next-boot` mode, an idle T3 Code server can pick up a new version before
the next boot. Set `t3os.server.autoUpdate = false;` to opt out.

## One-time setup for Atlas

These steps configure **GitHub reviews**. For a personal fleet, use the
[guided SSH setup](signed-deployments.md) instead.

1. Create a [private fleet](fleet.md), protect the base branch and enroll
   Atlas. A new installation can [propose its own public record](fleet.md#self-enrollment-as-agent).
   Review the SSH keys, age fingerprint and hardware before merging.
2. In GitHub, configure [branch protection](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)
   or equivalent rules. Require independent PR reviews, dismissal of stale
   approvals, an up-to-date branch and the **Fleet ready** check from GitHub
   Actions. Block direct pushes, force pushes, deletions and agent bypass.
   Protect review policy, workflows, scripts, inventory and lockfile changes.
   Set `T3OS_AGENT_LOGINS` as described in the [fleet guide](fleet.md#protect-the-repository-before-granting-agent-access).
   If these controls are unavailable, use SSH approvals or manual deployment.
3. Give the agent a dedicated GitHub account for proposals. If the agent
   uses your personal token, PRs appear under your name. You cannot serve
   as the independent approver of those PRs. Keep all reviewer credentials
   off the agent and separate from the deployment reader.
4. Create a separate fine-grained reader token scoped to this fleet only.
   Grant read access to [Contents](https://docs.github.com/en/rest/branches/branches#get-a-branch),
   [Pull requests](https://docs.github.com/en/rest/pulls/reviews#list-reviews-for-a-pull-request)
   and [Actions](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-workflow).
   Keep the automatic metadata permission. Give it no write access.
5. As an administrator, [set up SOPS](secrets.md) in a trusted fleet
   checkout. Run `nix run .#fleet -- secrets edit atlas` and put that token
   in a top-level YAML field named `t3os-deploy`. The editor handles plaintext.
   Commit only the encrypted file. Never put the token in the ISO, a Nix
   expression, an Actions variable or a shell command.

Add the following to `hosts/atlas/default.nix` on your reviewed setup
branch. For a self-enrolled host, create the file with the complete module
below. For an existing Nix host record, add only the assignments inside its
existing module and keep all imports and settings. Use your actual GitHub
reviewer login. Skip any SOPS declaration you already have.

```nix
{ ... }:
{
  sops.defaultSopsFile = ./secrets.yaml;
  sops.secrets.t3os-deploy = {
    owner = "root";
    mode = "0400";
  };
  t3os.deployment = {
    mode = "next-boot";
    approvers = [ "YOUR-GITHUB-LOGIN" ];
    interval = "15min";
    # extraHealthUnits = [ "my-important-app.service" ];
  };
}
```

Alternatively, after arranging the reader and SOPS declarations, use
**Fleet → Configure → deployment** to propose the mode and reviewers.
Use `lib.mkDefault` for shared Nix values that the menu can override.
The default reader location is `/run/secrets/t3os-deploy`. The service
checks the owner and permissions of the open file. Never reuse the
agent's token, including under a different filename.

Review and merge the setup PR. **Deploy it manually once** from your
[trusted checkout](first-fleet.md#4-deploy-on-the-vm) with `boot`,
then restart and unlock Atlas. This installs the trust policy, service
and reader. It also transitions the first generation's partition labels
to the machine's recorded devices. Leave `/etc/nixos` alone.

## Review and watch a rollout

For example, have the agent [propose a higher file watcher limit](fleet.md#agent-workflow).
The [PR workflow](../templates/fleet/.github/workflows/evaluate.yml)
checks the history of agent branches, evaluates all hosts with locked
inputs, compares system output paths with the base revision and builds
each changed host on an appropriate Linux runner. The Actions summaries
show selected effective settings and package closure changes. Deleted
hosts are reported and left running. Review the complete Git diff too.

Use an up-to-date PR branch in the same repository and merge without adding
edits. Both methods require a merged PR for the current branch tip, a
successful `evaluate.yml` run for that exact PR head and a Git tree identical
to that head. The [reader](../nix/deployment/approved.py) also checks the
installed approval method. GitHub mode requires branch protection and an
independent review before merging. In SSH mode, [preview and sign for
one host or the fleet](signed-deployments.md#approve-a-merged-change)
on the trusted workstation **after** merging. A direct push, changed tree
or missing check blocks deployment. Use a new reviewed PR to recover.
The host checks the latest tip and may skip intermediate merges while offline.
Review the entire change since your last authorization.

The first check is scheduled five minutes after boot. By default, the
next check is 15 minutes after the last run finishes. The timer adds up
to two minutes of random delay. The service builds this host from a
fresh root-only checkout in `/var/lib/t3os-deploy` with lock updates and
import-from-derivation disabled. Only the GitHub and Git readers receive
the reader token. The host rechecks the branch and approval after building.

To watch the timer, use **Host → Deployments → Status** or run these
commands as the administrator on the host. You can also
[check the result over SSH](signed-deployments.md#check-the-result).

```sh
systemctl list-timers t3os-deploy.timer
sudo journalctl -u t3os-deploy -u t3os-deploy-verify -u t3os-update -n 50 --no-pager
```

The first completed transaction creates `status.json`. Check its `commit`
against the revision you expect. During a trial or while waiting for a
reboot, `pending.json` in the same directory describes the new update.
The last result can still refer to a previous revision.

```sh
sudo cat /var/lib/t3os-deploy/status.json
```

### Check now from a workstation

After signing an approval, answer **y** at **Check now over SSH?** to
contact the same host or fleet. Press Enter to leave checks on the timer.
The approval is already published either way.

To request a check later, or when using GitHub reviews, choose **Fleet →
Check now** on a trusted workstation. Select your private checkout and
one host or the entire fleet. With the current operator tools you can
also run any of these commands.

```sh
nix run .#fleet -- check-now atlas
nix run .#fleet -- check-now atlas --target mira@atlas.local
nix run .#fleet -- check-now --all --preview
nix run .#fleet -- check-now --all
```

The command reads the latest inventory from GitHub using your `gh` login.
It finds the fleet from your checkout or saved signing setup. You can also
pass `--repo OWNER/REPO` and `--base BRANCH`. No signing key is required
to request a check. The separate `t3os-fleet check` command evaluates a
local checkout.

Review the SSH destinations before connecting. The helper uses the
destination saved by setup or a successful bootstrap. Otherwise it uses
the hostname and your SSH configuration.
Use `--target` for a one-time override on a single host. Verify SSH host
keys first. The helper requires known keys and disables agent forwarding.
`--preview` lists destinations without contacting any hosts.

Confirm once on the workstation. Each reachable machine checks its own
**current branch tip** under its installed approval rules. The helper
checks the hostname, repository and branch and skips manual hosts and
inactive timers. It queues `t3os-deploy.service` without waiting for each
build, so builds can overlap. An existing run continues. An unreachable
host keeps its normal schedule. The helper tries the rest and reports
any failed requests at the end.

**No per-host sudo passwords.** In `automatic` and `next-boot` mode,
only the configured administrator can run `sudo -n /etc/t3os/check-now`.
This helper accepts no arguments, checks that the timer is active and
queues only the usual deployment service. Other sudo commands still
require a password. SSH authentication and signing key passphrases are
unchanged. Set `t3os.deployment.passwordlessCheck = false;` in the host
configuration to disable this permission.

**Existing hosts** need to activate the [distribution update](updates.md)
containing this rule once. You can let their timers pick it up after
approval. Reboot any host that stages the change for its next boot.
Before activation or on a host with the permission disabled, the default
check reports that the helper is unavailable. To use interactive sudo
for that host, run `nix run .#fleet -- check-now atlas --ask-sudo-password`.

**Queued** means systemd accepted the request. [Check the logs and recorded
commit](signed-deployments.md#check-the-result) to verify the result.
`automatic` may activate live. `next-boot` still waits for you to reboot.

On the machine itself, choose **Host → Deployments → Check** or start
the service directly. This also works when you deliberately stopped the timer.

```sh
sudo systemctl start t3os-deploy.service
```

A manually selected different system profile blocks further updates.
Once a revision has been applied or rolled back, the timer skips that SHA
but still checks T3 Code and retries any deferred restart.
For a safe initial rollout, put only one host in `automatic` mode. Check
application behavior and remote connectivity before enabling more machines.

## Health checks and recovery

The [activation service](../nix/deployment/activate.py) compares the
booted kernel, initrd, modules, firmware, kernel arguments, mount tables
and selected driver settings. A change in those inputs requires a reboot.
For other changes, `automatic` uses a [NixOS trial activation](https://nixos.org/manual/nixos/stable/#sec-upgrading),
then checks the running generation, SSH, the Nix daemon socket, Tailscale
when enabled and any `extraHealthUnits`. Each must be active within 60
seconds. Choose long-running units that start during boot.

* A failed live trial switches back to the exact previous generation.
  The service also records an interrupted transaction for recovery.
* A staged update is verified after an administrator-initiated reboot.
  If the verifier runs and health fails, it restores the previous boot
  default. **Reboot again at the console** to load the previous kernel.
* If the new OS cannot reach the verifier, use the boot menu to choose
  a known-good generation. Boot verification cannot detect every network
  failure. A running daemon does not guarantee a reachable SSH connection
  or an authenticated tailnet.
* To pause polling, run `sudo systemctl stop t3os-deploy.timer`. A running
  deployment can still finish. For a persistent pause, set the host's
  mode to `manual` in a reviewed change. Revert the faulty change through
  a new PR. Retain working generations and backups. OS rollback cannot
  restore application data or reverse a disk format.

## Existing fleet repositories

If a build fails with `no space left on device`, copy the **Make room for
both NixOS generations** step from the [fleet workflow](../templates/fleet/.github/workflows/evaluate.yml)
into your build job before checkout. On GitHub-hosted runners with less
than 40 GiB free, it removes unused SDKs so Nix can build the proposed
system and its baseline. It skips self-hosted runners.

An OS input update brings in the [NixOS service](../nix/modules/deployment.nix).
It does not replace operator-owned template files in an existing fleet.
Compare your files with the [fleet starter](../templates/fleet) and merge
the changes through operator PRs. Bring in `.github/agent_policy.py`,
`.github/facts.py` and `.github/fleet_review.py` first. The new workflow
loads those files from its trusted base commit, so update `evaluate.yml`
in a subsequent PR. Merge the inventory logic in `flake.nix` without
changing your own `inputs.t3os.url`, along with `settings.nix`,
`preferences.nix` and the settings guide. Existing Nix records remain
usable. For a customized installation, use the [operator enrollment path](hardware.md#enroll-a-customized-machine).
