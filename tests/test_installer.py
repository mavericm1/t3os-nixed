"""Unit checks for the safety gates. No real block devices or network services."""

import subprocess
import sys
import unittest
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
import install


def disk(**overrides):
    return {
        "path": "/dev/nvme0n1",
        "type": "disk",
        "ro": False,
        "rm": False,
        "hotplug": False,
        "tran": "nvme",
        "mountpoints": [None],
        "disk-seq": 3,
        "size": 64_000_000_000,
        "maj:min": "259:0",
        **overrides,
    }


class Installer(unittest.TestCase):
    def test_required_username_retries_invalid_and_reserved_names(self):
        invalid = [
            "",
            "   ",
            "root",
            "agent",
            "sshd",
            "nixbld42",
            "-bad",
            "dev name",
            "0dev",
            "UPPER",
            "à",
            "a" * 32,
            "a;id",
            "../x",
        ]
        with (
            patch("builtins.input", side_effect=[*invalid, "dev-1_two"]) as prompt,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(
                install.read_username(["root", "agent", "sshd"]), "dev-1_two"
            )
            self.assertEqual(prompt.call_count, len(invalid) + 1)
        for login in ("a", "a" * 31, "mira"):
            with patch("builtins.input", return_value=login):
                self.assertEqual(install.read_username([]), login)

    def test_only_eligible_whole_devices(self):
        self.assertIsNone(install.ineligible(disk()))
        self.assertIsNone(install.ineligible(disk(path="/dev/vda", tran="virtio")))
        for change in (
            {"path": "/dev/nvme0n1p1"},
            {"path": "/dev/loop0"},
            {"ro": True},
            {"rm": True},
            {"hotplug": True},
            {"tran": "usb"},
            {"tran": None},
            {"mountpoints": ["/"]},
            {"children": [{}]},
            {"disk-seq": None},
            {"size": 59_999_999_999},
            {"type": "part"},
        ):
            with self.subTest(change=change):
                self.assertIsNotNone(install.ineligible(disk(**change)))

    def test_identity_changed_after_selection(self):
        with (
            patch.object(install, "devices", return_value=[disk(**{"disk-seq": 4})]),
            patch.object(install, "check_blank") as probe,
        ):
            with self.assertRaisesRegex(ValueError, "changed"):
                install.verify_disk(disk(), [])
            probe.assert_not_called()

    def test_signatures_and_inconclusive_probes_stop_install(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "holders").mkdir()
            with (
                patch.object(Path, "resolve", return_value=base),
                patch.object(install, "output", return_value="gpt") as scan,
                patch.object(subprocess, "run") as blkid,
            ):
                with self.assertRaisesRegex(ValueError, "signature"):
                    install.check_blank(disk())
                blkid.assert_not_called()
                scan.return_value = ""
                for code in (0, 1, 4, 8):
                    blkid.return_value.returncode = code
                    with self.assertRaisesRegex(ValueError, "blank-device probe"):
                        install.check_blank(disk())
                blkid.return_value.returncode = 2
                install.check_blank(disk())
                (base / "holders/in-use").touch()
                with self.assertRaisesRegex(ValueError, "in-use"):
                    install.check_blank(disk())

    def test_no_route_skips_login(self):
        log = StringIO()
        with (
            redirect_stdout(log),
            patch.object(install, "output", return_value=""),
            patch.object(subprocess, "Popen") as spawn,
        ):
            install.join_tailnet("atlas")
            self.assertIn("sudo tailscale up", log.getvalue())
            spawn.assert_not_called()

    def test_tailnet_login_uses_target_state_and_stops_private_daemon(self):
        for success in (True, False):
            with self.subTest(success=success), TemporaryDirectory() as directory:
                base = Path(directory)
                (base / "tailscaled.sock").touch()
                daemon = Mock()
                log = StringIO()
                with (
                    redirect_stdout(log),
                    patch.object(install, "ROOT", base / "target"),
                    patch.object(install, "output", return_value="default"),
                    patch.object(
                        install.tempfile,
                        "TemporaryDirectory",
                        return_value=nullcontext(directory),
                    ),
                    patch.object(subprocess, "Popen", return_value=daemon) as spawn,
                    patch.object(install, "run") as cli,
                ):
                    if not success:
                        cli.side_effect = subprocess.TimeoutExpired("tailscale", 130)
                    install.join_tailnet("atlas")
                args = spawn.call_args.args[0]
                self.assertIn(
                    f"--state={base}/target/var/lib/tailscale/tailscaled.state", args
                )
                self.assertIn("--tun=userspace-networking", args)
                self.assertIn("--hostname=atlas", cli.call_args.args)
                self.assertNotIn("auth-key", " ".join(cli.call_args.args))
                daemon.terminate.assert_called_once()
                daemon.wait.assert_called_once()
                self.assertIn(
                    "login complete" if success else "login pending", log.getvalue()
                )

    def test_reject_private_or_multiple_public_keys(self):
        for value in (
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            "ssh-ed25519 AAA\nssh-ed25519 AAA",
        ):
            with (
                patch("builtins.input", return_value=value),
                self.assertRaises(ValueError),
            ):
                install.read_public_key()


if __name__ == "__main__":
    unittest.main()
