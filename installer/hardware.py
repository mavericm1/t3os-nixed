"""Discover display adapters, export a minimal NixOS Facter report and test VA-API."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PCI = Path("/sys/bus/pci/devices")
DRI = Path("/dev/dri")
QEMU_PORT = Path("/dev/virtio-ports/org.qemu.guest_agent.0")
BDF = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")
ID = re.compile(r"[0-9a-f]{4}")
# A driver name from sysfs is useful to the operator. Only known, in-tree
# modules belong in an initrd, and an unbound device has no module to copy.
MODULES = {
    "amdgpu",
    "ast",
    "bochs",
    "i915",
    "mgag200",
    "qxl",
    "radeon",
    "virtio_gpu",
    "vmwgfx",
    "xe",
}


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def link_name(path):
    try:
        return path.readlink().name
    except OSError:
        return ""


def adapters():
    """Include secondary, headless and unbound VGA, 3D and display functions."""
    cards = []
    for path in sorted(PCI.glob("*")):
        if not BDF.fullmatch(path.name) or not read(path / "class").startswith("0x03"):
            continue
        vendor = read(path / "vendor").removeprefix("0x")
        device = read(path / "device").removeprefix("0x")
        if not ID.fullmatch(vendor) or not ID.fullmatch(device):
            continue
        # VirtIO binds the PCI transport first, the DRM driver below it.
        parents = [path, *sorted(path.glob("virtio[0-9]*"))]
        driver = module = ""
        nodes = []
        for parent in parents:
            driver = link_name(parent / "driver") or driver
            module = link_name(parent / "driver/module") or module
            nodes.extend(
                str(DRI / entry.name)
                for entry in sorted((parent / "drm").glob("renderD*"))
                if re.fullmatch(r"renderD[0-9]+", entry.name)
            )
        if module not in MODULES:
            module = driver if driver in MODULES else None
        cards.append(
            {
                "slot": path.name,
                "vendor": vendor,
                "device": device,
                "driver": driver or "unbound",
                "module": module,
                "nodes": nodes,
            }
        )
    return cards


def describe(card):
    node = ", ".join(card["nodes"]) or "no render node"
    return (
        f"{card['slot']}  {card['vendor']}:{card['device']}  {card['driver']}  {node}"
    )


def local_facts():
    # nixos-facter requires root. A human preview can collect the same
    # small set of CPU and hypervisor fields without elevating privileges.
    info = {
        key.strip(): value.strip()
        for line in read(Path("/proc/cpuinfo")).split("\n\n", 1)[0].splitlines()
        if ":" in line
        for key, value in [line.split(":", 1)]
    }
    cpu = {
        "vendor_name": info.get("vendor_id"),
        "features": info.get("flags", "").split(),
    }
    try:
        vm = subprocess.run(
            ["systemd-detect-virt", "--vm"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        vm = ""
    return {"hardware": {"cpu": [cpu]}, "virtualisation": vm}


def machine_facts():
    if os.geteuid() != 0:
        return local_facts()
    try:
        result = subprocess.run(
            [
                "nixos-facter",
                "--hardware",
                "cpu,pci,sysfs,udev",
                "--log-level",
                "error",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=25,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        print(
            "NixOS Facter unavailable. Keeping PCI graphics and standard NixOS hardware detection.",
            file=sys.stderr,
        )
        return local_facts()


def facter_report(cards):
    # Never write the full report to the target, a Git checkout or the store.
    # It contains DMI, serial numbers and other persistent machine identifiers.
    raw = machine_facts()
    report = {"version": 1, "hardware": {"graphics_card": []}}
    for card in cards:
        report["hardware"]["graphics_card"].append(
            {
                "sysfs_bus_id": card["slot"],
                "vendor": {"hex": card["vendor"], "value": int(card["vendor"], 16)},
                "device": {"hex": card["device"], "value": int(card["device"], 16)},
                "driver_modules": [card["module"]] if card["module"] else [],
            }
        )
    # Only the CPU vendor, relevant virtualization flags and hypervisor
    # affect the profiles we use. nixos-generate-config owns disks and UUIDs.
    cpus = raw.get("hardware", {}).get("cpu") or []
    if cpus and cpus[0].get("vendor_name") in ("GenuineIntel", "AuthenticAMD"):
        report["hardware"]["cpu"] = [
            {
                "vendor_name": cpus[0]["vendor_name"],
                "features": sorted(
                    {"svm", "vmx"}.intersection(cpus[0].get("features") or [])
                ),
            }
        ]
    vm = raw.get("virtualisation")
    if QEMU_PORT.exists() and vm not in ("kvm", "bochs", "qemu"):
        vm = "qemu"
    if vm in ("kvm", "qemu", "bochs", "microsoft") or (
        vm == "none" and "cpu" in report["hardware"]
    ):
        report["virtualisation"] = vm
    return report


def supports_xe(card):
    if card["vendor"] != "8086":
        return False
    if card["driver"] == "xe":
        return True
    alias = read(PCI / card["slot"] / "modalias")
    if not alias.startswith("pci:"):
        return False
    try:
        result = subprocess.run(
            ["modprobe", "--resolve-alias", alias],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        return "xe" in result.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return False


def active_overrides(cards):
    # Carry over only explicit, paired driver selections for a present PCI ID.
    # Never put the kernel command line (which may contain secrets) in a report.
    params = read(Path("/proc/cmdline")).split()

    def selected(module):
        values = [
            v.split("=", 1)[1] for v in params if v.startswith(module + ".force_probe=")
        ]
        if not values:
            # The prebuilt installer system uses modprobe options until
            # the fleet generation supplies the equivalent kernel parameters.
            values = re.findall(
                rf"^options {module} force_probe=([!0-9a-f,]+)$",
                read(Path("/etc/modprobe.d/t3os-bootstrap.conf")),
                re.MULTILINE,
            )
        return set(values[-1].split(",")) if values else set()

    xe, i915 = selected("xe"), selected("i915")
    return sorted(
        {
            c["device"]
            for c in cards
            if c["vendor"] == "8086"
            and c["driver"] == "xe"
            and c["device"] in xe
            and "!" + c["device"] in i915
        }
    )


def choose_xe(ui, cards, report):
    ids = set(active_overrides(cards))
    # A guest often lacks the PF's sysfs link. A device ID alone cannot
    # distinguish an SR-IOV VF from a physical device with the same ID.
    if report.get("virtualisation") in ("qemu", "kvm", "bochs", "microsoft"):
        for device in sorted({c["device"] for c in cards if supports_xe(c)} - ids):
            if ui.confirm(
                "Intel graphics",
                f"Use Xe for a passed-through Intel virtual function (8086:{device})?\n\n"
                "Choose Yes for an SR-IOV virtual function that requires Xe. "
                "This overrides i915 for every Intel display with this device ID. "
                "Choose No to keep normal kernel selection.",
            ):
                ids.add(device)
    return sorted(ids)


def nix_profile(ids):
    if not ids:
        return "# Normal kernel driver selection."
    if not all(ID.fullmatch(device) for device in ids):
        raise ValueError("Invalid Intel PCI device ID.")
    values = " ".join(json.dumps(device) for device in ids)
    return f"t3os.graphics.xeDeviceIds = lib.mkDefault [ {values} ];"


def modprobe_options(ids):
    if not ids:
        return ""
    return (
        "options i915 force_probe=" + ",".join("!" + d for d in ids) + "\n"
        "options xe force_probe=" + ",".join(ids) + "\n"
    )


def encode_test(node):
    """Test an actual H.264 frame under the caller's device permissions."""
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-vaapi_device",
                node,
                "-f",
                "lavfi",
                "-i",
                "color=size=1280x720",
                "-vf",
                "format=nv12,hwupload",
                "-frames:v",
                "1",
                "-c:v",
                "h264_vaapi",
                "-profile:v",
                "high",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    if result.returncode:
        return next(iter(result.stderr.splitlines()), "H.264 encode failed")
    return ""


