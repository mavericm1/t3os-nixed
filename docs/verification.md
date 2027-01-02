# Verification

Run these checks from the OS repository. Use a modern Nix with flakes enabled.

```sh
nix flake check --no-update-lock-file
nix flake check --all-systems --no-build --no-update-lock-file \
  --option allow-import-from-derivation false
nix run .#test-fleet
T3OS_TEST_BUILD=1 nix run .#test-fleet -- Fleet.test_review_real_host_diff
T3OS_TEST_BUILD=1 nix run .#test-fleet -- Fleet.test_operator_instructions_follow_fleet_and_host_changes
nix build --no-link .#test-deployment
nix build --no-link .#test-spaces
nix run .#test-iso
nix run .#test-iso -- --wifi
nix run .#test-iso -- --personalized --wifi
nix run .#test-iso -- --write-usb /path/to/older-generic.iso --wifi --tailscale
nix run .#test-iso -- --tailscale
nix run .#test-iso -- --personalized --tailscale
nix run .#test-iso -- --personalized --scsi --tailscale
nix run .#test-iso -- --stream
```

* [Module checks](../tests/modules.nix) cover disabled and enabled imports,
  appliance access policy, automatic garbage collection and host overrides,
  loopback binding, version pinning and mixed architecture inventory.
  They evaluate a KVM guest with Bochs and an Intel GPU using Xe, plus a
  bare-metal Intel machine that keeps i915.
  [Hardware tests](../tests/test_hardware.py) use fixture PCI devices
  and simulated encoder outcomes to exercise selection, timeout and fallback.
  The native flake checks also exercise the tool
  profile, installer safety gates, Tailscale failure cleanup, updater
  behavior, Git policy, ISO manifests, SSH presets and local SOPS credential
  storage. Nix's shell builders run ShellCheck.
* [Fleet integration tests](../tests/test_fleet.py) use disposable local Git
  repositories, a real two-host Nix evaluation, SOPS and throwaway age
  recipients. They exercise the enrollment preview, proposal branches,
  data-only self-enrollment, administrator preferences, scoped network
  settings, graphics, invalid changes, signed setup, encrypted reader rotation,
  adding and removing the test marker, snapshot updates, migration to a
  Git input and a lockfile-only update. GitHub and remote record reads are
  simulated. No real pull request or login is needed. The optional
  `T3OS_TEST_BUILD=1` run executes the CI planner and builds and compares
  both systems for a single changed host in a two-host fleet. The guide
  test covers OS updates, shared Markdown, host isolation and deletions.
  With `T3OS_TEST_BUILD=1` it also checks both hosts' built guides.
* [Deployment tests](../tests/test_deployment.py) check the approval
  rules with simulated API responses and fetch a real temporary Git tree.
  They exercise moved branches, withdrawn reviews, failed checks, token
  permissions, interrupted activation and a failed boot health check.
  [Signing tests](../tests/test_signing.py) generate temporary Ed25519 keys,
  sign real Git tags, verify single-host and fleet scopes, check the setup
  receipt and reject wrong signers, changed history, expiry and replay.
  Simulated SSH destinations cover immediate checks after signing, previews,
  manual hosts, mismatched policies and partial fleet failures.
  The [UEFI deployment VM](../tests/deployment.nix) uses a local Git remote,
  simulated GitHub metadata and prebuilt test generations. It waits for a
  valid SSH signature, activates through the real systemd timer, rolls back
  when a required unit is missing and checks that a failed commit stays
  blocked. The VM exercises `check-now` over loopback SSH, verifies that
  a paused timer stays paused, queues a signed kernel change without
  a sudo password and reboots into the staged system. It also checks
  that the agent, extra arguments and other administrator commands get
  no passwordless access. A disposable [T3 launcher](../tests/t3_vm.py)
  verifies the updater runs as the agent without reader access. It stages
  an update during an active run, then an SSH check at the same fleet
  revision exercises a real user service restart and loopback health check.
  [Updater tests](../tests/test_updater.py) also simulate connected clients,
  terminals, parked workers, handoffs, deleted and rolled-back history,
  missing state, concurrent activity, pins and failed updates.
  The VM requires KVM on x86-64 Linux.
  The same VM runs the real Nix collector on its own disk. It checks
  that the newest eight system generations and the separate user profile
  survive. After reboot, the test advances the guest clock to verify that
  an unreferenced store path survives day 14 and is collected on day 15.
