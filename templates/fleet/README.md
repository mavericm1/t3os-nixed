# NixOS agent fleet

Each directory under `hosts/` is a machine. Operators own `common.nix`, host
records, roles, scripts, instruction files, secrets, CI and the distribution
source. Treat the lockfile as a reviewed change to code that runs on every host.

Keep local operator notes above or below the marked guide. **Update fleet
inputs** refreshes the text between the HTML comments from the pinned
T3OS template. Edits inside that section will be replaced in a review PR.

<!-- BEGIN T3OS FLEET GUIDE -->

## Operator quick reference

Run from the fleet root. Replace `OWNER/REPO` with the fleet repository
and `mira` with the username chosen at install time.
Use `--publish` on `enroll` or `update` only after reviewing a preview.

For the menu, run `t3os-manage` on the host as your administrator
or `nix run github:mavericm1/t3os-nixed#manage` on a workstation.
**Fleet → Configure** reads the selected host's effective settings and
previews a PR for `hosts/<name>/preferences.json`. The changes can cover
Tailscale, T3 Code, the shared desktop, display size, automatic startup
and trusted interfaces for VNC, Moonlight and the Sunshine web console.
Use `lib.mkDefault` for shared values a host may
override. **Reset** removes that host's preferences after review.

```sh
nix run .#fleet -- enroll OWNER/REPO atlas --user mira
nix run .#fleet -- check
nix run .#fleet -- secrets init
nix run .#fleet -- secrets edit atlas
nix run .#fleet -- update OWNER/REPO
```

For a copied distribution run `nix run .#fleet -- update OWNER/REPO --vendored`
from a freshly updated OS source checkout. To switch to tracking a published
flake, use `--input github:OWNER/t3os-nixed` instead. The proposal leaves
machine records and shared policy in this repository.

Protect the default branch and require operator reviews before providing any
agent credential. Set the Actions variable `T3OS_AGENT_LOGINS` to the JSON
array of your agent accounts. Use GitHub push rules to protect sensitive
paths wherever supported. No deployment secrets belong in PR CI.

The **Fleet ready** check evaluates all hosts and builds changed NixOS
systems. Review the Actions summaries alongside the full diff. After
merging, adopt one machine at a time from a clean reviewed checkout.

```sh
admin=$(nix eval --raw .#nixosConfigurations.atlas.config.t3os.adminUser)
nixos-rebuild boot --flake .#atlas \
  --build-host "$admin@atlas.local" --target-host "$admin@atlas.local" \
  --sudo --ask-sudo-password
ssh -t "$admin@atlas.local" sudo systemctl reboot
```

Use `boot` for the first transition from partition labels to disk UUIDs.
Verify the new generation before continuing with other machines. If you chose
LUKS2 during installation, arrange console access to unlock each reboot.

Deployment defaults to manual. To enable `next-boot` or `automatic` for
an individual machine, follow the [reviewed deployment guide](https://github.com/mavericm1/t3os-nixed/blob/main/docs/deployment.md).
Use a separate root-only reader and choose trusted GitHub reviewers or
[SSH-signed approvals](https://github.com/mavericm1/t3os-nixed/blob/main/docs/signed-deployments.md).
For a personal fleet, run `t3os-fleet setup-signing atlas` from a trusted
workstation. After the one-time bootstrap, merge a reviewed PR and use
`t3os-fleet approve atlas` to authorize that exact revision for Atlas.
Answer **y** after signing to check immediately over administrator SSH.
Once hosts activate the updated deployment module, one confirmation
covers the selected hosts without per-host sudo passwords.
For a later [deployment check](https://github.com/mavericm1/t3os-nixed/blob/main/docs/deployment.md#check-now-from-a-workstation),
run `t3os-fleet check-now atlas` or `t3os-fleet check-now --all`.
In either polling mode, scheduled and immediate checks also
[update T3 Code](https://github.com/mavericm1/t3os-nixed/blob/main/docs/updates.md#automatic-t3-code-updates)
and restart it only when idle. Set `t3os.server.autoUpdate = false;` to opt out.

## Agent instructions

Operators can add `instructions/fleet.md` for all hosts and
`instructions/hosts/atlas.md` for just `atlas`. Use the directory name from
`hosts/` for each machine. Both Markdown files are optional. Keep secrets out.
Stage new files with Git, then preview the OS guide followed by the shared
and host instructions.

```sh
nix eval --raw --apply builtins.readFile \
  '.#nixosConfigurations.atlas.config.environment.etc."t3os/AGENTS.md".source'
```

Review and deploy edits or deletions like other fleet changes. On activation,
the managed home links and `t3os guide` update together. The next OS input
update keeps your files and refreshes the underlying T3OS guide.

## Self-enrollment

On a new machine installed with this repository URL, the agent can run
`t3os-fleet enroll`, then `t3os-fleet enroll --publish`. The helper can add
one new public record containing `enrollment.json`, `facter.json`,
`admin.pub` and `age.pub`. Compare the keys, recipient fingerprint, devices
and hardware to the installation console. The OS input supplies the machine
module. Administrators can add a `hosts/<name>/default.nix` for their own
configuration. Customized older installations use operator enrollment.

## Agent proposals

Try the current command first, then `nix run`, `nix shell` or `nix develop`.
For a required OS change read [the permitted settings](settings/hosts/README.md)
and use `t3os-fleet start`, `check` and `submit`. Agents must leave managed
instructions and scripts frozen. They can request a lockfile-only refresh
through `t3os-fleet update` on machines configured with a GitHub input.

## Scheduled input updates

**Update fleet inputs** runs on the default branch at 06:17 UTC on the
1st and 15th of each month. Use **Actions → Update fleet inputs → Run
workflow** for an extra check. For a GitHub-backed distribution it refreshes
the fleet lock, including T3OS Nixed, nixpkgs and sops-nix, within the
configured refs. Local snapshots still use the operator procedure above.
The same PR updates the managed section of this README when it changes.
The workflow can also propose just a guide update if the lock is current.

Enable **Allow GitHub Actions to create and approve pull requests** in the
repository's Actions settings for the built-in token. On the PR, review
the diff and select **Approve workflows to run** when prompted by
[GitHub](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).
For unattended checks, set the Actions secret `FLAKE_UPDATE_TOKEN` to a
dedicated bot account's fine-grained token scoped to this repository with
Contents and Pull requests read/write. Use an identity separate from the
maintainer who approves the update. GitHub reviewer deployments exclude
the PR author from trusted approvals.

Wait for **Fleet ready** on the exact PR head before merging. Both signed
and GitHub reviewer deployments require a successful PR evaluation.
The updater never approves, merges or deploys.

If inputs changed and evaluation passed, review the proposed revisions,
host settings and system package changes. Check the build summaries for
transitive package changes. A pending `t3os/refresh-lock-*` PR blocks a
second proposal until merged or closed. After merging, follow the operator
quick reference above. GitHub reviewer deployments may start automatically.

<!-- END T3OS FLEET GUIDE -->
