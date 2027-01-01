# SSH-signed fleet deployments

For a personal fleet, use a dedicated signing key on your trusted
workstation. An agent can propose a PR using the same GitHub login as
you. After the PR passes checks and merges, **you authorize the exact
revision** for one machine or for the current inventory. The machines
poll GitHub and apply their own configurations. You can leave
`/etc/nixos` owned by root.

Use **Fleet → Signing** in `t3os-manage` or the commands below. Run the
operator commands from a trusted version of T3OS Nixed. Running `nix run
.#fleet` from a checkout hands control of that command to its flake and
lockfile. Use the public package from outside the checkout if an agent
can change the private repository.

**Already set up?** [Approve one host](#approve-a-merged-change),
[roll out to all hosts](#roll-out-to-all-hosts) or [check the result](#check-the-result).

## How a change reaches a host

An [agent proposal](fleet.md#agent-workflow) and a
[distribution update](updates.md#t3os-nixed-distribution) follow the same
path after review. The signing key stays on the operator's workstation.

```mermaid
sequenceDiagram
    participant O as Operator
    participant G as Fleet on GitHub
    participant H as Enrolled host
    Note over O,G: An agent proposes a host setting<br/>or a maintainer opens a lockfile PR
    G-->>O: Report fleet checks
    O->>G: Review the diff and merge
    O->>G: Preview the remote tip
    O->>G: Publish an SSH-signed Git tag<br/>for one host or the fleet
    opt Check now over SSH
        O->>H: Request an immediate deployment check
    end
    H->>G: Check for approval now or on the timer
    G-->>H: Tag and matching revision
    Note over H: Verify, build<br/>and recheck
    Note over G,H: Try live if safe in automatic mode.<br/>Otherwise stage until you reboot.
    Note over O,H: After activation, check health, the commit and the expected behavior.
```

| When | What the operator does |
| --- | --- |
| [First setup](#prepare-the-workstation) | Merge the setup PR, [bootstrap once](#bootstrap-once) over SSH and reboot when ready to install the trust policy, reader and timer. |
| [Routine update](#approve-a-merged-change) | Sign the merged revision. Each opted-in host pulls its own configuration from GitHub. No SSH connection to the host is required to sign. |
| [Manual deployment](fleet.md#deploy-from-a-workstation) | Deploy the reviewed configuration yourself for a host in manual mode, a failed bootstrap receipt or an expired reader. |

## Prepare the workstation

Use a workstation whose login, SSH agent, terminal and signing files
are inaccessible to the managed agent. Keep a console available for
the first reboot, especially with disk encryption. Start with one
[enrolled host](fleet.md#enroll-a-machine). The fleet needs the
[current evaluation workflow](deployment.md#existing-fleet-repositories)
and the host's verified public age key. A fleet already using the
alpha.5 review workflow needs no additional workflow patch.
If you set `T3OS_AGENT_LOGINS`, every PR authored by a listed account is
restricted to the agent's allowed changes. Use a separate operator
account to prepare setup PRs when that rule covers your login.

In these examples the machine is `atlas`. Replace `OWNER/REPO` with your
private fleet's GitHub URL or short name. Use your existing GitHub CLI
login with permission to open PRs and push tags. Check the SSH host key
against the installation console before trusting it. The setup uses the
administrator login recorded at enrollment and the enrolled hostname.
Supply `--target USER@HOST` or an SSH alias if you connect another way.

```sh
nix shell github:mavericm1/t3os-nixed#fleet
t3os-fleet setup-signing atlas --repo OWNER/REPO
```

The shell gives you `t3os-fleet` for this terminal session. Reopen it
later to use the remaining commands. Inside a trusted fleet checkout the
tool can read the repository from `origin`. Elsewhere it remembers a single
configured fleet. Use `--repo` to disambiguate and `--base BRANCH` to
select a non-default branch.

## Review the setup PR

1. The helper clones the fleet into `~/Code/fleet-changes/`. It refreshes
   a GitHub `t3os` input when the locked version lacks SSH approval
   support. Review the OS revision and every transitive lockfile change.
   For an older vendored or explicitly pinned input, [update the
   distribution](updates.md) first.
2. Press Enter to verify the enrolled public age key over SSH with strict
   host checking and agent forwarding disabled. Alternatively, paste
   the SHA-256 digest of the installed `age.pub` from a trusted console.
   A mismatch stops setup before the reader prompt.
3. The first run creates an Ed25519 key under
   `~/.config/t3os/signing/<owner>/<repo>/` or your `XDG_CONFIG_HOME`.
   Use a passphrase. Back up the directory privately. Only the public key
   belongs in the fleet. Never copy the private key to an agent, installer,
   target host, CI secret or public GitHub profile.
4. Open the [prefilled GitHub token form](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#pre-filling-fine-grained-personal-access-token-details-using-url-parameters)
   printed by the helper. Choose **Only select repositories** and the
   one private fleet. Give the token **read-only** Contents, Pull requests
   and Actions permissions. Keep the automatic Metadata permission.
   Use a new reader per host. Record the expiry date. The hidden prompt
   checks read access, then pipes the value to SOPS. Check the scope and
   absence of write permissions yourself when creating the token.
5. Review the staged changes before agreeing to publish. The host module
   imports `deployment.nix`. That module declares the signing public key,
   deployment mode and root-only SOPS secret. `deployment.yaml` contains
   ciphertext encrypted only for this host. Existing `secrets.yaml` and
   `operators.age` stay untouched.

The guided setup selects `automatic` for this host. Pass `--mode next-boot`
to stage every change until you reboot. All other machines keep their
current policies. The OS default remains `manual`.

**Review the entire base as well as the PR.** On an unprotected branch,
a repository writer can modify code between PRs, including CI itself.
Check the existing inventory, administrator keys, boot settings, scripts,
workflows, secrets policy and pinned inputs before trusting the first
generation. Preserve any local driver overrides you need in the fleet.
The PR must be current with the base and pass the fleet checks. Merge
without further edits. Complete bootstrap before merging another PR.

## Bootstrap once

On the same workstation, run the following command.

```sh
t3os-fleet bootstrap atlas
```

The helper verifies the merged PR head and tree against the locally
recorded setup, checks CI again, and asks you to type `boot atlas`.
It verifies the target's identity over SSH and stages the system with
`nixos-rebuild boot` and password-protected remote sudo. **You choose
when to reboot.** The running machine stays on its previous generation.
If the setup PR was edited or another merge landed, the receipt will
fail. Review the changes and use the [manual deployment
procedure](fleet.md#deploy-from-a-workstation) for that case.

Use the actual administrator SSH destination in place of `ADMIN@atlas`.
Unlock encrypted disks at the console.

```sh
ssh -t ADMIN@atlas sudo systemctl reboot
```

After the host returns, verify the timer, approval method and reader
permissions without printing the credential.

```sh
ssh ADMIN@atlas 'systemctl is-active t3os-deploy.timer; cat /etc/t3os/deployment.json'
ssh -t ADMIN@atlas 'sudo stat -Lc "%U %a" /run/secrets/t3os-deploy'
```

Expect `active`, `"approval":"ssh"` and `root 400`. The setup PR needs
no separate approval tag. A poll waiting for a signature on an unsigned
branch tip is normal.

## Try one change

Run `t3os-fleet canary atlas` on the workstation and confirm the PR. Its
only change is a marker for `/etc/t3os/deployment-test`. Review the diff,
wait for CI and merge. The machine should keep waiting for your approval.

[Preview and sign for Atlas](#approve-a-merged-change), then
[check the result](#check-the-result). If the change was staged, reboot
when ready. Once it is active, read the marker.

```sh
ssh ADMIN@atlas cat /etc/t3os/deployment-test
```

Run `t3os-fleet canary atlas --remove` to propose cleanup. Review the
second PR, wait for checks, merge and sign the new revision for Atlas.
After it activates, confirm that the file is gone.

```sh
ssh ADMIN@atlas 'test ! -e /etc/t3os/deployment-test && echo "Marker removed"'
```

## Approve a merged change

On the **trusted signing workstation**, start at the root of a trusted
fleet or T3OS Nixed checkout. Replace `atlas` with an enrolled hostname.
[Without a checkout](#command-name-and-where-to-run-it), use the public package.

After the PR passes checks and merges, preview the update for one host.

```sh
nix run .#fleet -- approve atlas --preview
```

Check the repository, branch, PR, **full merge commit** and target host.
The command reads the current remote branch tip, even if your local
checkout is behind. If the tag already exists, the preview verifies and
reports that approval. Otherwise it shows the diff since this workstation's
last approval for that host, including intervening merges. On first use,
review the whole fleet. Inspect any changed inputs as well as the diff.
A preview signs and publishes nothing.

To authorize that host, run the command again without `--preview`.

```sh
nix run .#fleet -- approve atlas
```

The helper reads the tip again and offers to show the full patch. **If
the commit or targets differ from your preview, cancel and review again.**
In an interactive terminal, type the displayed phrase (`approve`, a space
and the first eight characters of the merge commit), then unlock your SSH key.
The helper rechecks the branch and CI before pushing one signed Git tag.
It never force-updates a tag.

**Check now over SSH?** After publication, review the destinations and
answer **y** to ask Atlas to check immediately. Press Enter to wait for
the normal timer. The same choice appears after `approve --all` and when
the helper verifies an existing approval. A preview never opens an SSH
connection to a host. Skipping the check or losing connectivity leaves
the approval in place. On [updated hosts](deployment.md#check-now-from-a-workstation)
one confirmation covers the selected hosts without per-host sudo prompts.

### Roll out to all hosts

Use `--all` in place of a hostname to sign once for the current inventory.
If you started with one host, [verify it](#check-the-result) before
approving the rest. Compare the full commit in the fleet preview with
the one you tested. If the branch moved, review and test the new tip first.

```sh
nix run .#fleet -- approve --all --preview
```

Review the hostname list and changes for each group of hosts. The first
host may appear as `Already authorized from this workstation`. When the
commit and scope are right, publish the fleet approval.

```sh
nix run .#fleet -- approve --all
```

The tag names every enrolled host **at this revision**.
Only machines using SSH approvals in `automatic` or `next-boot` mode
that trust the key for this repository and branch can act on it. A host
skips a commit it already processed.

**Approval scope and configuration scope are separate.** For example, a
watch limit in `settings/hosts/atlas.json` still applies only to Atlas.
Signing with `--all` authorizes each host's complete configuration at that
commit, including other changes it may have missed. A host whose resulting
system is unchanged skips activation.

### Command name and where to run it

`fleet` is the flake package. `t3os-fleet` is its executable. The flake
has no `.#t3os-fleet` output. In `nix run .#fleet -- approve atlas`,
Nix passes everything after `--` to `t3os-fleet`.

* At the root of the private fleet checkout (`flake.nix` and `hosts/`),
  the helper reads the repository from `origin`.
* In the T3OS Nixed checkout, it uses the single fleet saved by
  `setup-signing`. If you have several fleets, pass `--repo`.
* Outside either checkout, or if an agent can change the checkout,
  run the public package from a trusted directory. Replace the example
  repository and branch with your own. Omit `--preview` when ready to sign.

```sh
nix run github:mavericm1/t3os-nixed#fleet -- approve atlas \
  --repo example-org/my-fleet --base main --preview
```

`--repo` accepts a GitHub URL or `OWNER/REPO` and overrides discovery.
`--base` selects the branch, defaulting to the saved branch or `main`.
Even a preview needs your `gh` login and the signing key files for that fleet.

In the [Nix shell from setup](#prepare-the-workstation),
`t3os-fleet approve atlas --preview` runs the same preview.
**Fleet → Signing** in `t3os-manage` offers interactive approval for one
host or all hosts. For a preview without a signing prompt, use the CLI.

### Check the result

On the workstation, replace `ADMIN@atlas` with your SSH destination.
These commands observe the [deployment timer](deployment.md#review-and-watch-a-rollout)
and logs without starting an update.

```sh
ssh ADMIN@atlas systemctl list-timers t3os-deploy.timer
ssh -t ADMIN@atlas 'sudo journalctl -u t3os-deploy -u t3os-deploy-verify -n 30 --no-pager'
```

`Waiting for an SSH approval` means the current tip has no matching tag.
If the branch advanced, review the new tip. For a staged change, reboot
when ready. After the transaction finishes, check the recorded result.

```sh
ssh -t ADMIN@atlas 'sudo cat /var/lib/t3os-deploy/status.json'
```

Match `commit` to the revision you signed. Look for `active` after a live
trial, `verified` after a staged boot or `unchanged` for the same system
output. Verify the actual behavior before rolling out further. For a
rollback, follow [health checks and recovery](deployment.md#health-checks-and-recovery).

**Missed the prompt or had a host offline?** Use [Fleet → Check now](deployment.md#check-now-from-a-workstation)
or run `nix run .#fleet -- check-now atlas` on the workstation. Use
`--all` in place of `atlas` to ask the entire current inventory. The host
still checks the latest branch tip and its approval. You can also choose
**Host → Deployments → Check** locally or queue the check directly
over SSH with the timer active.

```sh
ssh ADMIN@atlas sudo -n /etc/t3os/check-now
```

## What is trusted

* The host checks the currently installed public keys, repository, branch
  and hostname. It reads the latest tip with a separate root-only token.
  Without a matching tag it waits before checkout, evaluation or building.
* The [operator](../nix/operator/signing.py) creates an annotated Git tag
  under `t3os/approvals/<commit>/host-<name>` or
  `t3os/approvals/<commit>/fleet`. [Git and OpenSSH](https://git-scm.com/docs/git-config#Documentation/git-config.txt-gpgsshallowedSignersFile)
  verify the signature against a temporary allowed-signers file built
  from the installed keys. GitHub's account identity and badge do not
  determine which signing keys a machine accepts.
* The signature binds the repository, base branch, merge commit, tree,
  PR number, PR head, host list and issue time. The host requires passing
  `evaluate.yml` checks for that head and an identical merged tree. It
  rechecks the approval and tip after building. A withdrawn or replaced
  tag during the build blocks activation.
* Approvals last seven days. Keep clocks synchronized. Up to five minutes
  of future skew is tolerated. The host records the last consumed approval
  in `/var/lib/t3os-deploy/last-signed.json` before activation. Older or
  equal timestamps and a retry of the last consumed commit are refused,
  including after a failed trial. Reverting a NixOS generation leaves this
  state intact. A reinstall or disk snapshot restore can lose this history.
* A GitHub writer can still delete tags, restore previously signed objects,
  change repository content or disrupt availability. Deleting a tag alone
  cannot revoke an already consumed approval or prevent a writer restoring
  a still-valid tag. Stop the timer to pause a host and inspect any in-flight
  transaction. Use [repository protections](fleet.md#protect-the-repository-before-granting-agent-access)
  where available. Keep sensitive GitHub permissions off the agent.

## Rotation and recovery

* Run `t3os-fleet rotate-reader atlas` before expiry. Review, merge and
  sign the PR while the old token works. Revoke the old token after the
  replacement is active. An expired or revoked reader requires a manual
  deployment of the replacement.
* To rotate signing keys, add a new public key to `signingKeys` in each
  host's policy, authorize the transition with a currently trusted key
  and verify it everywhere before removing the old key. Keep the matching
  operator key pair as `id_ed25519` and `id_ed25519.pub` in the private
  signing directory. If a signing key may be compromised, stop polling
  and install a reviewed replacement trust policy manually.
* For a failed trial, expired approval or blocked retry, use a new reviewed
  PR and signature. See [health checks and recovery](deployment.md#health-checks-and-recovery).
  No approval authorizes a reboot or restores application data.
* A customized Nix host can import a dedicated deployment module manually.
  Keep its existing hardware and age configuration. Set
  `t3os.deployment.approval = "ssh"`, `t3os.deployment.signingKeys` to
  the list of trusted `ssh-ed25519 BASE64` public keys without comments,
  and `t3os.deployment.mode` to `"automatic"` or `"next-boot"`.
  [Declare a root-only reader](deployment.md#one-time-setup-for-atlas)
  and stage the first reviewed generation manually. The guided marker
  and reader rotation commands expect the helper's dedicated files.