* The [per-agent spaces and `/tmp` cleanup VM](../tests/spaces.nix)
  (`nix build --no-link .#test-spaces`) checks that `t3os guide` and all
  five protected home links show the combined instructions. It exercises socket activation of
  `t3os-spaced` as the unprivileged agent, two concurrent isolated Xvnc +
  Openbox displays with negative `Xauthority` checks and zero new TCP
  listeners, per-space and aggregate cgroup memory/swap/task limits,
  literal argument preservation in `t3os space exec`, detached `t3os space run`,
  isolated Chromium launches via `t3os space browser`, RFB viewer socket
  access both directly and from inside `t3os-sunshine`'s `PrivateTmp`
  namespace, `maxWaiting` eviction with `~/Downloads/screen-N` preservation,
  hold/disconnect/reconnect reuse, grace-period teardown and inherited
  NixOS 10-day `/tmp` and 30-day `/var/tmp` aging (including day-9 survival
  and day-11 removal) on a disk-backed root filesystem.
  [Space unit tests](../tests/test_spaces.py) cover slot allocation,
  FIFO/symlink lock safety, concurrent single-flight creation, ABA lease
  isolation, launch-vs-teardown serialization, shutdown draining, failed
  cleanup retry, URL validation, symlink-safe deletion, Unix socket RPC
  and deterministic 30-minute timer transitions.
* [USB acceptance tests](../tests/usb.py) require x86-64 Linux with access
  to `/dev/kvm`. Allow 8 GiB guest RAM, about 15 GiB temporary space and
  space for Nix store paths. The test boots an OVMF guest with the read-only
  ISO as USB mass storage on an emulated EHCI controller, no network
  and a disposable sparse 64 GiB virtual disk. It
  refuses the live media, checks that cancellation leaves the disk unchanged,
  confirms the install and verifies that the used disk appears for reinstall.
  The second boot omits live media and restricts networking
  to local SSH forwarding. The test compares the console host key to SSH
  and verifies that the garbage collection timer is active. It runs the
  collector before testing the offline tools on the fresh installation.
  It checks that the chosen username, administrator UID 1000 and agent UID 1001
  match the fleet record and on-disk ownership, verifies sudo
  with the supplied password and checks agent isolation, frozen instructions,
  writable project state, direct and offline Nix commands, disk layout,
  local flake evaluation, Tailscale selection, automatic desktop startup,
  credential permissions and persistence, shutdown, Moonlight availability
  and a separate temporary display over SSH.
  It checks the reduced Facter record and software encoding fallback.
  The agent evaluates a temporary fleet with the four public enrollment
  files and compares it with the administrator's installed hardware record.
  With `--tailscale` the unprivileged agent changes a local preference,
  the administrator reverses it using password-protected sudo and the
  agent retains operator access after a daemon restart.
  Without a guest channel, the QEMU guest agent must stay inactive.
