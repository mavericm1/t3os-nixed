# Hardware detection and fleet policy

Boot the live image and run `t3os-hardware --check` before installing.
On an installed appliance use **Host → Graphics**. On an older Linux
installation you can run the same check without changing the system.

```sh
nix run --refresh github:mavericm1/t3os-nixed#hardware -- --check
```

The output shows the PCI address, vendor and device ID, active driver and
render nodes for each display adapter. A VM can have both a virtual console
and a usable GPU with no monitor. Check for a successful H.264 encode
on the latter. [Check the Sunshine session](streaming.md#check-the-encoder)
separately to see the encoder in use.

## What the installer records

| Part | Owner and purpose |
| --- | --- |
| `hardware-configuration.nix` | [`nixos-generate-config`](https://nixos.org/manual/nixos/stable/#sec-installation-manual) records storage, filesystems, UUIDs and boot modules. Keep the generated file with this host. |
| `facter.json` | The installer combines selected [NixOS Facter](https://nixos.org/manual/nixos/stable/#module-hardware-facter) fields with a scan of every PCI display controller. This catches secondary, headless and unbound devices. |
| `default.nix` | The host loads the report via `hardware.facter.reportPath`. It also holds reviewed choices such as a driver override. |
| Appliance modules | Shared defaults provide firmware, graphics support, VM integration and the [streaming service](streaming.md). The portable profile leaves the host unchanged. |

The report contains CPU vendor, VMX/SVM flags, VM type, display PCI
addresses and IDs, and recognized driver modules when available. The full
Facter output can include serial numbers and network identifiers. Keep it
out of Git. Enrollment checks the reduced schema before staging it. Disk
UUIDs and public keys still identify a machine, so keep the fleet private.

The first system boots from a prebuilt closure, even offline. On x86-64
the live image and installed appliance include Mesa, [Intel media
drivers](https://wiki.nixos.org/wiki/Intel_Graphics), the oneVPL GPU
runtime, `lspci` and `vainfo`. The administrator and `agent` get render
access. The reviewed generation uses the host report to include supported
active graphics modules in the initrd. The kernel handles normal device
binding. An unbound card, a proprietary driver or a hardware quirk can
still need an explicit fleet setting.

## Proxmox and QEMU

1. In [Proxmox](https://github.com/proxmox/pve-docs/blob/master/qm.adoc#L1398-L1432)
   enable **VM → Options → QEMU Guest Agent**. Fully shut down the guest
   and start it again after changing that setting.
2. Inside the installed system check **Host → Status**, or run
   `systemctl is-active qemu-guest-agent`. If it is inactive, check for
   `/dev/virtio-ports/org.qemu.guest_agent.0`. The hypervisor provides it.
3. In the Proxmox summary, check for the guest's reported IP addresses.

The appliance uses `services.qemuGuest.enable` for QEMU/KVM guests.
The live ISO, generic first boot and machines without a report also
include the NixOS service. Its udev rule starts it only when the virtio channel
appears. A bare-metal report disables it. This agent serves the hypervisor
and runs separately from the unprivileged user named `agent`. Operators
can explicitly set `services.qemuGuest.enable = false;` in a host module.

## Intel virtual functions

Keep the default driver unless a particular device needs an override. In
a VM the installer offers Xe when the kernel recognizes a compatible Intel
adapter. Choose **Yes** for a passed-through SR-IOV virtual function known
to require Xe. The device ID alone cannot distinguish that case from a
physical GPU. The choice affects **every Intel display with that ID**.

For example, a guest with a Bochs console and a working Intel `8086:46a6`
virtual function can use this one host setting.

```nix
t3os.graphics.xeDeviceIds = [ "46a6" ];
```

On first boot the installer supplies module options. The reviewed
system uses the [kernel's paired parameters](https://www.kernel.org/doc/html/next/gpu/rfc/xe.html)
`i915.force_probe=!46a6` and `xe.force_probe=46a6`. The virtual console
keeps its driver. If the running system already uses an explicit pair and
the matching card is bound to Xe, `t3os-hardware --profile` prints the
corresponding Nix setting. It never copies the whole kernel command line.

## Enroll a customized machine

For a machine already set up by hand, keep the working installation
intact. Complete [steps 1 and 2 of the first fleet walkthrough](first-fleet.md#1-check-the-vm-and-github-login).
Use a fleet pinned to alpha.4 or newer. If yours predates this release,
[refresh the OS input](updates.md) first. The following example uses
`atlas` and a public OS input. Run it as the administrator on that host.

```sh
fleet=example-org/t3os-fleet  # Replace with your private GitHub repository
nix run --refresh github:mavericm1/t3os-nixed#fleet -- enroll "$fleet" --prepare
```

Change into the **exact checkout printed by the command** under
`~/Code/fleet-changes/`. The helper has staged the standard files and
stopped before evaluation or publication. It leaves extra local modules
behind. Review the staged code and compare it with the working host.
For an older install without a report, run the following in that checkout.

```sh
nix run github:mavericm1/t3os-nixed#hardware -- --report > hosts/atlas/facter.json
nix run github:mavericm1/t3os-nixed#hardware -- --profile
```

Edit **only the proposal's** `hosts/atlas/default.nix`. Keep the existing
disk and machine imports, keys, username and service settings. Replace
any import of a local graphics workaround with the equivalent reviewed
options. For the example above, the relevant lines inside the module are

```nix
hardware.facter.reportPath = ./facter.json;
t3os.graphics.xeDeviceIds = [ "46a6" ];
```

Use the second line only for the matching device that requires this
override. Keep each setting once. If you have additional local changes,
review and translate them into the private fleet before deploying.

```sh
git add -- hosts/atlas/default.nix hosts/atlas/facter.json
git diff --cached
nix run .#fleet -- check
nix eval --json .#nixosConfigurations.atlas.config --apply \
  'c: { guest = c.services.qemuGuest.enable; inherit (c.boot) kernelParams; }'
```

After checking the settings and the public key fingerprints, publish
this branch using your administrator's GitHub login. Running enrollment
again would start over with a fresh checkout.

```sh
git commit -m "Enroll atlas with reviewed graphics settings"
git push -u origin HEAD
gh pr create --base main --fill
```

Review and merge the PR, then [stage the first deployment](first-fleet.md#4-deploy-on-the-vm)
from the persistent checkout. Use `boot` for driver changes, keep console
access and verify both the guest agent and the encoder after restarting.

## Maintain hardware across a fleet

* **After adding or replacing hardware**, create a review branch from
  current fleet `main`. On the affected host, run `t3os-hardware --report`
  into a temporary file, compare it with `hosts/<name>/facter.json` and
  stage the reviewed differences. Recheck driver overrides independently.
  The report contains no persistent render node number.
* **For repeated exceptions**, add a module such as `roles/intel-vf.nix`
  in the private fleet and import `../../roles/intel-vf.nix` from the
  relevant hosts. Use [`nixos-hardware`](https://github.com/NixOS/nixos-hardware)
  for a known model where appropriate. Pin the input and review its
  effects on one machine before deploying more widely.
* **Next step for the management menu** is to preview a rescan as a
  report diff and offer a separate PR. Preserve host choices and flag
  missing devices for human review. Never rewrite a deployed host or
  discover policy by importing arbitrary files from `/etc/nixos`.
