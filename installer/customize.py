"""Build a private, bootable USB image. Only the generic base is built by Nix."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import github_access
import install_profile as profile
from ui import UI, Cancelled

SOURCE = Path(__file__).resolve().parents[1]
ISO = "t3os-nixed-x86_64-linux.iso"
PERSONAL = "t3os-nixed-private.iso"


def build(link):
    subprocess.run(
        [
            "nix",
            "build",
            "--no-update-lock-file",
            f"{SOURCE}#packages.x86_64-linux.iso",
            "--out-link",
            link,
        ],
        check=True,
    )
    return (link / "iso" / ISO).resolve(strict=True)


def extract_profile(iso, destination):
    if not iso.is_file():
        raise ValueError("Choose a regular ISO file.")
    subprocess.run(
        [
            "xorriso",
            "-abort_on",
            "FAILURE",
            "-osirrox",
            "on",
            "-indev",
            iso,
            "-extract_single",
            "/" + profile.PROFILE,
            destination,
            "-end",
        ],
        check=True,
    )
    return profile.read_payload(destination)


def reuse_profile(raw, destination):
    # An encrypted profile stays opaque. The live installer authenticates
    # and validates it after the user supplies the original passphrase.
    if raw.startswith(profile.AGE_HEADER):
        destination.write_bytes(raw)
        return
    data = profile.validate(json.loads(raw), encrypted=False)
    if data == profile.DEFAULT:
        raise ValueError("Choose a private ISO with install settings to keep.")
    profile.save(data, destination)


def personalize(data, output, iso=None, *, profile_from=None):
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Choose a new file. {output} already exists.")
    if output.suffix.lower() != ".iso":
        raise ValueError("Choose an output file ending in .iso.")
    profile.validate(data, encrypted="github" in data)
    if profile_from and data != profile.DEFAULT:
        raise ValueError("Refresh keeps the original profile. Omit new settings.")
    if not profile_from and data == profile.DEFAULT:
        raise ValueError("Choose at least one install default.")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp).resolve()
        base = iso.resolve(strict=True) if iso else build(work / "base")
        payload = work / "profile"
        result = work / "output.iso"
        raw = extract_profile(base, work / "original")
        try:
            original = json.loads(raw)
        except ValueError:
            original = None
        if original != profile.DEFAULT:
            raise ValueError("Start with a generic T3OS Nixed image.")
        if profile_from:
            reuse_profile(
                extract_profile(profile_from.resolve(strict=True), work / "previous"),
                payload,
            )
        else:
            profile.save(data, payload)
        subprocess.run(
            [
                "xorriso",
                "-abort_on",
                "FAILURE",
                "-indev",
                base,
                "-outdev",
                result,
                "-overwrite",
                "on",
                "-map",
                payload,
                "/" + profile.PROFILE,
                "-boot_image",
                "any",
                "replay",
                "-commit",
                "-end",
            ],
            check=True,
        )
        result.chmod(0o600)
        with result.open("rb") as image:
            digest = hashlib.file_digest(image, "sha256").hexdigest()
        # A concurrent build must never replace this user's existing output.
        os.link(result, output)
    print(f"Private ISO ready at {output.resolve()}\nSHA-256 {digest}")
    return digest


def main():
    parser = argparse.ArgumentParser(prog="t3os-custom-iso", description=__doc__)
    parser.add_argument(
        "--iso",
        type=Path,
        help="generic ISO to personalize, otherwise build from the locked flake",
    )
    parser.add_argument("--output", type=Path, default=Path(PERSONAL))
    parser.add_argument(
        "--profile-from",
        type=Path,
        help="reuse the profile from an existing private ISO, keeping any credentials encrypted",
    )
    parser.add_argument("--username")
    parser.add_argument("--hostname")
    parser.add_argument("--repo", help="fleet GitHub repository URL or OWNER/REPO")
    parser.add_argument(
        "--ssh-key",
        action="append",
        help="Ed25519 public key file or quoted public key, repeat for more keys",
    )
    for name in ("encrypt", "tailscale"):
        parser.add_argument(
            "--" + name,
            action=argparse.BooleanOptionalAction,
            help="suggest this choice at installation",
        )
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument(
        "--github",
        action="store_true",
        help="prompt privately for one token shared by enrollment and agents",
    )
    auth.add_argument(
        "--separate-github",
        action="store_true",
        help="prompt for separate enrollment and agent tokens",
    )
    args = parser.parse_args()
    data = dict(profile.DEFAULT)
    for k in ("username", "hostname", "tailscale", "encrypt"):
        if getattr(args, k) is not None:
            data[k] = getattr(args, k)
    if args.repo is not None:
        data["repository"] = profile.parse_repository(args.repo)
    if args.ssh_key:
        data["sshKeys"] = [profile.public_key_input(key)[0] for key in args.ssh_key]
    profile.validate(data, encrypted=False)
    if args.github or args.separate_github:
        if args.profile_from:
            parser.error("--profile-from keeps the original GitHub settings")
        if not args.repo:
            parser.error("set --repo to the fleet URL before adding GitHub credentials")
        data["github"] = github_access.prompt_tokens(
            UI("GitHub", console=True), separate=args.separate_github
        )
    personalize(data, args.output, args.iso, profile_from=args.profile_from)


if __name__ == "__main__":
    try:
        main()
    except (Cancelled, EOFError, KeyboardInterrupt):
        sys.exit("Canceled.")
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Could not prepare an ISO. {exc}")
