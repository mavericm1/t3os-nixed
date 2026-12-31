# From a running VM to your first fleet update

Run these steps on the installed VM as the **administrator you chose
during installation**. Use an interactive terminal for the sudo prompts.
Keep the Proxmox console available for the first reboot.

Leave `/etc/nixos` owned by root. The installer saved a recovery copy
there. Enrollment reads the machine record from it. Your own Git checkout becomes
the input to future rebuilds. You never need to copy a checkout over
`/etc/nixos`, change its permissions or run Git with sudo.

| Location | Purpose |
| --- | --- |
| `/etc/nixos/hosts/<hostname>/` | Original machine record. Remains unchanged after deployment. |
| `~/Code/t3os-fleet` | Your persistent checkout of the private fleet. Pull reviewed commits here. |
| `~/Code/fleet-changes/` | Separate proposal checkouts created by the helpers. Keep these out of the deployment path. |
| `/run/current-system` | The system currently active on this host. |
| `/nix/var/nix/profiles/system` | The system selected for the next normal boot. |

## 1. Check the VM and GitHub login

```sh
whoami
hostname
id -u
id -u agent
ls "/etc/nixos/hosts/$(hostname)"
gh auth status
```

If this VM predates `v0.1.0-alpha.3`, the administrator may have UID 1001
and `agent` UID 1000. You can enroll it as it is. Rebuilding preserves
existing numeric identities. Fresh installs from alpha.3 use 1000 for the
administrator and 1001 for `agent`.

Use your own GitHub login for the initial push. The starter includes an
Actions workflow, so a GitHub CLI OAuth login needs the
[`workflow` scope](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps).
If you need to sign in, run the following and complete the browser prompt.

```sh
gh auth login --hostname github.com --git-protocol https --web --scopes workflow
```

