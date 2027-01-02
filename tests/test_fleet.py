"""Exercise real Git branches locally. Only the GitHub and SSH endpoints are simulated."""

import hashlib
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
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nix/operator"))
sys.path.insert(0, str(ROOT / "installer"))
sys.path.insert(0, str(ROOT / "templates/fleet/.github"))
import agent_policy
import fleet_preferences
import fleet_review
import install
import proposals
import secret_files
import signing
import signing_setup
import update_fleet
import updates

REAL_NIX = os.getenv("T3OS_TEST_NIX") == "1"
REPO = "test-owner/fleet"
URL = f"https://github.com/{REPO}.git"
run = proposals.run
output = proposals.output
configured_repo = proposals.configured_repo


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
        self.transport_tokens = []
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
        self.transport_tokens.append(token_file)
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
        proposals.checkout(REPO, "main", "watch-limit", scope="settings")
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

    def installed_agent(self):
        record = self.root.parent / "atlas"
        self.machine(record)
        key = record / "admin.pub"
        key.write_text(" ".join(key.read_text().split()[:2]) + "\n")
        (record / "hardware-configuration.nix").write_text("""
        { modulesPath, ... }:
        {
          imports = [ (modulesPath + "/profiles/qemu-guest.nix") ];
          boot.initrd.availableKernelModules = [ "virtio_scsi" ];
          boot.initrd.kernelModules = [ ];
          boot.kernelModules = [ "kvm-intel" ];
          fileSystems."/boot".device = "/dev/disk/by-uuid/ABCD-1201";
          fileSystems."/".device = "/dev/mapper/t3os-root";
          fileSystems."/home".device = "/dev/mapper/t3os-home";
          fileSystems."/var/lib/t3".device = "/dev/mapper/t3os-data";
          boot.initrd.luks.devices."t3os-root".device = "/dev/disk/by-uuid/00000000-0000-0000-0000-000000000004";
          boot.initrd.luks.devices."t3os-home".device = "/dev/disk/by-uuid/00000000-0000-0000-0000-000000000005";
          boot.initrd.luks.devices."t3os-data".device = "/dev/disk/by-uuid/00000000-0000-0000-0000-000000000006";
          environment.etc.test.text = throw "unrelated fields must not be evaluated";
        }
        """)
        if REAL_NIX:
            self.record.rmdir()
            install.enrollment_record(record, "mira", True, ["46a6"], self.record)
        else:
            for filename in proposals.PUBLIC_FILES - {"enrollment.json"}:
                shutil.copyfile(record / filename, self.record / filename)
            (self.record / "enrollment.json").write_text('{"version":1,"host":"atlas"}')
        (self.record / "private.key").write_text("never exported")
        config = self.root.parent / "managed"
        config.mkdir()
        (config / "agent").write_text("fixture-agent")
        (config / "enrollment").write_text("fixture-operator")
        (config / "repo").write_text(REPO)
        self.enterContext(patch.object(proposals, "FLEET", config / "fleet.json"))
        self.enterContext(patch.object(proposals, "INSTALL_REPO", config / "repo"))
        self.enterContext(patch.object(proposals, "GITHUB", config))
        self.enterContext(patch.object(proposals, "ENROLLMENT", self.record))
        self.enterContext(patch.object(proposals, "is_agent", return_value=True))
        self.enterContext(patch.object(proposals, "configured_repo", configured_repo))
        self.enterContext(
            patch.object(proposals.socket, "gethostname", return_value="atlas")
        )
        return SimpleNamespace(
            repo=None,
            host=None,
            user=None,
            address=None,
            base=None,
            prepare=False,
            publish=False,
        )

    def test_agent_self_enrolls_only_public_data(self):
        args = self.installed_agent()
        proposals.enroll(args)
        self.assertFalse(self.prs or self.pushes or self.downloads)
        args.publish = True
        proposals.enroll(args)
        self.assertEqual(len(self.prs), 1)
        self.assertTrue(
            all(t == proposals.GITHUB / "agent" for t in self.transport_tokens)
        )
        head = output("git", "rev-parse", "HEAD")
        branch = output("git", "branch", "--show-current")
        agent_policy.check_request(self.base, head, branch, "atlas-bot", ["atlas-bot"])
        self.assertEqual(
            {p.name for p in Path("hosts/atlas").iterdir()}, proposals.PUBLIC_FILES
        )
        self.assertFalse(Path("settings/hosts/README.md").stat().st_mode & 0o222)
        self.assertEqual(
            output("git", "--git-dir", self.remote, "rev-parse", "main"), self.base
        )
        if REAL_NIX:
            # A preview must be a complete buildable system in fleet CI.
            system = fleet_review.inventory(".")["atlas"]
            self.assertTrue(system["output"].startswith("/nix/store/"))
            self.assertEqual(
                system["review"]["mounts"], ["/", "/boot", "/home", "/var/lib/t3"]
            )
            data = json.loads(
                output(
                    "nix",
                    "eval",
                    "--offline",
                    "--json",
                    ".#nixosConfigurations.atlas.config",
                    "--apply",
                    """c: {
                  admin = c.t3os.adminUser;
                  graphics = c.t3os.graphics.xeDeviceIds;
                  operator = c.services.tailscale.extraSetFlags;
                  qemu = c.services.qemuGuest.enable;
                  luks = builtins.attrNames c.boot.initrd.luks.devices;
                  home = c.fileSystems."/home".device;
                }""",
                )
            )
            self.assertEqual(
                data,
                {
                    "admin": "mira",
                    "graphics": ["46a6"],
                    "operator": ["--operator=agent"],
                    "qemu": True,
                    "luks": ["t3os-data", "t3os-home", "t3os-root"],
                    "home": "/dev/mapper/t3os-home",
                },
            )
        self.accept_test_branch()
        with self.assertRaisesRegex(ValueError, "existing entry"):
            proposals.enroll(args)

    def test_self_enrollment_cannot_override_identity_or_send_code(self):
        args = self.installed_agent()
        for key, value in (
            ("host", "umbra"),
            ("user", "mira"),
            ("address", "localhost"),
            ("repo", REPO),
            ("base", "other"),
            ("prepare", True),
        ):
            request = SimpleNamespace(**(vars(args) | {key: value}))
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(ValueError, "without overrides"),
            ):
                proposals.enroll(request)
        with (
            patch.object(proposals.socket, "gethostname", return_value="umbra"),
            self.assertRaisesRegex(ValueError, "hostname"),
        ):
            proposals.enroll(args)
        self.assertFalse(self.transport_tokens)
        proposals.enroll(args)
        Path("hosts/atlas/default.nix").write_text("{}")
        head = commit("Sneak in a new Nix file")
        with self.assertRaisesRegex(ValueError, "public installer record"):
            agent_policy.check_request(
                self.base,
                head,
                output("git", "branch", "--show-current"),
                "atlas-bot",
                [],
            )
        with self.assertRaisesRegex(ValueError, "Protected fleet file"):
            agent_policy.check_request(
                self.base, head, "renamed", "Atlas-Bot", ["atlas-bot"]
            )
        self.assertFalse(self.prs or self.pushes)

    def test_agent_proposes_graphics_hardware_and_scoped_networking(self):
        self.machine(self.root / "hosts/atlas")
        Path("settings/fleet.json").write_text(
            '{"graphics":{"intelMedia":true},"streaming":{"hardwareEncoding":false}}\n'
        )
        Path("hosts/atlas/preferences.json").write_text('{"autoStart":false}\n')
        self.base = commit("Seed operator defaults")
        self.accept_test_branch()
        proposals.checkout(REPO, "main", "xe-profile", scope="settings")
        file = Path("settings/hosts/atlas.json")
        file.write_text(
            json.dumps(
                {
                    "graphics": {"xeDeviceIds": ["46a6"]},
                    "hardware": {"bluetooth": True, "bluetoothPowerOnBoot": False},
                    "services": {"qemuGuest": True, "tailscale": True},
                    "networking": {
                        "wifiPowersave": True,
                        "interfaces": {"tailscale0": {"tcpPorts": [8443]}},
                    },
                    "streaming": {
                        "hardwareEncoding": True,
                        "autoStart": True,
                        "resolution": "1600x900",
                    },
                }
            )
            + "\n"
        )
        head = commit("Request Xe on the virtual function")
        agent_policy.check_request(
            self.base, head, output("git", "branch", "--show-current"), "bot", []
        )
        proposals.submit(
            SimpleNamespace(
                why="Driver selection requires the kernel",
                scope="atlas VF",
                rollback="Revert",
            )
        )
        self.assertEqual(len(self.prs), 1)
        if not REAL_NIX:
            return
        data = json.loads(
            output(
                "nix",
                "eval",
                "--offline",
                "--json",
                ".#nixosConfigurations.atlas.config",
                "--apply",
                """c: {
            xe = c.t3os.graphics.xeDeviceIds;
            intel = c.t3os.graphics.intelMedia;
            bluetooth = c.hardware.bluetooth.enable;
            power = c.hardware.bluetooth.powerOnBoot;
            qemu = c.services.qemuGuest.enable;
            tailscale = c.services.tailscale.extraSetFlags;
            wifi = c.networking.networkmanager.wifi.powersave;
            scoped = builtins.elem 8443 c.networking.firewall.interfaces.tailscale0.allowedTCPPorts;
            global = builtins.elem 8443 c.networking.firewall.allowedTCPPorts;
            inherit (c.t3os.streaming) autoStart hardwareEncoding resolution;
        }""",
            )
        )
        self.assertEqual(
            data,
            {
                "xe": ["46a6"],
                "intel": True,
                "bluetooth": True,
                "power": False,
                "qemu": True,
                "tailscale": ["--operator=agent"],
                "wifi": True,
                "scoped": True,
                "global": False,
                "autoStart": False,
                "hardwareEncoding": True,
                "resolution": "1600x900",
            },
        )
        for bad in (
            {"graphics": {"xeDeviceIds": ["*"]}},
            {"hardware": {"kernelModules": ["other"]}},
            {"networking": {"interfaces": {"eth+": {"tcpPorts": [22]}}}},
            {"services": {"openssh": False}},
            {"streaming": {"extraApps": [{"cmd": "anything"}]}},
            {"deployment": {"mode": "automatic"}},
        ):
            file.write_text(json.dumps(bad))
            result = subprocess.run(
                [
                    "nix",
                    "eval",
                    "--offline",
                    "--json",
                    ".#nixosConfigurations.atlas.config.services.tailscale.enable",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertIn("Unsupported fleet settings", result.stderr)

    @unittest.skipUnless(REAL_NIX, "requires Nix")
    def test_operator_instructions_follow_fleet_and_host_changes(self):
        def guides():
            return json.loads(
                output(
                    "nix",
                    "eval",
                    "--offline",
                    "--json",
                    ".#nixosConfigurations",
                    "--apply",
                    'builtins.mapAttrs (_: h: builtins.readFile h.config.environment.etc."t3os/AGENTS.md".source)',
                )
            )

        self.machine(Path("hosts/atlas"))
        self.machine(Path("hosts/umbra"))
        shared = Path("instructions/fleet.md")
        local = Path("instructions/hosts/atlas.md")
        local.parent.mkdir(parents=True, exist_ok=True)
        shared.write_text("## Fleet\n\nUse `$HOME` and `${project}`.")
        local.write_text("## Atlas\n\nReserve GPU 0.\n")
        commit("Add operator instructions")
        upstream = Path("t3os-nixed/nix/tools/AGENTS.md")
        base = upstream.read_text()
        fleet = base + "\n" + shared.read_text() + "\n"
        expected = {"atlas": fleet + "\n" + local.read_text(), "umbra": fleet}
        self.assertEqual(guides(), expected)
        if os.getenv("T3OS_TEST_BUILD") == "1":
            for name, guide in expected.items():
                system = output(
                    "nix",
                    "build",
                    "--no-link",
                    "--print-out-paths",
                    "--no-update-lock-file",
                    f".#nixosConfigurations.{name}.config.system.build.toplevel",
                )
                self.assertEqual(Path(system, "etc/t3os/AGENTS.md").read_text(), guide)

        before = fleet_review.inventory(".")
        local.write_text("## Atlas\n\nReserve GPU 1.\n")
        commit("Change only the Atlas instructions")
        jobs, _ = fleet_review.plan(before, fleet_review.inventory("."))
        self.assertEqual([job["host"] for job in jobs], ["atlas"])

        upstream.write_text("# Updated OS guide")
        Path("instructions/hosts/umbra.md").write_text("  \n")
        commit("Refresh the OS guide and leave Umbra's file blank")
        fleet = "# Updated OS guide\n\n" + shared.read_text() + "\n"
        self.assertEqual(
            guides(), {"atlas": fleet + "\n" + local.read_text(), "umbra": fleet}
        )

        shared.unlink()
        commit("Remove fleet instructions")
        self.assertEqual(
            guides(),
            {
                "atlas": "# Updated OS guide\n\n" + local.read_text(),
                "umbra": "# Updated OS guide",
            },
        )

    def test_long_update_report(self):
        for prefix in ("Heading", "<pre>diff", "<pre>diff</pre>"):
            body = update_fleet.pr_body(prefix + "\n" + "&lt;" * 16000)
            self.assertLess(len(body), 65536)
            self.assertEqual(body.count("<pre>"), body.count("</pre>"))
            self.assertNotIn("&", body)
            self.assertIn("full report", body)

    @unittest.skipUnless(REAL_NIX, "requires Nix")
    def test_scheduled_local_upstream(self):
        # Stand in for GitHub with local upstreams to run the complete refresh offline.
        upstream = self.root.parent / "upstream"
        packages = self.root.parent / "packages"
        for repo, inputs in [
            (packages, ""),
            (upstream, f'inputs.nixpkgs.url = "git+file://{packages}";'),
        ]:
            run("git", "init", "-q", "-b", "main", repo)
            with chdir(repo):
                Path("flake.nix").write_text("{ " + inputs + " outputs = _: {}; }")
                run("git", "add", "flake.nix")
                run("nix", "flake", "lock")
                commit("Publish flake")
        Path("flake.nix").write_text(
            '{ inputs.t3os.url = "git+file://'
            + str(upstream)
            + '"; outputs = _: { nixosConfigurations = {}; }; }'
        )
        run("nix", "flake", "lock")
        begin = b"<!-- BEGIN T3OS FLEET GUIDE -->"
        end = b"<!-- END T3OS FLEET GUIDE -->"
        local = (
            b"# My fleet\r\n\r\n" + begin + b"\nOld guide\n" + end + b"\nAtlas notes\n"
        )
        Path("README.md").write_bytes(local)
        commit("Pin local upstream")
        with chdir(upstream):
            guide = Path("templates/fleet/README.md")
            guide.parent.mkdir(parents=True)
            guide.write_bytes(
                b"Template title\n" + begin + b"\nNew guide\n" + end + b"\n"
            )
            upstream_rev = commit("Publish updated guide")
        with chdir(packages):
            Path("revision").write_text("new")
            latest = commit("Update packages")
        lock = Path("flake.lock")

        def refresh(name):
            runner = self.root.parent / name
            runner.mkdir()
            with patch.dict(
                os.environ,
                {
                    "RUNNER_TEMP": str(runner),
                    "GITHUB_STEP_SUMMARY": str(runner / "summary"),
                    "GITHUB_OUTPUT": str(runner / "outputs"),
                },
            ):
                update_fleet.refresh(
                    lock, update_fleet.inputs(json.loads(lock.read_text()))
                )
            return runner / "proposal"

        combined = refresh("combined")
        proposal = json.loads((combined / "flake.lock").read_text())
        self.assertEqual(update_fleet.inputs(proposal)["t3os/nixpkgs"]["rev"], latest)
        self.assertEqual(update_fleet.inputs(proposal)["t3os"]["rev"], upstream_rev)
        expected = local.replace(b"Old guide", b"New guide")
        self.assertEqual((combined / "README.md").read_bytes(), expected)
        self.assertIn(
            "No host system outputs changed",
            (combined / "update-report.md").read_text(),
        )

        Path("README.md").write_bytes(local)
        commit("Adopt only the new lock")
        catchup = refresh("catchup")
        self.assertEqual((catchup / "README.md").read_bytes(), expected)
        self.assertEqual(output("git", "diff", "--name-only"), "README.md")
        commit("Adopt the updated guide")
        self.assertFalse(refresh("current").exists())

    def test_readme_sync_requires_an_unambiguous_guide(self):
        readme = Path("README.md").read_bytes()
        begin = b"<!-- BEGIN T3OS FLEET GUIDE -->"
        end = b"<!-- END T3OS FLEET GUIDE -->"
        self.assertIn(begin, readme)
        self.assertIn(end, readme)
        with patch.object(agent_policy, "pinned_readme", return_value=readme) as pinned:
            self.assertEqual(agent_policy.synced_readme(b"Local only"), b"Local only")
            pinned.assert_not_called()
            self.assertEqual(agent_policy.synced_readme(readme), readme)
            for bad in (begin, end, readme + begin, end + begin, begin + b"\n" + end):
                with self.assertRaisesRegex(ValueError, "README.md"):
                    agent_policy.synced_readme(bad)
                pinned.return_value = bad
                with self.assertRaisesRegex(ValueError, "README.md"):
                    agent_policy.synced_readme(readme)
            pinned.return_value = b"Earlier OS template"
            self.assertEqual(agent_policy.synced_readme(readme), readme)

    def test_scheduled_readme_policy(self):
        source = {"type": "github", "owner": "example", "repo": "os"}
        lock = {
            "root": "root",
            "nodes": {
                "root": {"inputs": {"t3os": "os"}},
                "os": {"original": source, "locked": source | {"rev": "a" * 40}},
            },
        }
        Path("flake.lock").write_text(json.dumps(lock))
        path = Path("README.md")
        local = b"Local\n<!-- BEGIN T3OS FLEET GUIDE -->\nOld\n<!-- END T3OS FLEET GUIDE -->\n"
        new = local.replace(b"Old", b"New")
        path.write_bytes(local)
        base = commit("Enable the managed guide")
        path.write_bytes(new)
        head = commit("Catch up to the pinned guide")
        scheduled = "t3os/refresh-lock-123-1"
        with patch.object(agent_policy, "pinned_readme", return_value=new):
            agent_policy.check_request(base, head, scheduled, "updater", [])
            for branch, agents in [
                (scheduled, ["updater"]),
                ("t3os/refresh-lock-test", []),
            ]:
                with self.assertRaisesRegex(ValueError, "Protected fleet file"):
                    agent_policy.check_request(base, head, branch, "updater", agents)
            for bad in (new.replace(b"Local", b"Lost"), new.replace(b"New", b"Other")):
                path.write_bytes(bad)
                run("git", "commit", "--amend", "--no-edit", "-q", "--", "README.md")
                with self.assertRaisesRegex(ValueError, "README.md"):
                    agent_policy.check_request(
                        base,
                        output("git", "rev-parse", "HEAD"),
                        scheduled,
                        "updater",
                        [],
                    )

    def test_scheduled_lock_update(self):
        source = {"type": "github", "owner": "example", "repo": "os", "rev": "a" * 40}
        lock = {
            "root": "root",
            "nodes": {
                "root": {"inputs": {"t3os": "os"}},
                "os": {"locked": source, "inputs": {"nixpkgs": "pkgs", "sops": "s"}},
                "pkgs": {"locked": source | {"repo": "nixpkgs"}},
                "s": {
                    "locked": source | {"repo": "sops"},
                    "inputs": {"pkgs": ["t3os", "nixpkgs"]},
                },
            },
        }
        path = Path("flake.lock")
        lock["nodes"]["os"]["original"] = {
            k: source[k] for k in ("type", "owner", "repo")
        }
        path.write_text(json.dumps(lock))
        base = commit("Pin distribution")
        runner = self.root.parent / "runner"
        runner.mkdir()
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "RUNNER_TEMP": str(runner),
                    "GITHUB_STEP_SUMMARY": str(runner / "summary"),
                    "GITHUB_OUTPUT": str(runner / "outputs"),
                },
            )
        )
        execute = self.enterContext(patch.object(update_fleet, "run"))
        self.enterContext(
            patch.object(
                agent_policy,
                "pinned_readme",
                return_value=Path("README.md").read_bytes(),
            )
        )
        update_fleet.main()
        self.assertEqual(
            execute.call_args_list,
            [
                call("nix", "flake", "update"),
                call("nix", "flake", "update", "t3os/nixpkgs", "t3os/sops"),
            ],
        )
        self.assertFalse((runner / "proposal").exists())

        def refresh(*args):
            if args[:3] == ("nix", "flake", "update"):
                lock["nodes"]["pkgs"]["locked"]["rev"] = "b" * 40
                path.write_text(json.dumps(lock))

        execute.side_effect = refresh
        host = {
            "system": "x86_64-linux",
            "output": "old",
            "review": {"systemPackages": ["foo-1"]},
        }
        new = host | {"output": "new", "review": {"systemPackages": ["foo-2"]}}
        with patch.object(
            update_fleet, "inventory", side_effect=[{"atlas": host}, {"atlas": new}]
        ):
            update_fleet.main()
        body = (runner / "proposal/update-report.md").read_text()
        for item in (
            "t3os/nixpkgs",
            "example/nixpkgs/compare/",
            "atlas",
            "foo-1",
            "foo-2",
            "t3os-fleet approve",
            "nixos-rebuild boot",
        ):
            self.assertIn(item, body)
        self.assertNotIn("example/os/compare/", body)
        self.assertEqual(
            (runner / "proposal/flake.lock").read_bytes(), path.read_bytes()
        )
        self.assertEqual((runner / "outputs").read_text(), "changed=true\n")

        head = commit("Refresh nested nixpkgs")
        agent_policy.check_request(base, head, "t3os/refresh-lock-1-1", "bot", ["bot"])

        execute.reset_mock()
        source["type"] = "path"
        path.write_text(json.dumps(lock))
        update_fleet.main()
        execute.assert_not_called()

    def test_review_covers_new_removed_unchanged_and_escaped_data(self):
        info = {"system": "aarch64-linux", "output": "same", "review": {"kernel": "6"}}
        new = info | {
            "output": "changed",
            "review": {"kernel": "7", "name": "</pre><a>"},
        }
        jobs, report = fleet_review.plan(
            {"atlas": info, "retired": info, "same": info},
            {"atlas": new, "new": info, "same": info},
        )
        self.assertEqual(
            jobs,
            [
                {"host": "atlas", "runner": "ubuntu-24.04-arm", "compare": True},
                {"host": "new", "runner": "ubuntu-24.04-arm", "compare": False},
            ],
        )
        self.assertIn("retired", report)
        self.assertNotIn("</pre><a>", report)
        self.assertIn("No host system outputs changed", fleet_review.plan({}, {})[1])

    @unittest.skipUnless(REAL_NIX, "requires Nix")
    def test_review_real_host_diff(self):
        for name in ("atlas", "umbra"):
            self.machine(self.root / "hosts" / name)
        base = commit("Two managed hosts")
        Path("settings/hosts/atlas.json").write_text(
            '{"graphics":{"xeDeviceIds":["46a6"]}}\n'
        )
        commit("Change only Atlas")
        temp = self.root.parent / "runner"
        temp.mkdir()
        summary = temp / "summary"
        outputs = temp / "outputs"
        with patch.dict(
            os.environ,
            {
                "BASE": base,
                "RUNNER_TEMP": str(temp),
                "GITHUB_STEP_SUMMARY": str(summary),
                "GITHUB_OUTPUT": str(outputs),
            },
        ):
            fleet_review.main("plan")
            matrix = json.loads(outputs.read_text().split("matrix=", 1)[1])
            self.assertEqual(
                matrix["include"],
                [{"host": "atlas", "runner": "ubuntu-24.04", "compare": True}],
            )
            self.assertIn("46a6", summary.read_text())
            self.assertNotIn("umbra", summary.read_text())
            if os.environ.get("T3OS_TEST_BUILD") == "1":
                fleet_review.build("atlas", True, temp / "base-fleet")
                self.assertIn("Built atlas", summary.read_text())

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
            "deployment",
            "next-boot",
            "Review",
        ]
        ui.ask.side_effect = ["tailscale0 enp1s0", "test-admin"]
        ui.confirm.return_value = True
        expected = {
            "t3Code": False,
            "hardwareEncoding": False,
            "interfaces": ["tailscale0", "enp1s0"],
            "resolution": "1600x900",
            "deployment": "next-boot",
            "approvers": ["test-admin"],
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
                            "deployment": "manual",
                            "approvers": [],
                            "reader": "/run/secrets/t3os-deploy",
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

    def test_guided_signing_setup_and_reader_rotation(self):
        self.addCleanup(os.umask, os.umask(0o077))
        directory = self.root / "hosts/atlas"
        self.machine(directory)
        (directory / "secrets.yaml").write_text("unrelated: unchanged\n")
        if not REAL_NIX:
            Path("flake.lock").write_text("{}\n")
        self.base = commit("Enrolled machine")
        self.accept_test_branch()
        signer = signing.LocalSigner(REPO, "main")
        signer.root.mkdir(parents=True, mode=0o700)
        run("ssh-keygen", "-q", "-t", "ed25519", "-f", signer.key, "-N", "")
        public = signer.public()
        args = SimpleNamespace(
            command="setup-signing",
            repo=REPO,
            base="main",
            host="atlas",
            target=None,
            mode="automatic",
            remove=False,
        )
        digest = hashlib.sha256((directory / "age.pub").read_bytes()).hexdigest()
        original = (directory / "default.nix").read_text()
        before = {
            "repository": REPO,
            "hostName": "atlas",
            "baseBranch": "main",
            "admin": "mira",
            "method": "github",
            "mode": "manual",
            "secret": None,
            "keys": [],
        }
        reader = "/run/secrets/t3os-deploy"
        after = before | {
            "method": "ssh",
            "keys": [public],
            "mode": "automatic",
            "reader": reader,
            "secret": {
                "file": "/store/hosts/atlas/deployment.yaml",
                "owner": "root",
                "mode": "0400",
                "path": reader,
            },
        }
        if not REAL_NIX:
            self.enterContext(
                patch.object(
                    signing_setup,
                    "host_config",
                    side_effect=lambda _: (
                        after if Path("hosts/atlas/deployment.nix").exists() else before
                    ),
                )
            )
        tokens = ["github_pat_" + "disposable" + str(i) for i in range(2)]
        prompts = self.enterContext(
            patch.object(signing_setup.getpass, "getpass", side_effect=tokens)
        )
        probe = self.enterContext(patch.object(signing_setup, "probe_reader"))
        with (
            patch("builtins.input", return_value="incorrect"),
            self.assertRaisesRegex(ValueError, "fingerprint"),
        ):
            signing_setup.setup(args)
        prompts.assert_not_called()
        self.assertFalse(self.prs)

        def accept():
            head = self.pushes[-1].split(":")[0]
            run("git", "--git-dir", self.remote, "update-ref", "refs/heads/main", head)
            run("git", "pull", "--ff-only", self.remote, "main")
            return head

        def check_ciphertext(token):
            encrypted = directory / "deployment.yaml"
            self.assertNotIn(token, encrypted.read_text())
            self.assertEqual(
                output(
                    "sops",
                    "decrypt",
                    "--extract",
                    '["t3os-deploy"]',
                    encrypted,
                    env=dict(
                        os.environ,
                        SOPS_AGE_KEY_FILE=str(self.record.parent / "atlas-machine"),
                    ),
                ),
                token,
            )
            self.assertEqual(
                (directory / "secrets.yaml").read_text(), "unrelated: unchanged\n"
            )
            self.assertNotIn(token, str(self.prs))
            self.assertNotIn(token, str(signer.history()))
            self.assertNotIn(token, output("git", "log", "-p", f"{self.base}..HEAD"))
            self.assertFalse(output("git", "ls-files", "*id_ed25519*"))

        with patch("builtins.input", side_effect=[digest, "yes"]):
            signing_setup.setup(args)
        self.assertEqual(len(self.prs), 1)
        self.assertEqual(Path.cwd(), self.root)
        self.assertEqual((directory / "default.nix").read_text(), original)
        setup = accept()
        self.assertEqual(signer.history()["atlas"]["setupHead"], setup)
        self.assertEqual(
            signer.history()["atlas"]["setupTree"],
            output("git", "rev-parse", "HEAD^{tree}"),
        )
        self.assertEqual(
            (directory / "default.nix").read_text().replace(" ./deployment.nix", ""),
            original,
        )
        self.assertIn(public, (directory / "deployment.nix").read_text())
        self.assertEqual(signer.history()["atlas"]["target"], "mira@atlas")
        check_ciphertext(tokens[0])
        args.command = "rotate-reader"
        with patch("builtins.input", side_effect=[digest, "yes"]):
            signing_setup.setup(args)
        accept()
        check_ciphertext(tokens[1])
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(
            output("git", "diff", "--name-only", setup, "HEAD"),
            "hosts/atlas/deployment.yaml",
        )
        marker = directory / "deployment-test.txt"
        for args.remove in [False, True]:
            with patch("builtins.input", return_value="y"):
                signing_setup.canary(args)
            accept()
            self.assertEqual(marker.exists(), not args.remove)
            if REAL_NIX:
                result = output(
                    "nix",
                    "eval",
                    "--json",
                    "--no-update-lock-file",
                    ".#nixosConfigurations.atlas.config.environment.etc",
                    "--apply",
                    'files: files ? "t3os/deployment-test"',
                )
                self.assertEqual(json.loads(result), not args.remove)

    def test_guided_setup_respects_custom_hosts_and_agent_boundaries(self):
        directory = self.root / "hosts/atlas"
        directory.mkdir()
        (directory / "enrollment.json").write_text("{}")
        self.assertIn("./deployment.nix", signing_setup.add_import(directory))
        default = directory / "default.nix"
        default.write_text("{...}: { imports = [ ./custom.nix ]; }")
        with self.assertRaisesRegex(ValueError, "Customized"):
            signing_setup.add_import(directory)
        default.unlink()
        default.symlink_to(self.root / "common.nix")
        with self.assertRaisesRegex(ValueError, "regular"):
            signing_setup.add_import(directory)
        with patch.object(proposals, "is_agent", return_value=True):
            for command in (
                signing_setup.setup,
                signing_setup.bootstrap,
                signing_setup.canary,
            ):
                with self.assertRaisesRegex(ValueError, "Operator"):
                    command(SimpleNamespace())
        self.assertFalse(self.prs or self.pushes)

    def test_frozen_files_and_git_history(self):
        proposals.checkout(REPO, "main", "limits", scope="settings")
        parent = self.base
        for name in (
            "AGENTS.md",
            "instructions/fleet.md",
            "instructions/hosts/atlas.md",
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
                proposals.validate_history(parent, head)
            path.unlink()
            parent = commit("Undo")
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

    def test_ci_allows_only_a_refresh_of_the_same_github_input(self):
        original = {"type": "github", "owner": "test-owner", "repo": "os"}

        def lock(source, rev):
            Path("flake.lock").write_text(
                json.dumps(
                    {
                        "root": "root",
                        "nodes": {
                            "root": {"inputs": {"t3os": "os"}},
                            "os": {
                                "original": original,
                                "locked": source | {"rev": rev},
                            },
                        },
                    }
                )
            )
            return commit("Lock input")

        before = lock(original, "a" * 40)
        refreshed = lock(original, "b" * 40)
        branch = "t3os/refresh-lock-test"
        agent_policy.check_request(before, refreshed, branch, "bot", [])
        replaced = lock(original | {"owner": "other"}, "c" * 40)
        with self.assertRaisesRegex(ValueError, "GitHub source"):
            agent_policy.check_request(before, replaced, branch, "bot", [])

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
        self.assertFalse(Path("settings.nix").stat().st_mode & 0o222)
        self.assertFalse(Path(".github/agent_policy.py").stat().st_mode & 0o222)
        self.assertTrue(Path("flake.lock").stat().st_mode & 0o200)
        self.assertEqual(
            output("git", "diff", "--name-only", "HEAD^", "HEAD"), "flake.lock"
        )
        self.assertEqual(len(self.prs), 3)
        self.accept_test_branch()
        updates.update(args)
        self.assertEqual(len(self.prs), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
