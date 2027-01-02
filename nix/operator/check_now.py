"""Ask an enrolled machine to run its installed deployment service over SSH."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import proposals
import signing
from signing_setup import destination

SSH = (
    "ssh",
    "-o",
    "ForwardAgent=no",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=10",
)
POLICY = "/etc/t3os/deployment.json"
TIMER_INACTIVE = 20
NO_HELPER = 21


def request(signer, host, target, *, ask_sudo_password):
    # Read the public policy without sudo or a remote JSON parser.
    try:
        raw = subprocess.check_output(
            [*SSH, "-n", "-T", "--", target, f"cat {POLICY}"],
            timeout=30,
            env=proposals.nix_environment(),
        )
    except subprocess.CalledProcessError:
        raise ValueError(f"Could not read {POLICY} over SSH.") from None
    except subprocess.TimeoutExpired:
        raise ValueError("Timed out reading the deployment policy over SSH.") from None
    policy = json.loads(raw)
    if not isinstance(policy, dict) or policy.get("host") != host:
        raise ValueError("Unexpected installed hostname.")
    if policy.get("mode") == "manual":
        print(f"{host}: skipped (manual deployment).")
        return
    if (
        not isinstance(policy.get("repository"), str)
        or policy["repository"].lower() != signer.repo.lower()
        or policy.get("baseBranch") != signer.branch
        or policy.get("mode") not in ("automatic", "next-boot")
    ):
        raise ValueError("Expected the selected fleet, branch and an opted-in host.")

    # Recheck identity and policy on the connection that queues the job.
    digest = hashlib.sha256(raw).hexdigest()
    command = (
        f'test "$(hostname)" = {host} || exit 1; '
        f'test "$(sha256sum < {POLICY})" = "{digest}  -" || exit 1; '
        f"systemctl is-active --quiet t3os-deploy.timer || exit {TIMER_INACTIVE}; "
    )
    if ask_sudo_password:
        options = ["-t"]
        command += "sudo systemctl start --no-block t3os-deploy.service"
    else:
        options = ["-n", "-T"]
        command += (
            f"test -x /etc/t3os/check-now || exit {NO_HELPER}; "
            "sudo -n /etc/t3os/check-now"
        )
    result = subprocess.run(
        [*SSH, *options, "--", target, command],
        env=proposals.nix_environment(),
        check=False,
    )
    if result.returncode == TIMER_INACTIVE:
        print(f"{host}: skipped (timer inactive).")
    elif result.returncode == NO_HELPER:
        raise ValueError(
            "Passwordless checks unavailable. Let the timer install the update "
            f"or run check-now {host} --ask-sudo-password."
        )
    elif result.returncode:
        raise ValueError("Check SSH, hostname, installed policy and sudo access.")
    else:
        print(f"{host}: deployment check queued or already running.")


def offer(signer, hosts, *, override=None, preview=False, ask_sudo_password=False):
    history = signer.history()
    targets = {}
    print(f"Deployment checks for {signer.repo} / {signer.branch}")
    for host in hosts:
        record = history.get(host, {})
        target = override if override is not None else record.get("target")
        targets[host] = destination(target, record.get("admin"), host)
        print(f"  {host} via {targets[host]}")
    if preview:
        print("Preview only. No SSH connections opened.")
        return
    sudo = "Expect sudo prompts." if ask_sudo_password else "No sudo prompts."
    print(f"{sudo} Automatic mode may activate a live OS update.")
    print("Hosts may also update T3 Code and restart it when idle, including in next-boot mode.")
    answer = input("Check now over SSH? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        print("No SSH checks requested. Hosts keep their normal schedules.")
        return

    failed = []
    for host, target in targets.items():
        print(f"Checking {host} via {target} ...", flush=True)
        try:
            request(signer, host, target, ask_sudo_password=ask_sudo_password)
        except (ValueError, OSError) as error:
            print(f"{host}: could not confirm the check. {error}")
            failed.append(host)
    if failed:
        raise ValueError("Could not confirm deployment checks for " + ", ".join(failed))


def check(args):
    signer = signing.LocalSigner(*signing.context(args))
    if args.all and args.target is not None:
        raise ValueError("--target requires one hostname.")
    # Read the latest inventory, including removals, without evaluating fleet code.
    with tempfile.TemporaryDirectory(prefix="t3os-check-now-") as tmp:
        root = Path(tmp)
        source = signer.source(root)
        signing.signatures.local_git(root, "init", "-q", "--bare")
        source.remote(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            "--depth=1",
            source.url,
            f"refs/heads/{signer.branch}",
        )
        hosts = signing.selected_hosts(root, "FETCH_HEAD", args)
    offer(
        signer,
        hosts,
        override=args.target,
        preview=args.preview,
        ask_sudo_password=args.ask_sudo_password,
    )
