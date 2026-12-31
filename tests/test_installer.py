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
import manage


def disk(**overrides):
    return {
        "path": "/dev/nvme0n1",
        "type": "disk",
        "ro": False,
        "rm": False,
        "hotplug": False,
        "tran": "nvme",
        "model": "Test disk",
        "serial": "TEST002",
        "mountpoints": [None],
        "disk-seq": 3,
        "size": 64_000_000_000,
        "maj:min": "259:0",
        **overrides,
    }


class Installer(unittest.TestCase):
    def test_admin_assignment_is_explicit_and_unique(self):
        with (
            patch.object(install, "run") as command,
            patch.object(subprocess, "run", return_value=Mock(returncode=0)),
            redirect_stdout(StringIO()),
        ):
            install.create_admin("mira", 1000)
        args = command.call_args.args
        self.assertEqual(args[args.index("--uid") + 1], "1000")
        self.assertNotIn("--non-unique", args)
        self.assertNotIn("-o", args)
        self.assertEqual(args[-1], "mira")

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
            {"mountpoints": ["/"]},
            {"children": [{}]},
            {"children": [{"type": "part", "mountpoints": ["/iso"]}]},
            {"children": [{"type": "part", "mountpoints": ["[SWAP]"]}]},
            {
                "children": [
                    {"type": "part", "mountpoints": [], "children": [{"type": "crypt"}]}
                ]
            },
            {"children": [{"type": "lvm", "mountpoints": []}]},
            {"disk-seq": None},
            {"size": 59_999_999_999},
            {"type": "part"},
        ):
            with self.subTest(change=change):
                self.assertIsNotNone(install.ineligible(disk(**change)))

    def test_proxmox_scsi_without_transport_can_be_selected(self):
        # Captured from QEMU virtio-scsi with a scsi-hd target.
        target = disk(
            path="/dev/sda",
            model="QEMU HARDDISK",
            serial="drive-scsi0",
            tran=None,
            size=64 * install.GIB,
            mountpoints=[],
            **{"maj:min": "8:0", "disk-seq": 9},
        )
        for hotplug in (False, True):
            with self.subTest(hotplug=hotplug):
                self.assertIsNone(install.ineligible({**target, "hotplug": hotplug}))

    def test_idle_removable_and_used_disks_can_be_selected(self):
        for change in (
            {"rm": True, "hotplug": True, "tran": "usb", "path": "/dev/sdb"},
            {"fstype": "ext4"},
            {"children": [{"type": "part", "mountpoints": [], "fstype": "xfs"}]},
        ):
            with self.subTest(change=change):
                self.assertIsNone(install.ineligible(disk(**change)))

    def test_identity_changed_after_selection(self):
        with (
            patch.object(install, "devices", return_value=[disk(**{"disk-seq": 4})]),
            patch.object(install, "check_idle") as probe,
        ):
            with self.assertRaisesRegex(ValueError, "changed"):
                install.verify_disk(disk(), [])
            probe.assert_not_called()

    def test_busy_disk_or_partition_stops_install(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            target = disk(children=[{"type": "part", "maj:min": "259:1"}])
            for device in ("259:0", "259:1"):
                (base / device / "holders").mkdir(parents=True)
            with patch.object(install, "SYS_BLOCK", base):
                install.check_idle(target)
                for device in ("259:0", "259:1"):
                    holder = base / device / "holders/in-use"
                    holder.touch()
                    with self.assertRaisesRegex(ValueError, "in use"):
                        install.check_idle(target)
                    holder.unlink()

    def test_reinstall_can_reuse_only_its_own_partition_labels(self):
        part = {"type": "part", "partlabel": "t3os-root", "mountpoints": []}
        target = disk(children=[part])
        layout = [{"label": "t3os-root"}]
        with (
            TemporaryDirectory() as work,
            patch.object(install, "ROOT", Path(work)),
            patch.object(install, "devices") as inventory,
            patch.object(install, "check_idle"),
            patch.object(install.os.path, "lexists", return_value=False) as mapped,
        ):
            inventory.return_value = [target]
            install.verify_disk(target, layout)
            mapped.return_value = True
            with self.assertRaisesRegex(ValueError, "t3os-root"):
                install.verify_disk(target, layout)
            mapped.return_value = False
            inventory.return_value = [target, disk(path="/dev/sdb", children=[part])]
            with self.assertRaisesRegex(ValueError, "t3os-root"):
                install.verify_disk(target, layout)
            for change in (
                {"mountpoints": ["/mnt"]},
                {"uuid": "new"},
                {"children": [{"type": "crypt"}]},
            ):
                inventory.return_value = [disk(children=[part | change])]
                with self.assertRaisesRegex(ValueError, "changed"):
                    install.verify_disk(target, layout)

    def test_overwrite_requires_exact_target_and_only_previews_beforehand(self):
        target = disk(children=[{"type": "part", "fstype": "ext4"}])
        with patch.object(install, "run") as command, patch.object(install, "ui") as ui:
            command.return_value.stdout = "[]"
            for response in ("", "yes", "ERASE /dev/sda", "ERASE /dev/nvme0n1"):
                ui.ask.return_value = response
                expected = (
                    nullcontext()
                    if response == "ERASE /dev/nvme0n1"
                    else self.assertRaisesRegex(ValueError, "untouched")
                )
                with self.subTest(response=response), expected:
                    install.confirm_plan(
                        target,
                        [],
                        ["systemd-repart"],
                        "atlas",
                        "kai",
                        None,
                        None,
                        False,
                        False,
                    )
                self.assertIn("1 partition", ui.notice.call_args.args[1])
                self.assertIn("TEST002", ui.ask.call_args.args[1])
            for call in command.call_args_list:
                self.assertIn("--dry-run=yes", call.args)
                self.assertNotIn("--dry-run=no", call.args)

    def test_no_route_skips_login(self):
        log = StringIO()
        with (
            redirect_stdout(log),
            patch.object(install, "output", return_value=""),
            patch.object(subprocess, "Popen") as spawn,
        ):
            install.join_tailnet("atlas")
            self.assertIn("sudo tailscale up --operator=agent", log.getvalue())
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
                self.assertIn("--operator=agent", cli.call_args.args)
                self.assertNotIn("auth-key", " ".join(cli.call_args.args))
                daemon.terminate.assert_called_once()
                daemon.wait.assert_called_once()
                self.assertIn(
                    "login complete" if success else "login pending", log.getvalue()
                )

    def test_first_login_preserves_operator_and_pending_hostname(self):
        for state, values, flags in (
            ("NeedsLogin", ["agent", ""], ["--operator=agent"]),
            (
                "NeedsLogin",
                ["worker", "atlas"],
                ["--operator=worker", "--hostname=atlas"],
            ),
            ("NeedsLogin", ["", ""], []),
            ("Running", [], []),
            ("Stopped", [], []),
        ):
            with (
                self.subTest(state=state, values=values),
                patch.object(
                    manage,
                    "output",
                    side_effect=['{"BackendState":"' + state + '"}', *values],
                ),
                patch.object(manage, "run") as run,
            ):
                manage.tailscale_up()
                run.assert_called_once_with("sudo", "tailscale", "up", *flags)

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
