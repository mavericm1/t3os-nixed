{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os.deployment;
  fleet = config.t3os.fleet;
  enabled = cfg.mode != "manual";
  updateT3 = enabled && config.t3os.server.enable && config.t3os.server.autoUpdate;
  agent = config.users.users.${config.t3os.user};
  tools = import ../tools { inherit pkgs; };
  allowCheck = enabled && cfg.passwordlessCheck && config.security.sudo.enable;
  systemctl = "${config.systemd.package}/bin/systemctl";
  checkNow = pkgs.writeShellScript "t3os-check-now" ''
    # A paused timer must stay paused even when called outside the fleet CLI.
    [ "$#" -eq 0 ] || exit 1
    ${systemctl} is-active --quiet t3os-deploy.timer || exit 20
    exec ${systemctl} start --no-block t3os-deploy.service
  '';
  state = "t3os-deploy";
  # Compare stable configuration values, not per-generation /etc paths.
  rebootSettings = {
    inherit (config.boot) kernelModules blacklistedKernelModules extraModprobeConfig;
    inherit (config.t3os.graphics) xeDeviceIds intelMedia;
    inherit (config.hardware.graphics) enable;
    graphicsPackages = map toString config.hardware.graphics.extraPackages;
    loader = config.boot.loader.systemd-boot.enable;
  };
  policy = {
    inherit (cfg)
      mode
      approval
      approvers
      signingKeys
      tokenFile
      ;
    inherit (fleet) repository baseBranch;
    host = config.networking.hostName;
    healthUnits = lib.unique (
      [
        "sshd.service"
        "nix-daemon.socket"
      ]
      ++ lib.optional config.services.tailscale.enable "tailscaled.service"
      ++ cfg.extraHealthUnits
    );
    bootProfile = builtins.hashString "sha256" (builtins.toJSON rebootSettings);
  };
  common = {
    # Activation may change these very units. Finish the transaction on the
    # immutable program that started it, just like NixOS's nixos-upgrade.
    restartIfChanged = false;
    unitConfig.X-StopOnRemoval = false;
    environment = config.nix.envVars // {
      HOME = "/root";
      inherit (config.environment.sessionVariables) NIX_PATH;
    };
    path = [
      config.nix.package.out
      config.systemd.package
      pkgs.gitMinimal
      pkgs.openssh
      pkgs.gh
      pkgs.coreutils
      pkgs.gnugrep
      pkgs.util-linux
    ];
    serviceConfig = {
      Type = "oneshot";
      User = "root";
      StateDirectory = state;
      StateDirectoryMode = "0700";
      TimeoutStartSec = "2h";
    };
  };
  program = "${pkgs.python3}/bin/python3 -Esu ${../deployment}/deploy.py";
