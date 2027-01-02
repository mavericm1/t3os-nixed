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
import disks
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
    def test_usb_wifi_requires_consent_and_can_stay_live_only(self):
        preset = {"ssid": "Workshop: 5G", "password": " Test:pass! 8 ", "hidden": True}
        live = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(install.wifi, "CONNECTIONS", live))
        active = {}

        def network_manager(args, **kwargs):
            self.assertNotIn(preset["password"], repr(args))
            if "add" in args:
                self.assertIn(preset["ssid"], args)
                self.assertEqual(args[args.index("wifi.hidden") + 1], "yes")
                active["uuid"] = args[args.index("connection.uuid") + 1]
                return Mock(stdout=b"[connection]\ntype=wifi\n")
            elif "load" in args:
                path = Path(args[-1])
                self.assertEqual(path.parent, live)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertIn(r"psk=\sTest:pass!\s8\s", path.read_text())
                active["loaded"] = True
            elif "up" in args:
                self.assertIn(active["uuid"], args)
                self.assertTrue(active["loaded"])
                active["connected"] = True
            elif "TYPE" in args:
                return Mock(stdout="wifi\n")
            elif "--active" in args:
                return Mock(stdout="")
            else:
                self.fail(f"Unexpected command {args}")
            return Mock(returncode=0)

        with patch.object(subprocess, "run", side_effect=network_manager):
            with patch("builtins.input", side_effect=["n", "n"]):
                self.assertIsNone(
                    install.wifi.setup(install.ui, encrypted=False, preset=preset)
                )
            self.assertFalse(active)
            with patch("builtins.input", side_effect=["y", ""]) as answers:
                self.assertIsNone(
                    install.wifi.setup(install.ui, encrypted=False, preset=preset)
                )
            self.assertTrue(active["connected"])
            self.assertIn(
                'Keep Wi-Fi "Workshop: 5G" after reboot?', answers.call_args.args[0]
            )
            self.assertNotIn(preset["password"], str(answers.call_args_list))

    def test_install_without_a_wifi_adapter_needs_no_network_answers(self):
        with (
            patch.object(
                subprocess, "run", return_value=Mock(stdout="ethernet\nloopback\n")
            ),
            patch(
                "builtins.input", side_effect=AssertionError("Unexpected Wi-Fi prompt")
            ),
        ):
            self.assertIsNone(install.wifi.setup(install.ui, encrypted=False))

    def test_failed_usb_wifi_removes_its_connection_and_offers_the_picker(self):
        preset = {"ssid": "Nearby", "password": "stale test password", "hidden": False}
        live = Path(self.enterContext(TemporaryDirectory()))
        replies = [
            Mock(stdout="wifi\n"),
            Mock(stdout=b"[connection]\ntype=wifi\n"),
            Mock(returncode=0),
            subprocess.CalledProcessError(4, ["nmcli"]),
            Mock(returncode=0),
            Mock(stdout=""),
        ]
        with (
            patch.object(install.wifi, "CONNECTIONS", live),
            patch.object(subprocess, "run", side_effect=replies) as commands,
            patch("builtins.input", side_effect=["y", "n"]) as answers,
            redirect_stdout(StringIO()) as messages,
        ):
            self.assertIsNone(
                install.wifi.setup(install.ui, encrypted=True, preset=preset)
            )
        add = commands.call_args_list[1].args[0]
        added_uuid = add[add.index("connection.uuid") + 1]
        self.assertEqual(
            commands.call_args_list[4].args[0][-3:], ["delete", "uuid", added_uuid]
        )
        self.assertEqual(list(live.iterdir()), [])
        self.assertIn("Set up Wi-Fi now?", answers.call_args.args[0])
        self.assertNotIn(preset["password"], messages.getvalue())

    def test_open_wifi_defaults_to_skip_and_preparation_errors_allow_manual_setup(self):
        preset = {"ssid": "Guest", "password": None, "hidden": False}
        with (
            patch.object(
                subprocess,
                "run",
                side_effect=[
                    Mock(stdout="wifi\n"),
                    Mock(stdout=""),
                    Mock(stdout="wifi\n"),
                    subprocess.CalledProcessError(1, ["nmcli"]),
                    Mock(stdout=""),
                ],
            ),
            patch("builtins.input", side_effect=["", "", "y", ""]) as answers,
            redirect_stdout(StringIO()) as messages,
        ):
            for _ in range(2):
                self.assertIsNone(
                    install.wifi.setup(install.ui, encrypted=False, preset=preset)
                )
        self.assertIn("Open network", answers.call_args_list[0].args[0])
        self.assertIn("[y/N]", answers.call_args_list[0].args[0])
        self.assertEqual(answers.call_count, 4)
        self.assertIn("Set up Wi-Fi now?", answers.call_args.args[0])
        self.assertIn("Choose a network manually", messages.getvalue())

    def test_wifi_picker_is_optional_and_saving_requires_a_second_yes(self):
        replies = [
            "ethernet\nwifi\n",
            "",
            "",
            "abc:802-11-wireless:activated:/etc/NetworkManager/system-connections/Cafe.nmconnection\n",
            "infrastructure\nCafe: upstairs\n",
        ]
        with (
            patch.object(
                subprocess, "run", side_effect=[Mock(stdout=value) for value in replies]
            ) as commands,
            patch("builtins.input", side_effect=["y", ""]) as prompt,
        ):
            self.assertIsNone(install.wifi.setup(install.ui, encrypted=False))
        self.assertIn("Set up Wi-Fi", prompt.call_args_list[0].args[0])
        keep = prompt.call_args_list[1].args[0]
        self.assertIn("Cafe: upstairs", keep)
        self.assertIn("unencrypted", keep)
        self.assertIn("[y/N]", keep)
        self.assertIn(
            "nmtui-connect", [call.args[0][0] for call in commands.call_args_list]
        )

    def test_wifi_can_retry_an_empty_picker_or_continue_offline(self):
        replies = ["wifi\n", "", "", "", "", ""]
        with (
            patch.object(
                subprocess, "run", side_effect=[Mock(stdout=value) for value in replies]
            ) as commands,
            patch("builtins.input", side_effect=["y", "y", ""]) as prompt,
            redirect_stdout(StringIO()),
        ):
            self.assertIsNone(install.wifi.setup(install.ui, encrypted=True))
        self.assertEqual(
            [call.args[0][0] for call in commands.call_args_list].count(
                "nmtui-connect"
            ),
            2,
        )
        self.assertIn("offline", prompt.call_args.args[0])

    def test_escape_at_wifi_confirmation_still_cancels_the_installer(self):
        with (
            patch.object(
                subprocess, "run", side_effect=[Mock(stdout="wifi\n"), Mock(stdout="")]
            ),
            patch.object(install.ui, "confirm", side_effect=install.Cancelled),
            self.assertRaises(install.Cancelled),
        ):
            install.wifi.setup(install.ui, encrypted=True)

    def test_wifi_does_not_promise_reconnection_with_a_session_only_password(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            path = directory / "wifi.nmconnection"
            data = b"[connection]\nuuid=abc\ntype=wifi\n[wifi-security]\nkey-mgmt=wpa-psk\npsk-flags=1\n"
            path.write_bytes(data)
            replies = [
                "wifi\n",
                f"abc:802-11-wireless:activated:{path}\n",
                "infrastructure\nOffice\n",
                data,
            ]
            with (
                patch.object(install.wifi, "CONNECTIONS", directory),
                patch.object(
                    subprocess,
                    "run",
                    side_effect=[Mock(stdout=value) for value in replies],
                ),
                patch("builtins.input", side_effect=["n", "y"]),
                redirect_stdout(StringIO()) as output,
            ):
                self.assertIsNone(install.wifi.setup(install.ui, encrypted=True))
            self.assertIn("Host → Network", output.getvalue())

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

    def test_usb_writer_only_accepts_idle_removable_usb_disks(self):
        stick = disk(path="/dev/sdb", tran="usb", rm=True, size=8_000_000_000)
        self.assertIsNone(disks.ineligible(stick, usb=True))
        self.assertIsNotNone(install.ineligible(stick))  # Too small to install onto.
        for change in (
            {"path": "/dev/sdb1"},
            {"type": "part"},
            {"tran": "sata", "hotplug": True},
            {"tran": None},
            {"rm": False},
            {"ro": True},
            {"disk-seq": None},
            {"size": 0},
            {"mountpoints": ["/"]},
            {"children": [{"type": "part", "mountpoints": ["/media/usb"]}]},
            {"children": [{"type": "part", "mountpoints": ["[SWAP]"]}]},
            {"children": [{"type": "part", "children": [{"type": "crypt"}]}]},
        ):
            with self.subTest(change=change):
                self.assertIsNotNone(disks.ineligible(stick | change, usb=True))

    def test_usb_erase_requires_an_exact_phrase_and_an_unchanged_drive(self):
        stick = disk(path="/dev/sdb", tran="usb", rm=True, size=8_000_000_000)
        ui = Mock()
        with (
            patch.object(disks, "devices") as inventory,
            patch.object(disks, "check_idle"),
        ):
            inventory.return_value = [stick]
            for answer in ("", "yes", "ERASE /dev/sda", "ERASE /dev/sdb "):
                ui.ask.return_value = answer
                with self.assertRaisesRegex(ValueError, "untouched"):
                    disks.confirm_usb(ui, stick)
                self.assertIn("TEST002", ui.ask.call_args.args[1])
            ui.ask.return_value = "ERASE /dev/sdb"
            for changed in (
                [],
                [stick | {"disk-seq": 9}],
                [stick | {"mountpoints": ["/media/usb"]}],
                [stick | {"children": [{"type": "part", "mountpoints": []}]}],
            ):
                inventory.return_value = changed
                with self.assertRaisesRegex(ValueError, "changed"):
                    disks.confirm_usb(ui, stick)
            inventory.return_value = [stick]
            disks.confirm_usb(ui, stick)
            disks.confirm_usb(ui, stick, source="Base\n\x1b[2Jimage.iso")
            self.assertNotIn("\x1b", ui.ask.call_args.args[1])
            self.assertNotIn("Base\n", ui.ask.call_args.args[1])

    def test_usb_picker_has_no_default_or_unsafe_fallback(self):
        stick = disk(path="/dev/sdb", tran="usb", rm=True, size=8_000_000_000)
        mounted = stick | {"path": "/dev/sdc", "mountpoints": ["/media/usb"]}
        ui = Mock(graphical=False)
        ui.choose.return_value = "/dev/sdb"
        with (
            patch.object(disks, "devices") as inventory,
            patch.object(disks, "check_idle"),
        ):
            inventory.return_value = [disk(), mounted]
            with self.assertRaisesRegex(ValueError, "mounted"):
                disks.select_usb(ui)
            ui.choose.assert_not_called()
            inventory.return_value.append(stick)
            self.assertEqual(disks.select_usb(ui), stick)
            options = ui.choose.call_args.args[2]
            self.assertEqual([key for key, _ in options], ["/dev/sdb"])
            self.assertIn("/dev/sdb", options[0][1])  # Console only prints labels.
            self.assertIn("TEST002", options[0][1])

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
            with patch.object(disks, "SYS_BLOCK", base):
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
