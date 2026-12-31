"""GitHub proposals. Only publish() writes to a remote. No deployment credentials."""

import hashlib
import json
import os
import pwd
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from github_repo import REPO

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "templates/fleet/.github"))
from agent_policy import HOST, PUBLIC_FILES, check_history, validate_public
from facts import public_report

RECORD_FILES = (
    "default.nix",
    "hardware-configuration.nix",
    "machine.nix",
    "admin.pub",
    "age.pub",
)
HARDWARE_REPORT = "facter.json"
ENROLLMENT = Path("/etc/t3os/enrollment")
FLEET = Path("/etc/t3os/fleet.json")
AGENT = Path("/etc/t3os/agent")
INSTALL_REPO = Path("/etc/t3os/enroll-repository")
GITHUB = Path("/run/t3os-github")


def is_agent():
    return (
        AGENT.is_file()
        and AGENT.read_text().strip() == pwd.getpwuid(os.getuid()).pw_name
    )


def require_operator():
    if is_agent():
        raise ValueError(
            "Operator action. Agents may enroll this host, propose settings or refresh the configured lock."
        )


def run(*cmd, **kwargs):
    return subprocess.run(cmd, text=True, check=True, **kwargs)


def output(*cmd, **kwargs):
    return run(*cmd, stdout=subprocess.PIPE, **kwargs).stdout.strip()


def repository(name, base):
    if not REPO.fullmatch(name):
        raise ValueError("Use GitHub OWNER/REPOSITORY, without a URL or credentials.")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9/_.-]*", base):
        raise ValueError("Invalid base branch.")
    run("git", "check-ref-format", "refs/heads/" + base)
    return f"https://github.com/{name}.git"


def configured_repo():
    path = FLEET
    if not path.exists() and is_agent() and INSTALL_REPO.is_file():
        token = GITHUB / "agent"
        return (
            INSTALL_REPO.read_text().strip(),
            "main",
            token if token.is_file() else None,
        )
    if not path.exists():
        path = (
            Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config"))
            / "t3os/fleet.json"
        )
    if not path.is_file():
        raise ValueError(
            "Set t3os.fleet.repository or configure ~/.config/t3os/fleet.json."
        )
    data = json.loads(path.read_text())
    token = data.get("tokenFile")
    if not token and is_agent() and (GITHUB / "agent").is_file():
        token = GITHUB / "agent"
    return data["repository"], data.get("baseBranch", "main"), token


def github_env(token_file):
    # Only Git transport and gh need this credential. No token in Git URLs, arguments or Nix.
    env = dict(
        os.environ,
        GH_HOST="github.com",
        GH_PROMPT_DISABLED="1",
        GIT_TERMINAL_PROMPT="0",
    )
    if token_file:
        token = Path(token_file).read_text().strip()
        if not token or "\n" in token:
            raise ValueError("Expected one GitHub token in the configured file.")
        env["GH_TOKEN"] = token
    return env


def transport(*args, token_file=None):
    run(
        "git",
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        *args,
        env=github_env(token_file),
    )


def checkout(repo, base, topic, token_file=None, *, scope=None):
    url = repository(repo, base)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,74}", topic):
        raise ValueError(
            "Use a short lowercase topic containing letters, digits and dashes."
        )
    parent = Path.home() / "Code/fleet-changes"
    parent.mkdir(parents=True, exist_ok=True)
    prefix = "agent-" if scope in ("settings", "enrollment") else ""
    dest = Path(tempfile.mkdtemp(prefix=f"{prefix}{topic}-", dir=parent))
    transport(
        "clone",
        "--branch",
        base,
        "--single-branch",
        url,
        str(dest),
        token_file=token_file,
    )
    os.chdir(dest)
    run("git", "switch", "-c", f"t3os/{dest.name}")
    if scope:
        # Make accidental edits fail in editors. The publish-time history check
        # and the fleet's GitHub rules are independent of local permissions.
        paths = run("git", "ls-files", "-z", stdout=subprocess.PIPE).stdout.split("\0")
        for path in filter(None, paths):
            file = Path(path)
            editable = (scope == "lock" and path == "flake.lock") or (
                scope == "settings"
                and (
                    path == "settings/fleet.json"
                    or re.fullmatch(r"settings/hosts/[a-z0-9-]+[.]json", path)
                )
            )
            if not editable and not file.is_symlink() and file.is_file():
                file.chmod(file.stat().st_mode & ~0o222)
    # Freshly provisioned users may have no Git identity. Configure only this checkout.
    if subprocess.run(
        ["git", "config", "--get", "user.email"], stdout=subprocess.DEVNULL, check=False
    ).returncode:
        account = json.loads(output("gh", "api", "user", env=github_env(token_file)))
        login = account["login"]
        run("git", "config", "--local", "user.name", login)
        run(
            "git",
            "config",
            "--local",
            "user.email",
            f"{account['id']}+{login}@users.noreply.github.com",
        )
    print(f"Isolated checkout: {dest}", flush=True)
    if scope == "settings":
        print("Only change settings/fleet.json or settings/hosts/<hostname>.json.")


