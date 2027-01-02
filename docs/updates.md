# Two independent update paths

## T3 Code application

The appliance supplies `nix-ld` so the unmodified upstream Linux binary can
run. The actual application is installed per user outside the Nix store.
On a portable profile, `t3os install-t3` explicitly opts in to that user-level
change. On an existing NixOS installation without the managed module, enable
[`programs.nix-ld.enable`](https://github.com/nix-community/nix-ld) through
the host's usual configuration first.

The [wrapper](../nix/tools/install-t3.sh) downloads a specific revision of
[the official shell installer](https://github.com/pingdotgg/t3code/blob/05565107229ae43017a12f14cdb3efe22280bfb9/scripts/install.sh)
and checks its SHA-256 before executing it. The installer verifies the release
archive against upstream checksums and checks the executable. The installer
revision is pinned independently of the application release. This trusts the
upstream release channel. For reproducible version selection, set an exact
version in the fleet.

On the appliance, the lingering user service installs stable on the first
online start. Subsequent starts reuse the installed CLI offline unless a
configured pin requires a different version. It runs `t3 serve` on loopback.
Let systemd manage this instance. Starting a second background service with
`t3 up` or `t3 service install` can conflict with it.

```sh
ssh agent@atlas.local t3 --version
ssh agent@atlas.local t3os update-t3
ssh agent@atlas.local systemctl --user status t3os
```

`t3os update-t3` invokes the [native updater](https://github.com/pingdotgg/t3code/blob/main/docs/user/background-service.md)
and verifies the resulting CLI version. It leaves the running managed server
alone. A new CLI version can differ from the version serving an active session.
When interruption is safe, restart from an independent connection.

```sh
# Apply an already installed update.
ssh agent@atlas.local systemctl --user restart t3os

# Or update, restart and check that the loopback UI responds in a single step.
ssh agent@atlas.local t3os update-t3 --restart
```

The portable profile cannot restart a managed service. For a portable install
you can request a specific release with `T3CODE_VERSION=0.1.18 t3os install-t3`
or follow nightly with `T3CODE_CHANNEL=nightly t3os update-t3`. Back up
application data before changing channels. You may need to wait for stable
to catch up.

For a fleet pin, use a reviewed host or role module. For example, set
`t3os.server.version = "0.1.18";` on a canary before changing `common.nix`.
The managed wrapper follows that policy, including manual updates.
The wrapper does not pass `--allow-downgrade`. Rolling back a NixOS generation
cannot undo T3 Code database migrations. The upstream runtime, user data and
launcher remain user-owned. The pin controls the managed workflow.
A user can still run a separately downloaded executable.

### Automatic T3 Code updates

On a host with the managed server enabled, the deployment timer,
**Fleet → Check now** and **Host → Deployments → Check** all run the
same check. In both `automatic` and `next-boot` mode, a successful check
also runs `t3os-update.service`. This includes an unchanged OS revision,
a pending reboot and a check that is still waiting for an SSH signature.
A failed OS check skips this step. Manual deployment mode and portable
profiles have no automatic application checks.

The installed host policy controls the update. To opt out on one host,
set `t3os.server.autoUpdate = false;` in its reviewed Nix module. Use
`common.nix` for fleet-wide changes. To follow the stable channel, keep
the default settings shown below.

```nix
t3os.server = {
  autoUpdate = true;
  version = null; # stable, or set an exact version such as "0.1.18"
};
```

Systemd runs the native updater as the managed account with no deployment
credential or interactive restart prompt. Checks share one systemd job.
Stable releases come from upstream independently of OS approvals. A pin
limits updates to that release. A new pin staged for the next boot takes
effect when the host boots that generation.

The CLI can update while the server stays on its current version. When
the installed version is newer, the check looks for activity twice, three
seconds apart. **Any of the following defers the restart.**

* A live or connecting client on the managed loopback port, including
  an idle browser tab with an open socket, or an open T3 terminal.
* Queued, starting, running or waiting work in any project, including
  agent turns, input and approval requests, parked workers, provider
  background tasks, unfinished workflows, thread handoffs and queued
  settle scripts. Disconnecting a browser leaves these active.
* Missing or inconsistent server, process, socket or work data. An
  unsupported T3 Code database schema can require a manual restart.

T3 Code tracks [connected clients](https://github.com/pingdotgg/t3code/blob/05565107229ae43017a12f14cdb3efe22280bfb9/apps/server/src/auth/SessionStore.ts#L571)
in the server process. A separate `t3 auth session list` command cannot
confirm the server is idle. The check matches [runtime metadata](https://github.com/pingdotgg/t3code/blob/05565107229ae43017a12f14cdb3efe22280bfb9/apps/server/src/serverRuntimeState.ts)
to the user service's PID and port. It checks Linux sockets and reads the
live [T3 orchestration state](https://github.com/pingdotgg/t3code/blob/05565107229ae43017a12f14cdb3efe22280bfb9/apps/server/src/orchestration-v2/ProjectionStore.ts)
from `~/.t3/userdata/statev2.sqlite` in read-only mode. Saved logins and
completed history alone do not indicate activity. The check ignores stale
thread records after deletion and unfinished nodes and tool calls from
explicitly rolled-back runs. It still checks shared provider sessions,
queued effects and workflows independently.

The check cannot see work held solely in server memory. New work can also
arrive between the last check and systemd stopping the server. For hosts
that require an operator-controlled maintenance window, disable automatic
T3 Code updates.

Later checks compare the serving version with the launcher again, even
after a manual CLI update. They can apply an already installed version
without contacting the release server. The check leaves a stopped service
alone. After a restart it allows up to two minutes to verify a new active
process, the expected version and HTTP 200 from the loopback UI. Application
errors appear in `journalctl -u t3os-update.service` and do not roll back
an approved OS deployment.

Changing the user unit during a live NixOS switch no longer restarts it
automatically. For a port change, or to pick up a changed pin with automatic
updates off, plan a manual restart or reboot. The explicit `--restart`
command above still interrupts sessions immediately.

## T3OS Nixed distribution

A fleet pins its OS module and dependencies through `flake.lock`.
Choose the command matching the fleet input. Each preview and publication
uses a fresh isolated clone. Compare the reviewed PR with your preview
because upstream can move between the two commands.

### Twice-monthly fleet PRs

New fleets include [scheduled updates](../templates/fleet/README.md#scheduled-input-updates).
Existing fleets retain their own CI when they update the OS. To opt in,
first bring [fleet evaluation](deployment.md) up to date. Review the
[template](../templates/fleet/) changes to `.github/agent_policy.py`,
`.github/fleet_review.py`, `.github/update_fleet.py` and the workflows
`evaluate.yml` and `update-fleet.yml` in `.github/workflows/`. Adopt them
together on the fleet default branch, preserving local policies.
Configure PR permissions as described in the template README and dispatch
the workflow once to verify it. This schedule is independent of the OS
repository's own lockfile updates.

### Keep the fleet README current

**Update fleet inputs** reads the guide from `templates/fleet/README.md`
in the proposed, locked T3OS revision. It copies only the section between
these two comments into the fleet's `README.md`.

```markdown
<!-- BEGIN T3OS FLEET GUIDE -->

Shared operator guide from T3OS

<!-- END T3OS FLEET GUIDE -->
```

New fleets include the markers. For an existing fleet, adopt the workflow
and policy changes above and wrap the shared guide once. Move local notes,
host-specific rollout steps and contact details outside the markers first.
Everything inside them is replaced on the next refresh. To opt out, remove
both comments. An unmarked OS template leaves the fleet README unchanged.
Incomplete or duplicate markers stop the update for review.

The scheduled and manually dispatched workflow can catch up a stale guide
even when the lock is current. Review the diff before merging. A lock-only
agent proposal still cannot edit the README. Use a dedicated updater identity
outside `T3OS_AGENT_LOGINS` so the scheduled job can propose the verified guide.

### Operator-initiated updates

**Published flake.** In the operator's fleet checkout, run the following.

```sh
nix run .#fleet -- update example-org/my-fleet
nix run .#fleet -- update example-org/my-fleet --publish
```

The helper runs `nix flake update t3os`, checks the complete inventory and
opens a review PR for the lockfile. It exits successfully without a PR if
the input is current. A fixed commit or tag remains fixed until an operator
chooses another ref.

On a managed agent account with a configured GitHub source and approved
proposal credential, `t3os-fleet update` previews this same upstream refresh.
When an operator requests an OS update, `t3os-fleet update --publish` can
propose just the resulting `flake.lock`. Repository, base, ref and snapshot
overrides are refused. This route cannot edit managed instructions or scripts.

**Local snapshot.** From a freshly updated, trusted T3OS Nixed checkout,
run the following as an operator. Using an older copy of the command would
request that older distribution.

```sh
nix run .#fleet -- update example-org/my-fleet --vendored
nix run .#fleet -- update example-org/my-fleet --vendored --publish
```

This replaces only the tracked `t3os-nixed/` snapshot in the proposal clone
and updates its lock. Inventory, roles, policy, encrypted secrets and CI
remain fleet-owned. Review upstream template changes separately.

**Move from a snapshot to the published flake.** Run the following as an
operator, replacing `example-org/my-fleet` with your private repository.

```sh
nix run .#fleet -- update example-org/my-fleet --input github:mavericm1/t3os-nixed
nix run .#fleet -- update example-org/my-fleet --input github:mavericm1/t3os-nixed --publish
```

The migration PR changes the input URL, removes the obsolete snapshot and
refreshes the lock. The same option can select another reviewed branch or
tag. The GitHub credential used to propose changes does not automatically
authorize Nix to fetch private flake inputs. Configure private input access
on trusted builders separately, or retain the local snapshot.

## Deploy the reviewed update

Review the source and lockfile together. Wait for fleet checks and merge
the PR. For SSH deployments, [preview and sign the merged revision](signed-deployments.md#approve-a-merged-change)
for one test host. Answer **y** to check immediately or use
[Fleet → Check now](deployment.md#check-now-from-a-workstation) later.
Verify that host before [signing the same revision for the fleet](signed-deployments.md#roll-out-to-all-hosts).
For manual deployments, [deploy one host](fleet.md#deploy-one-reviewed-host)
and check it before updating the rest.

## Automatic Nix garbage collection

Installed appliances and fleet hosts use [Nix garbage collection](../nix/modules/garbage-collection.nix)
during builds and on a schedule. During builds, Nix checks free space on
the store filesystem at most once every **5 seconds**. Below **8 GiB**
free, it tries to reclaim enough unreferenced paths to reach **12 GiB**.
This preserves all profile generations. Available garbage may be too
small to reach the target.

The scheduled job runs every **15 days** by default. Each run keeps the **eight most recent system
generations** including the current generation, then reclaims store paths
that have no remaining references. Generations can accumulate between runs.
The live USB and standalone agent module leave the host's cleanup policy alone.

Pruning targets only `/nix/var/nix/profiles/system`. Nix counts back from the
selected generation and [also keeps newer generations after a rollback](https://nix.dev/manual/nix/stable/command-ref/nix-env/delete-generations.html).
User profiles and the previous system pinned during a pending deployment
remain protected. New installs use the same limit for the systemd-boot menu.
Older machine records may specify a separate `boot.loader.systemd-boot.configurationLimit`.

The persistent `nix-gc.timer` checks daily at 03:15 UTC. It collects on the
first check, then every 15 days after a successful run. A skipped service
on intervening days is expected. The date survives reboots. A missed check
catches up at startup, and a failed run is retried at the next check.

To change the defaults, set the following options in the fleet's
`common.nix` or an individual host module. Set `nix.gc.automatic = false;`
to disable scheduled cleanup and omit the T3OS low-space defaults.
Set only `nix.settings.min-free = 0;` to disable low-space collection
while retaining the scheduled job.

```nix
{
  nix.settings = {
    min-free = 8589934592; # bytes
    max-free = 12884901888; # bytes
    min-free-check-interval = 5; # seconds
  };
  t3os.gc.intervalDays = 15;
  t3os.gc.keepGenerations = 8;
}
```

On a host, check the next daily trigger, the collection log and the
remaining system generations with these commands.

```sh
systemctl list-timers nix-gc.timer
sudo journalctl -u nix-gc.service
sudo nix-env --profile /nix/var/nix/profiles/system --list-generations
```

## Temporary directory aging

Appliances keep `/tmp` disk-backed (`boot.tmp.useTmpfs = false`, `boot.tmp.cleanOnBoot = false`)
and retain NixOS's standard systemd `tmp.conf` rules:

* `/tmp` files and directories become eligible for cleanup after **10 days** (`q /tmp 1777 root root 10d`).
* `/var/tmp` files and directories become eligible for cleanup after **30 days** (`q /var/tmp 1777 root root 30d`).
* `systemd-tmpfiles-clean.timer` runs `systemd-tmpfiles --clean` 15 minutes after boot and daily thereafter, using access, modification and status-change timestamps per `tmpfiles.d(5)`.

`boot.tmp.cleanOnBoot` is left `false` so reboots do not wipe `/tmp` unexpectedly (enabling it
adds a boot-time `D! /tmp` rule in `00-nixos.conf`, separate from daily aging). On a host,
inspect the active rule and timer with:

```sh
cat /etc/tmpfiles.d/tmp.conf
systemctl list-timers systemd-tmpfiles-clean.timer
```

## Rollback

To recover, choose a previous generation in systemd-boot, or run
`sudo nixos-rebuild switch --rollback` on the machine as the operator.
Revert the source PR to keep the next deployment consistent. Keep known-good
generations until the rollout finishes. Back up mutable data and handle
credential revocation separately.
