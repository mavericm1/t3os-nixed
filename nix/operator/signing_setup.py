"""Guided operator setup for SSH approvals and a host-only SOPS reader."""

import getpass
import hashlib
import json
import re
import subprocess
import tempfile
import warnings
from contextlib import chdir
from pathlib import Path
from urllib.parse import urlencode

import proposals
import signing
import updates
from approved import require, sha

WORKFLOW = Path(".github/workflows/evaluate.yml")
IMPORTS = re.compile(
    r"(?m)^([ \t]*imports\s*=\s*\[\s*\./hardware-configuration\.nix\s+\./machine\.nix\s*)\];"
)
MODULE = """{ lib, ... }:
{
  t3os.deployment = {
    mode = lib.mkDefault "@mode@";
    approval = "ssh";
    signingKeys = [ "@key@" ];
  };

  sops.secrets.t3os-deploy = {
    sopsFile = ./deployment.yaml;
    owner = "root";
    mode = "0400";
  };

  environment.etc."t3os/deployment-test" = lib.mkIf (builtins.pathExists ./deployment-test.txt) {
    source = ./deployment-test.txt;
  };
}
"""
MARKER = "T3OS signed deployment test"


def regular(path):
    require(
        path.resolve() == path.absolute() and (not path.exists() or path.is_file()),
        f"Expected a regular fleet file at {path}.",
    )
    return path


def checked_host(host):
    directory = Path("hosts", host)
    for path in (
        Path("flake.nix"),
        Path("flake.lock"),
        WORKFLOW,
        directory / "age.pub",
    ):
        require(
            regular(path).is_file(),
            f"Missing {path}. Use a current fleet with an enrolled host.",
        )
    require(
        "run-name: Fleet PR " in WORKFLOW.read_text(),
        "Upgrade the fleet's evaluate.yml workflow before enabling deployment.",
    )
    return directory


def host_config(host):
    return json.loads(
        proposals.output(
            "nix",
            "eval",
            "--json",
            "--no-update-lock-file",
            "--option",
            "allow-import-from-derivation",
            "false",
            "--option",
            "accept-flake-config",
            "false",
            f".#nixosConfigurations.{host}.config",
            "--apply",
            """c: {
          admin = c.t3os.adminUser;
          inherit (c.t3os.fleet) repository baseBranch;
          inherit (c.networking) hostName;
          method = c.t3os.deployment.approval or null;
          keys = c.t3os.deployment.signingKeys or [];
          mode = c.t3os.deployment.mode or "manual";
          reader = c.t3os.deployment.tokenFile or null;
          secret = if c.sops.secrets ? t3os-deploy then
            let s = c.sops.secrets.t3os-deploy; in {
              inherit (s) owner mode path;
              file = toString s.sopsFile;
            } else null;
        }""",
            env=proposals.nix_environment(),
        )
    )


def destination(target, admin, host):
    if target is None:
        target = f"{admin}@{host}" if admin else host
    require(
        isinstance(target, str)
        and re.fullmatch(r"(?:[a-z_][a-z0-9_-]*@)?[a-zA-Z0-9][a-zA-Z0-9._-]*", target),
        "Use an SSH host alias or USER@HOST for --target.",
    )
    return target


def verify_machine(target, host, recipient, *, bootstrap=False):
    # Read the installed public key over a connection to a known SSH host.
    # Never inspect the host's secret age identity or forward an SSH agent.
    command = f'test "$(hostname)" = {host} && '
    if bootstrap:
        command += (
            'test "$(readlink -e /run/current-system)" = '
            '"$(readlink -e /nix/var/nix/profiles/system)" && '
            "! systemctl is-active --quiet t3os-deploy.timer t3os-deploy.service && "
        )
    path = f"/etc/nixos/hosts/{host}/age.pub"
    command += (
        f"if test -r {path}; then cat {path}; else cat /etc/t3os/enrollment/age.pub; fi"
    )
    try:
        remote = proposals.output(
            "ssh",
            "-T",
            "-o",
            "ForwardAgent=no",
            "-o",
            "StrictHostKeyChecking=yes",
            "--",
            target,
            command,
        )
    except subprocess.CalledProcessError:
        raise ValueError(
            f"Could not verify {host} at {target}. Check SSH, the hostname, "
            "the installed public age key, a pending reboot or an already active deployment timer."
        ) from None
    require(
        remote == recipient,
        "The host's age recipient differs from the fleet. Check enrollment.",
    )


