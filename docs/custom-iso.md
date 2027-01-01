# Prepare a private installer

Start from the [generic USB image](installer.md). Use a trusted workstation
and a private directory **outside Git**. Run the menu as your regular user.

```sh
nix run github:mavericm1/t3os-nixed#manage
```

From a local checkout, run `nix run .#manage`. Choose **ISO → Customize**.
Select a verified generic ISO, or leave the source blank to build it with
an x86-64 Linux builder. Choose a new output path outside the checkout.
You can preset a username, hostname, fleet repository, SSH public keys,
Wi-Fi, Tailscale and LUKS2. Leave the hostname blank to reuse the media
for multiple machines. Give every machine a different hostname.

Paste the fleet's GitHub URL, such as `https://github.com/example-org/my-fleet`.
For each key, paste one `ssh-ed25519 …` public key line or enter a path
such as `~/.ssh/id_ed25519.pub`. You can mix the two methods. Check the
fingerprint and choose whether to add another key. Never paste a private key.

## Preset Wi-Fi

In **ISO → Customize**, use a generic image that supports Wi-Fi presets.
Leave the base path blank to build one from the current flake. A generic
image that only offers the manual Wi-Fi picker is too old for presets.

1. Choose **Yes** at **Include a Wi-Fi network in the encrypted USB profile?**
   You can leave the fleet and GitHub settings blank.
2. Enter the exact network name (SSID). Choose **Personal** for WPA2/WPA3
   and enter the Wi-Fi password twice, or **Open** for a network without
   a password. If the access point hides its name, mark the network as hidden.
3. Review the network name and choose a separate USB passphrase. This
   protects the whole profile, even for an open network.

