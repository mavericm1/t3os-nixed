"""Download a T3OS Nixed release and verify each part and the assembled ISO."""

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

ISO = "t3os-nixed-x86_64-linux.iso"
REPO = "mavericm1/t3os-nixed"
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?")


def latest_tag():
    # /releases/latest excludes prereleases, where the project's alpha
    # installers are published. Ignore drafts and releases without media.
    url = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
    with urlopen(url, timeout=60) as response:
        releases = json.load(response)
    candidates = [
        release
        for release in releases
        if not release["draft"]
        and release["published_at"]
        and TAG.fullmatch(release["tag_name"])
        and {"SHA256SUMS", ISO + ".part001"}
        <= {asset["name"] for asset in release["assets"]}
    ]
    if not candidates:
        raise ValueError(
            "No published T3OS Nixed installer found. Choose a file or build locally."
        )
    return max(candidates, key=lambda release: release["published_at"])["tag_name"]


def manifest(text):
    entries = [line.split() for line in text.splitlines()]
    if len(entries) < 2:
        raise ValueError("Missing ISO or parts in SHA256SUMS")
    for index, (digest, name) in enumerate(entries):
        expected = ISO if index == 0 else f"{ISO}.part{index:03d}"
        if name != expected or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid SHA256SUMS, expected a checksum for {expected}")
    return entries[0][0], entries[1:]


def download(base, *, directory=Path(".")):
    destination = directory / ISO
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"{ISO} already exists. Choose an empty directory.")
    with urlopen(f"{base}/SHA256SUMS", timeout=60) as response:
        expected, parts = manifest(response.read(128 * 1024).decode("ascii"))
    # Keep only one copy of the ISO, and expose it only after verification.
    with tempfile.TemporaryDirectory(dir=directory) as work:
        image = Path(work, ISO)
        total = hashlib.sha256()
        with image.open("wb") as out:
            for digest, name in parts:
                print(f"Downloading {name}", flush=True)
                part = hashlib.sha256()
                with urlopen(f"{base}/{name}", timeout=120) as response:
                    while data := response.read(1024 * 1024):
                        part.update(data)
                        total.update(data)
                        out.write(data)
                if part.hexdigest() != digest:
                    raise ValueError(f"SHA-256 mismatch for {name}")
        if total.hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {ISO}")
        # A second download or a user-created file may have won the race.
        os.link(image, destination)
    print(f"Verified {destination.resolve()}\nSHA-256 {expected}")
    return destination


def fetch(tag, repo=REPO, *, directory=Path(".")):
    if not TAG.fullmatch(tag):
        raise ValueError("provide a release tag such as v0.1.0-alpha.3")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo):
        raise ValueError("expected a GitHub OWNER/REPO")
    return download(
        f"https://github.com/{repo}/releases/download/{tag}", directory=directory
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="release tag, e.g. v0.1.0-alpha.3")
    parser.add_argument("--repo", default=REPO, help="GitHub OWNER/REPO")
    args = parser.parse_args()
    try:
        fetch(args.tag, args.repo)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        sys.exit(f"Download failed. {exc}")


if __name__ == "__main__":
    main()
