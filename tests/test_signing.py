"""Local Git remotes, disposable SSH keys, and synthetic GitHub metadata."""

import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nix/operator"))
sys.path.insert(0, str(ROOT / "nix/deployment"))
import activate
import fleet
import proposals
import signing
import signing_setup
from approved import Revision
from signing import GitHub, signatures

REPO = "test-org/fleet"


class Signed(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "HOME": str(work),
                    "XDG_CONFIG_HOME": str(work / "config"),
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_ALLOW_PROTOCOL": "file",
                },
            )
        )
        self.enterContext(patch.object(proposals, "is_agent", return_value=False))
        self.umask = os.umask(0o077)
        self.addCleanup(os.umask, self.umask)
        self.source = work / "repo"
        self.source.mkdir()
        self.git("init", "-qb", "main")
        for name in ("atlas", "nova"):
            path = self.source / "hosts" / name
            path.mkdir(parents=True)
            (path / "default.nix").write_text("{}\n")
        (self.source / "flake.lock").write_text("{}\n")
        self.revision = self.commit("Reviewed")
        self.signer = signing.LocalSigner(REPO, "main")
        self.signer.root.mkdir(parents=True, mode=0o700)
        self.key = self.signer.key
        self.make_key(self.key)
        self.public = self.signer.public()
        self.config = {
            "host": "atlas",
            "repository": REPO,
            "baseBranch": "main",
            "approval": "ssh",
            "signingKeys": [self.public],
            "tokenFile": "/test/reader",
        }
        self.enterContext(patch.object(GitHub, "url", self.source.as_uri()))
        self.enterContext(
            patch.object(
                GitHub, "api", lambda _client, path, **kwargs: self.api(path, **kwargs)
            )
        )
        self.enterContext(patch("approved.read_token", return_value="synthetic-reader"))
        self.work = work
        self.github = GitHub(self.config, work)
        self.github.env["GIT_ALLOW_PROTOCOL"] = "file"
        self.args = SimpleNamespace(
            repo=REPO, base="main", host="atlas", all=False, preview=False
        )
        self.success = True
        self.head = self.revision.head

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                *args,
            ],
            cwd=self.source,
            text=True,
        ).strip()

    def make_key(self, file):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-f", file, "-N", ""], check=True
        )

    def commit(self, label):
        self.git("add", "--", ".")
        self.git("commit", "-qm", label)
        return Revision(
            self.git("rev-parse", "HEAD"),
            self.git("rev-parse", "HEAD^{tree}"),
            11,
            "b" * 40,
        )

    def api(self, path, **kwargs):
        r = self.revision
        if path == "branches/main":
            return {"name": "main", "protected": False, "commit": {"sha": r.commit}}
        if path == f"commits/{r.commit}/pulls?per_page=100":
            return [
                {
                    "number": r.number,
                    "merge_commit_sha": r.commit,
                    "base": {"ref": "main"},
                }
            ]
        if path == "pulls/11":
            repo = {"full_name": REPO}
            return {
                "merged": True,
                "merge_commit_sha": r.commit,
                "head": {"repo": repo, "sha": self.head},
                "base": {"repo": repo, "ref": "main"},
                "user": {"login": "shared"},
            }
        if path.startswith("actions/workflows/evaluate.yml/runs?"):
            return {
                "workflow_runs": [
                    {
                        "run_number": 12,
                        "status": "completed",
                        "conclusion": "success" if self.success else "failure",
                        "event": "pull_request",
                        "head_sha": r.head,
                        "path": ".github/workflows/evaluate.yml",
                        "display_title": f"Fleet PR 11 at {r.head}",
                    }
                ]
            }
        if path == f"git/commits/{r.head}":
            return {"tree": {"sha": r.tree}}
        self.fail(f"Unexpected request {path}")

    def approve(self):
        with patch(
            "builtins.input", side_effect=["n", "approve " + self.revision.commit[:8]]
        ):
            signing.approve(self.args)

    def read(self):
        return self.github.approved(self.github.tip())

    def operator(self, *args, answers=(), tty=True):
        output = StringIO()
        with (
            patch.object(sys, "argv", ["t3os-fleet", *args, "--repo", REPO]),
            patch.object(sys.stdin, "isatty", return_value=tty),
            patch("builtins.input", side_effect=answers),
            redirect_stdout(output),
        ):
            fleet.main()
        return output.getvalue()

    def ssh_endpoint(self, policies):
        # The disposable Git remote and CLI are real. Only SSH is simulated.
        binary = self.work / "ssh"
        binary.write_text(
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
root = Path(__file__).parent
with (root / "connections").open("a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
policy = json.loads((root / "hosts.json").read_text()).get(sys.argv[-2])
if not policy:
    sys.exit(255)
if sys.argv[-1] == "cat /etc/t3os/deployment.json":
    print(json.dumps(policy))
elif "sudo -n /etc/t3os/check-now" in sys.argv[-1] and policy.get("legacy"):
    sys.exit(21)
"""
        )
        binary.chmod(0o700)
        (self.work / "hosts.json").write_text(json.dumps(policies))
        self.enterContext(
            patch.dict(
                os.environ, PATH=str(self.work) + os.pathsep + os.environ["PATH"]
            )
        )
        return self.work / "connections"

    def test_check_now_uses_saved_target_without_a_sudo_prompt(self):
        self.signer.save(["atlas"], target="mira@atlas.local")
        connections = self.ssh_endpoint(
            {"mira@atlas.local": self.config | {"mode": "automatic"}}
        )
        output = self.operator("check-now", "atlas", answers=["y"])
        commands = [json.loads(row) for row in connections.read_text().splitlines()]
        self.assertEqual({cmd[-2] for cmd in commands}, {"mira@atlas.local"})
        for cmd in commands:
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertIn("ForwardAgent=no", cmd)
        starts = [cmd for cmd in commands if "sudo" in cmd[-1]]
        self.assertEqual(len(starts), 1)
        self.assertIn("-n", starts[0])
        self.assertIn("-T", starts[0])
        self.assertNotIn("-t", starts[0])
        self.assertTrue(starts[0][-1].endswith("sudo -n /etc/t3os/check-now"))
        self.assertIn("queued", output)

    def test_check_now_fleet_continues_past_an_offline_host(self):
        self.signer.save(["atlas"], target="offline")
        self.signer.save(["retired"], target="retired")
        connections = self.ssh_endpoint(
            {"nova": self.config | {"host": "nova", "mode": "next-boot"}}
        )
        with self.assertRaisesRegex(ValueError, "atlas"):
            self.operator("check-now", "--all", answers=["yes"])
        commands = [json.loads(row) for row in connections.read_text().splitlines()]
        self.assertEqual({cmd[-2] for cmd in commands}, {"offline", "nova"})
        self.assertEqual([cmd[-2] for cmd in commands if "sudo" in cmd[-1]], ["nova"])

    def test_older_hosts_require_an_explicit_choice_to_prompt_for_sudo(self):
        connections = self.ssh_endpoint(
            {"atlas": self.config | {"mode": "automatic", "legacy": True}}
        )
        with self.assertRaisesRegex(ValueError, "atlas"):
            self.operator("check-now", "atlas", answers=["y"])
        attempts = [json.loads(row) for row in connections.read_text().splitlines()]
        self.assertTrue(all("-T" in cmd for cmd in attempts))
        self.assertEqual(sum("sudo" in cmd[-1] for cmd in attempts), 1)

        output = self.operator(
            "check-now", "atlas", "--ask-sudo-password", answers=["y"]
        )
        self.assertIn("queued", output)
        cmd = json.loads(connections.read_text().splitlines()[-1])
        self.assertIn("-t", cmd)
        self.assertTrue(
            cmd[-1].endswith("sudo systemctl start --no-block t3os-deploy.service")
        )

    def test_signing_offers_an_immediate_check_for_the_approved_scope(self):
        self.signer.save(["atlas"], target="mira@atlas")
        connections = self.ssh_endpoint(
            {
                "mira@atlas": self.config | {"mode": "automatic"},
                "nova": self.config | {"host": "nova", "mode": "next-boot"},
            }
        )
        confirm = "approve " + self.revision.commit[:8]
        self.operator("approve", "atlas", answers=["n", confirm, ""])
        self.assertFalse(connections.exists())
        proof = self.read().proof
        self.operator("approve", "atlas", "--preview")
        self.assertFalse(connections.exists())
        self.operator("approve", "atlas", answers=["y"])
        self.assertEqual(self.read().proof, proof)
        self.operator("approve", "--all", answers=["n", confirm, "y"])
        commands = [json.loads(row) for row in connections.read_text().splitlines()]
        starts = [cmd for cmd in commands if "sudo" in cmd[-1]]
        self.assertEqual(
            [cmd[-2] for cmd in starts], ["mira@atlas", "mira@atlas", "nova"]
        )
        for cmd in starts:
            self.assertIn("-T", cmd)
            self.assertTrue(cmd[-1].endswith("sudo -n /etc/t3os/check-now"))

    def test_offline_host_does_not_undo_a_published_approval(self):
        self.ssh_endpoint({})
        with self.assertRaisesRegex(ValueError, "approval remains published"):
            self.operator(
                "approve",
                "atlas",
                answers=["n", "approve " + self.revision.commit[:8], "y"],
            )
        self.assertEqual(
            self.read().proof.tag, signatures.tag_name(self.revision.commit, "atlas")
        )
        self.assertEqual(self.signer.history()["atlas"]["commit"], self.revision.commit)

    def test_check_now_preview_override_and_cancel_leave_hosts_untouched(self):
        self.signer.save(["atlas"], target="old-alias")
        self.key.unlink()  # A check does not need the private signing key.
        connections = self.ssh_endpoint(
            {"other-alias": self.config | {"mode": "automatic"}}
        )
        args = ("check-now", "atlas", "--target", "other-alias")
        preview = self.operator(*args, "--preview", tty=False)
        self.assertIn("other-alias", preview)
        self.assertNotIn("old-alias", preview)
        self.operator(*args, answers=[""])
        self.assertFalse(connections.exists())
        self.operator(*args, answers=["y"])
        self.assertIn("other-alias", connections.read_text())
        self.assertEqual(self.signer.history()["atlas"]["target"], "old-alias")

    def test_check_now_skips_manual_hosts_and_refuses_unrelated_policies(self):
        connections = self.ssh_endpoint({"atlas": self.config | {"mode": "manual"}})
        self.assertIn("manual", self.operator("check-now", "atlas", answers=["y"]))
        for change in (
            {"host": "nova"},
            {"repository": "other/fleet"},
            {"baseBranch": "other"},
            {"mode": "unknown"},
        ):
            with self.subTest(change=change):
                (self.work / "hosts.json").write_text(
                    json.dumps({"atlas": self.config | {"mode": "automatic"} | change})
                )
                with self.assertRaisesRegex(ValueError, "atlas"):
                    self.operator("check-now", "atlas", answers=["y"])
        self.assertNotIn("sudo", connections.read_text())

    def test_check_now_rejects_invalid_scope_and_target_before_ssh(self):
        connections = self.ssh_endpoint({})
        for args, message in [
            (("atlas", "--target", "mira@host other"), "SSH"),
            (("--all", "--target", "other"), "one host"),
            (("absent",), "not enrolled"),
            (("wrong/name",), "hostname"),
        ]:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, message):
                self.operator("check-now", *args)
        with self.assertRaisesRegex(ValueError, "interactive"):
            self.operator("check-now", "atlas", tty=False)
        with (
            patch.object(proposals, "is_agent", return_value=True),
            self.assertRaisesRegex(ValueError, "Operator"),
        ):
            self.operator("check-now", "--all", "--preview")
        self.assertFalse(connections.exists())

    def test_real_sign_and_fetch(self):
        self.assertIsNone(self.read())
        self.approve()
        proof = self.read().proof
        self.assertEqual(proof.tag, signatures.tag_name(self.revision.commit, "atlas"))
        self.assertEqual(proof.oid, self.git("rev-parse", proof.tag))
        self.assertEqual(self.signer.history()["atlas"]["commit"], self.revision.commit)
        self.approve()
        self.github.host = "nova"
        self.assertIsNone(self.read())
        self.github.host = "atlas"
        self.success = False
        with self.assertRaisesRegex(ValueError, "checks"):
            self.read()
        self.git("tag", "-d", proof.tag)
        self.assertIsNone(self.read())

    def test_bootstrap_requires_exact_receipt_and_confirmation(self):
        (self.source / "hosts/atlas/deployment.nix").write_text(self.public)
        self.revision = self.commit("Setup")
        self.args.target = None
        verify = self.enterContext(patch.object(signing_setup, "verify_machine"))
        calls = []
        local = proposals.run

        def capture(*args, **kwargs):
            if args[0] != "nixos-rebuild":
                return local(*args, **kwargs)
            calls.append(args)
            self.assertEqual(
                self.git("rev-parse", "HEAD"),
                subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=kwargs["cwd"], text=True
                ).strip(),
            )
            self.assertNotIn("GH_TOKEN", kwargs["env"])
            self.assertIn("ForwardAgent=no", kwargs["env"]["NIX_SSHOPTS"])

        self.enterContext(patch.object(proposals, "run", capture))
        with self.assertRaisesRegex(ValueError, "receipt"):
            signing_setup.bootstrap(self.args)
        self.signer.save(
            ["atlas"],
            setupHead=self.head,
            setupTree="a" * 40,
            admin="mira",
            target="mira@atlas",
            recipient="test-age",
        )
        with self.assertRaisesRegex(ValueError, "exact"):
            signing_setup.bootstrap(self.args)
        self.signer.save(["atlas"], setupTree=self.revision.tree)
        with patch("builtins.input", return_value="no"):
            signing_setup.bootstrap(self.args)
        self.assertFalse(calls)
        verify.assert_not_called()
        self.args.target = "mira@atlas.local"
        with patch("builtins.input", return_value="boot atlas"):
            signing_setup.bootstrap(self.args)
        verify.assert_called_once_with(
            "mira@atlas.local", "atlas", "test-age", bootstrap=True
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:4], ("nixos-rebuild", "boot", "--flake", ".#atlas"))
        self.assertIn("--ask-sudo-password", calls[0])
        self.assertEqual(calls[0].count("mira@atlas.local"), 2)
        self.assertEqual(self.signer.history()["atlas"]["target"], "mira@atlas.local")
        self.assertEqual(self.signer.history()["atlas"]["commit"], self.revision.commit)
        with self.assertRaisesRegex(ValueError, "receipt"):
            signing_setup.bootstrap(self.args)

    def test_signer_detects_rewritten_history(self):
        self.approve()
        self.git("checkout", "--orphan", "rewritten")
        self.revision = self.commit("Unrelated history")
        self.git("branch", "-M", "main")
        with self.assertRaisesRegex(ValueError, "no longer an ancestor"):
            self.approve()
        self.assertFalse(self.git("tag", "-l", f"*/{self.revision.commit}/*"))

    def test_fleet_signature_is_bound_to_explicit_inventory(self):
        self.args.host, self.args.all = None, True
        self.approve()
        proof = self.read().proof
        self.github.host = "nova"
        self.assertEqual(self.read().proof, proof)
        self.github.host = "other"
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.read()

    def test_wrong_signer_and_scope(self):
        self.approve()
        r = self.revision
        proof = self.read().proof
        other = self.work / "other"
        self.make_key(other)
        self.github.keys = [" ".join(other.with_suffix(".pub").read_text().split()[:2])]
        with self.assertRaisesRegex(ValueError, "signature verification failed"):
            self.read()
        for repo, branch, rev, host in [
            ("other-org/fleet", "main", r, "atlas"),
            (REPO, "other", r, "atlas"),
            (REPO, "main", Revision(r.commit, r.tree, 2, r.head), "atlas"),
            (REPO, "main", Revision(r.commit, "a" * 40, 11, r.head), "atlas"),
            (REPO, "main", r, "nova"),
        ]:
            with self.assertRaises(ValueError):
                signatures.verify(
                    self.source,
                    [self.public],
                    repo,
                    branch,
                    rev,
                    host,
                    proof.tag,
                    proof.oid,
                )
        with (
            patch.object(
                signatures.time, "time", return_value=proof.issued + signatures.LIFETIME
            ),
            self.assertRaisesRegex(ValueError, "expired"),
        ):
            signatures.verify(
                self.source,
                [self.public],
                REPO,
                "main",
                r,
                "atlas",
                proof.tag,
                proof.oid,
            )

    def test_unsigned_or_relabelled_tag(self):
        name = signatures.tag_name(self.revision.commit, "atlas")
        self.git("tag", name, self.revision.commit)
        with self.assertRaisesRegex(ValueError, "annotated"):
            self.read()
        self.git("tag", "-d", name)
        self.git("tag", "-m", "unsigned", name)
        with self.assertRaisesRegex(ValueError, "SSH-signed"):
            self.read()
        self.git("tag", "-d", name)
        self.approve()
        self.git(
            "update-ref",
            "refs/tags/" + signatures.tag_name(self.revision.commit, "nova"),
            self.git("rev-parse", name),
        )
        self.github.host = "nova"
        with self.assertRaisesRegex(ValueError, "SSH-signed"):
            self.read()

    def test_preview_decline_and_moved_revision_do_not_push(self):
        self.args.preview = True
        with patch(
            "builtins.input", side_effect=AssertionError("preview must not prompt")
        ):
            signing.approve(self.args)
        self.args.preview = False
        with patch("builtins.input", return_value="no"):
            signing.approve(self.args)
        self.assertFalse(self.git("tag", "-l"))
        with (
            patch.object(GitHub, "tip", side_effect=[self.revision.commit, "e" * 40]),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.approve()
        self.assertFalse(self.git("tag", "-l"))
        with (
            patch.object(proposals, "is_agent", return_value=True),
            self.assertRaisesRegex(ValueError, "Operator"),
        ):
            signing.approve(self.args)
        self.args.host = "not-enrolled"
        with self.assertRaisesRegex(ValueError, "not enrolled"):
            signing.approve(self.args)

    def test_reader_probe_is_independent_of_the_operator(self):
        target = self.work / "probe"
        target.mkdir()
        with (
            patch.dict(os.environ, {"GH_TOKEN": "operator", "GITHUB_TOKEN": "other"}),
            patch.object(GitHub, "api", autospec=True) as api,
        ):
            api.side_effect = [
                {"name": "main", "commit": {"sha": self.revision.commit}},
                [],
                {},
                subprocess.CalledProcessError(1, "gh"),
            ]
            signing_setup.probe_reader(self.signer, "test-reader", target)
            self.assertEqual(api.call_count, 3)
            for call in api.call_args_list:
                env = call.args[0].env
                self.assertEqual(env["GH_TOKEN"], "test-reader")
                self.assertNotIn("GITHUB_TOKEN", env)
                self.assertEqual(env["GH_CONFIG_DIR"], str(target))
            with self.assertRaisesRegex(ValueError, "reader could not read"):
                signing_setup.probe_reader(self.signer, "rejected", target)

    def test_verify_machine_rejects_wrong_age_recipient(self):
        with (
            patch.object(proposals, "output", return_value="unrelated") as ssh,
            self.assertRaisesRegex(ValueError, "differs"),
        ):
            signing_setup.verify_machine(
                "mira@atlas", "atlas", "expected", bootstrap=True
            )
        self.assertIn("ForwardAgent=no", ssh.call_args.args)
        self.assertIn("StrictHostKeyChecking=yes", ssh.call_args.args)
        self.assertIn("profiles/system", ssh.call_args.args[-1])
        with self.assertRaisesRegex(ValueError, "SSH host"):
            signing_setup.destination("-host", "mira", "atlas")

    def test_configured_fleet_discovery_and_private_directory(self):
        self.signer.provision()
        self.args.repo = self.args.base = None
        self.assertEqual(signing.context(self.args), (REPO, "main"))
        self.signer.root.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "0700"):
            self.signer.public()

    def test_replay_after_profile_and_status_change(self):
        now = int(time.time())
        with patch.object(activate, "STATE", self.work):
            activate.save(
                "last-signed.json", {"commit": self.revision.commit, "issued": now}
            )
            activate.save("status.json", {"commit": "0" * 40})
            for commit, issued in [
                (self.revision.commit, now + 1),
                ("e" * 40, now),
                ("f" * 40, now - 1),
            ]:
                with self.assertRaisesRegex(ValueError, "consumed"):
                    activate.check_approval(
                        commit, signatures.Proof("test", "oid", issued)
                    )
            activate.check_approval("a" * 40, signatures.Proof("test", "oid", now + 1))
