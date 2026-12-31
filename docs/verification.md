# Verification

Run these checks from the OS repository. Use a modern Nix with flakes enabled.

```sh
nix flake check --no-update-lock-file
nix flake check --all-systems --no-build --no-update-lock-file \
  --option allow-import-from-derivation false
nix run .#test-fleet
nix run .#test-iso
nix run .#test-iso -- --tailscale
```

* [Module checks](../tests/modules.nix) cover disabled and enabled imports,
  appliance access policy, loopback binding, version pinning and mixed
  architecture inventory. The native flake checks also exercise the tool
  profile, installer safety gates, Tailscale failure cleanup, updater
  behavior, Git policy and encryption. Nix's shell builders run ShellCheck.
* [Fleet integration tests](../tests/test_fleet.py) use disposable local Git
  repositories, a real two-host Nix evaluation, SOPS and throwaway age
  recipients. They exercise the enrollment preview, proposal branches,
  invalid changes, recipient rotation, snapshot updates, migration to a
  Git input and a lockfile-only update. GitHub and remote record reads are
  simulated. No real pull request or login is needed.
* [USB acceptance tests](../tests/usb.py) require x86-64 Linux with access
  to `/dev/kvm`. Allow 8 GiB guest RAM, about 15 GiB temporary space and
  space for Nix store paths. The test boots an OVMF guest with the read-only
  ISO as USB, no network and a disposable sparse 64 GiB virtual disk. It
  rejects the USB, cancels once, confirms the actual test install and then
  refuses the used disk. The second boot omits USB and restricts networking
  to local SSH forwarding. The test compares the console host key to SSH,
  checks both accounts, frozen instructions, writable project state, direct
  and offline Nix commands, disk layout, local flake evaluation, Tailscale
  selection and a temporary display over SSH.

## Further release checks

Use a disposable machine for network and hardware acceptance. Review the
T3 Code installer revision and hash independently when changing them. Check
`t3 --version` before and after `t3os update-t3`. Confirm the process ID
stays unchanged until a requested restart and check the loopback UI.

A VM cannot establish physical firmware compatibility, Tailscale account
approval, GitHub branch protection, real secret recovery or runtime support
on ARM and macOS. Test those with a trusted canary before wider deployment.
Operators should retain physical recovery access and verify backups.
