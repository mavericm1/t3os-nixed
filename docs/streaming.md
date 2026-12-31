# Share the agent desktop and apps

Use **Sunshine** on the NixOS appliance and **Moonlight** on the receiving
computer. The host can run headless. It creates a 1920×1080 virtual X11
desktop with Openbox, a panel, keyboard and mouse input, and its own audio
sink. It leaves the administrator's physical display alone.

**A paired client can control the agent account**, including projects, active
sessions, browser data and any GitHub access. App shortcuts launch on the
same display. Other windows can be visible. Pair only clients you trust with
the entire account. Use a separate machine or account for a different trust
boundary.

## Pair a client

1. Connect both machines to the same tailnet. If needed, choose **Host →
   Tailscale** in `t3os-manage`. The default firewall permits Moonlight on
   `tailscale0` only. For a private LAN, see the settings below.
2. As the administrator on the installed host, run `t3os-manage` and choose
   **Share → Start**. Record the IP shown in **Share → Pair**.
3. From the receiving computer, open an SSH tunnel and leave it running.
   Replace `mira` and `atlas.local` with your login and host address. Verify
   the SSH fingerprint recorded during installation.

   ```sh
   ssh -N -o ExitOnForwardFailure=yes -L 47990:127.0.0.1:47990 mira@atlas.local
   ```

4. On that computer, visit [the Sunshine console](https://localhost:47990).
   Sunshine uses a self-signed certificate. Check that the tunnel connected
   to the intended machine before continuing. Set a unique Sunshine login
   on first use. Keep this console off the network.
5. Launch [Moonlight](https://moonlight-stream.org/) on the client. You can
   use `moonlight` on a T3OS Nixed appliance or run it directly with Nix.

   ```sh
   nix run github:mavericm1/t3os-nixed#moonlight
   ```

6. Manually add the host using the IP from step 2. Select it, then enter
   Moonlight's displayed PIN in the Sunshine console. Approve your client,
   close the SSH tunnel when done and open **Desktop** or a listed app.
   Start with 720p at 30 fps on smaller hosts.

**Desktop** reconnects to the shared workspace. **Terminal** and **Chromium**
start apps on that workspace. **T3 Code** opens the host's loopback web
app when the managed server is enabled. It needs its first online download
and may request T3 pairing separately. Sunshine pairing is independent.

To show a program from an agent shell, use `t3os desktop COMMAND` while
Sunshine runs. For example, run `t3os desktop xterm`. For a separate
short-lived display, see [private screens and VNC](architecture.md#private-and-shared-screens).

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

## Stop and reconnect

Disconnecting a client can leave its session running. Save work and use
**Share → Stop** to end the desktop and its applications. Remove clients
you no longer trust in the Sunshine console. The service starts on demand
by default. You can also use these commands as the administrator.

```sh
sudo systemctl start t3os-sunshine
sudo systemctl status t3os-sunshine
sudo journalctl -u t3os-sunshine -b
sudo systemctl stop t3os-sunshine
```

## Change host settings

Choose **Fleet → Configure**, select a host and review the streaming,
startup, size and interface settings. Changes go through a PR and a
[reviewed deployment](fleet.md#deploy-one-reviewed-host). To allow a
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
    autoStart = lib.mkDefault false;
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
