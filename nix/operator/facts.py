"""Allow the installer's reduced Facter schema, never an entire machine dump."""

import json
import re


def public_report(data):
    if len(data) > 65536:
        raise ValueError(
            "Unexpectedly large facter.json. Export with t3os-hardware --report."
        )
    report = json.loads(data)
    if not isinstance(report, dict) or report.get("version") != 1:
        raise ValueError("Expected a version 1 hardware report.")
    if report.keys() - {"version", "hardware", "virtualisation"} or report.get(
        "virtualisation"
    ) not in (
        None,
        "qemu",
        "kvm",
        "bochs",
        "microsoft",
        "none",
    ):
        raise ValueError("Unfiltered facter.json. Export with t3os-hardware --report.")
    hw = report.get("hardware")
    if not isinstance(hw, dict) or hw.keys() - {"graphics_card", "cpu"}:
        raise ValueError("Unexpected hardware fields in facter.json.")
    if (
        not isinstance(hw.get("cpu", []), list)
        or not isinstance(hw.get("graphics_card"), list)
        or (report.get("virtualisation") == "none" and not hw.get("cpu"))
    ):
        raise ValueError("Malformed hardware report.")
    for cpu in hw.get("cpu", []):
        if (
            not isinstance(cpu, dict)
            or cpu.keys() != {"vendor_name", "features"}
            or cpu["vendor_name"] not in ("AuthenticAMD", "GenuineIntel")
            or cpu["features"] not in ([], ["vmx"], ["svm"], ["svm", "vmx"])
        ):
            raise ValueError("Unexpected CPU fields in facter.json.")
    for card in hw["graphics_card"]:
        if (
            not isinstance(card, dict)
            or card.keys() != {"sysfs_bus_id", "vendor", "device", "driver_modules"}
            or not re.fullmatch(
                r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", str(card["sysfs_bus_id"])
            )
            or not isinstance(card["driver_modules"], list)
            or not all(
                isinstance(m, str) and re.fullmatch("[a-z0-9_]{1,32}", m)
                for m in card["driver_modules"]
            )
        ):
            raise ValueError("Unexpected graphics fields in facter.json.")
        for field in ("vendor", "device"):
            pci_id = card[field]
            if (
                not isinstance(pci_id, dict)
                or pci_id.keys() != {"hex", "value"}
                or not isinstance(pci_id["hex"], str)
                or not re.fullmatch("[0-9a-f]{4}", pci_id["hex"])
                or int(pci_id["hex"], 16) != pci_id["value"]
            ):
                raise ValueError("Invalid PCI ID in facter.json.")
    # Canonicalize to drop duplicate keys before writing anything to Git.
    return json.dumps(report, sort_keys=True, indent=2) + "\n"