def nix_environment():
    env = os.environ.copy()
    for var in ("GH_TOKEN", "GITHUB_TOKEN", "SOPS_AGE_KEY", "SOPS_AGE_KEY_FILE"):
        env.pop(var, None)
    return env


def check(*, allow_empty=False):
    env = nix_environment()
    flags = [
        "--no-update-lock-file",
        "--option",
        "allow-import-from-derivation",
        "false",
        "--option",
        "accept-flake-config",
        "false",
    ]
    run("nix", "flake", "check", "--no-build", "--all-systems", *flags, env=env)
    # Flake shape checks can leave invalid NixOS options unevaluated. Force
    # the same system outputs that fleet CI compares, without building them.
    systems = json.loads(
        output(
            "nix",
            "eval",
            "--json",
            ".#nixosConfigurations",
            "--apply",
            "builtins.mapAttrs (_: host: host.config.system.build.toplevel.outPath)",
            *flags,
            env=env,
        )
    )
    hosts = list(systems)
    if not hosts and not allow_empty:
        raise ValueError("No fleet machines found in this flake.")
    print("Evaluated hosts:", ", ".join(hosts) or "(empty fleet)")
    return hosts


def validate_history(
    parent, head, *, required_host=None, update_paths=None, self_enrollment=False
):
    if self_enrollment:
        return check_history(parent, head, enrollment=required_host)
    if not required_host and update_paths is None:
        return check_history(parent, head)
    # The remaining paths are for the administrator's existing enrollment,
    # preferences and distribution workflows.
    allowed = (
        update_paths
        if not required_host
        else {
            f"hosts/{required_host}/{name}" for name in (*RECORD_FILES, HARDWARE_REPORT)
        }
    )
    for row in output(
        "git", "rev-list", "--reverse", "--parents", f"{parent}..{head}"
    ).splitlines():
        commit, *parents = row.split()
        if parents != [parent]:
            raise ValueError("Use a linear proposal based on the current fleet branch.")
        changed = run(
            "git",
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            parent,
            commit,
            stdout=subprocess.PIPE,
        ).stdout
        for path in filter(None, changed.split("\0")):
            if path not in allowed and not (
                "t3os-nixed/" in allowed and path.startswith("t3os-nixed/")
            ):
                raise ValueError(f"Protected fleet file {path!r}.")
            entry = output("git", "ls-tree", commit, "--", path)
            if entry and not entry.startswith("100644 blob "):
                raise ValueError(f"Expected a regular non-executable file: {path!r}")
        parent = commit
    return set()


