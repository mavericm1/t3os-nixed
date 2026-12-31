Each directory here defines a NixOS machine named after that directory.

After booting a new machine, use your administrator login and choose
**Enroll** in `t3os-manage`. Sign in to GitHub first if the installer
did not provision an enrollment credential for this fleet. If you entered
the fleet repository during installation, run `t3os-fleet enroll` to
preview the diff and `t3os-fleet enroll --publish` to open a PR. From an
operator workstation use `nix run .#fleet -- enroll OWNER/REPO atlas --user mira`.
Replace `mira` with the username selected during installation. Append
`--publish` after reviewing the preview.

Check the generated Nix code, public keys, SSH fingerprint, age recipient
fingerprint and disk UUIDs against the console before approval. Keep private
keys and unencrypted secrets outside this repository. The optional
`preferences.json` file is reserved for administrator changes through
**Fleet → Configure**.
