# NixOS agent fleet

Each directory under `hosts/` is a machine. Operators own `common.nix`, host
records, roles, scripts, instruction files, secrets, CI and the distribution
source. Treat the lockfile as a reviewed change to code that runs on every host.

## Operator quick reference

Run from the fleet root. Replace `OWNER/REPO` with the fleet repository.
Use `--publish` on `enroll` or `update` only after reviewing a preview.

```sh
nix run .#fleet -- enroll OWNER/REPO atlas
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

After merging, adopt one machine at a time from a clean reviewed checkout.

```sh
nixos-rebuild boot --flake .#atlas \
  --build-host operator@atlas.local --target-host operator@atlas.local \
  --sudo --ask-sudo-password
ssh -t operator@atlas.local sudo systemctl reboot
```

Use `boot` for the first transition from partition labels to disk UUIDs.
Verify the new generation before continuing with other machines.

## Agent proposals

Try the current command first, then `nix run`, `nix shell` or `nix develop`.
For a required OS change read [the permitted settings](settings/hosts/README.md)
and use `t3os-fleet start`, `check` and `submit`. Agents must leave managed
instructions and scripts frozen. They can request a lockfile-only refresh
through `t3os-fleet update` on machines configured with a GitHub input.
