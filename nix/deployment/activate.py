"""NixOS generation transactions. Never reboot, overwrite a manual stage or publish."""

import json
import os
import subprocess
import time
from pathlib import Path

from approved import require

CURRENT = Path("/run/current-system")
BOOTED = Path("/run/booted-system")
PROFILE = Path("/nix/var/nix/profiles/system")
STORE = Path("/nix/store")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
STATE = Path("/var/lib/t3os-deploy")


def generation(path):
    system = Path(path).resolve(strict=True)
    require(
        system.parent == STORE and (system / "bin/switch-to-configuration").is_file(),
        "Expected a NixOS generation in the Nix store.",
    )
    return system


def policy(system):
    return json.loads((system / "etc/t3os/deployment.json").read_text())


def requires_boot(booted, target):
    # Kernel, initrd, module tree and firmware are store links. Per-generation
    # files need content comparisons instead of comparing their parent paths.
    def contents(file):
        return file.read_bytes() if file.exists() else None

    for item in ("kernel", "initrd", "kernel-modules", "firmware"):
        if (booted / item).resolve() != (target / item).resolve():
            return True
    for item in ("kernel-params", "etc/fstab", "etc/crypttab"):
        if contents(booted / item) != contents(target / item):
            return True
    return policy(booted)["bootProfile"] != policy(target)["bootProfile"]


def healthy(system, *, timeout=60):
    units = policy(system)["healthUnits"]
    until = time.monotonic() + timeout
    while True:
        missing = [
            unit
            for unit in units
            if subprocess.run(
                ["systemctl", "is-active", "--quiet", "--", unit],
                check=False,
                timeout=15,
            ).returncode
        ]
        if generation(CURRENT) == system and not missing:
            return
        if time.monotonic() >= until:
            raise RuntimeError(
                "Generation health check failed: "
                + (", ".join(missing) or "wrong running generation")
            )
        time.sleep(2)


def select(system):
    subprocess.run(
        ["nix-env", "--profile", PROFILE, "--set", system], check=True, timeout=120
    )


def activate(system, action):
    subprocess.run(
        [system / "bin/switch-to-configuration", action], check=True, timeout=900
    )


def pin(system):
    # A GC root also preserves the previous system if an administrator
    # expires old system profile generations while a reboot is pending.
    root = STATE / "previous"
    root.unlink(missing_ok=True)
    subprocess.run(
        ["nix-store", "--add-root", root, "--realise", system],
        check=True,
        timeout=120,
        stdout=subprocess.DEVNULL,
    )


def read(name):
    file = STATE / name
    return json.loads(file.read_text()) if file.exists() else {}


def save(name, data):
    tmp = STATE / (name + ".tmp")
    with tmp.open("w") as file:
        json.dump(data, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(STATE / name)
    directory = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def finish(change, result):
    print(f"{change['commit']}: {result}", flush=True)
    save("status.json", change | {"result": result})
    (STATE / "pending.json").unlink(missing_ok=True)
    (STATE / "previous").unlink(missing_ok=True)


def rollback(change):
    old = generation(change["previous"])
    target = Path(change["target"])
    # Do not overwrite a different generation chosen by a person.
    require(
        generation(PROFILE) in (old, target) and generation(CURRENT) in (old, target),
        "Another generation was selected. Check the pending transaction manually.",
    )
    print(f"Restoring {old}", flush=True)
    if generation(PROFILE) != old:
        select(old)
    if change["live"] and BOOT_ID.read_text().strip() == change["bootId"]:
        activate(old, "switch")
        healthy(old)
        finish(change, "rolled-back")
    else:
        activate(old, "boot")
        finish(
            change,
            "rolled-back" if generation(CURRENT) == old else "rollback-needs-reboot",
        )


def verify():
    change = read("pending.json")
    if not change:
        return
    if BOOT_ID.read_text().strip() == change["bootId"]:
        if change["phase"] == "staged":
            print("Waiting for the planned reboot.")
            return
        # OnFailure or a later run found a transaction that never completed.
        rollback(change)
        return
    try:
        target = generation(change["target"])
        require(
            generation(PROFILE) == generation(CURRENT) == target,
            "The staged generation did not boot.",
        )
        healthy(target)
    except Exception:
        rollback(change)
        raise
    finish(change, "verified")


def check_approval(commit, proof):
    proof.fresh()
    last = read("last-signed.json")
    if last:
        require(
            last["commit"] != commit and proof.issued > last["issued"],
            "This SSH approval has already been consumed or predates the last deployment.",
        )


def rollout(commit, previous, target, *, proof=None):
    require(
        generation(CURRENT) == generation(PROFILE) == previous,
        "A manual generation is running or already staged. Leaving it alone.",
    )
    before = policy(previous)
    after = policy(target)
    require(
        before["mode"] in ("automatic", "next-boot")
        and before["host"] == after["host"],
        "Expected this machine's opted-in configuration.",
    )
    healthy(previous, timeout=0)
    details = {"commit": commit, "target": str(target)}
    if before.get("approval", "github") == "ssh":
        require(proof is not None, "Missing operator signature.")
        check_approval(commit, proof)
        details.update(tag=proof.tag, oid=proof.oid, issued=proof.issued)
        # Keep the watermark outside the Nix profile. A failed trial, an
        # interrupted switch or a rollback must never make a signature reusable.
        save("last-signed.json", details)
    if previous == target:
        finish(details, "unchanged")
        return
    live = (
        before["mode"] == "automatic"
        and after["mode"] != "next-boot"
        and not requires_boot(generation(BOOTED), target)
    )
    change = {
        **details,
        "previous": str(previous),
        "bootId": BOOT_ID.read_text().strip(),
        "phase": "applying",
        "live": live,
    }
    pin(previous)
    save("pending.json", change)
    try:
        if live:
            # Keep the boot default intact until the trial passes.
            activate(target, "test")
            healthy(target)
        require(
            generation(PROFILE) == previous,
            "The system profile changed during activation.",
        )
        select(target)
        activate(target, "boot")
        if live:
            finish(change, "active")
        else:
            save("pending.json", change | {"phase": "staged"})
            print(f"{commit}: staged for the next operator-initiated boot.", flush=True)
    except Exception:
        rollback(change)
        raise
