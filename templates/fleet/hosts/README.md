Each directory here defines a NixOS machine named after that directory.

After booting a new machine, log into GitHub as its human operator. If you
entered the fleet repository during installation, run `t3os-fleet enroll` to
preview the diff and `t3os-fleet enroll --publish` to open a PR. From an
operator workstation use `nix run .#fleet -- enroll OWNER/REPO atlas` and
append `--publish` after reviewing the preview.

Check the generated Nix code, public keys, SSH fingerprint, age recipient
fingerprint and disk UUIDs against the console before approval. Keep private
keys and unencrypted secrets outside this repository.