def select_encoder(cards, *, verbose=False):
    # A virtual console is often card0. Render node numbers can change at boot.
    # Bound probe time so a stalled driver cannot consume the readiness window.
    deadline = time.monotonic() + 8
    for card in sorted(cards, key=lambda c: c["vendor"] != "8086"):
        for node in card["nodes"]:
            if time.monotonic() >= deadline:
                return None
            if not os.access(node, os.R_OK | os.W_OK):
                error = "no read/write access"
            else:
                error = encode_test(node)
            if verbose:
                print(f"{node}  {error or 'H.264 VA-API encode passed'}")
            if not error:
                return node
    return None


def main():
    parser = argparse.ArgumentParser(prog="t3os-hardware", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--profile",
        action="store_true",
        help="show a Nix setting for active, explicit Xe overrides",
    )
    mode.add_argument(
        "--report",
        action="store_true",
        help="print the filtered Facter JSON for a fleet host",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="test hardware H.264 encoding as this account",
    )
    mode.add_argument("--sunshine-device", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    cards = adapters()
    if args.profile:
        print(nix_profile(active_overrides(cards)))
        return
    if args.report:
        print(json.dumps(facter_report(cards), indent=2, sort_keys=True))
        return
    if args.sunshine_device:
        print(select_encoder(cards) or "")
        return
    print("PCI displays")
    print("\n".join(map(describe, cards)) or "No PCI displays found.")
    ids = active_overrides(cards)
    if ids:
        print("Active Xe override for " + ", ".join(ids))
    if args.check:
        node = select_encoder(cards, verbose=True)
        print(
            f"Sunshine candidate: VA-API on {node}"
            if node
            else "Sunshine fallback: software"
        )


if __name__ == "__main__":
    main()
