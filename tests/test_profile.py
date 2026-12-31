"""Personalization must stay local, preserve installer safety, and never evaluate credentials."""

import json
import os
import secrets
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer"))
sys.path.insert(0, str(ROOT / "nix/operator"))
import fleet_preferences
import github_access
import install
import install_profile as profile
import proposals
from ui import UI


class Profiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.tokens = {role: secrets.token_hex(24) for role in ("agent", "enrollment")}
        self.data = {
            "version": 1,
            "username": "kai",
            "repository": "demo/fleet",
            "encrypt": True,
        }

    def test_public_profile_and_multiple_scrubbed_keys(self):
        keys = []
        for name in ("first", "second"):
            key = self.root / name
            subprocess.run(
                [
                    "ssh-keygen",
                    "-q",
                    "-t",
                    "ed25519",
                    "-f",
                    key,
                    "-C",
                    "omit-this",
                    "-N",
                    "",
                ],
                check=True,
            )
            keys.append(key.with_suffix(".pub").read_text().strip())
        path = self.root / profile.PROFILE
        profile.save({**self.data, "sshKeys": [*keys, keys[0]]}, path)
        self.assertNotIn("omit-this", path.read_text())
        loaded = profile.load(Mock(), path)
        self.assertEqual(len(loaded["sshKeys"]), 2)
        self.assertTrue(loaded["encrypt"])
        self.assertEqual(loaded["username"], "kai")

    def test_profile_cannot_supply_disk_choices_or_plaintext_secrets(self):
        for value in (
            {"disk": "/dev/vda"},
            {"confirm": True},
            {"password": "x"},
            {"script": "x"},
            {"sshKeys": ["not a public key"]},
            {"sshKeys": ["-----BEGIN OPENSSH PRIVATE KEY-----"]},
            {"username": "agent"},
            {"username": "root"},
            {"repository": "https://example.org/repo"},
            {"version": 2},
            {"version": True},
            {"encrypt": "no"},
            {"github": self.tokens},
        ):
            with self.subTest(field=next(iter(value))), self.assertRaises(ValueError):
                profile.validate(self.data | value, encrypted=False)
        with self.assertRaises(ValueError):
            profile.validate({"version": 1, "github": self.tokens}, encrypted=True)

    def test_private_profile_only_passes_data_on_stdin(self):
        dest = self.root / profile.PROFILE
        log = StringIO()
        with patch.object(subprocess, "run") as command, redirect_stdout(log):
            profile.save({**self.data, "github": self.tokens}, dest)
        self.assertEqual(
            json.loads(command.call_args.kwargs["input"])["github"], self.tokens
        )
        for value in self.tokens.values():
            self.assertNotIn(value, repr(command.call_args.args) + log.getvalue())
        self.assertFalse(dest.exists())

    def test_github_data_is_bound_to_the_installer_repository(self):
        for repo, confirm, permitted in [
            ("demo/fleet", False, False),
            ("demo/fleet", True, True),
            ("other/fleet", True, False),
        ]:
            with (
                self.subTest(repo=repo, confirm=confirm),
                patch.object(install, "ui") as ui,
            ):
                ui.ask.return_value = repo
                ui.confirm.return_value = confirm
                _, tokens, _ = install.fleet_settings(
                    {**self.data, "github": self.tokens}
                )
                self.assertEqual(tokens, self.tokens if permitted else None)

    def test_operator_credential_only_used_for_local_enrollment(self):
        repository = self.root / "enroll-repository"
        repository.write_text("demo/fleet\n")
        token = self.root / "enrollment"
        token.write_text(self.tokens["enrollment"])
        with (
            patch.object(proposals, "INSTALL_REPO", repository),
            patch.object(proposals, "GITHUB", self.root),
        ):
            for repo, remote, expected in [
                ("demo/fleet", None, token),
                ("demo/fleet", "atlas", None),
                ("other/fleet", None, None),
            ]:
                request = Mock(
                    repo=repo, host=remote, address=None, user=None, base="main"
                )
                with (
                    patch.object(proposals.socket, "gethostname", return_value="atlas"),
                    patch.object(
                        proposals, "checkout", side_effect=RuntimeError
                    ) as checkout,
                ):
                    with self.assertRaises(RuntimeError):
                        proposals.enroll(request)
                    self.assertEqual(checkout.call_args.kwargs["token_file"], expected)

    def test_local_sops_roundtrip(self):
        identity = self.root / github_access.IDENTITY
        identity.parent.mkdir(parents=True)
        subprocess.run(
            ["age-keygen", "-o", identity], stderr=subprocess.DEVNULL, check=True
        )
        github_access.seal(self.root, self.tokens)
        sealed = self.root / github_access.SEALED
        self.assertEqual(sealed.stat().st_mode & 0o777, 0o600)
        for value in self.tokens.values():
            self.assertNotIn(value, sealed.read_text())
        decode = subprocess.check_output(
            ["sops", "decrypt", "--output-type", "json", sealed],
            env={**os.environ, "SOPS_AGE_KEY_FILE": str(identity)},
        )
        self.assertEqual(json.loads(decode), self.tokens)
        self.assertFalse((self.root / "etc/nixos").exists())

    def test_disk_passphrase_requires_confirmation(self):
        value = secrets.token_hex(18)
        with patch.object(install, "ui") as ui:
            ui.ask.side_effect = ["", value, "mismatch", value, value]
            self.assertEqual(install.read_passphrase(), value.encode())
            self.assertTrue(all(c.kwargs["secret"] for c in ui.ask.call_args_list))

    def test_fleet_interface_list_is_explicit(self):
        self.assertEqual(
            fleet_preferences.interfaces("tailscale0 lan0 lan0"), ["tailscale0", "lan0"]
        )
        self.assertEqual(fleet_preferences.interfaces(""), [])
        for invalid in ("*", "eth+", "name;command", "lo/../etc"):
            with self.assertRaises(ValueError):
                fleet_preferences.interfaces(invalid)

    def test_status_dialog_fits_content(self):
        ui = UI("test", console=True)
        with patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 24))):
            height, width = ui.dimensions("\n".join(["Host"] * 8), 5)
            self.assertTrue(12 <= int(height) <= 22)
            self.assertLess(int(width), 80)

    def test_long_review_and_clearable_presets(self):
        ui = UI("test", console=True)
        with patch("builtins.input", return_value="-"):
            self.assertEqual(ui.ask("Fleet", "Repo", "demo/fleet", clearable=True), "")
        ui.graphical = True
        lines = [f"Fingerprint {i}" for i in range(16)]
        with (
            patch("shutil.get_terminal_size", return_value=os.terminal_size((64, 20))),
            patch.object(ui, "dialog") as dialog,
        ):
            ui.notice("Review", "\n".join(lines))
            self.assertEqual(dialog.call_count, 2)
            self.assertEqual(
                "\n".join(c.args[2] for c in dialog.call_args_list).splitlines(),
                lines,
            )
