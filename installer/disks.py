"""Linux disk inventory and safety checks shared by the installer and USB writer."""

import json
import re
import subprocess
from pathlib import Path

SYS_BLOCK = Path("/sys/dev/block")
GIB = 1024**3


def devices():
    subprocess.run(["udevadm", "settle", "--timeout=15"], check=True)
    columns = (
        "PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,HOTPLUG,MOUNTPOINTS,DISK-SEQ,MAJ:MIN,"
        "FSTYPE,PTTYPE,PARTLABEL,PARTUUID,UUID"
    )
    result = subprocess.check_output(
        ["lsblk", "--json", "--bytes", "--tree", "-o", columns]
    )
    return json.loads(result)["blockdevices"]


def ineligible(d, *, usb=False):
    if d["type"] != "disk" or not re.fullmatch(
        r"/dev/(sd[a-z]+|vd[a-z]+|nvme\d+n\d+)", d["path"]
    ):
        return "not a supported whole disk"
    # Only the workstation writer requires a removable USB device. The
    # live installer also accepts internal disks and VirtIO SCSI without TRAN.
    if usb and (
        d["tran"] != "usb"
        or not d["rm"]
        or not re.fullmatch(r"/dev/sd[a-z]+", d["path"])
    ):
        return "not a removable USB stick"
    if d["ro"]:
        return "read-only"
    if not d["disk-seq"]:
        return "missing disk identity"
    if not d["size"]:
        return "no media"
    if not usb and d["size"] < 60_000_000_000:
        return "smaller than 60 GB"
    parts = d.get("children", [])
    if any(p.get("type") != "part" or p.get("children") for p in parts):
        return "in use by another block device"
    if any(any(node["mountpoints"]) for node in [d, *parts]):
        return "mounted or active swap"
    return None


def check_idle(disk):
    for node in [disk, *disk.get("children", [])]:
        if any((SYS_BLOCK / node["maj:min"] / "holders").iterdir()):
            raise ValueError(f"{disk['path']} is in use by another block device")


def printable(value):
    return "".join(c for c in value if c.isprintable())


def describe_disk(disk):
    fields = [
        f"{disk['size'] / GIB:.1f} GiB",
        disk["model"] or "Unknown model",
        disk["serial"] or "No serial",
    ]
    if disk["tran"]:
        fields.append(disk["tran"])
    if disk["rm"]:
        fields.append("removable")
    if disk["hotplug"]:
        fields.append("hotplug")
    return "  ".join(map(printable, fields))


def contents(disk):
    count = len(disk.get("children", []))
    if count:
        return f"{count} partition{'s' if count != 1 else ''}"
    return printable(
        disk.get("fstype") or disk.get("pttype") or "no partitions detected"
    )


def select_usb(ui, *, update=False):
    available = {}
    skipped = []
    for disk in devices():
        if disk["type"] != "disk" or disk["tran"] != "usb":
            continue
        path = disk["path"]
        problem = ineligible(disk, usb=True)
        if problem:
            skipped.append(f"{path}  {problem}")
            continue
        try:
            check_idle(disk)
        except (ValueError, OSError) as error:
            skipped.append(str(error))
            continue
        available[path] = disk
    if not available:
        raise ValueError(
            "No eligible USB stick. Connect a writable, removable USB drive and "
            "unmount its partitions first." + "".join(f"\n{line}" for line in skipped)
        )
    choice = ui.choose(
        "Update a USB installer" if update else "Select a USB stick",
        (
            "Read the existing profile with sudo and keep it on a new base. "
            "All other data will be lost."
            if update
            else "The entire stick will be erased."
        )
        + " Check the size and serial.\nYou will confirm before any writes.",
        [
            (path, ("" if ui.graphical else f"{path}  ") + describe_disk(disk))
            for path, disk in available.items()
        ],
        back="Cancel",
    )
    return available[choice]


def confirm_usb(ui, disk, *, source="", update=False):
    path = disk["path"]
    phrase = f"ERASE {path}"
    warning = (
        "Rewrite this USB stick and preserve its installer profile. All other data will be lost."
        if update
        else "Writing the installer erases this entire USB stick. All data will be lost."
    )
    answer = ui.ask(
        "Confirm USB erasure",
        f"{path}  {describe_disk(disk)}\n"
        f"Current contents: {contents(disk)}\n\n"
        f"{printable(source)}\n{warning}\n"
        f"Type '{phrase}' to proceed",
    )
    if answer != phrase:
        raise ValueError("confirmation did not match, USB stick untouched")
    current = next((d for d in devices() if d["path"] == path), None)
    if current != disk or ineligible(current, usb=True):
        raise ValueError("USB drive changed since selection, USB stick untouched")
    check_idle(current)
