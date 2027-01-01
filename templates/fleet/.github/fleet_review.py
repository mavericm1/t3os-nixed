"""Evaluate both revisions. Build only changed systems on native hosted runners."""

import difflib
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from agent_policy import HOST

FLAGS = [
    "--no-update-lock-file",
    "--option",
    "allow-import-from-derivation",
    "false",
    "--option",
    "accept-flake-config",
    "false",
]
RUNNERS = {"x86_64-linux": "ubuntu-24.04", "aarch64-linux": "ubuntu-24.04-arm"}
# A deliberately small projection. Do not print the whole configuration,
# user accounts, secret definitions, service environments or generated files.
SUMMARY = r"""
builtins.mapAttrs (_: host: let
  c = host.config;
  services = builtins.filter (unit: c.systemd.services.${unit}.enable)
    (builtins.attrNames c.systemd.services);
  ports = fw: { inherit (fw) allowedTCPPorts allowedUDPPorts; };
in {
  system = host.pkgs.stdenv.hostPlatform.system;
  output = c.system.build.toplevel.outPath;
  review = {
    inherit services;
    inherit (c.t3os.graphics) intelMedia xeDeviceIds;
    inherit (c.t3os.streaming) autoStart hardwareEncoding resolution interfaces;
    streaming = c.t3os.streaming.enable;
    operatorFlags = builtins.filter (f: builtins.substring 0 11 f == "--operator=")
      c.services.tailscale.extraSetFlags;
    wifiPowersave = c.networking.networkmanager.wifi.powersave;
    bluetooth = c.hardware.bluetooth.enable;
    deployment = c.t3os.deployment.mode or "manual";
    kernel = c.boot.kernelPackages.kernel.version;
    systemPackages = builtins.attrNames (builtins.listToAttrs
      (map (p: { inherit (p) name; value = null; }) c.environment.systemPackages));
    inherit (c.boot) kernelModules;
    mounts = builtins.attrNames c.fileSystems;
    encrypted = builtins.attrNames c.boot.initrd.luks.devices;
    ports = ports c.networking.firewall;
    interfacePorts = builtins.mapAttrs (_: ports) c.networking.firewall.interfaces;
    sysctl = builtins.mapAttrs (_: value: if builtins.isInt value then value else null)
      c.boot.kernel.sysctl;
  };
})
"""


def output(*command, cwd=None):
    return subprocess.check_output(command, cwd=cwd, text=True).strip()


def inventory(root):
    data = json.loads(
        output(
            "nix",
            "eval",
            "--json",
            *FLAGS,
            ".#nixosConfigurations",
            "--apply",
            SUMMARY,
            cwd=root,
        )
    )
    for host, info in data.items():
        if not HOST.fullmatch(host) or info["system"] not in RUNNERS:
            raise ValueError("Unsupported host name or architecture.")
    return data


def report(text):
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(text, file=summary)


def block(text):
    # A pull request can control host settings, strings and package names.
    return (
        "<pre>"
        + html.escape(text[:30000])
        + ("… (truncated)" if len(text) > 30000 else "")
        + "</pre>"
    )


def plan(before, after):
    jobs = []
    lines = ["## NixOS fleet review", ""]
    for host in sorted(before.keys() | after.keys()):
        old, new = before.get(host), after.get(host)
        if old and new and old["output"] == new["output"]:
            continue
        if not new:
            lines.append(
                f"- **{host}** removed from the inventory. No build or decommission."
            )
            continue
        system = new["system"]
        jobs.append(
            {
                "host": host,
                "runner": RUNNERS[system],
                "compare": bool(old and old["system"] == system),
            }
        )
        lines.append(f"### {host} ({system})" + ("" if old else " · new host"))
        previous = old["review"] if old else {}
        diff = list(
            difflib.unified_diff(
                json.dumps(previous, indent=2, sort_keys=True).splitlines(),
                json.dumps(new["review"], indent=2, sort_keys=True).splitlines(),
                fromfile="base",
                tofile="proposed",
                lineterm="",
                n=1,
            )
        )
        lines.append(
            block("\n".join(diff))
            if diff
            else "System output changed outside the selected settings. See the build summary."
        )
    if len(lines) == 2:
        lines.append("No host system outputs changed.")
    return jobs, "\n\n".join(lines)


def build(host, compare, baseline):
    if not HOST.fullmatch(host):
        raise ValueError("Invalid host")

    def system(root):
        return output(
            "nix",
            "build",
            *FLAGS,
            "--no-link",
            "--print-out-paths",
            f".#nixosConfigurations.{host}.config.system.build.toplevel",
            cwd=root,
        )

    new = system(".")
    report(f"### Built {host}\n\n" + block(new))
    if compare:
        old = system(baseline)
        diff = output("nix", "store", "diff-closures", old, new)
        report(block(diff or "No package version or significant closure size changes."))


def main(action):
    base = os.environ["BASE"]
    if not re.fullmatch("[0-9a-f]{40}", base):
        raise ValueError("Invalid base revision.")
    baseline = Path(os.environ["RUNNER_TEMP"]) / "base-fleet"
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(baseline), base], check=True
    )
    if action == "plan":
        subprocess.run(
            ["nix", "flake", "check", "--no-build", "--all-systems", *FLAGS], check=True
        )
        jobs, text = plan(inventory(baseline), inventory("."))
        report(text)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as f:
            print("changed=" + json.dumps(bool(jobs)), file=f)
            print("matrix=" + json.dumps({"include": jobs}), file=f)
    elif action == "build":
        build(os.environ["HOST"], os.environ["COMPARE"] == "true", baseline)
    else:
        raise ValueError("Expected plan or build.")


if __name__ == "__main__":
    main(sys.argv[1])