The [live installer](installer.md#wi-fi-during-installation) asks before
connecting. You can use the saved password without typing it again, switch
networks or install offline. **Keep Wi-Fi after reboot?** defaults to **No**.
Choose **Yes** on each machine that should reconnect.

You can preset one network per image. For **Personal**, enter 8–63 printable
ASCII characters or a 64-digit hexadecimal key. The builder doesn't support
enterprise authentication.

**Refresh** keeps the preset and its USB passphrase. Use a compatible base
when refreshing. To change the network or password, choose **Customize**
and create a new private image.

## Update an existing private ISO

The **base ISO supplies the installer**. Changing the management tool alone
leaves the installer on previously written media unchanged. To pick up
agent self-enrollment, local Tailscale operator access and the previous
hardware improvements, use a generic image from `v0.1.0-alpha.5` or later,
or leave the base field blank for a fresh build.

Choose **ISO → Refresh**, select your existing private ISO, then choose the
new generic base and a new output filename. Only the install profile is
carried over. Encrypted credentials stay encrypted with the same passphrase.
They are authenticated and validated at installation. The original file
stays untouched. Boot the new file in your VM or write it to USB.

```sh
nix run github:mavericm1/t3os-nixed#custom-iso -- \
  --profile-from ./t3os-nixed-private.iso \
  --iso ./t3os-nixed-x86_64-linux.iso \
  --output ./t3os-nixed-refreshed.iso
```

## From the command line

From a local checkout, this example builds a fresh base and prompts privately
for the Wi-Fi password and a separate USB passphrase. The SSID is visible in
your shell history. Use the menu if you prefer to enter it privately.

```sh
nix run .#custom-iso -- --wifi "Workshop 5G" --output ../workshop-private.iso
```

The following example prompts for one GitHub token for both local enrollment
and agent access. Replace the sample username and repository. You can also
add `--wifi "Workshop 5G"` to this command.

```sh
nix run github:mavericm1/t3os-nixed#custom-iso -- \
  --iso ./t3os-nixed-x86_64-linux.iso \
  --username mira --repo https://github.com/example-org/my-fleet \
  --ssh-key ~/.ssh/id_ed25519.pub \
  --tailscale --encrypt --github \
  --output ./t3os-nixed-private.iso
```

| Option | Behavior |
| --- | --- |
| `--iso PATH` | Use an existing generic ISO. Omit to build from the locked flake. |
| `--username NAME`, `--hostname HOST` | Pre-fill editable human login and fleet hostname. |
| `--profile-from PRIVATE.iso` | Reuse just the existing profile. Omit new settings and token options. |
| `--repo URL` | Set the private fleet. GitHub clone addresses and `OWNER/REPO` also work. Required for GitHub provisioning. |
| `--ssh-key FILE.pub` or `--ssh-key "ssh-ed25519 …"` | Repeat for up to 16 OpenSSH Ed25519 public keys. Comments and duplicate keys are removed. These authorize both the administrator and `agent`. |
| `--encrypt`, `--no-encrypt` | Suggest the disk encryption choice. Choose the passphrase at installation. |
| `--tailscale`, `--no-tailscale` | Suggest joining a tailnet. Enabling it makes `agent` the [local operator](installer.md#local-tailscale-access). Login and approval remain interactive. |
| `--wifi SSID` | Include one Wi-Fi network. Enter the WPA2/WPA3 Personal password at the prompt. |
| `--wifi-hidden` | The network named by `--wifi` hides its SSID. |
| `--wifi-open` | The network named by `--wifi` has no password. The profile is still encrypted. |
| `--github` | Ask for one token usable for enrollment and agent GitHub operations. |
| `--separate-github` | Ask for different enrollment and agent tokens. Recommended for fleets. |
| `--output FILE.iso` | Create a new file, default `t3os-nixed-private.iso`. Existing files are refused. |

**Keep passwords and tokens out of commands, flakes, GitHub Actions inputs and issues.**
The builder reads credentials at the terminal. With Wi-Fi or GitHub enabled,
[age](https://github.com/FiloSottile/age) asks for a separate USB passphrase
and encrypts the entire profile before it is added to the ISO. Choose a long,
unique passphrase and keep it separate from the media. With public defaults
only, anyone holding the image can read the defaults.

Only the generic system goes through a Nix build. The local tool checks the
base profile, adds the new profile with `xorriso`, preserves boot metadata,
writes a mode `0600` image outside the Nix store and prints its SHA-256.
Keep this copy private. Do not publish it in a release or use it as a flake
input. Flash the **complete** private ISO with a raw USB image writer.

## What the installer asks

Unlock a protected profile at the live console after selecting the target disk.
Check the administrator name, SSH key fingerprints and fleet. The wizard
asks separately whether to install the GitHub credentials. Declining or
changing the repository skips them. Confirm Tailscale and disk encryption.
If prompted, choose whether to connect to Wi-Fi and keep it after reboot.
Review the partition plan and type the exact erase phrase. **This replaces
all partitions on the selected disk.**

A profile cannot name the target disk, authorize a wipe, supply login or
disk passwords, run scripts, carry private SSH keys or bypass confirmation.
Set the local sudo password at the installed system's `passwd` prompt.

## What the token can do

**Every process running as `agent` can use the agent token**, including
apps controlled through VNC or Moonlight. Shared mode gives those processes the same
GitHub permissions as the enrollment token. The repository check in the
installer only controls when it provisions the credential. GitHub enforces
the token's actual scope. A shared identity cannot distinguish an agent's
actions from the human's actions in branch rules and audit history.

Prefer short-lived [fine-grained tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
and separate identities for fleet enrollment and agent work. Limit access
to the intended repositories. For a proposal, the helper needs contents
and pull requests read/write. Keep administration, workflow changes and
review bypass out of agent access. Set up [repository protections](fleet.md#protect-the-repository-before-granting-agent-access)
before granting write access.

After boot, use **Enroll** to preview a PR. The agent can use `gh` and
Git over HTTPS for the permitted repositories. Rotate or remove credentials
through **Host → GitHub**. Revoke old tokens at GitHub as well. Provision
separate credentials per machine where practical. Reusing a sealed USB
also reuses its token until you rotate it. See [host credential storage
and recovery](secrets.md#local-github-access).
