# Secrets without an extra server

For a small or medium Git-managed fleet, use
[sops-nix](https://github.com/Mic92/sops-nix) with an age identity per host
and one or more independent operator recipients. Operators can recover and
rotate secrets offline. A host can decrypt only files addressed to it.
Keep each machine's secrets in its own file.

Use an external secret broker for short-lived, dynamically issued database
or cloud credentials when that becomes necessary. A service such as
[Vault](https://developer.hashicorp.com/vault/docs/secrets) adds availability,
authentication and recovery responsibilities. It is optional here.

## First secret

On a trusted operator workstation, in the private fleet checkout and on a
review branch, run the following after enrollment.

```sh
nix run .#fleet -- secrets init
nix run .#fleet -- secrets edit atlas
```

`init` creates an age identity if needed at
`$XDG_CONFIG_HOME/sops/age/keys.txt`, normally `~/.config/sops/age/keys.txt`.
Set `SOPS_AGE_KEY_FILE` to use another identity outside the checkout.
Back it up securely before relying on it. The helper writes only public
recipients to `operators.age`. Verify each operator and host recipient
out of band before granting it access.

`edit` invokes SOPS with the public operators and `hosts/atlas/age.pub`.
Choose a trusted local editor that avoids persistent backups of plaintext.
Set `EDITOR` or `SOPS_EDITOR` if needed. Add a value for `example` in the
editor, save and exit. Only ciphertext and SOPS metadata should remain in
`hosts/atlas/secrets.yaml`. Key names are visible.

Enable just the keys required by the host in `hosts/atlas/default.nix`.
The generated file already points at the local age identity.

```nix
sops.defaultSopsFile = ./secrets.yaml;
sops.secrets.example = {
  owner = "root";
  mode = "0400";
};
```

Review the encrypted file and the Nix declarations, then commit
`operators.age`, `hosts/atlas/secrets.yaml` and the host declaration on the
operator branch. After deployment the example is available at
`/run/secrets/example`. Verify metadata with `sudo stat -L /run/secrets/example`.
Avoid printing the value in logs, prompts or PRs.

Never write a plaintext secret into an option, derivation, a file tracked by
Git, the ISO or the [Nix store](https://nix.dev/manual/nix/stable/store/secrets).
Use a runtime file path or systemd credentials. Avoid expressions such as
`builtins.readFile /run/secrets/example`.

## Proposal credential

Prefer an independent, narrowly scoped GitHub identity per host. Set up
[the repository protections](fleet.md#protect-the-repository-before-granting-agent-access)
first. A credential readable by the agent is usable by **every process**
running as that agent. Never put a personal administrative token here.

Add a `fleet_github_token` key via `secrets edit atlas`. In its host module
with `config` in scope, declare the following alongside `sops.defaultSopsFile`.

```nix
sops.secrets.fleet_github_token = {
  owner = config.t3os.user;
  mode = "0400";
};
t3os.fleet.tokenFile = config.sops.secrets.fleet_github_token.path;
```

The helper supplies that credential to GitHub transport and the GitHub CLI
only when needed. It never embeds the value in the repository URL or Nix
configuration. Operator enrollment uses the operator's own GitHub login.

## Rotation and recovery

* The installer creates `/var/lib/sops-nix/key.txt` locally under a root-only
  directory. Treat a reinstall as a new identity. Verify the replacement
  `age.pub` fingerprint at the console before changing recipients.
* After changing a host recipient or the public list of operators, run
  `nix run .#fleet -- secrets rekey atlas` and approve the recipient diff.
  Repeat for each affected host. Review the ciphertext changes.
* Rekeying changes who can unwrap the current file key. A retired identity
  may still read historical ciphertext. Rotate the underlying service
  credentials and the SOPS data key after exposure. Revoke lost tokens
  directly at their issuer.
* Standard SOPS editing and decryption need no network once the tools are
  present. Keep a tested operator recovery key separate from the fleet.
  A backup containing encrypted files alone cannot recover lost keys.
