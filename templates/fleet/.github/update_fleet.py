"""Prepare a pinned input and README proposal on the read-only fleet runner."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from agent_policy import synced_readme
from fleet_review import FLAGS, inventory, output, plan, report

ROLLOUT = """
## After maintainer review and merge

If GitHub shows **Approve workflows to run**, review the diff and approve
the checks. Wait for **Fleet ready** before merging. See its summaries for package
closure changes, including dependencies beyond the system packages below.
This PR does not update the per-user T3 Code application.

1. From a clean checkout of the fleet default branch, run `git pull --ff-only`
   and verify the merged revision. Check each host's deployment policy.
2. For manual hosts, follow the fleet README
   to run `nixos-rebuild boot` and reboot one canary. Verify services and
   connectivity before repeating. Keep a known-good generation for rollback.
3. For SSH-signed deployments, run `t3os-fleet approve HOST` for the reviewed
   revision. For GitHub reviewer deployments, merge can already authorize rollout.
   Use `t3os-fleet check-now HOST` to check immediately. Next-boot hosts still
   need a reboot.
"""


def inputs(lock):
    """Index concrete sources by input path, independent of lock node IDs."""
    nodes = lock["nodes"]
    result = {}

    def visit(key, prefix):
        for name, child in nodes[key].get("inputs", {}).items():
            if isinstance(child, list):  # follows another path
                continue
            path = prefix + name
            result[path] = nodes[child]["locked"]
            visit(child, path + "/")

    visit(lock["root"], "")
    return result


def revision(source):
    if not source:
        return "absent"
    return (source.get("rev") or source.get("narHash") or source.get("path", "?"))[:16]


def changes(before, after):
    lines = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        line = f"- `{path}`  `{revision(old)}` → `{revision(new)}`"
        if old and new and old.get("type") == new.get("type") == "github":
            repo = f"{new['owner']}/{new['repo']}"
            if (
                (old["owner"], old["repo"]) == (new["owner"], new["repo"])
                and re.fullmatch(r"[\w.-]+/[\w.-]+", repo)
                and all(re.fullmatch("[0-9a-f]{40}", s["rev"]) for s in (old, new))
            ):
                line += f" [Compare {repo}](https://github.com/{repo}/compare/{old['rev']}...{new['rev']})"
        lines.append(line)
    return "\n".join(lines) or "Only lock metadata changed."


def run(*args):
    subprocess.run(args, check=True)


def pr_body(body):
    if len(body) <= 60000:
        return body
    # Keep whole lines so HTML tags and escaped package names stay intact.
    cut = body[:60000].rpartition("\n")[0]
    if cut.rfind("<pre>") > cut.rfind("</pre>"):
        cut += "\n</pre>"
    return cut + "\n\n… See the Update fleet inputs run for the full report."


def main():
    lock = Path("flake.lock")
    before = inputs(json.loads(lock.read_text()))
    if before["t3os"]["type"] != "github":
        report(
            "Local distribution snapshot. Use the operator's vendored update procedure."
        )
        return

    refresh(lock, before)


def refresh(lock, before):
    run("nix", "flake", "update")
    # A parent update can import the distribution's own, older lockfile.
    current = inputs(json.loads(lock.read_text()))
    nested = [path for path in current if path.startswith("t3os/")]
    if nested:
        run("nix", "flake", "update", *nested)
    readme = Path("README.md")
    if readme.is_symlink():
        raise ValueError("Expected a regular fleet README.md.")
    local = readme.read_bytes() if readme.exists() else b""
    updated = synced_readme(local)
    if updated != local:
        readme.write_bytes(updated)
    if not output("git", "diff", "--name-only", "--", "flake.lock", "README.md"):
        report("Fleet inputs and guide are current.")
        return

    run("nix", "flake", "check", "--no-build", "--all-systems", *FLAGS)
    baseline = Path(os.environ["RUNNER_TEMP"]) / "base-fleet"
    run("git", "worktree", "add", "--detach", str(baseline), "HEAD")
    _, impact = plan(inventory(baseline), inventory("."))
    after = inputs(json.loads(lock.read_text()))
    summary = (
        changes(before, after) if before != after else "Input revisions are unchanged."
    )
    if updated != local:
        summary = (
            "Refreshed the managed README guide from the pinned T3OS input.\n\n"
            + summary
        )
    body = f"## Updated fleet inputs\n\n{summary}\n\n{ROLLOUT}\n{impact}"
    report(body)
    proposal = Path(os.environ["RUNNER_TEMP"]) / "proposal"
    proposal.mkdir()
    shutil.copyfile(lock, proposal / "flake.lock")
    if updated != local:
        shutil.copyfile(readme, proposal / "README.md")
    (proposal / "update-report.md").write_text(pr_body(body) + "\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as outputs:
        print("changed=true", file=outputs)


if __name__ == "__main__":
    main()
