"""Use synthetic GitHub responses and disposable profile links, never the actual host."""

import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nix/deployment"))
import activate
import approved
import deploy
import signatures

COMMIT = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
REPO = "test-owner/fleet"
CONFIG = {
    "repository": REPO,
    "baseBranch": "main",
    "approvers": ["Reviewer"],
    "mode": "automatic",
    "tokenFile": "/run/secrets/test",
    "host": "atlas",
}


class Approval(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(approved, "read_token", return_value="synthetic-reader"):
            self.github = approved.GitHub(CONFIG, self.root)
        self.tip = {"name": "main", "protected": True, "commit": {"sha": COMMIT}}
        self.pr = {
            "user": {"login": "proposer"},
            "number": 7,
            "merged": True,
            "merge_commit_sha": COMMIT,
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}},
        }
        self.review = {
            "user": {"login": "reviewer", "type": "User"},
            "commit_id": HEAD,
            "state": "APPROVED",
        }
        self.reviews = [self.review]
        self.runs = [
            {
                "run_number": 77,
                "status": "completed",
                "event": "pull_request",
                "path": ".github/workflows/evaluate.yml",
                "head_sha": HEAD,
                "display_title": f"Fleet PR 7 at {HEAD}",
                "conclusion": "success",
            }
        ]
        self.responses = {
            "branches/main": self.tip,
            f"commits/{COMMIT}/pulls?per_page=100": [self.pr],
            "pulls/7": self.pr,
            "pulls/7/reviews?per_page=100": self.reviews,
            f"actions/workflows/evaluate.yml/runs?event=pull_request&head_sha={HEAD}&per_page=100": {
                "workflow_runs": self.runs
            },
            f"git/commits/{HEAD}": {"tree": {"sha": TREE}},
        }

    def read(self):
        def endpoint(args, *, env, **kwargs):
            self.assertEqual(args[:4], ["gh", "api", "--hostname", "github.com"])
            self.assertEqual(env["GH_TOKEN"], "synthetic-reader")
            self.assertNotIn(env["GH_TOKEN"], " ".join(args))
            path = args[-1].removeprefix(f"repos/{REPO}/")
            data = self.responses[path]
            if "reviews?" in path:
                self.assertIn("--paginate", args)
                return json.dumps([data[:1], data[1:]])
            return json.dumps(data)

        with patch.object(subprocess, "check_output", side_effect=endpoint):
            return self.github.approved(self.github.tip())

    def test_exact_independent_review(self):
        self.assertEqual(self.read(), approved.Revision(COMMIT, TREE, 7, HEAD))
        self.reviews.append(self.review | {"state": "COMMENTED"})
        self.assertEqual(self.read().commit, COMMIT)
        self.reviews.append(self.review | {"state": "DISMISSED"})
        with self.assertRaisesRegex(ValueError, "independent"):
            self.read()

    def test_rejects_untrusted_events(self):
        for part, changes in [
            (self.tip, {"protected": False}),
            (self.tip, {"name": "other"}),
            (self.pr, {"merged": False}),
            (self.pr, {"merge_commit_sha": HEAD}),
            (self.pr, {"user": {"login": "Reviewer"}}),
            (self.pr["head"], {"repo": {"full_name": "unrelated/fork"}}),
            (self.review, {"commit_id": COMMIT}),
            (self.review, {"user": {"login": "stranger", "type": "User"}}),
            (self.review, {"user": {"login": "Reviewer", "type": "Bot"}}),
            (self.review, {"state": "CHANGES_REQUESTED"}),
            (self.runs[0], {"conclusion": "failure"}),
            (self.runs[0], {"status": "in_progress"}),
            (self.runs[0], {"display_title": f"Fleet PR 8 at {HEAD}"}),
            (self.runs[0], {"head_sha": COMMIT}),
            (self.runs[0], {"event": "push"}),
        ]:
            with (
                self.subTest(changes=changes),
                patch.dict(part, changes),
                self.assertRaises(ValueError),
            ):
                self.read()
        self.runs.append(self.runs[0] | {"run_attempt": 2, "conclusion": "failure"})
        with self.assertRaisesRegex(ValueError, "checks"):
            self.read()
        self.runs.append(self.runs[0] | {"run_number": 78, "conclusion": None})
        with self.assertRaisesRegex(ValueError, "checks"):
            self.read()
        self.responses[f"commits/{COMMIT}/pulls?per_page=100"] = []
        with self.assertRaisesRegex(ValueError, "merged"):
            self.read()

    def test_token_must_be_private(self):
        path = self.root / "credential"
        path.write_text("not-a-real-credential")
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "root-owned"):
            approved.read_token(path)
        path.chmod(0o600)
        if os.geteuid() != 0:
            with self.assertRaisesRegex(ValueError, "root-owned"):
                approved.read_token(path)

    def test_git_source_must_equal_reviewed_tree_and_tip(self):
        src = self.root / "origin"
        src.mkdir()

        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@example.invalid",
                    *args,
                ],
                env=self.github.env,
                text=True,
                cwd=src,
            ).strip()

        git("init", "-q", "-b", "main")
        (src / "flake.lock").write_text("{}")
        git("add", "flake.lock")
        git("commit", "-qm", "test")
        sha, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
        self.github.env.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"url.{src.as_uri()}.insteadOf",
            GIT_CONFIG_VALUE_0=f"https://github.com/{REPO}.git",
            GIT_ALLOW_PROTOCOL="file",
        )
        revision = approved.Revision(sha, tree, 7, HEAD)
        self.github.checkout(revision, self.root / "good")
        self.assertEqual((self.root / "good/flake.lock").read_text(), "{}")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.github.checkout(
                approved.Revision(sha, TREE, 7, HEAD), self.root / "wrong-tree"
            )
        with self.assertRaisesRegex(ValueError, "moved"):
            self.github.checkout(
                approved.Revision(COMMIT, tree, 7, HEAD), self.root / "wrong-tip"
            )


