"""PCI inventory and encoder selection without access to host graphics devices."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "installer"), str(ROOT / "templates/fleet/.github")]
import facts
import hardware


class Graphics(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(hardware, "PCI", self.root))
        self.enterContext(patch.object(hardware, "DRI", self.root / "dev" / "dri"))
        self.enterContext(patch.object(hardware, "QEMU_PORT", self.root / "qga"))

    def device(
        self, slot, vendor, device, driver="", module="", node=None, code="030000"
    ):
        path = self.root / slot
        path.mkdir()
        (path / "vendor").write_text("0x" + vendor)
        (path / "device").write_text("0x" + device)
        (path / "class").write_text("0x" + code)
        (path / "modalias").write_text("pci:v0000" + vendor + "d0000" + device.upper())
        if driver:
            binding = self.root / "drivers" / driver
            binding.mkdir(parents=True, exist_ok=True)
            (path / "driver").symlink_to(binding)
            if module and not (binding / "module").is_symlink():
                (binding / "module").symlink_to(self.root / "modules" / module)
        if node:
            (path / "drm" / node).mkdir(parents=True)
            hardware.DRI.mkdir(parents=True, exist_ok=True)
            (hardware.DRI / node).touch()
        return path

    def atlas(self):
        self.device("0000:00:01.0", "1234", "1111", "bochs-drm", "bochs")
        self.device("0000:01:00.0", "8086", "46a6", "xe", "xe", "renderD129")
        self.device("0000:01:00.1", "8086", "51c8", "snd_hda_intel", code="040300")
        return hardware.adapters()

    def test_atlas_keeps_both_displays_and_only_public_facts(self):
        cards = self.atlas()
        self.assertEqual([c["driver"] for c in cards], ["bochs-drm", "xe"])
        self.assertEqual(cards[1]["nodes"], [str(hardware.DRI / "renderD129")])
        raw = {
            "smbios": {"serial": "private"},
            "virtualisation": "kvm",
            "hardware": {
                "cpu": [
                    {"vendor_name": "GenuineIntel", "features": ["vmx", "private"]}
                ],
                "network_interface": [{"mac": "private"}],
                "graphics_card": [{"serial": "private"}],
            },
        }
        with patch.object(hardware, "machine_facts", return_value=raw):
            report = hardware.facter_report(cards)
        approved = facts.public_report(json.dumps(report))
        self.assertNotIn("private", approved)
        self.assertNotIn("renderD", approved)
        self.assertIn("vmx", approved)
        self.assertIn("bochs", approved)
        self.assertIn("46a6", approved)
        for unknown in ({"smbios": {}}, {"hardware": raw["hardware"]}):
            with self.assertRaises(ValueError):
                facts.public_report(json.dumps(report | unknown))

    def test_xe_is_a_deliberate_choice_per_id(self):
        cards = self.atlas()
        ui = Mock()
        with patch.object(hardware, "read", return_value=""):
            self.assertEqual(
                hardware.choose_xe(ui, cards, {"virtualisation": "none"}), []
            )
            ui.confirm.assert_not_called()
            ui.confirm.return_value = False
            self.assertEqual(
                hardware.choose_xe(ui, cards, {"virtualisation": "kvm"}), []
            )
            ui.confirm.return_value = True
            ids = hardware.choose_xe(ui, cards, {"virtualisation": "kvm"})
        self.assertEqual(ids, ["46a6"])
        self.assertEqual(
            hardware.modprobe_options(ids),
            "options i915 force_probe=!46a6\noptions xe force_probe=46a6\n",
        )
        self.assertEqual(
            hardware.nix_profile(ids),
            't3os.graphics.xeDeviceIds = lib.mkDefault [ "46a6" ];',
        )
        self.assertEqual(hardware.modprobe_options([]), "")
        with self.assertRaises(ValueError):
            hardware.nix_profile(["*"])

    def test_keep_only_matching_explicit_running_driver_pair(self):
        cards = self.atlas()
        cmdline = "i915.force_probe=!46a6,!1234 xe.force_probe=46a6,1234 private=value"
        ui = Mock()
        with patch.object(hardware, "read", return_value=cmdline):
            self.assertEqual(
                hardware.choose_xe(ui, cards, {"virtualisation": "kvm"}), ["46a6"]
            )
            ui.confirm.assert_not_called()
        with patch.object(hardware, "read", return_value="xe.force_probe=46a6"):
            self.assertEqual(hardware.active_overrides(cards), [])
        with patch.object(
            hardware, "read", return_value=hardware.modprobe_options(["46a6"])
        ):
            self.assertEqual(hardware.active_overrides(cards), ["46a6"])

    def test_unbound_and_headless_devices_do_not_require_a_monitor(self):
        self.device("0000:02:00.0", "8086", "46a6", code="030200")
        self.device("0000:00:01.0", "1af4", "1050", "virtio-pci", code="038000")
        self.device("0000:00:03.0", "0000", "bad\ncode")
        cards = hardware.adapters()
        self.assertEqual([c["driver"] for c in cards], ["virtio-pci", "unbound"])
        with patch.object(
            subprocess, "run", return_value=Mock(stdout="i915\nxe\n")
        ) as resolve:
            self.assertTrue(hardware.supports_xe(cards[1]))
            self.assertEqual(resolve.call_args.args[0][1], "--resolve-alias")
        self.assertIsNone(hardware.select_encoder(cards))

    def test_prefers_working_intel_over_first_render_node_and_falls_back(self):
        self.device("0000:00:02.0", "1002", "73bf", "amdgpu", "amdgpu", "renderD128")
        cards = self.atlas()
        intel = str(hardware.DRI / "renderD129")
        amd = str(hardware.DRI / "renderD128")
        with patch.object(hardware, "encode_test", return_value="") as encode:
            self.assertEqual(hardware.select_encoder(cards), intel)
            encode.assert_called_once_with(intel)
        with patch.object(hardware, "encode_test", side_effect=["device rejected", ""]):
            self.assertEqual(hardware.select_encoder(cards), amd)
        with patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 6)
        ):
            self.assertIsNone(hardware.select_encoder(cards))
        with (
            patch("os.access", return_value=False),
            patch.object(subprocess, "run") as probe,
        ):
            self.assertIsNone(hardware.select_encoder(cards))
            probe.assert_not_called()

    def test_facter_failure_keeps_pci_information(self):
        cards = self.atlas()
        with (
            patch("os.geteuid", return_value=0),
            patch.object(subprocess, "run", side_effect=FileNotFoundError),
            patch.object(
                hardware, "local_facts", return_value={"virtualisation": "kvm"}
            ),
        ):
            report = hardware.facter_report(cards)
        self.assertEqual(report["virtualisation"], "kvm")
        self.assertEqual(len(report["hardware"]["graphics_card"]), 2)

    def test_qemu_channel_survives_a_hidden_hypervisor(self):
        with patch.object(hardware, "machine_facts", return_value={}):
            self.assertNotIn("virtualisation", hardware.facter_report([]))
            hardware.QEMU_PORT.touch()
            self.assertEqual(hardware.facter_report([])["virtualisation"], "qemu")


if __name__ == "__main__":
    unittest.main()
