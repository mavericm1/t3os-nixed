# Agent proposals

Try the command directly first, then an appropriate `nix run`, `nix shell`
or project development environment. A missing tool belongs in user space.
For a required host change, edit only `settings/hosts/<hostname>.json`.
Preserve the other settings. Use `settings/fleet.json` only for a genuine
fleet-wide need. The administrator maintains the Nix modules, scripts,
instructions, deployment settings and secrets.

Start with `t3os-fleet start <topic>`. Enter the checkout it prints, edit
the JSON, review `git diff`, commit the data, run `t3os-fleet check` and
use `t3os-fleet submit --help`. Include the diagnosis, affected machines,
verification and rollback. Every submission requires review.

For example, a confirmed Intel virtual function requiring Xe on device
`8086:46a6` could use the following host setting. It changes driver selection
for all matching functions and needs a reboot. Leave working drivers alone.

```json
{
  "graphics": { "xeDeviceIds": ["46a6"], "intelMedia": true },
  "streaming": { "hardwareEncoding": true }
}
```

To open a port only on a trusted interface, use this shape.

```json
{ "networking": { "interfaces": { "tailscale0": { "tcpPorts": [8443] } } } }
```

| Key | Accepted data |
| --- | --- |
| `services` | Boolean enable flags for `avahi`, `fstrim`, `fwupd`, `power-profiles-daemon`, `printing`, `qemuGuest`, `tailscale` and `thermald` |
| `sysctl` | Kernel setting names mapped to integers, for example `{"fs.inotify.max_user_watches":1048576}` |
| `tcpPorts`, `udpPorts` | Lists of global firewall ports. Prefer an interface-specific change when possible. |
| `networking` | Boolean `wifiPowersave` and `interfaces`, keyed by exact interface name with `tcpPorts` and/or `udpPorts` lists |
| `hardware` | Boolean `bluetooth` and `bluetoothPowerOnBoot` |
| `graphics` | Boolean `intelMedia` and `xeDeviceIds`, a list of lowercase four-digit hexadecimal Intel IDs |
| `streaming` | Boolean `enable`, `autoStart` and `hardwareEncoding`, a `resolution` such as `1920x1080` and a list of trusted `interfaces` |

The trusted [schema](../../settings.nix) validates both files before
merging. Host keys override matching fleet keys. Lists replace the
corresponding proposed list. Other NixOS modules may add firewall rules.
Administrator preferences take precedence over proposed toggles. Inspect
the effective configuration in the GitHub Actions review summary.