in
{
  options.t3os.deployment = {
    mode = lib.mkOption {
      type = lib.types.enum [
        "manual"
        "automatic"
        "next-boot"
      ];
      default = "manual";
      description = "Pull reviewed fleet merges. Automatic tests live when safe. Next-boot never switches live.";
    };
    approval = lib.mkOption {
      type = lib.types.enum [
        "github"
        "ssh"
      ];
      default = "github";
      description = "Require protected-branch review or an operator's SSH signature, in addition to a merged PR and successful fleet checks.";
    };
    signingKeys = lib.mkOption {
      type = lib.types.listOf (
        lib.types.strMatching "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}"
      );
      default = [ ];
      description = "Dedicated Ed25519 deployment public keys, without comments, trusted by this installed generation.";
    };
    approvers = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9-]{0,38}");
      default = [ ];
      description = "Independent GitHub users whose approval of the current PR head permits deployment.";
    };
    tokenFile = lib.mkOption {
      type = lib.types.strMatching "/run/secrets/[a-zA-Z0-9_-]+(/[a-zA-Z0-9_-]+)*";
      default = "/run/secrets/t3os-deploy";
      description = "Private root-only runtime file containing a dedicated read-only GitHub token.";
    };
    interval = lib.mkOption {
      type = lib.types.strMatching "[1-9][0-9]*(min|h|d)";
      default = "15min";
      description = "Time between checks for reviewed fleet changes, plus a random delay.";
    };
    passwordlessCheck = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Let the administrator queue a deployment check without a sudo password while the deployment timer is active.";
    };
    extraHealthUnits = lib.mkOption {
      type = lib.types.listOf (
        lib.types.strMatching "[a-zA-Z0-9][a-zA-Z0-9@_:+.-]*[.](service|socket|target|mount)"
      );
      default = [ ];
      description = "Extra mandatory systemd units to check before accepting a generation.";
    };
  };

  config = lib.mkIf (config.t3os.adminUser != null) {
    assertions = [
      {
        assertion = !enabled || fleet.repository != null;
        message = "Unattended T3OS deployments require a fleet repository.";
      }
      {
        assertion = !enabled || cfg.approval != "github" || cfg.approvers != [ ];
        message = "GitHub deployment approval requires trusted GitHub approvers.";
      }
      {
        assertion = !enabled || cfg.approval != "ssh" || cfg.signingKeys != [ ];
        message = "SSH deployment approval requires a trusted public signing key.";
      }
      {
        assertion = !enabled || cfg.tokenFile != fleet.tokenFile;
        message = "The deployment reader cannot share the agent proposal credential.";
      }
      {
        assertion = !enabled || !config.system.autoUpgrade.enable;
        message = "Choose a single automatic upgrade service for this machine.";
      }
      {
        assertion = !updateT3 || (agent.uid != null && agent.uid != 0);
        message = "Automatic T3 Code updates require a fixed non-root UID for the managed user.";
      }
    ];
    environment.etc."t3os/deployment.json".text = builtins.toJSON policy;
    environment.etc."t3os/check-now" = lib.mkIf allowCheck { source = checkNow; };
    security.sudo.extraRules = lib.mkIf allowCheck [
      {
        users = [ config.t3os.adminUser ];
        runAs = "root";
        commands = [
          {
            command = ''/etc/t3os/check-now ""'';
            options = [
              "NOPASSWD"
              "NOSETENV"
            ];
          }
        ];
      }
    ];
    systemd.timers.t3os-deploy = lib.mkIf enabled {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "5min";
        OnUnitInactiveSec = cfg.interval;
        RandomizedDelaySec = "2min";
      };
    };
    systemd.services.t3os-deploy = lib.mkIf enabled (
      lib.recursiveUpdate common {
        description = "Build a reviewed T3OS fleet revision for this machine";
        wants = [ "network-online.target" ];
        after = [
          "network-online.target"
          "sops-nix.service"
          "t3os-deploy-verify.service"
        ];
        onFailure = [ "t3os-deploy-verify.service" ];
        serviceConfig.ExecStart = "${program} pull";
        # Include successful no-op pulls. Wait for the single systemd job, but
        # never treat an application failure as an OS deployment failure.
        serviceConfig.ExecStartPost = lib.mkIf updateT3 "-${systemctl} start t3os-update.service";
      }
    );
    systemd.services.t3os-update = lib.mkIf updateT3 {
      description = "Update the managed T3 Code installation and restart when idle";
      # A concurrent activation must not interrupt the installer or start it again.
      restartIfChanged = false;
      unitConfig.X-StopOnRemoval = false;
      path = [ config.systemd.package ];
      environment = {
        HOME = agent.home;
        XDG_RUNTIME_DIR = "/run/user/${toString agent.uid}";
        T3CODE_TELEMETRY_ENABLED = "false";
      };
      serviceConfig = {
        Type = "oneshot";
        User = config.t3os.user;
        WorkingDirectory = agent.home;
        NoNewPrivileges = true;
        UMask = "0077";
        TimeoutStartSec = "20min";
        ExecStart = "${pkgs.python3}/bin/python3 -Iu ${../deployment/update_t3.py} ${lib.getExe tools.installT3}";
      };
    };
    # A staged generation can itself turn automatic updates off. Keep the
    # boot verifier available in manual mode. It never fetches a revision.
    systemd.services.t3os-deploy-verify = lib.recursiveUpdate common {
      description = "Check a staged T3OS generation or recover an interrupted switch";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ] ++ policy.healthUnits;
      unitConfig.ConditionPathExists = "/var/lib/${state}/pending.json";
      serviceConfig.ExecStart = "${program} verify";
    };
  };
}
