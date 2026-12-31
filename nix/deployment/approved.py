"""Read exactly one reviewed GitHub revision. No credentials reach Nix."""

import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(value):
    require(re.fullmatch("[0-9a-f]{40}", value), "Invalid Git object ID.")
    return value


def read_token(path):
    # SOPS rotates secrets through a symlink. Check the opened file itself.
    with Path(path).open() as file:
        info = os.fstat(file.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and not info.st_mode & 0o077,
            "The deployment credential must be a private, root-owned file.",
        )
        token = file.read().strip()
    require(
        token and not any(c.isspace() for c in token), "Expected one deployment token."
    )
    return token


@dataclass(frozen=True)
class Revision:
    commit: str
    tree: str
    number: int
    head: str


def approved_review(pr, reviews, approvers):
    # GitHub returns reviews in chronological order. A comment does not
    # supersede an approval, a dismissal or a later request for changes does.
    latest = {}
    trusted = {name.lower() for name in approvers}
    trusted.discard(pr["user"]["login"].lower())
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login", "").lower()
        if (
            login in trusted
            and user.get("type") == "User"
            and review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
        ):
            latest[login] = review
    return any(
        review["state"] == "APPROVED" and review["commit_id"] == pr["head"]["sha"]
        for review in latest.values()
    ) and not any(review["state"] == "CHANGES_REQUESTED" for review in latest.values())


class GitHub:
    def __init__(self, config, working):
        self.repo = config["repository"]
        self.branch = config["baseBranch"]
        self.approvers = config["approvers"]
        require(
            re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", self.repo),
            "Invalid installed fleet repository.",
        )
        require(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9/_.-]*", self.branch)
            and ".." not in self.branch,
            "Invalid installed fleet branch.",
        )
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(working),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "GH_PROMPT_DISABLED": "1",
            "GH_HOST": "github.com",
            "GH_CONFIG_DIR": str(working / "gh"),
            "GH_TOKEN": read_token(config["tokenFile"]),
        }
        if "SSL_CERT_FILE" in os.environ:
            self.env["SSL_CERT_FILE"] = os.environ["SSL_CERT_FILE"]

    def api(self, resource, *, pages=False):
        flags = ["--paginate", "--slurp"] if pages else []
        data = json.loads(
            subprocess.check_output(
                [
                    "gh",
                    "api",
                    "--hostname",
                    "github.com",
                    *flags,
                    f"repos/{self.repo}/{resource}",
                ],
                text=True,
                env=self.env,
                timeout=90,
            )
        )
        return [item for page in data for item in page] if pages else data

    def tip(self):
        branch = self.api("branches/" + quote(self.branch, safe=""))
        require(
            branch["name"] == self.branch and branch["protected"] is True,
            "Automatic deployment requires the configured protected branch.",
        )
        return sha(branch["commit"]["sha"])

    def approved(self, commit):
        associated = self.api(f"commits/{sha(commit)}/pulls?per_page=100")
        numbers = [
            p["number"]
            for p in associated
            if p["merge_commit_sha"] == commit and p["base"]["ref"] == self.branch
        ]
        require(len(numbers) == 1, "The branch tip must be a merged fleet PR.")
        number = int(numbers[0])
        pr = self.api(f"pulls/{number}")
        require(
            pr["merged"] is True
            and pr["merge_commit_sha"] == commit
            and pr["base"]["ref"] == self.branch
            and pr["base"]["repo"]["full_name"].lower() == self.repo.lower()
            and pr["head"]["repo"]["full_name"].lower() == self.repo.lower(),
            "Expected a merged pull request in this fleet.",
        )
        head = sha(pr["head"]["sha"])
        reviews = self.api(f"pulls/{number}/reviews?per_page=100", pages=True)
        require(
            approved_review(pr, reviews, self.approvers),
            "No current independent approval from a trusted reviewer for this exact head.",
        )
        runs = self.api(
            f"actions/workflows/evaluate.yml/runs?event=pull_request&head_sha={head}&per_page=100"
        )
        matching = [
            run
            for run in runs["workflow_runs"]
            if run["event"] == "pull_request"
            and run["head_sha"] == head
            and run["display_title"] == f"Fleet PR {number} at {head}"
            and run["path"] == ".github/workflows/evaluate.yml"
        ]
        require(
            matching
            and max(matching, key=lambda r: r["run_number"])["conclusion"] == "success",
            "The latest fleet checks for this PR revision did not succeed.",
        )
        tree = sha(self.api(f"git/commits/{head}")["tree"]["sha"])
        return Revision(commit, tree, number, head)

    def checkout(self, revision, dest):
        # Use a fresh root-only clone. A moving branch, a manual merge edit or
        # a PR that was behind its base must not change the reviewed tree.
        subprocess.run(["git", "init", "-q", dest], check=True, env=self.env)

        def git(*args):
            return subprocess.check_output(
                ["git", *args], cwd=dest, env=self.env, timeout=300, text=True
            ).strip()

        git(
            "-c",
            "http.followRedirects=false",
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            "--depth=1",
            f"https://github.com/{self.repo}.git",
            f"refs/heads/{self.branch}",
        )
        require(
            git("rev-parse", "FETCH_HEAD") == revision.commit,
            "The branch moved during checkout.",
        )
        require(
            git("rev-parse", "FETCH_HEAD^{tree}") == revision.tree,
            "The merged tree differs from the reviewed head. Update the PR branch before merging.",
        )
        git("checkout", "--quiet", "--detach", revision.commit)
        require(
            (dest / "flake.lock").is_file() and not (dest / "flake.lock").is_symlink(),
            "The reviewed fleet needs a checked-in lockfile.",
        )
