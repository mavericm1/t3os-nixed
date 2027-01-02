"""Exercise USB image and device checks without opening a physical disk."""

import hashlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import unittest
from contextlib import nullcontext, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
import customize
import disks
import manage
import usb_writer


def installer_header():
    header = bytearray(18 * 2048)
    header[510:512] = b"\x55\xaa"
    header[32768:32775] = b"\x01CD001\x01"
    header[32808:32840] = b"T3OS_NIXED".ljust(32)
    header[32848:32852] = (512).to_bytes(4, "little")
    header[34816:34846] = b"\x00CD001\x01EL TORITO SPECIFICATION"
    return bytes(header)


@unittest.skipUnless(sys.platform == "linux", "USB device access requires Linux")
class USBWriter(unittest.TestCase):
    def setUp(self):
        self.stick = {
            "path": "/dev/sdb",
            "type": "disk",
            "tran": "usb",
            "ro": False,
            "rm": True,
            "hotplug": True,
            "size": 8_000_000_000,
            "model": "USB",
            "serial": "TEST123",
            "disk-seq": 5,
            "maj:min": "8:16",
            "mountpoints": [],
        }

    def test_menu_offers_all_presets_and_can_cancel_before_creating_secrets(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            base = root / "generic.iso"
            base.write_bytes(installer_header().ljust(1048576))
            (root / "8:16/holders").mkdir(parents=True)
            tokens = [secrets.token_hex(20) for _ in range(2)]
            password = secrets.token_hex(12)
            ui = Mock(graphical=False)
            ui.choose.side_effect = [
                "Write USB",
                "/dev/sdb",
                "File",
                "Separate",
                "Personal",
            ]
            ui.ask.side_effect = [
                str(base),
                "root",
                "mira",
                "atlas!",
                "atlas",
                "demo/fleet",
                "",
                *tokens,
                "Workshop 5G",
                password,
                password,
            ]
            ui.confirm.side_effect = [True, True, True, True, True, False, False]

            def extract(command, **kwargs):
                self.assertEqual(command[0], "xorriso")
                target = command[command.index("-extract_single") + 2]
                target.write_text(json.dumps({"version": 1}))
                return Mock(stdout=b"t3os-wifi-presets")

            with (
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(disks, "devices", return_value=[self.stick]),
                patch.object(disks, "SYS_BLOCK", root),
                patch("subprocess.run", side_effect=extract),
            ):
                manage.media(ui)
            review = ui.confirm.call_args.args[1]
            self.assertEqual(ui.notice.call_count, 2)
            for setting in (
                "mira",
                "atlas",
                "demo/fleet",
                "LUKS2",
                "Tailscale",
                "Separate GitHub tokens",
                "Workshop 5G",
            ):
                self.assertIn(setting, review)
            for secret in [*tokens, password]:
                self.assertNotIn(secret, str(ui.mock_calls))
            self.assertEqual(
                sum(bool(call.kwargs.get("secret")) for call in ui.ask.call_args_list),
                4,
            )
            self.assertEqual(list(root.glob("*.iso")), [base])

    def virtual_stick(self, *, supports_wifi=True):
        if not shutil.which("xorriso"):
            self.skipTest("needs xorriso")
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "8:16/holders").mkdir(parents=True)
        tree = root / "live"
        (tree / "EFI/BOOT").mkdir(parents=True)
        (tree / "efi.img").write_bytes(bytes(512 * 1024))
        (tree / "t3os-profile").write_bytes(b'{"version":1}')
        if supports_wifi:
            (tree / "t3os-wifi-presets").write_bytes(b"supported")
        base = root / "base.iso"
        subprocess.run(
            [
                "xorriso",
                "-no_rc",
                "-as",
                "mkisofs",
                "-quiet",
                "-V",
                "T3OS_NIXED",
                "-o",
                base,
                "-e",
                "efi.img",
                "-no-emul-boot",
                "-efi-boot-part",
                "--efi-boot-image",
                "--protective-msdos-label",
                tree,
            ],
            check=True,
        )
        destination = root / "virtual-stick"
        invoke = subprocess.run

        def capture(command, **kwargs):
            if command[0] != "sudo":
                if command[0] == "age-inspect":
                    return Mock(returncode=0, stdout=b'{"stanza_types":["scrypt"]}')
                self.assertEqual(command[0], "xorriso")
                return invoke(command, **kwargs)
            self.assertIn("/dev/sdb", command)
            self.assertNotIn(str(base), str(command))
            if command[-1] == "read":
                with destination.open("rb") as stick:
                    stick.seek(16 * 2048 + 190)  # ISO 9660 volume set identifier
                    metadata = stick.read(128) + usb_writer.device_profile(stick)
                    return Mock(returncode=0, stdout=metadata)
            if "update" in command:
                self.assertEqual(len(list(root.glob("t3os/usb/*.profile"))), 1)
            # sudo may proxy even a regular ISO through a pipe.
            with (
                destination.open("r+b" if destination.exists() else "w+b") as target,
                subprocess.Popen(
                    ["cat"], stdin=kwargs["stdin"], stdout=subprocess.PIPE
                ) as relay,
                patch.object(sys, "argv", command[4:]),
                patch.object(
                    sys, "stdin", Mock(buffer=relay.stdout, isatty=lambda: False)
                ),
                patch("os.geteuid", return_value=0),
                patch("usb_writer.open_device", return_value=nullcontext(target)),
                patch("fcntl.ioctl"),
                redirect_stdout(StringIO()),
            ):
                usb_writer.main()
            return Mock(returncode=0)

        def wizard(
            answers,
            confirmations=(),
            *,
            action="Write USB",
            restore=None,
            source="File",
            current=False,
        ):
            ui = Mock(graphical=False)
            ui.choose.side_effect = (
                ["/dev/sdb", source] if restore else [action, "/dev/sdb", source]
            )
            ui.ask.side_effect = [*answers, "ERASE /dev/sdb"]
            ui.confirm.side_effect = confirmations
            with (
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(disks, "devices", return_value=[self.stick]),
                patch.object(disks, "SYS_BLOCK", root),
                patch.dict(os.environ, XDG_STATE_HOME=str(root)),
                patch("subprocess.run", side_effect=capture),
            ):
                if restore:
                    manage.write_usb(ui, restore=restore)
                else:
                    manage.media(ui)
            if current:
                ui.ask.assert_not_called()
                self.assertIn("already", ui.notice.call_args.args[1])
            else:
                self.assertIn("Verified", ui.notice.call_args.args[1])

        return base, destination, wizard

    def test_saved_iso_padding_survives_a_sudo_pipe(self):
        base, destination, wizard = self.virtual_stick()
        saved = base.parent / "padded.iso"
        shutil.copyfile(base, saved)
        with saved.open("ab") as output:
            output.write(bytes(2048))
        wizard([str(saved)], [False])
        self.assertEqual(destination.read_bytes(), saved.read_bytes())

    def test_old_base_skips_wifi_and_refuses_encrypted_restore(self):
        base, _, wizard = self.virtual_stick(supports_wifi=False)
        wizard([str(base), "mira", "", "", ""], [True, True, False, True])
        raw = manage.profile.AGE_HEADER + secrets.token_bytes(128)
        recovery = base.parent / "sealed.profile"
        recovery.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Wi-Fi"):
            wizard([str(base)], restore=recovery)

    def test_sealed_restore_and_update_preserve_the_opaque_payload(self):
        base, destination, wizard = self.virtual_stick()
        recovery = base.parent / "sealed.profile"
        raw = manage.profile.AGE_HEADER + secrets.token_bytes(128)
        recovery.write_bytes(raw)
        wizard([str(base)], restore=recovery)
        wizard([str(base)], action="Update USB")
        with destination.open("rb") as device:
            self.assertEqual(usb_writer.device_profile(device), raw)

    def test_invalid_restore_stops_before_drive_selection(self):
        ui = Mock(graphical=False)
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(disks, "devices", return_value=[]) as inventory,
        ):
            with self.assertRaisesRegex(ValueError, "regular install profile"):
                manage.write_usb(ui, restore=Path("/nonexistent/absent.profile"))
            inventory.assert_not_called()

    def test_wizard_streams_a_private_profile_and_can_copy_an_existing_one(self):
        base, destination, wizard = self.virtual_stick()
        root = base.parent
        original = base.read_bytes()
        wizard([str(base), "mira", "atlas", "", ""], [True, True, True, False, True])
        self.assertEqual(base.read_bytes(), original)
        self.assertEqual(list(root.glob("*.iso")), [base])
        private = destination.read_bytes()
        self.assertEqual(
            usb_writer.image_size(private[: usb_writer.HEADER_SIZE]), len(private)
        )
        raw, _ = customize.extract_profile(destination, root / "check")
        with destination.open("rb") as stick:
            self.assertEqual(usb_writer.device_profile(stick), raw)
        self.assertEqual(
            json.loads(raw),
            {
                "version": 1,
                "username": "mira",
                "hostname": "atlas",
                "encrypt": True,
                "tailscale": True,
            },
        )
        saved = root / "saved.iso"
        destination.rename(saved)
        wizard([str(saved)])
        self.assertEqual(destination.read_bytes(), private)
        destination.unlink()
        wizard([str(base)], [False])
        self.assertEqual(destination.read_bytes(), original)
        with destination.open("rb") as stick:
            self.assertEqual(usb_writer.device_profile(stick), b'{"version":1}')
        # A changed root record or a truncated device must fail closed.
        start = private.index(b"T3OS_PROFILE.;1") - 33
        record = private[start : start + private[start]]
        for damaged in (
            private.replace(b"T3OS_PROFILE.;1", b"OTHER_CONFIG.;1"),
            private.replace(b"t3os-profile", b"other-config"),
            private.replace(record, record + record, 1),
            private.replace(record, record[:25] + b"\x02" + record[26:], 1),
            private.replace(record, record[:2] + bytes(4) + record[6:], 1),
            private[: 32 * 2048],
        ):
            with self.assertRaises(ValueError):
                usb_writer.device_profile(BytesIO(damaged))

    def test_update_and_restore_keep_exact_original_bytes(self):
        base, destination, wizard = self.virtual_stick()
        recovery = base.parent / "original.profile"
        raw = b'{"version":1,  "hostname":"atlas", "tailscale": true}\n'
        recovery.write_bytes(raw)
        wizard([str(base)], restore=recovery)
        self.assertEqual(recovery.read_bytes(), raw)
        with destination.open("rb") as stick:
            self.assertEqual(usb_writer.device_profile(stick), raw)
        wizard([str(base)], action="Update USB")
        self.assertEqual(list(base.parent.glob("t3os/usb/*.profile")), [])
        with destination.open("rb") as stick:
            self.assertEqual(usb_writer.device_profile(stick), raw)
        with self.assertRaisesRegex(ValueError, "generic"):
            wizard([str(destination)], action="Update USB")
        with destination.open("rb") as stick:
            self.assertEqual(usb_writer.device_profile(stick), raw)

    def test_latest_skips_the_download_and_erase_when_the_release_is_current(self):
        base, destination, wizard = self.virtual_stick()
        with (
            patch("download_iso.latest_tag", return_value="v0.1.0-alpha.13") as latest,
            patch("download_iso.fetch", return_value=base) as fetch,
        ):
            wizard(
                ["mira", "", "", ""], [True, True, True, False, True], source="Latest"
            )
            original = destination.read_bytes()
            fetch.reset_mock()
            wizard([], action="Update USB", source="Latest", current=True)
            fetch.assert_not_called()
            self.assertEqual(destination.read_bytes(), original)
            latest.return_value = "v0.1.0-alpha.14"
            wizard([], action="Update USB", source="Latest")
            self.assertEqual(fetch.call_args.args, ("v0.1.0-alpha.14",))
            wizard([], action="Update USB", source="Latest", current=True)
            fetch.assert_called_once()

    def test_recognize_a_complete_t3os_base_before_erasing(self):
        header = installer_header()
        self.assertEqual(usb_writer.image_size(header), 1048576)
        # A saved ISO may include padding after the filesystem.
        self.assertEqual(usb_writer.image_size(header, 1050624), 1050624)
        for damaged in (
            b"",
            header[:33000],
            header.replace(b"T3OS_NIXED", b"OTHER_DIST"),
            header.replace(b"EL TORITO", b"NO BOOT!!"),
            header.replace(b"\x55\xaa", b"\x00\x00"),
        ):
            with self.assertRaises(ValueError):
                usb_writer.image_size(damaged)
        with self.assertRaises(ValueError):
            usb_writer.image_size(header, 1046528)

    def test_update_keeps_a_private_recovery_file_until_verification(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(root)))
        raw = b'{"version":1, "hostname":"atlas"}'
        with (
            self.assertRaisesRegex(OSError, "unplugged"),
            manage.usb_recovery(raw) as backup,
        ):
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            raise OSError("unplugged")
        self.assertEqual(backup.read_bytes(), raw)
        with (
            self.assertRaisesRegex(ValueError, "--restore-usb") as error,
            manage.usb_recovery(raw) as interrupted,
        ):
            raise KeyboardInterrupt
        self.assertIn(str(interrupted), str(error.exception))
        self.assertEqual(interrupted.read_bytes(), raw)
        with manage.usb_recovery(raw) as second:
            self.assertEqual(second.read_bytes(), raw)
        self.assertFalse(second.exists())
        self.assertEqual(backup.read_bytes(), raw)

    def test_bad_or_empty_profiles_never_proceed_to_a_rewrite(self):
        ui = Mock(graphical=False)
        ui.choose.return_value = self.stick["path"]
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "8:16/holders").mkdir(parents=True)
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(disks, "devices", return_value=[self.stick]),
            patch.object(disks, "SYS_BLOCK", root),
            patch("subprocess.check_output") as read,
        ):
            for raw in (
                b'{"version":1}',
                b'{"version":1,"script":"oops"}',
                b"age-encryption.org/v1\ntruncated",
                b"broken profile",
            ):
                read.return_value = b" " * 128 + raw
                ui.choose.reset_mock()
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    manage.write_usb(ui, update=True)
                ui.choose.assert_called_once()
                ui.ask.assert_not_called()

    def test_recovery_never_uses_a_relative_state_directory_inside_a_checkout(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        with (
            patch.dict(os.environ, HOME=str(home), XDG_STATE_HOME="relative"),
            manage.usb_recovery(b'{"version":1,"hostname":"atlas"}') as backup,
        ):
            self.assertEqual(backup.parent, home / ".local/state/t3os/usb")

    def test_write_then_verify_only_the_image_and_detect_corruption(self):
        image = installer_header().ljust(1048576, b"x")
        with TemporaryFile() as target, redirect_stdout(StringIO()):
            target.write(b"-" * (len(image) + 17))
            target.seek(0)
            with patch("fcntl.ioctl"):
                digest = usb_writer.write_verified(BytesIO(image), target, len(image))
            self.assertEqual(digest, hashlib.sha256(image).hexdigest())
            target.seek(0)
            self.assertEqual(target.read(), image + b"-" * 17)

            def corrupt(*args):
                target.seek(512)
                target.write(b"!")

            target.seek(0)
            with (
                patch("fcntl.ioctl", side_effect=corrupt),
                self.assertRaisesRegex(ValueError, "verification"),
            ):
                usb_writer.write_verified(BytesIO(image), target, len(image))

    def test_update_stops_before_overwriting_a_profile_that_has_changed(self):
        before = b"original-profile"
        expected = hashlib.sha256(before).hexdigest()
        with (
            TemporaryFile() as device,
            patch("usb_writer.device_profile", return_value=b"new-profile"),
            self.assertRaisesRegex(ValueError, "profile changed"),
        ):
            usb_writer.write_verified(
                BytesIO(), device, 2097152, profile_hash=expected, update=True
            )

    def test_recheck_the_open_device_even_if_the_path_was_reused_during_sudo(self):
        fd = 42
        with (
            patch("os.fstat") as probe,
            patch("fcntl.ioctl", return_value=(19).to_bytes(8, sys.byteorder)),
        ):
            for mode, minor, sequence in (
                (stat.S_IFREG, 16, 19),
                (stat.S_IFBLK, 17, 19),
                (stat.S_IFBLK, 16, 18),
            ):
                probe.return_value = Mock(st_mode=mode, st_rdev=os.makedev(8, minor))
                with self.assertRaisesRegex(ValueError, "changed"):
                    usb_writer.check_device(fd, "8:16", sequence)

    def test_oversize_and_incomplete_files_fail_before_writing(self):
        with TemporaryDirectory() as work:
            image = Path(work, "base.iso")
            image.write_bytes(installer_header())
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                usb_writer.check_image(image, 2097152)
            image.write_bytes(installer_header().ljust(1048576))
            with self.assertRaisesRegex(ValueError, "too large"):
                usb_writer.check_image(image, 1048575)
            usb_writer.check_image(image, 1048576)
        with TemporaryFile() as target:
            with self.assertRaisesRegex(ValueError, "too large"):
                usb_writer.write_verified(BytesIO(installer_header()), target, 1048575)
            self.assertEqual(target.tell(), 0)

    def test_never_open_a_partition_or_a_busy_target_for_writing(self):
        with patch("os.open", side_effect=OSError("busy")) as opened:
            with (
                self.assertRaises(ValueError),
                usb_writer.open_device(
                    "/dev/sdb1", "8:17", 3, 1048576, read_only=False
                ),
            ):
                self.fail("partition accepted")
            opened.assert_not_called()
            with (
                self.assertRaisesRegex(OSError, "busy"),
                usb_writer.open_device("/dev/sdb", "8:16", 3, 1048576, read_only=False),
            ):
                self.fail("busy drive accepted")
            flags = opened.call_args.args[1]
            self.assertTrue(flags & os.O_EXCL)
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertFalse(flags & (os.O_CREAT | os.O_TRUNC))

    def test_helper_rejects_invalid_requests_before_opening_the_device(self):
        argv = usb_writer.helper(self.stick)[4:] + ["write", "a" * 64]
        with patch("usb_writer.open_device") as opened:
            for uid, tty, size in (
                (1000, False, "stream"),
                (0, True, "stream"),
                (0, False, "-1"),
                (0, False, "0"),
            ):
                with (
                    patch.object(sys, "argv", [*argv, size]),
                    patch("os.geteuid", return_value=uid),
                    patch.object(sys.stdin, "isatty", return_value=tty),
                    self.assertRaises(ValueError),
                ):
                    usb_writer.main()
            opened.assert_not_called()

    def test_open_descriptor_must_still_be_a_removable_whole_usb_disk(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        info = Mock(st_mode=stat.S_IFBLK, st_rdev=os.makedev(8, 16))
        with (
            patch("os.fstat", return_value=info),
            patch("fcntl.ioctl", return_value=(5).to_bytes(8, sys.byteorder)),
            patch("usb_writer.Path") as sysfs,
        ):
            for bus, removable, partition in (
                ("pci", "1", False),
                ("usb1", "0", False),
                ("usb1", "1", True),
            ):
                device = root / bus / "block" / "sdb"
                device.mkdir(parents=True, exist_ok=True)
                (device / "removable").write_text(removable)
                if partition:
                    (device / "partition").touch()
                sysfs.return_value.resolve.return_value = device
                with self.assertRaisesRegex(ValueError, "whole removable USB"):
                    usb_writer.check_device(42, "8:16", 5)