def publish(
    repo,
    base,
    title,
    body,
    token_file=None,
    required_host=None,
    update_paths=None,
    self_enrollment=False,
):
    url = repository(repo, base)
    branch = output("git", "branch", "--show-current")
    if not re.fullmatch(r"t3os/[a-z0-9][a-z0-9_-]*", branch) or branch == base:
        raise ValueError("Use an isolated proposal branch created with t3os-fleet.")
    if output("git", "remote", "get-url", "origin") != url:
        raise ValueError("The checkout does not match the configured fleet repository.")
    if output("git", "status", "--porcelain"):
        raise ValueError("Review and commit only the intended files before submitting.")
    transport("fetch", "origin", base, token_file=token_file)
    parent = output("git", "rev-parse", "FETCH_HEAD")
    head = output("git", "rev-parse", "HEAD")
    run("git", "merge-base", "--is-ancestor", parent, head)
    if not output("git", "diff", "--name-only", parent, head):
        raise ValueError("There are no changes to propose.")
    settings = validate_history(
        parent,
        head,
        required_host=required_host,
        update_paths=update_paths,
        self_enrollment=self_enrollment,
    )
    run("git", "--no-pager", "diff", "--check", parent, head)
    run("git", "--no-pager", "diff", "--stat", parent, head)
    hosts = check(allow_empty=update_paths is not None)
    if required_host and required_host not in hosts:
        raise ValueError("The fleet inventory did not pick up the new host.")
    if settings.difference(hosts):
        raise ValueError("Settings refer to an unknown host.")
    if head != output("git", "rev-parse", "HEAD") or output(
        "git", "status", "--porcelain"
    ):
        raise ValueError(
            "The checkout changed during evaluation. Recheck your changes."
        )
    # Push exactly the checked commit. Never force, merge or activate a host here.
    transport("push", url, f"{head}:refs/heads/{branch}", token_file=token_file)
    run(
        "gh",
        "pr",
        "create",
        "--repo",
        repo,
        "--base",
        base,
        "--head",
        branch,
        "--title",
        title,
        "--body-file",
        "-",
        env=github_env(token_file),
        input=body
        + "\n\nEvaluated with locked inputs (no build): "
        + ", ".join(hosts)
        + "\n",
    )


def submit(args):
    why = args.why.strip()
    if not why or not args.scope.strip() or not args.rollback.strip():
        raise ValueError(
            "Describe why Nix alone is insufficient, the scope and the rollback."
        )
    repo, base, token_file = configured_repo()
    os.chdir(output("git", "rev-parse", "--show-toplevel"))
    title = output("git", "log", "-1", "--format=%s")
    body = (
        f"## Why the OS must change\n{why}\n\n## Affected hosts and behavior\n"
        f"{args.scope}\n\n## Rollback\n{args.rollback}"
    )
    publish(repo, base, title, body, token_file)


def self_enroll(args):
    """Always use this machine's installed identity, repository and public record."""
    if any((args.repo, args.host, args.address, args.user, args.base, args.prepare)):
        raise ValueError(
            "Use t3os-fleet enroll [--publish] without overrides to enroll this machine."
        )
    if not INSTALL_REPO.is_file() or not ENROLLMENT.is_dir():
        raise ValueError(
            "No public self-enrollment record. Ask the administrator to enroll this host."
        )
    repo, base, token = configured_repo()
    if repo != INSTALL_REPO.read_text().strip():
        raise ValueError(
            "The configured fleet differs from the installation repository."
        )
    name = socket.gethostname()
    files = {}
    for filename in PUBLIC_FILES:
        path = ENROLLMENT / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected a regular installer record.")
        files[filename] = path.read_text()
    validate_public(name, files)
    checkout(repo, base, "enroll-" + name, token_file=token, scope="enrollment")
    destination = Path("hosts", name)
    if (
        not Path("hosts").is_dir()
        or Path("hosts").is_symlink()
        or destination.exists()
        or destination.is_symlink()
        or not Path("flake.nix").is_file()
    ):
        raise ValueError("Expected a fleet with no existing entry for this hostname.")
    destination.mkdir()
    for filename, data in files.items():
        (destination / filename).write_text(data)
    for key in files["admin.pub"].splitlines():
        run("ssh-keygen", "-lf", "-", input=key + "\n")
    run("age", "-r", files["age.pub"].strip(), input="", stdout=subprocess.DEVNULL)
    fingerprint = hashlib.sha256(files["age.pub"].encode()).hexdigest()
    print(f"Compare age.pub SHA-256 with the install console: {fingerprint}")
    run("git", "add", "--", destination)
    run("git", "--no-pager", "diff", "--cached", "--", destination)
    if not args.publish:
        if name not in check():
            raise ValueError("Fleet did not recognize the installation record.")
        print("Preview only. Run t3os-fleet enroll --publish to open the PR.")
        return
    title = f"Enroll {name} in the NixOS fleet"
    run("git", "commit", "-m", title, "--", destination)
    publish(
        repo,
        base,
        title,
        f"Add the public installer record for `{name}`.\n\n"
        f"Compare the SSH key, disk UUIDs, administrator and hardware with this device. "
        f"Verify age.pub SHA-256 independently at the console: {fingerprint}\n\n"
        "No deployment or credentials are included.",
        token_file=token,
        required_host=name,
        self_enrollment=True,
    )


