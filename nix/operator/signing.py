"""Operator-only authorization of exact merged fleet revisions."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import proposals
from github_repo import parse_repository

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deployment"))
import signatures
from approved import GitHub, require, sha


def config_root():
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).resolve()
        / "t3os/signing"
    )


def context(args):
    proposals.require_operator()
    os.umask(0o077)
    repo, branch = args.repo, args.base
    if not repo:
        if Path("hosts").is_dir() and Path("flake.nix").is_file():
            repo = parse_repository(
                proposals.output("git", "remote", "get-url", "origin")
            )
        else:
            saved = list(config_root().glob("*/*/fleet.json"))
            if len(saved) == 1:
                info = json.loads(saved[0].read_text())
                repo, branch = info["repository"], branch or info["baseBranch"]
            else:
                raise ValueError(
                    "Run in your private fleet checkout or supply --repo OWNER/REPO."
                )
    repo = parse_repository(repo)
    settings = config_root() / repo.lower() / "fleet.json"
    if not branch and settings.is_file():
        branch = json.loads(settings.read_text())["baseBranch"]
    branch = branch or "main"
    proposals.repository(repo, branch)
    if args.host:
        require(
            bool(signatures.HOST.fullmatch(args.host)), "Specify an enrolled hostname."
        )
    elif not getattr(args, "all", False):
        raise ValueError("Choose a hostname or --all.")
    return repo, branch


class LocalSigner:
    """Local, per-fleet state, deliberately independent of the checkout."""

    def __init__(self, repo, branch):
        self.repo, self.branch = repo, branch
        self.root = config_root() / repo.lower()
        self.key = self.root / "id_ed25519"
        self.info = self.root / "fleet.json"
        self.records = self.root / ("history-" + quote(branch, safe="") + ".json")
        require(
            self.root.resolve() == self.root, "Expected a regular operator directory."
        )
        if Path("flake.nix").exists():
            require(
                not self.root.is_relative_to(Path.cwd()),
                "Keep the signing key outside the checkout.",
            )

    def check_directory(self):
        metadata = self.root.stat()
        require(
            metadata.st_uid == os.geteuid() and not metadata.st_mode & 0o077,
            f"Use a private operator directory (mode 0700) at {self.root}.",
        )

    def provision(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.check_directory()
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            with ignore.open("x") as out:
                out.write("*\n")
        if not self.key.exists():
            require(
                not self.key.is_symlink() and not self.key.with_suffix(".pub").exists(),
                "Restore your existing signing key before continuing.",
            )
            print(
                f"Creating {self.key}. Use a passphrase and keep an offline backup.",
                flush=True,
            )
            proposals.run(
                "ssh-keygen",
                "-q",
                "-t",
                "ed25519",
                "-C",
                f"t3os-deploy {self.repo}",
                "-f",
                self.key,
            )
        public = self.public()
        self.write(self.info, {"repository": self.repo, "baseBranch": self.branch})
        return public

    def public(self):
        require(
            self.key.is_file(),
            f"No deployment key at {self.key}. Run setup-signing on the trusted workstation.",
        )
        self.check_directory()
        info = self.key.lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077,
            "Expected a private, operator-owned SSH key.",
        )
        public = self.key.with_suffix(".pub")
        require(not public.is_symlink(), "Expected a regular deployment public key.")
        key = " ".join(public.read_text().split()[:2])
        require(
            bool(signatures.KEY.fullmatch(key)),
            "Expected an Ed25519 deployment public key.",
        )
        return key

    def history(self):
        return json.loads(self.records.read_text()) if self.records.exists() else {}

    @staticmethod
    def write(path, value):
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, delete=False
        ) as out:
            json.dump(value, out, indent=2, sort_keys=True)
        Path(out.name).replace(path)

    def save(self, hosts, **record):
        records = self.history()
        for host in hosts:
            records[host] = records.get(host, {}) | record
        self.write(self.records, records)

    def source(self, directory):
        return GitHub(
            {"repository": self.repo, "baseBranch": self.branch, "approval": "ssh"},
            directory,
            operator=True,
        )


def review_diff(directory, revision, hosts, history, *, full=False):
    # Show all changes since this workstation's last approval, including
    # intervening commits on an unprotected main branch.
    def git(*args):
        return signatures.local_git(directory, *args).decode(errors="replace").strip()

    bases = {}
    for host in hosts:
        previous = history.get(host, {}).get("commit")
        if previous:
            previous = sha(previous)
            try:
                git("merge-base", "--is-ancestor", previous, revision.commit)
            except subprocess.CalledProcessError:
                raise ValueError(
                    "The last approved commit is no longer an ancestor. Inspect the fleet history."
                ) from None
        bases.setdefault(previous, []).append(host)
    for previous, names in bases.items():
        if previous == revision.commit:
            print(f"Already authorized from this workstation: {', '.join(names)}")
            continue
        if previous:
            print(f"Changes since {previous} for {', '.join(names)}")
        else:
            print(f"First approval for {', '.join(names)}. Review the entire fleet.")
            previous = (
                signatures.local_git(
                    directory, "hash-object", "-w", "-t", "tree", "--stdin", input=b""
                )
                .decode()
                .strip()
            )
        args = ["diff", "--no-textconv", "--no-ext-diff", "--no-renames", "--no-color"]

        # Never relay control sequences from remote filenames or file contents.
        def display(value):
            print(
                "".join(
                    c if c.isprintable() or c in "\n\t" else ascii(c)[1:-1]
                    for c in value
                )
            )

        display(git(*args, "--stat", previous, revision.commit))
        if full or input("Display the full patch here? [y/N] ").strip().lower() in (
            "y",
            "yes",
        ):
            display(git(*args, previous, revision.commit))


def selected_hosts(directory, commit, args):
    tracked = signatures.local_git(
        directory, "ls-tree", "-d", "--name-only", "-z", f"{commit}:hosts"
    )
    inventory = sorted(h for h in tracked.decode().split("\0") if h)
    require(
        inventory and all(signatures.HOST.fullmatch(h) for h in inventory),
        "Invalid or empty fleet inventory.",
    )
    if args.all:
        return inventory
    require(
        args.host in inventory, "The selected host is not enrolled in this revision."
    )
    return [args.host]


def approve(args):
    """Return the verified approval's scope for the optional SSH check."""
    repo, branch = context(args)
    signer = LocalSigner(repo, branch)
    public = signer.public()
    with tempfile.TemporaryDirectory(prefix="t3os-approve-") as tmp:
        root = Path(tmp)
        source = signer.source(root)
        commit = source.tip()
        revision = source.reviewed(commit)
        directory = root / "review"
        source.checkout(revision, directory, history=True)
        hosts = selected_hosts(directory, commit, args)
        name = signatures.tag_name(commit, args.host)
        ref = f"refs/tags/{name}"
        print(
            f"{repo} / {branch} at {commit}\nMerged PR https://github.com/{repo}/pull/{revision.number} (fleet checks passed)"
        )
        print("Authorize system changes on: " + ", ".join(hosts))
        existing = source.remote("ls-remote", "--refs", source.url, ref)
        if existing:
            source.keys, source.host = [public], hosts[0]
            proof = signatures.read(source, revision, (name, existing.split()[0]))
            print(f"Approval already published: {proof.tag}")
            return None if args.preview else (signer, hosts)
        history = signer.history()
        review_diff(directory, revision, hosts, history, full=args.preview)
        if args.preview:
            print("Preview only. No approval signed or published.")
            return
        confirm = f"approve {commit[:8]}"
        if (
            input(
                f"Eligible hosts may activate live. Type '{confirm}' to sign and publish: "
            ).strip()
            != confirm
        ):
            print("Cancelled. No approval was published.")
            return
        issued = int(time.time())
        payload = signatures.message(repo, branch, revision, hosts, issued)
        oid = signatures.sign(directory, signer.key, name, revision, payload)
        signatures.verify(
            directory, [public], repo, branch, revision, hosts[0], name, oid
        )
        require(
            source.tip() == commit and source.reviewed(commit) == revision,
            "The branch or checks changed. Review the new revision before approving.",
        )
        source.remote(
            "push", "--no-follow-tags", source.url, f"{ref}:{ref}", cwd=directory
        )
        signer.save(hosts, commit=commit, tag=name, issued=issued)
        print(f"Published {name}. No reboot requested.")
        return signer, hosts
