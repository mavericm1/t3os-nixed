{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os;
  tools = import ../tools { inherit pkgs; };
  agent = config.users.users.${cfg.user};
  home = agent.home;
  # A read-only target alone still allows replacement of the link or its parent.
  # Sticky, root-owned directories protect the managed names. A private group
  # lets the account create, edit and delete its own files alongside them.
  protectedDir = path: "d ${home}${path} 1770 root t3os-agent -";
  instruction = path: "L+ ${home}/${path} - root root - /etc/t3os/AGENTS.md";
  baseGuide = ../tools/AGENTS.md;
  additions = builtins.filter (text: lib.trim text != "") (
    map builtins.readFile cfg.agentInstructionFiles
  );
in
{
  options.t3os = {
    enable = lib.mkEnableOption "a dedicated, unprivileged T3OS agent account and toolset";
    user = lib.mkOption {
      type = lib.types.strMatching "[a-z_][a-z0-9_-]*";
      default = "agent";
      description = "Normal, non-administrator account for agents, worktrees and T3 Code.";
    };
    extraPackages = lib.mkOption {
      type = lib.types.listOf lib.types.package;
      default = [ ];
      description = "Additional packages for the agent account, e.g. pkgs.claude-code.";
    };
    agentInstructionFiles = lib.mkOption {
      type = lib.types.listOf lib.types.path;
      default = [ ];
      description = "Operator Markdown files to append to the managed T3OS instructions, in order.";
    };
    fleet = {
      repository = lib.mkOption {
        type = lib.types.nullOr (lib.types.strMatching "[a-zA-Z0-9-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*");
        default = null;
        description = "GitHub owner/repository for agent proposals. Null disables system configuration.";
      };
      baseBranch = lib.mkOption {
        type = lib.types.str;
        default = "main";
        description = "Reviewed fleet branch to target in GitHub.";
      };
      tokenFile = lib.mkOption {
        type = lib.types.nullOr (
          lib.types.strMatching "/run/secrets/([a-zA-Z0-9_-]+/)*[a-zA-Z0-9_-][a-zA-Z0-9_.-]*"
        );
        default = null;
        description = "Runtime file for a repository-scoped proposal token, or null to use gh auth.";
      };
    };
    server = {
      enable = lib.mkEnableOption "a persistent loopback T3 Code server" // {
        default = true;
      };
      version = lib.mkOption {
        type = lib.types.nullOr (lib.types.strMatching "[0-9]+[.][0-9]+[.][0-9]+(-[a-zA-Z0-9.-]+)?");
        default = null;
        description = "Exact upstream T3 CLI version, or null to follow stable.";
      };
      autoUpdate = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Update T3 Code after successful fleet deployment checks and restart only when idle.";
      };
      port = lib.mkOption {
        type = lib.types.port;
        default = 3773;
        description = "Local port for T3 Code. Forward it via SSH.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion =
          cfg.user != "root"
          && !(builtins.elem "wheel" agent.extraGroups)
          && agent.group != "wheel"
          && !(builtins.elem cfg.user config.users.groups.wheel.members)
          && !(lib.any (name: builtins.elem name config.nix.settings.trusted-users) (
            [
              cfg.user
              "*"
            ]
            ++ map (group: "@${group}") ([ agent.group ] ++ agent.extraGroups)
          ));
        message = "t3os.user must be a dedicated account outside wheel and Nix trusted-users.";
      }
      {
        assertion = home == "/home/${cfg.user}";
        message = "t3os.user requires its own dedicated /home/<name>.";
      }
    ];

    nix.settings.experimental-features = [
      "nix-command"
      "flakes"
    ];
    users.groups.t3os-agent = { };
    users.users.${cfg.user} = {
      isNormalUser = true;
      group = "t3os-agent";
      createHome = false; # Created by tmpfiles with the protected directories below.
      shell = pkgs.bashInteractive;
      linger = true;
      packages = [ tools.portable ] ++ cfg.extraPackages;
    };

    environment.etc."t3os/AGENTS.md".source =
      if additions == [ ] then
        baseGuide
      else
        builtins.toFile "AGENTS.md" (
          lib.concatMapStringsSep "\n\n" (lib.removeSuffix "\n") (
            [ (builtins.readFile baseGuide) ] ++ additions
          )
          + "\n"
        );
    environment.etc."t3os/agent".text = cfg.user + "\n";
    environment.etc."t3os/fleet.json" = lib.mkIf (cfg.fleet.repository != null) {
      text = builtins.toJSON cfg.fleet;
    };
    environment.etc."t3os/server.json" = lib.mkIf cfg.server.enable {
      text = builtins.toJSON {
        inherit (cfg) user;
        inherit (cfg.server) port version autoUpdate;
      };
    };
    systemd.tmpfiles.rules =
      map protectedDir [
        ""
        "/.codex"
        "/.claude"
        "/.config"
        "/.config/opencode"
      ]
      ++ map instruction [
        "AGENTS.md"
        ".codex/AGENTS.md"
        ".codex/AGENTS.override.md"
        ".claude/CLAUDE.md"
        ".config/opencode/AGENTS.md"
      ];
    systemd.user.tmpfiles.users.${cfg.user}.rules = [ "d %h/Code 0750 - - -" ];

    # The vendor's unmodified Linux binary needs the standard dynamic loader.
    programs.nix-ld.enable = lib.mkIf cfg.server.enable true;
    environment.localBinInPath = lib.mkIf cfg.server.enable true;
    systemd.user.services.t3os = lib.mkIf cfg.server.enable {
      description = "T3 Code for ${cfg.user}";
      # A new pin or store path must not interrupt work during a live switch.
      restartIfChanged = false;
      unitConfig.ConditionUser = cfg.user;
      wantedBy = [ "default.target" ];
      after = [ "systemd-tmpfiles-setup.service" ];
      environment = {
        PATH = lib.mkForce "%h/.local/bin:%h/.nix-profile/bin:/etc/profiles/per-user/%u/bin:/run/wrappers/bin:/run/current-system/sw/bin";
        T3CODE_TELEMETRY_ENABLED = "false";
        T3CODE_VERSION = lib.mkIf (cfg.server.version != null) cfg.server.version;
        T3CODE_BROWSER_PATH = "${pkgs.chromium}/bin/chromium";
      };
      serviceConfig = {
        WorkingDirectory = "%h";
        ExecStartPre = "${lib.getExe tools.installT3} --ensure";
        TimeoutStartSec = "15min";
        ExecStart = "%h/.local/bin/t3 serve --no-browser --host 127.0.0.1 --port ${toString cfg.server.port}";
        Restart = "on-failure";
        RestartSec = 60;
        UMask = "0077";
        # The foreground CLI prints pairing links to stdout.
        StandardOutput = "null";
        StandardError = "journal";
      };
    };
  };
}