def enroll(args):
    if is_agent():
        return self_enroll(args)
    if not args.repo:
        if not INSTALL_REPO.exists():
            raise ValueError(
                "Provide the fleet repository, e.g. t3os-fleet enroll OWNER/REPO."
            )
        args.repo = INSTALL_REPO.read_text().strip()
    name = args.host or socket.gethostname()
    if not HOST.fullmatch(name):
        raise ValueError("Use the hostname selected during installation.")
    if (args.address is not None or args.user is not None) and not args.host:
        raise ValueError("--address and --user require a remote hostname.")
    if args.user is not None and (
        not re.fullmatch(r"[a-z][a-z0-9_-]{0,30}", args.user)
        or args.user in ("root", "agent")
        or args.user.startswith("nixbld")
    ):
        raise ValueError("Use the human username selected during installation.")
    if args.address and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]*", args.address):
        raise ValueError("Expected a hostname or IP address.")
    remote = args.address or name + ".local"
    if args.user:
        remote = f"{args.user}@{remote}"
    token = None
    if (
        not args.host
        and INSTALL_REPO.is_file()
        and args.repo == INSTALL_REPO.read_text().strip()
        and (GITHUB / "enrollment").is_file()
    ):
        token = GITHUB / "enrollment"
    args.base = args.base or "main"
    checkout(args.repo, args.base, "enroll-" + name, token_file=token)
    destination = Path("hosts", name)
    if (
        destination.exists()
        or not Path("hosts").is_dir()
        or not Path("flake.nix").is_file()
    ):
        raise ValueError(
            "Expected a fleet repository with no existing entry for this hostname."
        )
    destination.mkdir()

    def read_record(filename):
        source = Path("/etc/nixos/hosts", name, filename)
        if args.host:
            data = run(
                "ssh", "-T", remote, "cat", str(source), stdout=subprocess.PIPE
            ).stdout
        else:
            data = source.read_text()
        if not data.strip() or "PRIVATE KEY" in data or "AGE-SECRET-KEY-" in data:
            raise ValueError(f"Refusing invalid enrollment file {filename}")
        return data

    for filename in RECORD_FILES:
        (destination / filename).write_text(read_record(filename))
    # Read only the known filtered report. Never follow arbitrary Nix
    # imports or open the host's full hardware inventory.
    if "./facter.json" in (destination / "default.nix").read_text():
        (destination / HARDWARE_REPORT).write_text(
            public_report(read_record(HARDWARE_REPORT))
        )
    run("ssh-keygen", "-lf", destination / "admin.pub")
    recipient = (destination / "age.pub").read_text().strip()
    if not re.fullmatch(r"age1[a-z0-9]+", recipient):
        raise ValueError("Invalid host age recipient.")
    run("age", "-r", recipient, input="", stdout=subprocess.DEVNULL)
    fingerprint = hashlib.sha256((destination / "age.pub").read_bytes()).hexdigest()
    print(f"Compare age.pub SHA-256 with the install console: {fingerprint}")
    run("git", "add", "--", destination)
    run("git", "--no-pager", "diff", "--cached", "--", destination)
    if getattr(args, "prepare", False):
        print(
            f"Staged for operator review in {Path.cwd()}. No evaluation or publication yet."
        )
        print(
            "Review local imports and hardware settings, then git add the intended files and run t3os-fleet check."
        )
        print(
            "Commit, push this branch and open a PR with gh pr create. Running enroll again would start over."
        )
        return
    if not args.publish:
        if name not in check():
            raise ValueError("The fleet inventory did not pick up the new host.")
        print("Preview only. Repeat enrollment with --publish to open a PR.")
        return
    title = f"Enroll {name} in the NixOS fleet"
    run("git", "commit", "-m", title, "--", destination)
    publish(
        args.repo,
        args.base,
        title,
        f"Add the public machine record for `{name}`.\n\n"
        f"Verify the username, SSH key, disk UUIDs and age recipient before approving.\n\n"
        f"age.pub SHA-256: {fingerprint}\n\nNo deployment was requested.",
        required_host=name,
        token_file=token,
    )