If already signed in without that scope, use
`gh auth refresh -h github.com -s workflow`. Keep this permission separate
from agent access. A token supplied during installation can enroll the
machine in the selected repo. It does not sign your administrator into
`gh` for normal Git operations. To keep your operator login off the VM,
use [workstation enrollment](fleet.md#enroll-a-machine) and
[remote deployment](fleet.md#deploy-from-a-workstation) instead.

## 2. Create the fleet once

Choose the private repo you control. In this example `example-org` is your
GitHub username or organization and `t3os-fleet` is the private repo.
Leave `github:mavericm1/t3os-nixed` as the public OS source.

```sh
fleet=example-org/t3os-fleet
mkdir -p "$HOME/Code"
```

If the repository does not exist, create it empty with
`gh repo create "$fleet" --private`. Skip creation for an existing empty
repo. If the fleet already has a `main` branch with the starter files, use
`gh repo clone "$fleet" "$HOME/Code/t3os-fleet"` and continue at step 3.

```sh
nix run github:mavericm1/t3os-nixed#init-fleet -- \
  "$HOME/Code/t3os-fleet" \
  "https://github.com/$fleet" \
  github:mavericm1/t3os-nixed
```

Alternatively, choose **Fleet → Create** in `t3os-manage` after creating
`~/Code`. Use one method. The [initializer](fleet.md#what-the-initializer-arguments-mean)
sets the remote, pins the OS in `flake.lock`, checks the empty fleet and
stages its files. Publish the initial commit yourself.

```sh
cd "$HOME/Code/t3os-fleet"
git remote -v
git diff --cached --stat
git commit -m "Initialize private NixOS fleet"
git push -u origin main
```

If Git asks for your identity, use your preferred name and verified
email or run these commands to use your GitHub login and no-reply address
in this checkout. Then repeat the commit and push.

```sh
git config --local user.name "$(gh api user --jq .login)"
git config --local user.email "$(gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"')"
```

The first push establishes
`main`. [Protect the branch](fleet.md#protect-the-repository-before-granting-agent-access)
before granting write access to agents.

## 3. Enroll this VM once

If a fresh alpha.5 or newer install has the fleet URL and agent GitHub
access, you can instead [let the agent submit its public record](fleet.md#self-enrollment-as-agent).
After reviewing and merging the PR, resume with step 4 as administrator.

If you added a local module or driver workaround since installation,
[prepare the host for review](hardware.md#enroll-a-customized-machine)
instead of using the automatic enrollment below. The helper deliberately
leaves extra local files behind. Return to step 4 after merging the PR.

Run `t3os-manage` and choose **Enroll**. Select this machine, confirm the
private repo and inspect the preview. Or run these commands, pausing to
review the output of the first before running the second. Use `OWNER/REPO`
to work with older installed helpers too.

```sh
fleet=example-org/t3os-fleet  # Same private repo as step 2
t3os-fleet enroll "$fleet"
```

After verifying the preview, publish the proposal.

```sh
t3os-fleet enroll "$fleet" --publish
```

Each command reads the local hostname and uses a fresh proposal checkout.
The second opens a GitHub PR. Compare the actual PR with the VM even if
you already checked the preview.

* `default.nix` names your administrator, SSH key files and service choices.
* `hardware-configuration.nix` contains the disk UUIDs and hardware settings.
* On newer installs, `facter.json` records graphics cards, CPU vendor,
  virtualization flags and VM type when available.
* `machine.nix` contains the boot policy and original state version.
* `admin.pub` and `age.pub` contain public keys. Compare these fingerprints
  to the ones in the enrollment output and PR.

```sh
ssh-keygen -lf "/etc/nixos/hosts/$(hostname)/admin.pub"
sha256sum "/etc/nixos/hosts/$(hostname)/age.pub"
```

The private age identity, passwords, GitHub credentials and Tailscale
state stay on the host. Review the Nix code and CI result, then **merge
the enrollment PR**. A merge changes the desired configuration on GitHub.
The VM is still running its original system.

## 4. Deploy on the VM

Return to the persistent checkout after the merge. If you enrolled from
another computer, clone the private fleet to this directory first or
[deploy over SSH](fleet.md#deploy-from-a-workstation).

```sh
cd "$HOME/Code/t3os-fleet"
git switch main
git pull --ff-only
git status -sb
git log -1 --oneline
ls "hosts/$(hostname)"
t3os-manage
```

Choose **Fleet → Deploy** and accept the current directory. Check the
displayed commit against the merge you reviewed. The menu checks for a
clean checkout at the local `origin/main`, evaluates the fleet, and asks
before using sudo. It does not fetch from GitHub for you.

For manual deployment, first verify that `git status -sb` shows only
`## main...origin/main` and the commit is the one you approved. The
following commands skip the menu's Git checks. Skip this block if you
used the menu.

```sh
t3os-fleet check
sudo nixos-rebuild boot --flake ".#$(hostname)" --no-update-lock-file
```

The dot selects your current directory and `#$(hostname)` selects this
machine from the fleet. A bare `nixos-rebuild switch` can select the old
`/etc/nixos` flake instead. **Use `boot` the first time.** The installer
uses partition labels and the generated hardware file uses UUIDs. A live
switch between those descriptions may try to remount a busy filesystem.

After a successful build and when ready for downtime, run
`sudo systemctl reboot`. Unlock LUKS at the VM console if enabled.
Reconnect as the administrator and verify the running system.

```sh
cd "$HOME/Code/t3os-fleet"
cat /etc/t3os/fleet.json
systemctl --failed
expected=$(nix eval --raw --no-update-lock-file \
  ".#nixosConfigurations.$(hostname).config.system.build.toplevel.outPath")
test "$(readlink -f /run/current-system)" = "$expected" && echo "Running the reviewed build"
```

## 5. Manage later updates

| Goal | How to propose it |
| --- | --- |
| Change a single VM | **Fleet → Configure** opens a PR for `hosts/<hostname>/preferences.json`. |
| Change shared policy | Edit `common.nix` on a review branch. Put machine-specific Nix in `hosts/<hostname>/default.nix`. |
| Refresh the OS and its pinned inputs | **Fleet → Update** previews the change and offers a PR. The CLI is `t3os-fleet update`, then `t3os-fleet update --publish`. |
| Approve an update with one GitHub login | Use [Fleet → Signing](signed-deployments.md) on a trusted workstation. After bootstrap, [preview and sign the merged revision](signed-deployments.md#approve-a-merged-change) for one host or the fleet. |
| Update the T3 Code application | Use **Host → T3Code**. Its [native updater](updates.md#t3-code-application) is independent of NixOS deployment. |
| Add a VM | Reuse the same private repo. Enroll the new hostname and repeat step 4 on that VM. |

For example, try **Fleet → Configure → your host → Desktop size**. Pick a
different resolution, choose **Review** and inspect the PR. After the
merge, repeat step 4. Check `/etc/t3os/streaming.json` after reboot.
The new size applies when the managed desktop starts.

For later service changes that can safely activate live, you can instead
pull the reviewed commit, check the clean checkout and run the following.
`test` affects running services immediately. Run `switch` only after you
verify the change and your SSH access.

```sh
t3os-fleet check
sudo nixos-rebuild test --flake ".#$(hostname)" --no-update-lock-file
systemctl --failed
# After verifying the result
sudo nixos-rebuild switch --flake ".#$(hostname)" --no-update-lock-file
```

Use `boot` for kernel or storage changes. Start with one VM and verify it
before deploying the same reviewed commit to other hosts. This walkthrough
uses manual deployment. [Enable reviewed deployment](deployment.md) if
individual hosts should follow approved merges.

Agents try the command directly, then use `nix run`, `nix shell` or
`nix develop` if needed. Only a requirement that needs a system change
belongs in an [agent proposal](fleet.md#agent-workflow). An administrator
reviews the proposal. The operator or opted-in host handles deployment.

To undo a temporary `test`, reboot into the previous boot default. After
a persistent change, choose a known-good generation in systemd-boot or
use `sudo nixos-rebuild switch --rollback` for a live-safe rollback.
Revert the PR in Git as well so the next deploy keeps the fix. Generations
do not undo changes to application data.