* `--scsi` attaches the ISO as a virtual CD-ROM and the target as a VirtIO
  SCSI disk named `drive-scsi0`. The test creates an old GPT and ext4
  filesystem in the guest. It checks that a mounted partition blocks
  selection, compares hashes of both GPT regions and the old filesystem
  after cancellation, then confirms erasure and boots the replacement OS.
  It attaches a second display adapter and a virtio serial channel. Both
  graphics adapters must appear in the report, and the agent must answer
  a real [`guest-ping`](https://www.qemu.org/docs/master/interop/qemu-ga-ref.html#command-QGA-qapi-schema-guest-ping)
  from the hypervisor on the live ISO and again after installing.
* `--wifi` uses two simulated wireless radios inside the VM. It enters a
  disposable password through the real NetworkManager picker, saves the
  selected connection and checks its permissions and automatic reconnection
  after reboot. No physical adapter or external network is needed.
  Add `--personalized` to supply the network through an encrypted ISO profile
  instead. The guest must join without a second password prompt, get an
  address over DHCP and reconnect after the user opts in to saving it.
* `--personalized` builds a private copy with disposable keys and a
  synthetic GitHub credential. It drives the full-screen installer at 80×24,
  unlocks the profile, installs with LUKS2 and types one passphrase at
  the next boot. It checks all three encrypted volumes, the generated LUKS
  UUIDs, role-specific credential files and a local `gh` invocation. No
  GitHub token or live tailnet is required.
* `--write-usb PREVIOUS_ISO` runs the management wizard in an additional
  offline guest. Supply a previous generic T3OS Nixed ISO with Wi-Fi preset
  support when using `--wifi`. The guest tests mounted-drive refusal and
  cancellation, then writes an 8 GiB emulated USB stick using the older
  base. It updates that stick with the current base and compares the
  encrypted profile and new system contents before booting the written
  media through the full personalized installation test. Allow an additional
  11 GiB for the two generic inputs and the written portion of the virtual
  stick. No physical drive or host sudo access is needed.
* `--stream` runs [TigerVNC Viewer and Moonlight](../tests/streaming.py)
  on independent displays inside the guest. A [client network namespace](../tests/stream-network.sh)
  simulates a late `tailscale0` join and an untrusted LAN. The clients
  use the real desktop ports and the Sunshine web API with the browser
  origin set to the simulated tailnet address. The test checks the LAN
  firewall, app list, Openbox and tint2 recovery, password changes and
  reconnects. It sends mouse and keyboard events through both clients,
  checks decoded pixels from the same terminal and verifies that viewer
  resizing and 720p streaming leave the 1920×1080 workspace intact.
  A separate PulseAudio receiver checks a 731 Hz tone to catch silent
  audio streams. No external tailnet, speakers or physical display are used.

## Continuous integration

[CI](../.github/workflows/ci.yml) runs on pull requests, pushes to `main` and `dev`, and
manual dispatches using GitHub-hosted `ubuntu-24.04` runners with KVM and
`magic-nix-cache-action` (backed by the repository's GitHub Actions cache, with
FlakeHub and diagnostic telemetry disabled):

* **Always on every PR, push to `main`/`dev`, and manual dispatch**:
  `nix flake check --no-update-lock-file`,
  `nix flake check --all-systems --no-build --no-update-lock-file --option allow-import-from-derivation false`,
  and `nix run --no-update-lock-file .#test-fleet`.
* **Path-triggered KVM VM tests on PRs (always on `main`/`dev` pushes and manual dispatch)**:
  `.#test-spaces` runs when `flake.*`, `nix/modules/{appliance,host,spaces,streaming}.nix`,
  `nix/{spaces,streaming,tools}/`, `nix/source.nix`, `tests/{spaces,modules}.nix`, or
  `.github/workflows/ci.yml` change; `.#test-deployment` runs when `flake.*`,
  `nix/modules/{appliance,deployment,garbage-collection}.nix`, `nix/{deployment,operator}/`,
  `nix/source.nix`, `tests/{deployment.nix,deployment_vm.py,modules.nix}`, or `.github/workflows/ci.yml` change.
* **Opt-in live ISO VM test ([Live ISO VM test](../.github/workflows/iso-test.yml))**:
  apply the `run-iso-tests` label to a PR (or dispatch the workflow manually) to run
  `nix run --no-update-lock-file .#test-iso -- --stream` in a separate workflow so
  labeling never cancels main PR checks. This workflow intentionally omits
  `magic-nix-cache-action` so multi-gigabyte ISO images do not evict cached PR check
  and VM derivations. Note that GitHub's manual dispatch UI only lists workflows
  present on the repository's default branch (`main`).
* **Automatic `flake.lock` refresh ([Update flake.lock](../.github/workflows/update-flake-lock.yml))**:
  active once merged to the default branch (`main`), running weekly (Mondays at
  06:00 UTC) against `dev` or on manual dispatch against `dev`/`main`. A
  read-only job runs `nix flake update` and verifies `nix flake check`, then a
  separate write-enabled job opens or updates a `chore/update-flake-lock-<base>`
  PR with the verified `flake.lock`. Without a custom token, `GITHUB_TOKEN`
  requires enabling *Allow GitHub Actions to create and approve pull requests* in
  repository settings and `GITHUB_TOKEN`-generated PR CI runs require manual
  maintainer approval; configure an optional `FLAKE_UPDATE_TOKEN` repository
  secret (`Contents: Read and write`, `Pull requests: Read and write`) to run
  full PR CI automatically without approval.
* Branch protection can require the single aggregate **`CI ready`** check.

## Publish a generic ISO

Run [Release live ISO](../.github/workflows/release.yml) from the Actions tab
on `main` with an unused version such as `v0.1.0-alpha.7`. Alternatively,
push a reviewed `vMAJOR.MINOR.PATCH` tag. A suffix such as `-rc.1` marks
the release as a prerelease. The manual run creates the tag only at
publication. A regular push to `main` leaves releases unchanged.

The build job has read-only repository access. It checks the flake and
fleet, builds the generic ISO, runs the deployment VM, per-agent spaces VM,
offline USB streaming and encrypted SCSI installation tests when KVM is
available, then [packages and verifies](../.github/package-iso.sh) the
numbered parts. A separate publication job checks the artifact and hashes
again before publishing with the workflow token. It has no private image
inputs. Never add a personal profile, SSH private key or fleet token to
the release job.

To verify the public assets, use an empty directory and [download the
release](installer.md#download-or-build-the-iso), then pass its absolute
path to `nix run .#test-iso -- --iso /path/to/t3os-nixed-x86_64-linux.iso`
from this checkout.

## Further release checks

Use a disposable machine for network and hardware acceptance. Review the
T3 Code installer revision and hash independently when changing them. Check
`t3 --version` before and after `t3os update-t3`. Confirm the process ID
stays unchanged until a requested restart and check the loopback UI.

The virtual displays exercise software fallback. Verify [hardware encoding](streaming.md#check-the-encoder)
on a real GPU or passed-through virtual function before rolling it out.
A VM cannot establish physical firmware compatibility, Tailscale account
approval, GitHub branch protection, real secret recovery or runtime support
on ARM and macOS. Test those with a trusted canary before wider deployment.
Operators should retain physical recovery access and verify backups.
