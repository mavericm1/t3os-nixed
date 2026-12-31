# Dedicated, unprivileged X11 desktop. It never captures a physical seat.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os.streaming;
  agent = config.t3os.user;
  home = "/home/${agent}";
  display = ":90";
  runtime = "/run/t3os-sunshine";
  pulseSocket = "${runtime}/pulse/native";
  terminal = "${pkgs.xterm}/bin/xterm -fa 'DejaVu Sans Mono' -fs 12 -bg '#101722' -fg '#e1ebf6'";
  browser = "${lib.getExe pkgs.chromium} --no-first-run --disable-gpu --user-data-dir=${home}/.local/state/t3os-stream-browser";
  # Sunshine launches a program directly. Let a store script preserve each
  # command's argument boundaries, including the font name and browser URL.
  launchApp = name: command: {
    inherit name;
    cmd = toString (
      pkgs.writeShellScript "t3os-stream-app" ''
        exec ${command}
      ''
    );
    working-dir = home;
  };
  apps = [
    { name = "Desktop"; }
    (launchApp "Terminal" "${terminal} -fullscreen")
    (launchApp "Chromium" "${browser} --start-maximized")
  ]
  ++ lib.optional config.t3os.server.enable (
    launchApp "T3 Code" "${browser} --app=http://127.0.0.1:${toString config.t3os.server.port} --start-maximized"
  )
  ++ map (app: launchApp app.name app.cmd) cfg.extraApps;
  catalog = pkgs.writeText "t3os-apps.json" (
    builtins.toJSON {
      inherit apps;
      env = { };
    }
  );
  # Leave audio_sink unset. When Moonlight mutes host playback, Sunshine
  # moves clients to its own virtual sink and must capture its monitor.
  settings = pkgs.writeText "t3os-sunshine.conf" ''
    file_apps = ${catalog}
    capture = x11
    sw_preset = ultrafast
    sw_tune = zerolatency
    controller = disabled
    system_tray = disabled
    upnp = disabled
    lan_encryption_mode = 2
    wan_encryption_mode = 2
  '';
  panel = pkgs.writeText "t3os-panel" ''
    rounded = 0
    background_color = #182536 100
    rounded = 4
    background_color = #2e455c 100
    panel_items = PPTC
    panel_position = bottom center horizontal
    panel_background_id = 1
    panel_size = 100% 40
    panel_padding = 12 5 10
    disable_transparency = 1
    taskbar_mode = single_desktop
    task_icon = 0
    task_text = 1
    task_font = DejaVu Sans 10
    task_font_color = #c0d2e2 100
    task_active_background_id = 2
    task_active_font_color = #ffffff 100
    task_maximum_size = 260 30
    button = new
    button_text = + Terminal
    button_font = DejaVu Sans Bold 10
    button_font_color = #7ae7c8 100
    button_padding = 8 0 0
    button_lclick_command = ${terminal}
    button = new
    button_text = Browser
    button_font = DejaVu Sans 10
    button_font_color = #b8dbff 100
    button_padding = 8 0 0
    button_lclick_command = ${browser}
    time1_format = %H:%M
    time1_font = DejaVu Sans Mono 11
    clock_font_color = #e1ebf6 100
    clock_padding = 8 0
  '';
  initialTerminal = pkgs.writeShellScript "t3os-terminal" ''
    exec ${terminal} -T 'T3OS Nixed' -geometry 104x30+64+64
  '';
  access = pkgs.writeShellApplication {
    name = "t3os-stream-access";
    runtimeInputs = [ pkgs.tigervnc ];
    text = ''
      exec ${lib.getExe pkgs.python3} -BEs ${../streaming}/access.py "$@"
    '';
  };
  launch = pkgs.writeShellApplication {
    name = "t3os-stream";
    runtimeInputs = with pkgs; [
      dbus
      iproute2
      openbox
      pulseaudio
      systemd
      tigervnc
      tint2
      xauth
      xdpyinfo
      xdotool
      xprop
      xsetroot
    ];
    text = ''
      # dbus-daemon would otherwise tell systemd the entire desktop was
      # ready as soon as its bus came up, before even starting Xvnc.
      export T3OS_NOTIFY_SOCKET="$NOTIFY_SOCKET"
      unset NOTIFY_SOCKET
      encoder=(encoder=software)
      ${lib.optionalString cfg.hardwareEncoding ''
        if device=$(${lib.getExe (import ../hardware-tool.nix { inherit pkgs; })} --sunshine-device) \
          && [[ "$device" =~ ^/dev/dri/renderD[0-9]+$ ]]; then
          encoder=(encoder=vaapi "adapter_name=$device")
        fi
      ''}
      echo "Sunshine encoder preference: ''${encoder[*]}"
      exec dbus-run-session -- ${lib.getExe pkgs.python3} -BEsu ${../streaming}/session.py \
        ${panel} ${initialTerminal} ${lib.getExe pkgs.sunshine} ${settings} "''${encoder[@]}"
    '';
  };
  attach = pkgs.writeShellApplication {
    name = "t3os-desktop";
    text = ''
      if (( $# == 0 )); then
        echo 'Usage: t3os desktop COMMAND [ARG...]' >&2
        exit 2
      fi
      export DISPLAY=${display} XAUTHORITY=${runtime}/Xauthority
      export PULSE_SERVER=unix:${pulseSocket}
      if [[ "$(id -un)" != ${lib.escapeShellArg agent} || ! -r "$XAUTHORITY" ]]; then
        echo 'Have the administrator start the shared desktop in t3os-manage, then run this as ${agent}.' >&2
        exit 1
      fi
      exec "$@"
    '';
  };
in
{
  options.t3os.streaming = {
    enable = lib.mkEnableOption "the shared TigerVNC and Sunshine desktop and Moonlight client" // {
      default = true;
    };
    autoStart = lib.mkEnableOption "start the shared desktop on boot" // {
      default = true;
    };
    hardwareEncoding =
      lib.mkEnableOption "prefer a working VA-API H.264 encoder, with software fallback"
      // {
        default = true;
      };
    resolution = lib.mkOption {
      type = lib.types.strMatching "[1-9][0-9]{2,3}x[1-9][0-9]{2,3}";
      default = "1920x1080";
      description = "Fixed desktop dimensions in pixels. VNC resize requests are ignored.";
    };
    interfaces = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[A-Za-z0-9_.-]+");
      default = [ "tailscale0" ];
      description = "Trusted interfaces for VNC, Moonlight and the Sunshine pairing console. Use an empty list for local access only.";
    };
    extraApps = lib.mkOption {
      type = lib.types.listOf (
        lib.types.submodule {
          options = {
            name = lib.mkOption { type = lib.types.str; };
            cmd = lib.mkOption { type = lib.types.str; };
          };
        }
      );
      default = [ ];
      description = "Additional Sunshine launch commands, run as the agent in the same desktop.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.interfaces == [ ] || config.networking.firewall.enable;
        message = "The shared desktop requires the NixOS firewall for remote access.";
      }
    ];
    environment.systemPackages = [
      pkgs.moonlight-qt
      access
    ];
    users.users.${agent}.packages = [ attach ];
    environment.etc."t3os/streaming.json".text = builtins.toJSON {
      inherit (cfg)
        interfaces
        resolution
        hardwareEncoding
        autoStart
        ;
      apps = map (app: app.name) apps;
    };
    fonts.packages = [ pkgs.dejavu_fonts ];
    networking.firewall.interfaces = lib.genAttrs cfg.interfaces (_: {
      # Direct TigerVNC, GameStream and HTTPS pairing on trusted links only.
      allowedTCPPorts = [
        5900
        47984
        47989
        47990
        48010
      ];
      allowedUDPPorts = [
        47998
        47999
        48000
        48002
        48010
      ];
    });
    systemd.services.t3os-sunshine = {
      description = "T3OS shared agent desktop for TigerVNC and Moonlight";
      wantedBy = lib.optional cfg.autoStart "multi-user.target";
      # The supervisor reads resolution and trusted links from this file.
      # Apply fleet changes even if the launcher itself stays identical.
      restartTriggers = [ config.environment.etc."t3os/streaming.json".source ];
      after = [
        "systemd-tmpfiles-setup.service"
        "network.target"
      ];
      environment = {
        HOME = home;
        XDG_RUNTIME_DIR = runtime;
        XDG_CONFIG_DIRS = "${pkgs.openbox}/etc/xdg:/etc/xdg";
        DISPLAY = display;
        XAUTHORITY = "${runtime}/Xauthority";
        PULSE_SERVER = "unix:${pulseSocket}";
        XDG_SESSION_TYPE = "x11";
        PATH = lib.mkForce "${home}/.local/bin:/etc/profiles/per-user/${agent}/bin:/run/current-system/sw/bin:/run/wrappers/bin";
      };
      serviceConfig = {
        User = agent;
        WorkingDirectory = home;
        RuntimeDirectory = "t3os-sunshine";
        RuntimeDirectoryMode = "0700";
        StateDirectory = "t3os-streaming";
        StateDirectoryMode = "0700";
        Type = "notify";
        NotifyAccess = "all";
        ExecStart = lib.getExe launch;
        Restart = "on-failure";
        RestartSec = "3s";
        TimeoutStartSec = "90s";
        UMask = "0077";
        # Keep XTest and Xvnc for input and capture. Bind only DRM render
        # nodes into the private /dev, never card*, input or uinput devices.
        PrivateDevices = true;
        BindPaths = lib.optionals cfg.hardwareEncoding (
          lib.genList (i: "-/dev/dri/renderD${toString (128 + i)}") 64
        );
        DeviceAllow = lib.optional cfg.hardwareEncoding "char-drm rw";
        PrivateTmp = true;
        NoNewPrivileges = true;
        KillMode = "control-group";
        TimeoutStopSec = "15s";
      };
    };
  };
}
