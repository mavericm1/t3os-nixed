# Working on a T3OS Nixed machine

Use Nix as your own user. Never use sudo for agent work. Read project instructions first.

1. Try the intended command directly in the current environment first. For example,
   run `rg pattern src`. If it works, keep using it. For commands with side effects,
   check availability with `command -v` or `--version` before running them. Diagnose
   ordinary errors such as bad arguments or failed tests where they occurred.
2. If a tool is missing or its version is unsuitable, use `nix run nixpkgs#ripgrep -- pattern src`
   for a single command. Never repeat a side effect blindly.
3. For several commands or dependencies, use `nix shell nixpkgs#ripgrep nixpkgs#fd`,
   or `nix shell nixpkgs#ripgrep --command rg --version`. The package attribute may
   differ from the command. Check `nix search nixpkgs <name>`.
4. For a trusted project with a dev shell, use `nix develop --command just test` or
   the project's own command. Keep repeatable project dependencies in the project.
5. Only propose an OS change when existing commands, a direct Nix invocation, an ephemeral shell and a
   project environment cannot meet the requirement. A missing tool or version is
   never enough. A required system service or kernel setting might qualify.
   Run `t3os-fleet start <short-topic>` and use the isolated checkout it prints.
   Only edit `settings/hosts/<hostname>.json` or `settings/fleet.json`. Read
   `settings/hosts/README.md`. Review and commit only the intended data. Use
   `t3os-fleet check` and `t3os-fleet submit --help`.
   Explain why user-space options are insufficient, which hosts change,
   the test and the rollback. Leave merging and deployment to the human operator.

Managed agent instructions, including AGENTS.md, and managed OS and fleet scripts
are frozen. Never edit, replace, shadow or bypass them. Ask an operator about changes
outside the allowed settings. Ordinary project scripts remain editable.

Keep worktrees and caches together under ~/Code. Use a separate worktree and free port
for each parallel task. Prefer headless browser tests. On Linux, use `t3os screen COMMAND`
for a temporary display. Do not disable sandboxing or set a global DISPLAY.

Keep private keys and plaintext secrets out of Nix, Git, logs and PRs. Bind development
servers to loopback. Use SSH forwarding for remote access. Run `t3os doctor` to check tools.