def verify_recipient(target, host, path):
    recipient = path.read_text().strip()
    require(
        re.fullmatch("age1[a-z0-9]+", recipient), "Expected one host age public key."
    )
    print(
        f"Verify the public recipient for {host} before encrypting the reader.\n"
        f"On the host you can run sha256sum /etc/nixos/hosts/{host}/age.pub"
    )
    digest = input(
        f"Press Enter to check over SSH at {target}, or paste the SHA-256 digest: "
    ).strip()
    if digest:
        require(
            digest == hashlib.sha256(path.read_bytes()).hexdigest(),
            "Wrong age recipient fingerprint.",
        )
    else:
        verify_machine(target, host, recipient)
    print(
        f"Verified {host} age.pub SHA-256 {hashlib.sha256(path.read_bytes()).hexdigest()}"
    )
    return recipient


def probe_reader(signer, token, tmp):
    # Keep the test completely independent of the operator's GitHub login.
    source = signer.source(tmp)
    source.env = {
        key: source.env[key] for key in ("PATH", "SSL_CERT_FILE") if key in source.env
    }
    source.env.update(
        GH_CONFIG_DIR=str(tmp),
        HOME=str(tmp),
        GH_HOST="github.com",
        GH_PROMPT_DISABLED="1",
        GH_TOKEN=token,
    )
    try:
        source.tip()
        source.api("pulls?per_page=1")
        source.api("actions/workflows/evaluate.yml/runs?per_page=1")
    except subprocess.CalledProcessError:
        raise ValueError(
            "The reader could not read this fleet's branch, PRs and Actions runs. "
            "Check its repository selection and permissions."
        ) from None


