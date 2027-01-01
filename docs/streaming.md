# Share one desktop over Tailscale

The appliance starts one persistent **TigerVNC Xvnc** desktop at boot.
Sunshine captures that same X11 display for Moonlight. Connect either
client or use both at once. The agent can open a window there with
`t3os desktop xterm`. Everyone sees the same windows, keyboard focus
and pointer. The administrator's physical console stays separate.

**Give access only to people you trust with the entire agent account.**
Clients can use its files, browser, running terminals and GitHub access.
Restrict the host in your [tailnet access policy](https://tailscale.com/kb/1018/acls).
Each machine generates its own credentials when it first starts. They
are absent from the ISO, Nix store and fleet repository.

## Connect without a tunnel

1. Join the appliance and client to the same tailnet. On the appliance,
   sign in as the administrator and run `t3os-manage`. If needed, use
   **Host → Tailscale** to join. If you skipped Tailscale at install,
   enable it under **Fleet → Configure** and deploy that change first.
2. Open **Share → Connect**. Use the displayed **Tailscale IPv4 address**
   in place of `100.101.102.103` below. The default firewall opens
   these services only on `tailscale0`. An offline or unjoined machine
   still starts the desktop. It becomes reachable when it joins.
3. Open **Share → Access** on a private terminal for the VNC password,
   initial Sunshine login and SHA-256 certificate fingerprint. This uses
   password-protected sudo. An existing Sunshine login stays in effect.

### TigerVNC

Enter `100.101.102.103::5900` in TigerVNC Viewer. The double colon
selects a TCP port. Enter the VNC password when prompted. With Nix,
you can launch the viewer directly.

```sh
nix run github:mavericm1/t3os-nixed#vncviewer -- 100.101.102.103::5900
```

Use a viewer supporting `TLSVnc`. Unencrypted and unauthenticated
connections are disabled. [TigerVNC passwords](https://tigervnc.org/doc/vncpasswd.html)
use only eight characters and the password file is reversible. Keep
the service on a trusted tailnet. **Share → Rotate** generates a new
random VNC password for future connections. Existing connections stay
open. To revoke current access, restrict the tailnet policy, rotate the
password, save work and stop the desktop.

### Sunshine and Moonlight

1. Open `https://100.101.102.103:47990` on the client. Compare Sunshine's
   self-signed certificate fingerprint with **Share → Access** before
   signing in. Use the exact address shown in **Connect** for browser
   requests. The host configures [allowed origins](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2configuration.html#csrf_allowed_origins)
   when the interface gets its address.
2. Sign in with the existing Sunshine account or the generated login.
   First-time setup happens over loopback before the network listener
   opens. You can change this login in Sunshine. Share stops displaying
   the initial password once you change it.
3. Open [Moonlight](https://moonlight-stream.org/), manually add
   `100.101.102.103`, then approve **your client's** PIN in Sunshine.
   Select **Desktop** to join the persistent workspace. Start with
   720p at 30 fps on smaller machines.

```sh
nix run github:mavericm1/t3os-nixed#moonlight
```

**Terminal** and **Chromium** launch on the shared display. **T3 Code**
opens the local T3 Code web app when the managed server is enabled.
It needs its first online download and may request its own pairing.
Moonlight carries desktop audio through a dedicated PulseAudio sink.

## Resolution and reconnects

[Xvnc](https://tigervnc.org/doc/Xvnc.html) owns display `:90`. The default
desktop is 1920×1080. A VNC window resize cannot resize it for everyone
else. Turn off remote resizing in the viewer and use local scaling or
scrolling. Choosing 720p in Moonlight scales the video stream. Set the
actual workspace size in **Fleet → Configure → Desktop size**.

Close either client to disconnect. Applications opened on the desktop
stay alive across viewer disconnects. Quitting an app through Moonlight
can close that app. Reconnect with **Desktop** to pick up where you
left off. If Openbox or tint2 exits, the service starts it again on the
same display. Changing the trusted interface's IP restarts Sunshine to
update its pairing page. Reconnect Moonlight using the new address.

From an agent shell, run `t3os desktop COMMAND` to use this same display
and audio server. For isolated per-agent X11 spaces with 30-minute post-use
cleanup (viewable from a terminal inside `:90` via `t3os space view <slot|key>`
or over SSH socket forwarding) and short-lived Xvfb displays, see
[private and shared screens](architecture.md#private-and-shared-screens).

## Check the encoder

At startup the service tries to encode one H.264 High frame on accessible
VA-API render nodes, starting with Intel. It passes the first working node
to Sunshine as [`adapter_name`](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2configuration.html#adapter_name).
An emulated display can stay attached for the VM console while a second
GPU encodes the stream. A failed or missing hardware probe selects software.
The virtual X11 display and audio work either way.

Use **Host → Graphics** for a local test. To check the service account
and see what Sunshine actually chose, run these commands after starting
the desktop and connecting a client.

```sh
sudo -u agent t3os-hardware --check
sudo journalctl -b -u t3os-sunshine --no-pager | grep -Ei 'encoder|vaapi|renderD|libx264'
```

Look for a successful H.264 probe and `h264_vaapi` in the session log.
The preference line alone only records the launch request. `libx264` means
CPU encoding. If the Intel device shows no render node, check its [kernel
driver and VM passthrough](hardware.md#intel-virtual-functions). Node
numbers can change when hardware is added or reordered. Restart the
desktop after a hardware change, saving any work first.

To keep the CPU encoder, turn off **Fleet → Configure → Prefer hardware
video encoding** for the host. The equivalent Nix setting is
`t3os.streaming.hardwareEncoding = false;`. Apply it through the normal
fleet review and deployment process.

## Stop, restart and upgrade

Save work before **Share → Stop**, a service restart, a reboot or a fleet
switch that replaces this unit. These actions close the desktop and its
applications. **Share → Start** starts it again. To stay stopped across
boots, disable automatic startup in the host's fleet preferences.
Remove untrusted Moonlight clients in the Sunshine console separately.

```sh
sudo systemctl status t3os-sunshine
sudo journalctl -u t3os-sunshine -b
sudo systemctl stop t3os-sunshine
sudo systemctl start t3os-sunshine
```

To upgrade an installed machine, [update the fleet input](updates.md#t3os-nixed-distribution),
review the diff and deploy when the session can end. Existing Sunshine
credentials and client pairings in the agent's `~/.config/sunshine`
are reused. The generated VNC password and initial web login live in
`/var/lib/t3os-streaming`, accessible to the agent and root. Treat
backups of both directories as sensitive. Existing `autoStart = false`
overrides still apply. **Review any extra trusted interfaces before
deploying** because they will also admit VNC and the web console.

## Change host settings

Choose **Fleet → Configure**, select a host and review the streaming,
startup, size and interface settings. Changes go through a PR and a
[reviewed deployment](fleet.md#deploy-one-reviewed-host). Changing the
desktop size or trusted interface list restarts the desktop on activation.
Save work first or stage the change for the next boot. To allow a
trusted LAN, add its exact interface name from `ip -br address`, such as
`enp3s0`. An empty list leaves the firewall closed to remote clients.
Adding an interface permits connections from that network. Restrict
tailnet access to the clients you trust.

For a fleet role or a custom app, put a module like this in the private
fleet. The `cmd` value is a trusted shell command run as the agent. Keep
credentials out of it. The preferences menu changes built-in settings only.
Use `lib.mkDefault` for role defaults a host may override.

```nix
{ lib, pkgs, ... }:
{
  t3os.streaming = {
    enable = lib.mkDefault true;
    autoStart = lib.mkDefault true;
    hardwareEncoding = lib.mkDefault true;
    resolution = lib.mkDefault "1920x1080";
    interfaces = lib.mkDefault [ "tailscale0" ];
    extraApps = [
      { name = "Files"; cmd = "${pkgs.pcmanfm}/bin/pcmanfm"; }
    ];
  };
}
```

The module requires encrypted streams, disables UPnP and excludes the
Sunshine web port from its firewall rules. It allows TCP 47984, 47989 and
48010 and UDP 47998, 47999, 48000, 48002 and 48010 on the selected
interfaces. Keep router port forwarding off. The service uses virtual
input and a private `/dev`. Hardware encoding exposes DRM render nodes
to the service. Display control, physical input, a physical desktop mirror
and gamepads are outside this profile.

See [the module](../nix/modules/streaming.nix),
[Sunshine configuration](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2configuration.html)
and the [Moonlight setup guide](https://github.com/moonlight-stream/moonlight-docs/wiki/Setup-Guide).
