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
import customize
import fleet_preferences
import github_access
import install
import install_profile as profile
import manage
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

    def new_key(self, name):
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
        return key.with_suffix(".pub").read_text().strip()

    def test_public_profile_and_multiple_scrubbed_keys(self):
        keys = [self.new_key("first"), self.new_key("second")]
        path = self.root / profile.PROFILE
        profile.save({**self.data, "sshKeys": [*keys, keys[0]]}, path)
        self.assertNotIn("omit-this", path.read_text())
        loaded = profile.load(Mock(), path)
        self.assertEqual(len(loaded["sshKeys"]), 2)
        self.assertTrue(loaded["encrypt"])
        self.assertEqual(loaded["username"], "kai")

    def test_private_iso_menu_accepts_paste_and_file_without_losing_defaults(self):
        keys = [self.new_key("pasted"), self.new_key("from file")]
        ui = Mock()
        ui.ask.side_effect = [
            "",
            str(self.root / "private.iso"),
            "kai",
            "atlas",
            "https://example.org/demo/fleet",
            "https://github.com/demo/fleet.git/",
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            str(self.root / "missing.pub"),
            keys[0],
            str(self.root / "from file.pub"),
        ]
        ui.confirm.side_effect = [True, False, True, False, False, False, True]
        with (
            patch.object(manage.customize, "personalize") as build,
            patch.object(manage, "review"),
        ):
            manage.private_iso(ui)
        data = build.call_args.args[0]
        self.assertEqual(data["repository"], "demo/fleet")
        self.assertEqual(data["username"], "kai")
        self.assertEqual(
            data["sshKeys"], [key.removesuffix(" omit-this") for key in keys]
        )
        self.assertEqual(ui.notice.call_count, 3)
        self.assertNotIn("PRIVATE KEY", str(ui.notice.call_args_list))
        self.assertNotIn("wifi", data)

    def test_customize_menu_can_include_wifi_without_a_fleet(self):
        password = secrets.token_hex(12)
        ui = Mock()
        ui.ask.side_effect = [
            "base.iso",
            str(self.root / "private.iso"),
            "",
            "",
            "",
            "",
            "Workshop 5G",
            password,
            "oops",
            password,
            password,
        ]
        ui.choose.side_effect = ["Customize", "Personal"]
        ui.confirm.side_effect = [False, False, True, True, True]
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(customize, "personalize") as build,
            patch.object(manage, "review"),
        ):
            manage.media(ui)
        data = build.call_args.args[0]
        self.assertEqual(
            data["wifi"], {"ssid": "Workshop 5G", "password": password, "hidden": True}
        )
        self.assertNotIn("repository", data)
        self.assertTrue(all(c.kwargs["secret"] for c in ui.ask.call_args_list[-4:]))
        self.assertIn("Workshop 5G", ui.confirm.call_args.args[1])
        self.assertNotIn(password, str(ui.mock_calls))

    def test_custom_iso_cli_prompts_for_wifi_separately_from_github(self):
        password = secrets.token_hex(10)
        network = "Café: wireless"
        for extra, expected in ((["--wifi-hidden"], password), (["--wifi-open"], None)):
            with (
                patch.object(
                    sys, "argv", ["t3os-custom-iso", "--wifi", network, *extra]
                ),
                patch.object(sys.stdin, "isatty", return_value=True),
                patch("getpass.getpass", side_effect=[password, password]) as prompt,
                patch.object(customize, "personalize") as build,
            ):
                customize.main()
            self.assertEqual(prompt.call_count, 2 if expected else 0)
            self.assertEqual(
                build.call_args.args[0]["wifi"],
                {
                    "ssid": network,
                    "password": expected,
                    "hidden": "--wifi-hidden" in extra,
                },
            )

    def test_custom_iso_refuses_wifi_flags_before_requesting_any_password(self):
        for args in (
            ["--wifi-hidden"],
            ["--wifi-open"],
            ["--wifi", "new", "--profile-from", "old.iso"],
        ):
            with (
                patch.object(sys, "argv", ["t3os-custom-iso", *args]),
                patch.object(sys, "stderr", StringIO()),
                patch(
                    "getpass.getpass",
                    side_effect=AssertionError("Unexpected password prompt"),
                ),
                self.assertRaises(SystemExit) as stopped,
            ):
                customize.main()
            self.assertEqual(stopped.exception.code, 2)

    def share(self, action, *, active=True, interfaces=("tailscale0",), confirm=True):
        settings = {
            "agent": "worker",
            "streaming.json": json.dumps(
                {
                    "interfaces": interfaces,
                    "apps": ["Desktop", "Terminal"],
                    "resolution": "1920x1080",
                    "autoStart": True,
                    "hardwareEncoding": True,
                }
            ),
        }
        links = [
            {"ifname": iface, "addr_info": [{"local": addr}]}
            for iface, addr in (("eth0", "192.168.1.8"), ("tailscale0", "100.77.8.1"))
        ]
        ui = Mock()
        ui.choose.return_value = action
        ui.confirm.return_value = confirm
        with (
            patch.object(manage, "setting", side_effect=settings.__getitem__),
            patch.object(
                manage,
                "output",
                side_effect=["active" if active else "inactive", json.dumps(links)],
            ),
            patch.object(manage, "run") as run,
            patch.object(manage, "review"),
        ):
            manage.streaming(ui)
        return ui, run

    def test_share_lists_only_trusted_direct_endpoints(self):
        ui, run = self.share("Connect")
        run.assert_not_called()
        message = ui.notice.call_args.args[1]
        self.assertIn("100.77.8.1::5900", message)
        self.assertIn("https://100.77.8.1:47990", message)
        self.assertNotIn("192.168", str(ui.mock_calls))
        self.assertNotIn("ssh", message)
        ui, _ = self.share("Connect", interfaces=[])
        self.assertIn("local access only", ui.notice.call_args.args[1])
        self.assertNotIn("47990", str(ui.mock_calls))

    def test_share_credentials_are_printed_as_the_agent_outside_dialog(self):
        for action in ("Access", "Rotate"):
            ui, run = self.share(action)
            run.assert_called_once_with(
                "sudo",
                "-H",
                "-u",
                "worker",
                "/run/current-system/sw/bin/t3os-stream-access",
                "show" if action == "Access" else "rotate",
            )
            ui.notice.assert_not_called()
        for action in ("Rotate", "Stop", "Start"):
            _, run = self.share(action, active=action != "Start", confirm=False)
            run.assert_not_called()

    def test_repository_inputs_only_allow_github_repository_roots(self):
        for text in (
            "Example/team.fleet",
            "https://github.com/Example/team.fleet/",
            "  https://github.com/Example/team.fleet.git  ",
            "github.com/Example/team.fleet",
            "git@github.com:Example/team.fleet.git",
            "ssh://git@github.com/Example/team.fleet.git",
        ):
            with (
                self.subTest(text=text),
                patch.object(manage, "repository", return_value=""),
            ):
                ui = Mock()
                ui.ask.side_effect = [text]
                self.assertEqual(manage.ask_repo(ui), "Example/team.fleet")
        for text in (
            "",
            "demo",
            "https://github.com.evil/demo/team",
            "https://user@github.com/demo/team",
            "https://github.com/demo/team/tree/main",
            "https://github.com/demo/team?key=1",
            "https://github.com/demo/team#fragment",
            "git@other.net:demo/team.git",
            "https://github.com/demo/..",
            "https://github.com/demo/team//",
            "demo/team\nother/repo",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                profile.parse_repository(text)

    def test_live_repository_prompt_retries_and_allows_clearing_preset(self):
        with patch.object(install, "ui") as ui:
            ui.ask.side_effect = ["https://example.com/demo/fleet", ""]
            ui.confirm.return_value = False
            self.assertEqual(install.fleet_settings(self.data), (None, None, False))
            self.assertTrue(ui.ask.call_args.kwargs["clearable"])
            ui.notice.assert_called_once()

    def test_profile_cannot_supply_disk_choices_or_plaintext_secrets(self):
        for value in (
            {"disk": "/dev/vda"},
            {"adminUid": 0},
            {"uid": 1001},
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

    def test_refresh_preserves_ciphertext_and_validates_public_defaults(self):
        target = self.root / "profile"
        protected = profile.AGE_HEADER + os.urandom(128)
        with patch.object(subprocess, "run") as process:
            customize.reuse_profile(protected, target)
            process.assert_not_called()
        self.assertEqual(target.read_bytes(), protected)
        customize.reuse_profile(json.dumps(self.data).encode(), target)
        self.assertEqual(profile.load(Mock(), target), self.data)
        for data in (
            profile.DEFAULT,
            self.data | {"github": self.tokens},
            self.data | {"confirm": True},
        ):
            with self.assertRaises(ValueError):
                customize.reuse_profile(json.dumps(data).encode(), target)
        with self.assertRaisesRegex(ValueError, "Omit new settings"):
            customize.personalize(
                self.data, self.root / "output.iso", profile_from=self.root / "old.iso"
            )
        target.write_bytes(b"x" * 65537)
        with self.assertRaisesRegex(ValueError, "too large"):
            profile.read_payload(target)

    def test_refresh_menu_uses_separate_paths_and_requires_confirmation(self):
        old, new, base = (
            self.root / name for name in ("old.iso", "new.iso", "generic.iso")
        )
        for confirmed in (False, True):
            ui = Mock()
            ui.choose.return_value = "Refresh"
            ui.ask.side_effect = list(map(str, (old, base, new)))
            ui.confirm.return_value = confirmed
            with (
                patch.object(customize, "personalize") as build,
                patch.object(manage, "review"),
            ):
                manage.media(ui)
            if confirmed:
                build.assert_called_once_with(
                    profile.DEFAULT, new, base, profile_from=old
                )
            else:
                build.assert_not_called()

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

    def test_wifi_alone_requires_an_encrypted_profile_and_stays_off_the_command_line(
        self,
    ):
        password = secrets.token_hex(18)
        network = {"ssid": "Studio: 5 GHz", "password": password, "hidden": False}
        data = profile.DEFAULT | {"wifi": network}
        dest = self.root / profile.PROFILE
        with self.assertRaisesRegex(ValueError, "encrypted"):
            profile.validate(data, encrypted=False)
        with self.assertRaises(ValueError):
            customize.reuse_profile(json.dumps(data).encode(), dest)
        with (
            patch.object(subprocess, "run") as command,
            redirect_stdout(StringIO()) as log,
        ):
            profile.save(data, dest)
        self.assertEqual(json.loads(command.call_args.kwargs["input"]), data)
        self.assertIn("--passphrase", command.call_args.args[0])
        self.assertNotIn(password, repr(command.call_args.args) + log.getvalue())
        self.assertFalse(dest.exists())

    def test_wifi_profile_only_accepts_a_network_name_and_valid_personal_settings(self):
        network = {
            "ssid": "Café: 5 GHz",
            "password": "  spaces & symbols! ",
            "hidden": True,
        }
        for password in (network["password"], None, "f" * 64):
            profile.validate(
                self.data | {"wifi": network | {"password": password}}, encrypted=True
            )
        for invalid in (
            "not an object",
            {"ssid": "Missing fields"},
            network | {"ssid": ""},
            network | {"ssid": "é" * 17},
            network | {"ssid": "one\ntwo"},
            network | {"password": ""},
            network | {"password": "short"},
            network | {"password": "z" * 64},
            network | {"password": "line one\nline two"},
            network | {"hidden": 1},
            network | {"command": "ignored"},
            network | {"keep": True},
        ):
            with self.assertRaises(ValueError) as error:
                profile.validate(self.data | {"wifi": invalid}, encrypted=True)
            self.assertNotIn(network["password"], str(error.exception))

    def test_github_data_is_bound_to_the_installer_repository(self):
        for repo, confirm, permitted in [
            ("demo/fleet", False, False),
            ("demo/fleet", True, True),
            ("https://github.com/demo/fleet.git", True, True),
            ("https://github.com/other/fleet", True, False),
            ("other/fleet", True, False),
        ]:
            with (
                self.subTest(repo=repo, confirm=confirm),
                patch.object(install, "ui") as ui,
            ):
                ui.ask.side_effect = [repo]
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

    def test_rollout_check_needs_an_enabled_policy_and_confirmation(self):
        ui = Mock()
        ui.choose.return_value = "Check"
        config = json.dumps(
            {
                "repository": "example/fleet",
                "mode": "next-boot",
                "baseBranch": "main",
                "approvers": ["test-admin"],
            }
        )
        with (
            patch.object(manage, "setting", side_effect=["", config, config]),
            patch.object(manage, "run") as run,
            patch.object(manage, "review"),
        ):
            manage.deployments(ui)
            ui.choose.assert_not_called()
            ui.confirm.return_value = False
            manage.deployments(ui)
            run.assert_not_called()
            ui.confirm.return_value = True
            manage.deployments(ui)
            self.assertEqual(
                run.call_args_list[0].args,
                ("sudo", "systemctl", "start", "t3os-deploy.service"),
            )

    def test_signing_menu_is_scoped_and_uses_the_fleet_checkout(self):
        (self.root / "hosts/atlas").mkdir(parents=True)
        for choices, flags in [
            (
                ["setup-signing", "atlas", "next-boot"],
                ["setup-signing", "atlas", "--mode", "next-boot"],
            ),
            (["bootstrap", "atlas"], ["bootstrap", "atlas"]),
            (["canary", "atlas", "remove"], ["canary", "atlas", "--remove"]),
            (["approve", "atlas"], ["approve", "atlas"]),
            (["all"], ["approve", "--all"]),
            (["rotate-reader", "atlas"], ["rotate-reader", "atlas"]),
        ]:
            ui = Mock()
            ui.choose.side_effect = choices
            with patch.object(manage, "run") as run:
                manage.signing_menu(ui, self.root)
                run.assert_called_once_with("t3os-fleet", *flags, cwd=self.root)

    def test_fleet_menu_can_request_a_remote_check_without_signing(self):
        (self.root / "hosts/atlas").mkdir(parents=True)
        (self.root / "flake.nix").touch()
        for selection, alias, flags in [
            ("atlas", "", ["atlas"]),
            ("atlas", "mira@atlas.local", ["atlas", "--target", "mira@atlas.local"]),
            ("--all", "", ["--all"]),
        ]:
            ui = Mock()
            ui.choose.side_effect = ["Check now", selection]
            ui.ask.side_effect = [str(self.root), alias]
            with (
                patch.object(manage, "run") as run,
                patch.object(manage, "review"),
            ):
                manage.fleet(ui)
                run.assert_called_once_with(
                    "t3os-fleet", "check-now", *flags, cwd=self.root
                )

    def test_signed_preferences_keep_the_installed_signer(self):
        ui = Mock()
        ui.choose.side_effect = ["deployment", "next-boot", "Review"]
        config = {
            "resolution": "1920x1080",
            "interfaces": [],
            "deployment": "automatic",
            "approval": "ssh",
            "reader": "/run/secrets/t3os-deploy",
            "approvers": [],
        }
        self.assertEqual(
            fleet_preferences.edit(ui, "atlas", config, {}), {"deployment": "next-boot"}
        )
        ui.ask.assert_not_called()
        ui.choose.side_effect = ["Status"]
        config.update(
            repository="test/fleet",
            mode="automatic",
            baseBranch="main",
            signingKeys=["key"],
        )
        with (
            patch.object(manage, "setting", return_value=json.dumps(config)),
            patch.object(manage, "run") as run,
            patch.object(manage, "review"),
        ):
            manage.deployments(ui)
            self.assertIn("SSH approval", ui.choose.call_args.args[1])
            self.assertEqual(run.call_args.args[:2], ("sudo", "journalctl"))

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