def encrypt_reader(signer, host, recipient, path):
    params = urlencode(
        {
            "name": f"T3OS reader {host}"[:40],
            "target_name": signer.repo.split("/")[0],
            "contents": "read",
            "pull_requests": "read",
            "actions": "read",
        }
    )
    print(
        f"Create a new fine-grained reader for {host}.\n"
        f"https://github.com/settings/personal-access-tokens/new?{params}\n"
        f"Choose only {signer.repo}. Grant read-only Contents, Pull requests and Actions.\n"
        "Keep the expiration date for rotation. Never reuse an agent or operator token.",
        flush=True,
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("New reader token (hidden): ").strip()
        except getpass.GetPassWarning:
            raise ValueError(
                "Enter the reader from an interactive terminal with echo disabled."
            ) from None
    require(
        re.fullmatch(r"github_pat_[a-zA-Z0-9_]+", token),
        "Expected a fine-grained GitHub token.",
    )
    with tempfile.TemporaryDirectory() as tmp:
        probe_reader(signer, token, Path(tmp))
        # Do not load .sops.yaml from the proposed checkout or add recipients
        # from it. Only the verified machine may decrypt this replaceable token.
        rules = Path(tmp) / "rules.yaml"
        rules.write_text(json.dumps({"creation_rules": [{"age": recipient}]}))
        encrypted = proposals.output(
            "sops",
            "--config",
            rules,
            "encrypt",
            "--input-type",
            "json",
            "--output-type",
            "yaml",
            "/dev/stdin",
            input=json.dumps({"t3os-deploy": token}),
            cwd=tmp,
            env=proposals.nix_environment(),
        )
        require(
            token not in encrypted
            and encrypted.startswith("t3os-deploy: ENC[")
            and f"recipient: {recipient}" in encrypted,
            "SOPS did not encrypt the reader for this machine.",
        )
        candidate = Path(tmp) / "reader.yaml"
        candidate.write_text(encrypted + "\n")
        require(
            json.loads(proposals.output("sops", "filestatus", candidate, cwd=tmp))[
                "encrypted"
            ],
            "SOPS could not validate the encrypted reader.",
        )
        path.write_bytes(candidate.read_bytes())


def add_import(directory):
    default = regular(directory / "default.nix")
    if not default.exists():
        require(
            regular(directory / "enrollment.json").is_file(),
            "Missing enrolled host record.",
        )
        return "{ ... }:\n{\n  imports = [ ./deployment.nix ];\n}\n"
    content = default.read_text()
    require(
        len(IMPORTS.findall(content)) == 1 and "./deployment.nix" not in content,
        "Customized host imports. Add the signed deployment module manually as described in the fleet guide.",
    )
    return IMPORTS.sub(r"\1./deployment.nix ];", content)


def publish(signer, title, body, paths):
    proposals.run("git", "add", "--", *sorted(paths))
    diff = ("git", "--no-pager", "diff", "--cached", "--no-ext-diff", "--no-textconv")
    proposals.run(*diff, "--check")
    proposals.run(*diff, "--stat")
    proposals.run(*diff, "--", ".", ":(exclude)hosts/*/deployment.yaml")
    if input(
        f"Open a PR in {signer.repo} for these changes? [y/N] "
    ).strip().lower() not in ("y", "yes"):
        print("Cancelled. No proposal published or machine changed.")
        return False
    proposals.run("git", "commit", "-m", title)
    proposals.publish(signer.repo, signer.branch, title, body, update_paths=paths)
    return True


def setup(args):
    repo, branch = signing.context(args)
    signer = signing.LocalSigner(repo, branch)
    host = args.host
    rotate = args.command == "rotate-reader"
    with chdir(Path.cwd()):
        proposals.checkout(
            repo, branch, f"reader-{host}" if rotate else f"signing-{host}"
        )
        directory = checked_host(host)
        module = regular(directory / "deployment.nix")
        reader = regular(directory / "deployment.yaml")
        paths = {str(reader)}
        before = host_config(host)
        if rotate:
            require(
                module.is_file() and reader.is_file() and before["method"] == "ssh",
                "This machine does not use the guided SSH reader. Run setup-signing first.",
            )
            public = signer.public()
            require(
                public in before["keys"], "This key is not trusted by the fleet host."
            )
        else:
            require(
                not module.exists()
                and not reader.exists()
                and before["secret"] is None
                and before["mode"] == "manual"
                and not before["keys"],
                "This machine has a deployment policy or reader. Review it manually, or use rotate-reader.",
            )
            content = add_import(directory)
            if before["method"] is None:
                current = updates.INPUT.search(Path("flake.nix").read_text())
                require(
                    current and updates.GITHUB.fullmatch(current[2]),
                    "Update the vendored or customized t3os input to a release with SSH approvals first.",
                )
                print("Refreshing the fleet's t3os input to include SSH approvals.")
                updates.prepare(lock_only=True)
                paths.add("flake.lock")
                before = host_config(host)
                require(
                    before["method"] is not None,
                    "Update the pinned t3os input to a release with SSH approvals first.",
                )
        require(
            before["hostName"] == host
            and (before["repository"] or "").lower() == repo.lower()
            and before["baseBranch"] == branch,
            "The host must use the same fleet repository, base branch and hostname.",
        )
        target = destination(args.target, before["admin"], host)
        recipient = verify_recipient(target, host, directory / "age.pub")
        if not rotate:
            public = signer.provision()
        encrypt_reader(signer, host, recipient, reader)
        print(
            f"Encrypted {reader} for {host} only. The preview omits ciphertext. "
            "Use git diff --cached in the isolated checkout to inspect it.",
            flush=True,
        )
        if rotate:
            title = f"Rotate the deployment reader for {host}"
            body = "Replace the host-only encrypted reader. Keep the previous token valid until activation."
        else:
            default = directory / "default.nix"
            default.write_text(content)
            module.write_text(
                MODULE.replace("@mode@", args.mode).replace("@key@", public)
            )
            paths.update({str(module), str(default)})
            title = f"Enable SSH-approved deployments for {host}"
            body = (
                f"Use `{args.mode}` deployment on `{host}`. Review the complete base and changes, "
                "the signing public key, age recipient and locked OS input. "
                "Bootstrap once from the trusted workstation after checks pass and the PR merges."
            )
        proposals.run("git", "add", "--", *sorted(paths))
        after = host_config(host)
        secret = after["secret"] or {}
        require(
            all(
                after[field] == before[field]
                for field in ("hostName", "admin", "repository", "baseBranch")
            )
            and after["method"] == "ssh"
            and public in after["keys"]
            and (rotate or (after["keys"] == [public] and after["mode"] == args.mode))
            and after["reader"] == "/run/secrets/t3os-deploy"
            and secret.get("path") == after["reader"]
            and secret.get("owner") == "root"
            and secret.get("mode") == "0400"
            and secret.get("file", "").endswith("/" + str(reader)),
            "The evaluated host did not apply the requested signing and reader policy. Check its overrides.",
        )
        if not publish(signer, title, body, paths):
            return
        if rotate:
            print(
                f"After review and merge run t3os-fleet approve {host}. Revoke the old reader after activation."
            )
        else:
            signer.save(
                [host],
                setupHead=proposals.output("git", "rev-parse", "HEAD"),
                setupTree=proposals.output("git", "rev-parse", "HEAD^{tree}"),
                admin=after["admin"],
                target=target,
                recipient=recipient,
            )
            print(
                f"After checks, review and merge, run t3os-fleet bootstrap {host} on this workstation."
            )


def bootstrap(args):
    repo, branch = signing.context(args)
    signer = signing.LocalSigner(repo, branch)
    host = args.host
    record = signer.history().get(host, {})
    require(
        record.get("setupHead") and record.get("setupTree"),
        "No local setup receipt for this host. Use the workstation that opened the setup PR.",
    )
    target = destination(args.target or record["target"], record["admin"], host)
    with tempfile.TemporaryDirectory(prefix="t3os-bootstrap-") as tmp:
        source = signer.source(Path(tmp))
        revision = source.reviewed(source.tip())
        require(
            revision.head == sha(record["setupHead"])
            and revision.tree == sha(record["setupTree"]),
            "The branch must be the exact checked setup PR prepared here. Review intervening changes manually.",
        )
        checkout = Path(tmp) / "fleet"
        source.checkout(revision, checkout)
        require(
            signer.public()
            in (checkout / "hosts" / host / "deployment.nix").read_text(),
            "The current local signing key does not match the prepared setup.",
        )
        print(
            f"Stage {repo} PR #{revision.number} at {revision.commit} on {target} for the next boot.\n"
            "Review the entire fleet first. This installs root trust. Keep a console available."
        )
        confirm = f"boot {host}"
        if input(f"Type '{confirm}' to stage without rebooting: ").strip() != confirm:
            print("Cancelled before connecting to the host.")
            return
        verify_machine(target, host, record["recipient"], bootstrap=True)
        require(
            source.tip() == revision.commit
            and source.reviewed(revision.commit) == revision,
            "The branch or checks changed before bootstrap.",
        )
        env = proposals.nix_environment()
        env["NIX_SSHOPTS"] = "-o ForwardAgent=no -o StrictHostKeyChecking=yes"
        proposals.run(
            "nixos-rebuild",
            "boot",
            "--flake",
            f".#{host}",
            "--no-update-lock-file",
            "--build-host",
            target,
            "--target-host",
            target,
            "--sudo",
            "--ask-sudo-password",
            "--option",
            "allow-import-from-derivation",
            "false",
            "--option",
            "accept-flake-config",
            "false",
            cwd=checkout,
            env=env,
        )
        signer.save(
            [host],
            commit=revision.commit,
            setupHead=None,
            setupTree=None,
            target=target,
        )
        print(
            f"Staged. Reboot {host} when ready, then check systemctl status t3os-deploy.timer."
        )


def canary(args):
    repo, branch = signing.context(args)
    signer = signing.LocalSigner(repo, branch)
    host = args.host
    with chdir(Path.cwd()):
        proposals.checkout(repo, branch, f"canary-{host}")
        directory = checked_host(host)
        module = regular(directory / "deployment.nix")
        path = regular(directory / "deployment-test.txt")
        require(
            module.is_file()
            and "./deployment-test.txt" in module.read_text()
            and signer.public() in host_config(host)["keys"],
            "Run setup-signing and bootstrap this host first.",
        )
        if args.remove:
            require(
                path.is_file() and path.read_text() == f"{MARKER} for {host}\n",
                "No matching deployment test marker to remove.",
            )
            path.unlink()
        else:
            require(
                not path.exists(),
                "Test marker already exists. Use --remove to clear it.",
            )
            path.write_text(f"{MARKER} for {host}\n")
        title = f"{'Remove' if args.remove else 'Add'} the deployment test marker for {host}"
        if publish(
            signer,
            title,
            f"{title}. Only /etc/t3os/deployment-test should change.",
            {str(path)},
        ):
            print(
                f"After review and merge run t3os-fleet approve {host}. Inspect /etc/t3os/deployment-test on {host}."
            )