class Rollout(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for key in ("CURRENT", "BOOTED", "PROFILE", "STORE", "BOOT_ID", "STATE"):
            self.enterContext(patch.object(activate, key, root / key))
        activate.STORE.mkdir()
        activate.STATE.mkdir()
        activate.BOOT_ID.write_text("boot0")
        self.old = self.generation("old")
        self.new = self.generation("new")
        self.link(activate.PROFILE, self.old)
        self.link(activate.CURRENT, self.old)
        self.link(activate.BOOTED, self.old)
        self.actions = []
        self.health = self.enterContext(patch.object(activate, "healthy"))
        self.enterContext(patch.object(activate, "pin"))
        self.enterContext(
            patch.object(
                activate, "select", side_effect=lambda x: self.link(activate.PROFILE, x)
            )
        )

        def switch(path, action):
            self.actions.append((path, action))
            if action in ("switch", "test"):
                self.link(activate.CURRENT, path)

        self.enterContext(patch.object(activate, "activate", side_effect=switch))

    def link(self, path, dest):
        path.unlink(missing_ok=True)
        path.symlink_to(dest)

    def generation(self, name, **settings):
        path = activate.STORE / name
        (path / "bin").mkdir(parents=True)
        (path / "bin/switch-to-configuration").touch()
        (path / "etc/t3os").mkdir(parents=True)
        (path / "etc/t3os/deployment.json").write_text(
            json.dumps(CONFIG | {"bootProfile": "one", "healthUnits": []} | settings)
        )
        for link in ("kernel", "firmware", "kernel-modules", "initrd"):
            self.link(path / link, activate.STORE / link)
        return path

    def test_manual_and_wrong_machine_fail_closed(self):
        for path in [
            self.generation("manual", mode="manual"),
            self.generation("other", host="other"),
        ]:
            self.link(activate.PROFILE, path)
            self.link(activate.CURRENT, path)
            with self.assertRaises(ValueError):
                activate.rollout(COMMIT, path, self.new)
        self.assertEqual(self.actions, [])

    def test_live_activation_and_rollback(self):
        self.health.side_effect = [None, RuntimeError("unhealthy"), None]
        with self.assertRaisesRegex(RuntimeError, "unhealthy"):
            activate.rollout(COMMIT, self.old, self.new)
        self.assertEqual(self.actions, [(self.new, "test"), (self.old, "switch")])
        self.assertEqual(activate.read("status.json")["result"], "rolled-back")
        self.assertFalse(activate.read("pending.json"))
        self.assertEqual(activate.PROFILE.resolve(), self.old)
        self.assertEqual(activate.CURRENT.resolve(), self.old)

    def test_no_manual_stage_overwrite(self):
        self.link(activate.PROFILE, self.new)
        with self.assertRaisesRegex(ValueError, "manual"):
            activate.rollout(COMMIT, self.old, self.new)
        self.assertFalse(self.actions)

    def test_detect_reboot_only_changes(self):
        for artifact in (
            "kernel",
            "initrd",
            "kernel-modules",
            "firmware",
            "etc/fstab",
            "etc/crypttab",
            "kernel-params",
        ):
            with self.subTest(artifact=artifact):
                candidate = self.generation(artifact.replace("/", "-") + "-changed")
                file = candidate / artifact
                file.unlink(missing_ok=True)
                file.write_text("changed")
                self.assertTrue(activate.requires_boot(self.old, candidate))
        self.assertTrue(
            activate.requires_boot(
                self.old, self.generation("different-gpu", bootProfile="two")
            )
        )
        self.assertFalse(activate.requires_boot(self.old, self.new))

    def test_stage_and_recover_bad_boot(self):
        stage = self.generation("stage", mode="next-boot")
        activate.rollout(COMMIT, self.old, stage)
        activate.verify()
        self.assertEqual(self.actions, [(stage, "boot")])
        self.assertEqual(activate.PROFILE.resolve(), stage)
        self.assertEqual(activate.CURRENT.resolve(), self.old)
        self.link(activate.CURRENT, stage)
        activate.BOOT_ID.write_text("boot1")
        self.health.side_effect = RuntimeError("health failed")
        with self.assertRaisesRegex(RuntimeError, "health failed"):
            activate.verify()
        self.assertEqual(self.actions, [(stage, "boot"), (self.old, "boot")])
        self.assertEqual(activate.PROFILE.resolve(), self.old)
        self.assertEqual(
            activate.read("status.json")["result"], "rollback-needs-reboot"
        )

    def test_interrupted_switch_recovers_on_next_run(self):
        self.health.side_effect = [None, KeyboardInterrupt(), None]
        with self.assertRaises(KeyboardInterrupt):
            activate.rollout(COMMIT, self.old, self.new)
        self.assertTrue(activate.read("pending.json"))
        activate.verify()
        self.assertEqual(activate.CURRENT.resolve(), self.old)
        self.assertEqual(activate.read("status.json")["result"], "rolled-back")

    def test_no_switch_if_branch_moves_or_commit_was_rejected(self):
        source = Mock()
        source.tip.side_effect = [COMMIT, HEAD, COMMIT]
        with (
            patch.object(deploy, "GitHub", return_value=source),
            patch.object(deploy, "build", return_value=self.new) as build,
        ):
            with self.assertRaisesRegex(ValueError, "revision arrived"):
                deploy.pull()
            activate.finish({"commit": COMMIT}, "rolled-back")
            deploy.pull()
            self.assertEqual(build.call_count, 1)
        self.assertFalse(self.actions)

    def test_signed_trial_consumption_survives_rollback(self):
        config = self.old / "etc/t3os/deployment.json"
        config.write_text(json.dumps(activate.policy(self.old) | {"approval": "ssh"}))
        proof = signatures.Proof("test", "d" * 40, int(time.time()))
        with self.assertRaisesRegex(ValueError, "Missing operator"):
            activate.rollout(COMMIT, self.old, self.new)
        self.health.side_effect = [None, RuntimeError("unhealthy"), None]
        with self.assertRaisesRegex(RuntimeError, "unhealthy"):
            activate.rollout(COMMIT, self.old, self.new, proof=proof)
        self.assertEqual(activate.read("last-signed.json")["oid"], proof.oid)
        self.assertEqual(activate.read("status.json")["result"], "rolled-back")
        with self.assertRaisesRegex(ValueError, "consumed"):
            activate.check_approval(COMMIT, proof)

    def test_missing_or_withdrawn_tag_never_activates(self):
        config = self.old / "etc/t3os/deployment.json"
        config.write_text(json.dumps(activate.policy(self.old) | {"approval": "ssh"}))
        proof = signatures.Proof("test", "d" * 40, int(time.time()))
        source = Mock()
        source.tip.return_value = COMMIT
        source.approved.side_effect = [
            None,
            approved.Revision(COMMIT, TREE, 7, HEAD, proof),
            None,
        ]
        with (
            patch.object(deploy, "GitHub", return_value=source),
            patch.object(deploy, "build", return_value=self.new) as build,
        ):
            deploy.pull()
            build.assert_not_called()
            source.checkout.assert_not_called()
            with self.assertRaisesRegex(ValueError, "approval changed"):
                deploy.pull()
            build.assert_called_once()
        self.assertFalse(self.actions or activate.read("last-signed.json"))

    def test_approval_revoked_during_build_prevents_switch(self):
        source = Mock()
        source.tip.return_value = COMMIT
        source.approved.side_effect = [
            approved.Revision(COMMIT, TREE, 7, HEAD),
            ValueError("withdrawn"),
        ]
        with (
            patch.object(deploy, "GitHub", return_value=source),
            patch.object(deploy, "build", return_value=self.new),
            self.assertRaisesRegex(ValueError, "withdrawn"),
        ):
            deploy.pull()
        self.assertFalse(self.actions)
