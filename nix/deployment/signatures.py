"""SSH-signed Git tags shared by the operator and the installed host."""

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HOST = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
KEY = re.compile(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}")
LIFETIME = 7 * 86400
SKEW = 300
PREFIX = "t3os/approvals"


@dataclass(frozen=True)
class Proof:
    tag: str
    oid: str
    issued: int

    def fresh(self):
        now = int(time.time())
        if self.issued > now + SKEW or self.issued + LIFETIME <= now:
            raise ValueError(
                "SSH approval expired or not yet valid. Check the clocks and approve a new merge."
            )


def tag_name(commit, host=None):
    scope = "fleet" if host is None else "host-" + host
    return f"{PREFIX}/{commit}/{scope}"


def message(repo, branch, revision, hosts, issued):
    """Every security-relevant field is inside the signed annotated tag."""
    data = {
        "purpose": "t3os-deployment-v1",
        "repository": repo.lower(),
        "branch": branch,
        "commit": revision.commit,
        "tree": revision.tree,
        "pr": revision.number,
        "head": revision.head,
        "hosts": hosts,
        "issued": issued,
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n"


def local_git(directory, *args, **kwargs):
    # No global signing configuration, Git filters, inherited credentials or
    # forwarded SSH agent. The private key is opened only by the local signer.
    return subprocess.check_output(
        ["git", *args],
        cwd=directory,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(directory),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        },
        **kwargs,
    )


def sign(directory, key, name, revision, payload):
    local_git(
        directory,
        "-c",
        "user.name=T3OS operator",
        "-c",
        "user.email=deployment@t3os.invalid",
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={key}",
        "tag",
        "--sign",
        "--cleanup=verbatim",
        "-F",
        "-",
        name,
        revision.commit,
        input=payload.encode(),
    )
    return local_git(directory, "rev-parse", "refs/tags/" + name).decode().strip()


def verify(directory, keys, repo, branch, revision, host, name, oid):
    if not keys or not all(isinstance(k, str) and KEY.fullmatch(k) for k in keys):
        raise ValueError("The installed SSH approval policy has no valid signers.")
    if not re.fullmatch("[0-9a-f]{40}", oid):
        raise ValueError("Expected an annotated tag object ID.")
    if (
        local_git(directory, "cat-file", "-t", oid) != b"tag\n"
        or int(local_git(directory, "cat-file", "-s", oid)) > 128 * 1024
    ):
        raise ValueError("Expected a small SSH-signed annotated tag.")
    raw = local_git(directory, "cat-file", "tag", oid)
    header, _, body = raw.partition(b"\n\n")
    prefix = f"object {revision.commit}\ntype commit\ntag {name}\ntagger ".encode()
    marker = b"-----BEGIN SSH SIGNATURE-----\n"
    payload, separator, signature = body.partition(marker)
    if (
        not header.startswith(prefix)
        or b"\n" in header[len(prefix) :]
        or not separator
        or not re.fullmatch(
            rb"[a-zA-Z0-9+/=\n]+-----END SSH SIGNATURE-----\n", signature
        )
    ):
        raise ValueError(
            "Approval must be an SSH-signed deployment tag for this commit and scope."
        )
    # Git delegates verification to OpenSSH. Restrict trust to the installed
    # keys, even when the proposed commit itself changes the trust policy.
    with tempfile.TemporaryDirectory() as tmp:
        signers = Path(tmp) / "allowed_signers"
        signers.write_text("".join(f'deploy namespaces="git" {key}\n' for key in keys))
        try:
            local_git(
                directory,
                "-c",
                "gpg.format=ssh",
                "-c",
                "gpg.minTrustLevel=fully",
                "-c",
                f"gpg.ssh.allowedSignersFile={signers}",
                "verify-tag",
                oid,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except subprocess.CalledProcessError:
            raise ValueError(
                "SSH signature verification failed for the installed signing keys."
            ) from None
    data = json.loads(payload)
    if not isinstance(data, dict) or data.get("purpose") != "t3os-deployment-v1":
        raise ValueError("Invalid SSH approval.")
    issued, hosts = data.get("issued"), data.get("hosts")
    if (
        type(issued) is not int
        or not isinstance(hosts, list)
        or not all(isinstance(h, str) and HOST.fullmatch(h) for h in hosts)
        or hosts != sorted(set(hosts))
        or host not in hosts
        or not (
            name == tag_name(revision.commit)
            or (name == tag_name(revision.commit, host) and hosts == [host])
        )
        or payload != message(repo, branch, revision, hosts, issued).encode()
    ):
        raise ValueError(
            "SSH approval does not match this fleet, PR, host or revision."
        )
    proof = Proof(name, oid, issued)
    proof.fresh()
    return proof


def find(source, commit, host):
    """Check exact refs only. Missing approval is normal while awaiting review."""
    choices = [tag_name(commit, host), tag_name(commit)]
    refs = ["refs/tags/" + name for name in choices]
    result = source.remote("ls-remote", "--refs", source.url, *refs)
    matches = {
        ref: oid for oid, ref in (line.split("\t") for line in result.splitlines())
    }
    for name, ref in zip(choices, refs):
        if ref in matches:
            return name, matches[ref]
    return None


def read(source, revision, selected):
    name, oid = selected
    with tempfile.TemporaryDirectory(dir=source.working) as tmp:
        local_git(tmp, "init", "-q", "--bare")
        source.remote(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            "--depth=1",
            source.url,
            "refs/tags/" + name,
            cwd=tmp,
        )
        if local_git(tmp, "rev-parse", "FETCH_HEAD").decode().strip() != oid:
            raise ValueError("The approval tag changed during fetch.")
        return verify(
            tmp,
            source.keys,
            source.repo,
            source.branch,
            revision,
            source.host,
            name,
            oid,
        )
