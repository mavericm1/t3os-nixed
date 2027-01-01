"""VM-only fleet. Real Git, SSH verification and activation, no external network."""

import subprocess
import sys
import time
from pathlib import Path

DEPLOYMENT = Path(sys.argv.pop(1))
sys.path.insert(0, str(DEPLOYMENT))
import activate
import deploy
import signatures
from approved import GitHub, Revision

REMOTE = Path("/run/test-fleet")
KEY = Path("/run/test-operator")
REPO = "test-owner/fleet"


def git(*args):
    return signatures.local_git(REMOTE, *args).decode().strip()


def prepare():
    REMOTE.mkdir(mode=0o700)
    git("init", "-qb", "main")
    git("config", "user.name", "VM Test")
    git("config", "user.email", "test@example.invalid")
    (REMOTE / "flake.lock").write_text("{}")
    (REMOTE / "hosts/machine").mkdir(parents=True)
    (REMOTE / "hosts/machine/default.nix").write_text("{}")
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", KEY], check=True
    )
    reader = Path("/run/secrets/t3os-deploy")
    reader.parent.mkdir(exist_ok=True)
    reader.touch(mode=0o400)
    reader.write_text("disposable")


def revision():
    return Revision(
        git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}"), 1, "b" * 40
    )


def sign():
    config = activate.policy(activate.generation(activate.CURRENT))
    rev = revision()
    name = signatures.tag_name(rev.commit, config["host"])
    data = signatures.message(REPO, "main", rev, [config["host"]], int(time.time()))
    signatures.sign(REMOTE, KEY, name, rev, data)


class LocalFleet(GitHub):
    url = REMOTE.as_uri()

    def __init__(self, config, root):
        # Generate a disposable key at runtime. Never put a test private key
        # in the Nix store. The host's production policy selects the SSH mode.
        public = " ".join(KEY.with_suffix(".pub").read_text().split()[:2])
        super().__init__(config | {"signingKeys": [public]}, root)

    def api(self, resource, *, pages=False):
        rev = revision()
        if resource == "branches/main":
            return {"name": "main", "protected": False, "commit": {"sha": rev.commit}}
        repo = {"full_name": REPO}
        pr = {
            "number": 1,
            "merged": True,
            "merge_commit_sha": rev.commit,
            "head": {"sha": rev.head, "repo": repo},
            "base": {"ref": "main", "repo": repo},
        }
        if resource == f"commits/{rev.commit}/pulls?per_page=100":
            return [pr]
        if resource == "pulls/1":
            return pr
        if resource == f"git/commits/{rev.head}":
            return {"tree": {"sha": rev.tree}}
        if resource.startswith("actions/workflows/evaluate.yml/runs?"):
            return {
                "workflow_runs": [
                    {
                        "run_number": 1,
                        "status": "completed",
                        "event": "pull_request",
                        "head_sha": rev.head,
                        "display_title": f"Fleet PR 1 at {rev.head}",
                        "path": ".github/workflows/evaluate.yml",
                        "conclusion": "success",
                    }
                ]
            }
        raise ValueError(resource)


def prebuilt(checkout, host, out):
    # These specialisations are built up front to keep the VM offline.
    return activate.generation((checkout / "target").read_text())


def trigger(paused):
    """Confirm once on the workstation. No host gets a password."""
    import pexpect

    with pexpect.spawn(
        sys.executable,
        ["-Esu", __file__, str(DEPLOYMENT), "operator"],
        encoding="utf-8",
        timeout=30,
    ) as cli:
        cli.expect_exact("Check now over SSH?")
        cli.sendline("y")
        expected = "timer inactive" if paused else "check queued"
        if cli.expect_exact([expected, "password for mira"]):
            raise RuntimeError("The deployment check requested a sudo password")
        cli.expect(pexpect.EOF)
    if cli.exitstatus != 0:
        raise RuntimeError("Immediate deployment check failed")


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "prepare":
        prepare()
    elif action == "commit":
        (REMOTE / "target").write_text(sys.argv[2])
        git("add", ".")
        git("commit", "-qm", "Test deployment")
    elif action == "sign":
        sign()
    elif action == "trigger":
        trigger(sys.argv[2] == "paused")
    elif action == "operator":
        sys.path.insert(0, str(DEPLOYMENT.parent / "operator"))
        import fleet

        GitHub.url = REMOTE.as_uri()
        sys.argv = [
            "t3os-fleet",
            "check-now",
            "machine",
            "--repo",
            REPO,
            "--target",
            "mira@127.0.0.1",
        ]
        fleet.main()
    elif action == "pull":
        deploy.GitHub = LocalFleet
        deploy.build = prebuilt
        deploy.main("pull")
    else:
        raise ValueError(action)
