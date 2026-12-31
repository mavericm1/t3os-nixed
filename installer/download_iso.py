"""Download a T3OS Nixed release and verify each part and the assembled ISO."""

import argparse
import hashlib
import http.client
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

ISO = "t3os-nixed-x86_64-linux.iso"


def manifest(text):
    entries = [line.split() for line in text.splitlines()]
    if len(entries) < 2:
        raise ValueError("Missing ISO or parts in SHA256SUMS")
    for index, (digest, name) in enumerate(entries):
        expected = ISO if index == 0 else f"{ISO}.part{index:03d}"
        if name != expected or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid SHA256SUMS, expected a checksum for {expected}")
    return entries[0][0], entries[1:]


def download(base):
    destination = Path(ISO)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"{ISO} already exists. Choose an empty directory.")
    with urlopen(f"{base}/SHA256SUMS", timeout=60) as response:
        expected, parts = manifest(response.read(128 * 1024).decode("ascii"))
    # Keep only one copy of the ISO, and expose it only after verification.
    with tempfile.TemporaryDirectory(dir=".") as work:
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


def fetch(tag, repo="mavericm1/t3os-nixed"):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", tag):
        raise ValueError("provide a release tag such as v0.1.0-alpha.1")
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo):
        raise ValueError("expected a GitHub OWNER/REPO")
    download(f"https://github.com/{repo}/releases/download/{tag}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="release tag, e.g. v0.1.0-alpha.1")
    parser.add_argument(
        "--repo", default="mavericm1/t3os-nixed", help="GitHub OWNER/REPO"
    )
    args = parser.parse_args()
    try:
        fetch(args.tag, args.repo)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        sys.exit(f"Download failed. {exc}")


if __name__ == "__main__":
    main()
