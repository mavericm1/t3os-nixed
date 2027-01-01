# Unprivileged per-agent X11 spaces with cgroup limits and 30-minute post-use cleanup.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os.spaces;
  agent = config.t3os.user;
  settings = {
    inherit (cfg)
      resolution
      maxSpaces
      maxWaiting
      displayBase
      memoryMax
      memorySwapMax
      tasksMax
      ;
    graceSeconds = cfg.graceMinutes * 60;
  };
  sessionHelper = pkgs.writeShellApplication {
    name = "t3os-space-session";
    runtimeInputs = with pkgs; [
      dbus
      openbox
      tigervnc
      xauth
      xdpyinfo
      xprop
      xsetroot
    ];
    text = ''
      export XDG_CONFIG_DIRS="${pkgs.openbox}/etc/xdg:/etc/xdg"
      exec dbus-run-session -- ${lib.getExe pkgs.python3} -BEsu ${../spaces}/daemon.py session "$@"
    '';
  };
  daemon = pkgs.writeShellApplication {
    name = "t3os-spaced";
    runtimeInputs = [ pkgs.systemd ];
    text = ''
      export T3OS_SPACE_SESSION=${lib.getExe sessionHelper}
      export T3OS_SPACE_BROWSER=${lib.getExe pkgs.chromium}
      exec ${lib.getExe pkgs.python3} -BEsu ${../spaces}/daemon.py "$@"
    '';
  };
  cli = pkgs.writeShellApplication {
    name = "t3os-space";
    runtimeInputs = with pkgs; [
      systemd
      tigervnc
    ];
    text = ''
      exec ${lib.getExe pkgs.python3} -BEs ${../spaces}/cli.py "$@"
    '';
  };
in
{
  options.t3os.spaces = {
    enable = lib.mkEnableOption "per-agent private X11 screens with post-use cleanup" // {
      default = true;
    };
    resolution = lib.mkOption {
      type = lib.types.strMatching "[1-9][0-9]{2,3}x[1-9][0-9]{2,3}";
      default = "1440x900";
      description = "Fixed virtual screen dimensions in pixels for each agent space.";
    };
    graceMinutes = lib.mkOption {
      type = lib.types.ints.positive;
      default = 30;
      description = "Minutes to retain a disconnected or idle space before stopping its slice and removing its ephemeral browser profile.";
    };
    maxSpaces = lib.mkOption {
      type = lib.types.ints.between 1 40;
      default = 40;
      description = "Maximum simultaneous per-agent X11 spaces.";
    };
    maxWaiting = lib.mkOption {
      type = lib.types.ints.between 1 40;
      default = 3;
      description = "Maximum disconnected spaces retained in the grace queue before evicting the oldest one.";
    };
    displayBase = lib.mkOption {
      type = lib.types.ints.between 100 200;
      default = 101;
      description = "First X11 display number allocated to per-agent spaces (kept disjoint from :90 and xvfb-run's :99).";
    };
    memoryMax = lib.mkOption {
      type = lib.types.strMatching "[1-9][0-9]*[KMG]";
      default = "6G";
      description = "Per-space systemd slice MemoryMax cap.";
    };
    memorySwapMax = lib.mkOption {
      type = lib.types.strMatching "(0|[1-9][0-9]*[KMG])";
      default = "1G";
      description = "Per-space systemd slice MemorySwapMax cap.";
    };
    aggregateMemoryMax = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "[1-9][0-9]*[KMG]");
      default = null;
      description = "Optional aggregate MemoryMax cap on the parent t3os-space.slice shared by all spaces.";
    };
    tasksMax = lib.mkOption {
      type = lib.types.ints.positive;
      default = 512;
      description = "Per-space systemd slice TasksMax limit.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = config.t3os.enable;
        message = "t3os.spaces requires t3os.enable = true.";
      }
      {
        assertion = cfg.maxWaiting <= cfg.maxSpaces;
        message = "t3os.spaces.maxWaiting must not exceed t3os.spaces.maxSpaces.";
      }
    ];

    environment.etc."t3os/spaces.json".text = builtins.toJSON settings;
    users.users.${agent}.packages = [ cli ];
    fonts.packages = [ pkgs.dejavu_fonts ];

    systemd.user.slices."t3os-space" = {
      description = "Aggregate slice for T3OS per-agent X11 spaces";
      sliceConfig = lib.optionalAttrs (cfg.aggregateMemoryMax != null) {
        MemoryMax = cfg.aggregateMemoryMax;
      };
    };

    systemd.user.units."t3os-space-.slice" = {
      overrideStrategy = "asDropin";
      text = ''
        [Slice]
        MemoryMax=${cfg.memoryMax}
        MemorySwapMax=${cfg.memorySwapMax}
        TasksMax=${toString cfg.tasksMax}
      '';
    };

    systemd.user.sockets.t3os-spaced = {
      description = "Control socket for T3OS per-agent X11 spaces";
      unitConfig.ConditionUser = agent;
      wantedBy = [ "sockets.target" ];
      socketConfig = {
        ListenStream = "%t/t3os-spaces/ctl.sock";
        SocketMode = "0600";
        DirectoryMode = "0700";
        Accept = false;
        RemoveOnStop = true;
      };
    };

    systemd.user.services.t3os-spaced = {
      description = "T3OS per-agent X11 screen manager";
      unitConfig.ConditionUser = agent;
      requires = [ "t3os-spaced.socket" ];
      after = [
        "t3os-spaced.socket"
        "systemd-tmpfiles-setup.service"
      ];
      restartTriggers = [ config.environment.etc."t3os/spaces.json".source ];
      environment = {
        T3OS_SPACE_APP_PATH = "%h/.local/bin:%h/.nix-profile/bin:/etc/profiles/per-user/%u/bin:/run/wrappers/bin:/run/current-system/sw/bin";
      };
      serviceConfig = {
        ExecStart = "${lib.getExe daemon} daemon";
        Restart = "on-failure";
        RestartSec = "3s";
        TimeoutStopSec = "30s";
        UMask = "0077";
        KillMode = "control-group";
        NoNewPrivileges = true;
      };
    };
  };
}
