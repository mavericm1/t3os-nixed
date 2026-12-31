"""Exercise real Git branches locally. Only the GitHub and SSH endpoints are simulated."""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nix/operator"))
sys.path.insert(0, str(ROOT / "installer"))
import fleet_preferences
import proposals
import secret_files
import updates

REAL_NIX = os.getenv("T3OS_TEST_NIX") == "1"
REPO = "test-owner/fleet"
URL = f"https://github.com/{REPO}.git"
run = proposals.run
output = proposals.output


def commit(title):
    run("git", "add", "--", ".")
    run("git", "commit", "-qm", title)
    return output("git", "rev-parse", "HEAD")


def writable_fixture(src, dest):
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".git", "result*"))
    for path in (dest, *dest.rglob("*")):
        path.chmod(path.stat().st_mode | 0o200)


class Fleet(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(work))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(work),
                    "XDG_CONFIG_HOME": str(work / "config"),
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": str(work / "gitconfig"),
                    "GIT_ALLOW_PROTOCOL": "file",
                    "SOPS_AGE_KEY_FILE": str(work / "operator-identity"),
                    "T3OS_DISTRIBUTION": str(ROOT),
                },
            )
        )
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "SOPS_AGE_KEY", "SOPS_AGE_KEY_CMD"):
            os.environ.pop(key, None)
        run("git", "config", "--global", "user.name", "Test operator")
        run("git", "config", "--global", "user.email", "operator@example.invalid")
        self.remote = work / "fleet.git"
        self.root = work / "fleet"
        self.record = work / "record"
        self.record.mkdir()
        self.prs = []
        self.pushes = []
        self.downloads = []
        if REAL_NIX:
            run("t3os-init-fleet", self.root, f"https://github.com/{REPO}.git")
            self.assertEqual(
                subprocess.check_output(
                    ["git", "-C", self.root, "remote", "get-url", "origin"], text=True
                ).strip(),
                f"https://github.com/{REPO}.git",
            )
        else:
            writable_fixture(ROOT / "templates/fleet", self.root)
            run("git", "init", "-q", "-b", "main", self.root)
            self.enterContext(
                patch.object(proposals, "check", return_value=["atlas", "umbra"])
            )
        os.chdir(self.root)
        self.base = commit("Initialize fleet")
        run("git", "clone", "-q", "--bare", ".", self.remote)
        config = work / "config/t3os/fleet.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"repository": REPO}))
        self.enterContext(patch.object(proposals, "transport", self.transport))
        self.enterContext(patch.object(proposals, "run", self.local_run))
        self.enterContext(
            patch.object(
                proposals, "configured_repo", return_value=(REPO, "main", None)
            )
        )
        self.enterContext(patch.object(updates, "is_agent", return_value=False))

    def transport(self, command, *args, token_file=None):
        if command == "clone":
            self.assertEqual(args[-2], URL)
            run("git", command, *args[:-2], self.remote, args[-1])
            run("git", "-C", args[-1], "remote", "set-url", "origin", URL)
        elif command == "fetch":
            self.assertEqual(args, ("origin", "main"))
            run("git", "fetch", self.remote, "main")
        elif command == "push":
            self.assertEqual(args[0], URL)
            self.assertRegex(args[1], r"^[0-9a-f]+:refs/heads/t3os/")
            self.pushes.append(args[1])
            run("git", "push", self.remote, args[1])
        else:
            self.fail(command)

    def local_run(self, *args, **kwargs):
        if args[0] == "gh":
            self.assertEqual(args[:5], ("gh", "pr", "create", "--repo", REPO))
            self.prs.append((args, kwargs["input"]))
            return
        if args[0] == "ssh":
            self.assertEqual(args[:4], ("ssh", "-T", self.endpoint, "cat"))
            file = Path(args[4]).name
            self.downloads.append(file)
            return SimpleNamespace(stdout=(self.record / file).read_text())
        return run(*args, **kwargs)

    def machine(self, path):
        path.mkdir(exist_ok=True)
        (path / "facter.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "virtualisation": "kvm",
                    "hardware": {"graphics_card": []},
                }
            )
        )
        record = (
            (ROOT / "installer/record.nix.in")
            .read_text()
            .replace("@username@", '"mira"')
        )
        (path / "default.nix").write_text(
            record.replace("@tailscale@", "false").replace(
                "@repository@", json.dumps(REPO)
            )
        )
        shutil.copyfile(ROOT / "installer/machine.nix", path / "machine.nix")
        (path / "hardware-configuration.nix").write_text(
            """
          {
            fileSystems."/" = { device = "/dev/vda2"; fsType = "ext4"; };
            fileSystems."/boot" = { device = "/dev/vda1"; fsType = "vfat"; };
          }
        """.strip()
            + "\n"
        )
        key = self.record.parent / f"{path.name}-ssh"
        run("ssh-keygen", "-q", "-t", "ed25519", "-f", key, "-N", "")
        shutil.copyfile(key.with_suffix(".pub"), path / "admin.pub")
        self.recipient(path, "machine")

    def recipient(self, path, name):
        key = self.record.parent / f"{path.name}-{name}"
        run("age-keygen", "-o", key, stderr=subprocess.PIPE)
        (path / "age.pub").write_text(output("age-keygen", "-y", key) + "\n")
        return key

    def accept_test_branch(self):
        # Only the disposable bare test remote is ever advanced.
        run("git", "push", "-q", self.remote, "HEAD:refs/heads/main")

    def test_invalid_remote_login(self):
        for login in ("", "root", "agent", "-o", "dev@other", "nixbld2", "x" * 32):
            with (
                self.subTest(login=login),
                self.assertRaisesRegex(ValueError, "username"),
            ):
                proposals.enroll(
                    SimpleNamespace(repo=REPO, host="atlas", address=None, user=login)
                )

    def test_enrollment_and_proposal(self):
        if REAL_NIX:
            self.machine(self.root / "hosts/umbra")
            self.base = commit("Add another managed host")
            self.accept_test_branch()
        self.machine(self.record)
        (self.record / "key.txt").write_text("must not be read")
        args = SimpleNamespace(
            repo=REPO, host="atlas", address=None, user=None, base="main", publish=False
        )
        self.endpoint = "atlas.local"
        proposals.enroll(args)
        self.assertCountEqual(self.downloads, (*proposals.RECORD_FILES, "facter.json"))
        self.assertFalse(self.prs or self.pushes)
        args.publish = True
        args.user = "mira"
        self.endpoint = "mira@atlas.local"
        proposals.enroll(args)
        self.assertEqual(len(self.prs), 1)
        self.assertIn("age.pub SHA-256", self.prs[0][1])
        self.assertEqual(
            output("git", "--git-dir", self.remote, "rev-parse", "main"), self.base
        )
        self.accept_test_branch()
        with self.assertRaisesRegex(ValueError, "existing entry"):
            proposals.enroll(args)
        proposals.checkout(REPO, "main", "watch-limit", agent=True)
        self.assertFalse(Path("settings.nix").stat().st_mode & 0o222)
        Path("settings/hosts/atlas.json").write_text(
            '{"sysctl":{"fs.inotify.max_user_watches":1048576}}\n'
        )
        self.assertNotEqual(commit("Allow the project to watch more files"), self.base)
        request = SimpleNamespace(
            why="Requires a host kernel setting", scope="atlas", rollback="Revert"
        )
        proposals.submit(request)
        self.assertEqual(len(self.prs), 2)
        self.assertEqual(len(self.pushes), 2)
        self.assertIn(request.why, self.prs[1][1])
        if REAL_NIX:
            self.assertIn("atlas, umbra", self.prs[1][1])
            count = output(
                "nix",
                "eval",
                "--offline",
                "--json",
                ".#nixosConfigurations.atlas.config",
                "--apply",
                'c: c.boot.kernel.sysctl."fs.inotify.max_user_watches"',
            )
            self.assertEqual(count, "1048576")

    def test_prepare_older_install_does_not_follow_local_imports(self):
        self.machine(self.record)
        default = self.record / "default.nix"
        default.write_text(
            default.read_text().replace(
                "  hardware.facter.reportPath = ./facter.json;",
                "  # local adjustments in ./custom.nix",
            )
        )
        (self.record / "facter.json").unlink()
        (self.record / "custom.nix").write_text("must not travel")
        self.endpoint = "atlas.local"
        args = SimpleNamespace(
            repo=REPO,
            host="atlas",
            address=None,
            user=None,
            base="main",
            prepare=True,
            publish=False,
        )
        with patch.object(proposals, "check") as check:
            proposals.enroll(args)
            check.assert_not_called()
        self.assertCountEqual(self.downloads, proposals.RECORD_FILES)
        self.assertFalse(self.prs or self.pushes)
        self.assertFalse(Path("hosts/atlas/custom.nix").exists())

    def test_unfiltered_hardware_report_stops_enrollment(self):
        self.machine(self.record)
        (self.record / "facter.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "hardware": {"graphics_card": []},
                    "smbios": {"serial_number": "private"},
                }
            )
        )
        self.endpoint = "atlas.local"
        args = SimpleNamespace(
            repo=REPO,
            host="atlas",
            address=None,
            user=None,
            base="main",
            publish=True,
        )
        with self.assertRaisesRegex(ValueError, "Unfiltered"):
            proposals.enroll(args)
        self.assertFalse(self.prs or self.pushes)
        self.assertFalse(Path("hosts/atlas/facter.json").exists())

    def test_operator_settings_proposal(self):
        self.machine(self.root / "hosts/atlas")
        self.base = commit("Add a host")
        self.accept_test_branch()
        ui = Mock()
        ui.choose.side_effect = [
            "atlas",
            "t3Code",
            "hardwareEncoding",
            "interfaces",
            "resolution",
            "1600x900",
            "Review",
        ]
        ui.ask.return_value = "tailscale0 enp1s0"
        ui.confirm.return_value = True
        expected = {
            "t3Code": False,
            "hardwareEncoding": False,
            "interfaces": ["tailscale0", "enp1s0"],
            "resolution": "1600x900",
        }
        if not REAL_NIX:
            self.enterContext(
                patch.object(
                    fleet_preferences,
                    "current",
                    side_effect=[
                        {
                            "t3Code": True,
                            "tailscale": False,
                            "resolution": "1920x1080",
                            "streaming": True,
                            "hardwareEncoding": True,
                            "autoStart": False,
                            "interfaces": ["tailscale0"],
                        },
                        expected,
                    ],
                )
            )
        with patch("builtins.input", return_value=""):
            fleet_preferences.configure(ui, REPO, "main")
        self.assertEqual(len(self.prs), 1)
        self.assertEqual(Path.cwd(), self.root)
        head = self.pushes[0].split(":")[0]
        data = output(
            "git",
            "--git-dir",
            self.remote,
            "show",
            f"{head}:hosts/atlas/preferences.json",
        )
        self.assertEqual(json.loads(data), expected)
        self.assertEqual(
            output("git", "--git-dir", self.remote, "rev-parse", "main"), self.base
        )

    def test_frozen_files_and_git_history(self):
        proposals.checkout(REPO, "main", "limits", agent=True)
        for name in (
            "AGENTS.md",
            "scripts/configure.sh",
            "hosts/atlas/preferences.json",
            "settings/hosts/atlas.nix",
            "flake.lock",
            ".github/workflows/other.yml",
            "settings/aliases.json",
        ):
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                continue
            path.write_text("changed")
            head = commit("Attempt to change a frozen file")
            with self.assertRaisesRegex(ValueError, "Protected fleet file"):
                proposals.validate_history(self.base, head)
            path.unlink()
            commit("Undo")
        Path("settings/fleet.json").write_text('{"tcpPorts":[443]}\n')
        commit("A valid final diff cannot hide a previous protected change")
        with self.assertRaisesRegex(ValueError, "Protected fleet file"):
            proposals.publish(REPO, "main", "Limits", "test")
        self.assertFalse(self.prs or self.pushes)

    def test_no_script_or_symlink_in_settings(self):
        path = Path("settings/hosts/atlas.json")
        path.symlink_to("../../common.nix")
        head = commit("Symlink")
        with self.assertRaisesRegex(ValueError, "non-executable"):
            proposals.validate_history(self.base, head)
        path.unlink()
        path.write_text('{"script":"no"}\n')
        changed = commit("Script")
        with self.assertRaisesRegex(ValueError, "Unsupported settings"):
            proposals.validate_history(head, changed)

    def test_agent_cannot_choose_a_new_update_source(self):
        args = SimpleNamespace(
            repo=None,
            base=None,
            input="github:test-owner/other",
            vendored=False,
            publish=True,
        )
        with (
            patch.object(updates, "is_agent", return_value=True),
            self.assertRaisesRegex(ValueError, "without overrides"),
        ):
            updates.update(args)
        with self.assertRaisesRegex(ValueError, "already chosen"):
            updates.prepare(lock_only=True)
        self.assertFalse(self.prs or self.pushes)

    def test_secrets_stay_outside_repository_and_rekey(self):
        host = Path("hosts/atlas")
        host.mkdir()
        old = self.recipient(host, "old")
        secret_files.manage(SimpleNamespace(action="init", host=None))
        editor = self.record.parent / "editor"
        editor.write_text(
            f"#!{sys.executable}\nimport sys\nopen(sys.argv[1],'w').write('example: fixture-value\\n')\n"
        )
        editor.chmod(0o700)
        with patch.dict(
            os.environ, {"EDITOR": str(editor), "SOPS_EDITOR": str(editor)}
        ):
            secret_files.manage(SimpleNamespace(action="edit", host="atlas"))
        encrypted = host / "secrets.yaml"
        self.assertNotIn("fixture-value", encrypted.read_text())
        self.assertNotIn("AGE-SECRET-KEY", Path("operators.age").read_text())

        def decrypt(key):
            result = subprocess.run(
                ["sops", "decrypt", "--extract", '["example"]', encrypted],
                text=True,
                capture_output=True,
                check=False,
                env=dict(os.environ, SOPS_AGE_KEY_FILE=str(key)),
            )
            return result.returncode, result.stdout.strip()

        self.assertEqual(decrypt(old), (0, "fixture-value"))
        new = self.recipient(host, "new")
        self.assertNotEqual(decrypt(new)[0], 0)
        with patch.object(
            secret_files, "run", lambda *a, **kw: run(*a, **kw, input="y\n")
        ):
            secret_files.manage(SimpleNamespace(action="rekey", host="atlas"))
        self.assertEqual(decrypt(new), (0, "fixture-value"))
        self.assertNotEqual(decrypt(old)[0], 0)
        with (
            patch.dict(
                os.environ, {"SOPS_AGE_KEY_FILE": str(Path.cwd() / "public.key")}
            ),
            self.assertRaisesRegex(ValueError, "outside"),
        ):
            secret_files.identity()

    @unittest.skipUnless(REAL_NIX, "needs the Nix daemon")
    def test_updates(self):
        # Model an older fleet snapshot, then refresh it without contacting GitHub.
        marker = self.root / "t3os-nixed/old-version"
        marker.write_text("obsolete")
        commit("Simulate a previous version")
        self.accept_test_branch()
        updates.update(
            SimpleNamespace(
                repo=REPO, base="main", input=None, vendored=True, publish=True
            )
        )
        self.assertFalse(Path("t3os-nixed/old-version").exists())
        self.assertEqual(len(self.prs), 1)
        self.assertFalse(any(push.endswith(":refs/heads/main") for push in self.pushes))
        self.accept_test_branch()

        # A local git+file input exercises the same nix flake update path as GitHub.
        remote = self.record.parent / "published"
        writable_fixture(ROOT, remote)
        with chdir(remote):
            run("git", "init", "-q", "-b", "main")
            first = commit("First published revision")
        url = "git+file://" + str(remote)
        # Stand in for the trusted input URL while retaining the real lock operation.
        self.enterContext(patch.object(updates, "GITHUB", re.compile(re.escape(url))))
        updates.update(
            SimpleNamespace(
                repo=REPO, base="main", input=url, vendored=False, publish=True
            )
        )
        self.assertEqual(updates.locked_version(), first)
        self.assertFalse(Path("t3os-nixed").exists())
        self.assertEqual(len(self.prs), 2)
        self.accept_test_branch()
        with chdir(remote):
            Path("revision").write_text("next")
            second = commit("Second published revision")
        self.enterContext(patch.object(updates, "is_agent", return_value=True))
        self.enterContext(
            patch.object(updates, "configured_repo", return_value=(REPO, "main", None))
        )
        args = SimpleNamespace(
            repo=None, base=None, input=None, vendored=False, publish=True
        )
        updates.update(args)
        self.assertEqual(updates.locked_version(), second)
        self.assertEqual(
            output("git", "diff", "--name-only", "HEAD^", "HEAD"), "flake.lock"
        )
        self.assertEqual(len(self.prs), 3)
        self.accept_test_branch()
        updates.update(args)
        self.assertEqual(len(self.prs), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
