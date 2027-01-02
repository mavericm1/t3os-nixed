{
  self,
  nixpkgs,
  pkgs,
}:
let
  inherit (pkgs) lib;
  testSigner = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + lib.concatStrings (lib.replicate 43 "A");
  existing =
    enable:
    (nixpkgs.lib.nixosSystem {
      modules = [
        self.nixosModules.default
        {
          nixpkgs.hostPlatform = "x86_64-linux";
          networking.hostName = "existing";
          system.stateVersion = "26.11";
          t3os = {
            inherit enable;
            user = "worker";
            server.enable = false;
          };
        }
      ];
    }).config;
  off = existing false;
  on = existing true;
  customSpaces =
    (nixpkgs.lib.nixosSystem {
      modules = [
        self.nixosModules.appliance
        {
          nixpkgs.hostPlatform = "x86_64-linux";
          networking.hostName = "spaces-only";
          system.stateVersion = "26.11";
          t3os = {
            adminUser = "mira";
            user = "worker";
            streaming.enable = false;
            spaces.enable = true;
          };
        }
      ];
    }).config;
  machine = self.nixosConfigurations.bootstrap.config;
  live = self.nixosConfigurations.live.config;
  targets = self.nixosConfigurations.live._module.specialArgs.targets;
  fleet = self.lib.mkFleet {
    common = [
      {
        t3os.fleet.repository = "example-org/fleet";
        system.stateVersion = "26.11";
      }
    ];
    hosts = {
      atlas = {
        t3os.adminUser = "mira";
        t3os.deployment = {
          mode = "automatic";
          approvers = [ "test-admin" ];
          extraHealthUnits = [ "example.service" ];
        };
        t3os.graphics.xeDeviceIds = [ "46a6" ];
        hardware.facter.report = {
          virtualisation = "kvm";
          hardware.graphics_card = [
            {
              vendor.hex = "1234";
              device.hex = "1111";
              driver_modules = [ "bochs" ];
            }
            {
              vendor.hex = "8086";
              device.hex = "46a6";
              driver_modules = [ "i915" ];
            }
          ];
        };
      };
      bare = {
        t3os.adminUser = "mira";
        nix.gc.automatic = false;
        t3os.streaming = {
          hardwareEncoding = false;
          autoStart = false;
          interfaces = [ ];
          resolution = "1600x900";
        };
        t3os.spaces = {
          graceMinutes = 15;
          maxWaiting = 2;
          memoryMax = "4G";
          memorySwapMax = "512M";
          aggregateMemoryMax = "8G";
        };
        hardware.facter.report = {
          virtualisation = "none";
          hardware.cpu = [ { vendor_name = "GenuineIntel"; } ];
          hardware.graphics_card = [
            {
              vendor.hex = "8086";
              device.hex = "46a6";
              driver_modules = [ "i915" ];
            }
          ];
        };
      };
      nova = { lib, ... }: {
        imports = [ ../installer/machine.nix ];
        nixpkgs.hostPlatform = lib.mkDefault "aarch64-linux";
        nix.settings = {
          min-free = 1073741824;
          max-free = 2147483648;
          min-free-check-interval = 10;
        };
        t3os.gc = {
          intervalDays = 7;
          keepGenerations = 4;
        };
        t3os.streaming.enable = false;
        t3os.spaces.enable = false;
        t3os.adminUser = "dev-user";
        t3os.deployment = {
          mode = "next-boot";
          approval = "ssh";
          signingKeys = [ testSigner ];
        };
        t3os.server.version = "0.1.18";
      };
    };
  };
  atlas = fleet.atlas.config;
  withoutUpdate =
    server: (fleet.atlas.extendModules { modules = [ { t3os.server = server; } ]; }).config;
  signed = builtins.fromJSON fleet.nova.config.environment.etc."t3os/deployment.json".text;
  bare = fleet.bare.config;
  sunshine = machine.systemd.services.t3os-sunshine.serviceConfig;
  desktop = builtins.fromJSON machine.environment.etc."t3os/streaming.json".text;
  spaces = builtins.fromJSON machine.environment.etc."t3os/spaces.json".text;
  bareSpaces = builtins.fromJSON bare.environment.etc."t3os/spaces.json".text;
  streamingTCP = [
    5900
    47984
    47989
    47990
    48010
  ];
  streamingUDP = [
    47998
    47999
    48000
    48002
    48010
  ];
  firewall = machine.networking.firewall;
in
assert !off.t3os.enable && !(off.users.users ? worker);
assert !(off.environment.etc ? "t3os/AGENTS.md");
assert !(off.systemd.user.services ? t3os);
assert on.users.users.worker.isNormalUser && on.networking.hostName == "existing";
assert on.users.users.worker.uid == null;
assert !on.hardware.graphics.enable && !on.services.qemuGuest.enable;
assert !(on.users.users ? operator) && !on.services.openssh.enable;
assert !(on.systemd.user.services ? t3os);
assert !live.services.openssh.enable && live.services.qemuGuest.enable;
assert !off.nix.gc.automatic && !on.nix.gc.automatic && !live.nix.gc.automatic;
assert lib.all (
  host:
  host.nix.gc.automatic
  && host.nix.settings.min-free == 8589934592
  && host.nix.settings.max-free == 12884901888
  && host.nix.settings.min-free-check-interval == 5
  && host.nix.gc.options == ""
  && host.t3os.gc.intervalDays == 15
  && host.t3os.gc.keepGenerations == 8
  && builtins.elem "timers.target" host.systemd.timers.nix-gc.wantedBy
  && host.systemd.timers.nix-gc.timerConfig.Persistent
  && host.systemd.timers.nix-gc.timerConfig.OnCalendar == [ "03:15 UTC" ]
) (lib.attrValues targets ++ [ atlas ]);
assert lib.all (host: !(host.nix.settings ? min-free)) [
  off
  on
  live
  bare
];
assert fleet.nova.config.nix.settings.min-free == 1073741824;
assert fleet.nova.config.nix.settings.max-free == 2147483648;
assert fleet.nova.config.nix.settings.min-free-check-interval == 10;
assert machine.boot.loader.systemd-boot.configurationLimit == machine.t3os.gc.keepGenerations;
assert !(bare.systemd.timers ? nix-gc) && bare.systemd.services.nix-gc.preStart == "";
assert
  fleet.nova.config.t3os.gc.intervalDays == 7 && fleet.nova.config.t3os.gc.keepGenerations == 4;
assert fleet.nova.config.boot.loader.systemd-boot.configurationLimit == 4;
assert machine.security.sudo.wheelNeedsPassword;
assert !(machine.systemd.timers ? t3os-deploy);
assert !(machine.environment.etc ? "t3os/check-now");
assert !(on.systemd.services ? t3os-deploy-verify);
assert !(bare.systemd.timers ? t3os-deploy);
assert !(bare.environment.etc ? "t3os/check-now");
assert bare.t3os.deployment.mode == "manual";
assert atlas.environment.etc ? "t3os/check-now" && atlas.security.sudo.wheelNeedsPassword;
assert fleet.nova.config.environment.etc ? "t3os/check-now";
assert atlas.systemd.services.t3os-deploy.serviceConfig.User == "root";
assert atlas.systemd.services.t3os-deploy.restartIfChanged == false;
assert atlas.systemd.timers.t3os-deploy.timerConfig.OnUnitInactiveSec == "15min";
assert !atlas.systemd.user.services.t3os.restartIfChanged;
assert lib.all
  (
    host:
    lib.hasSuffix " start t3os-update.service" host.systemd.services.t3os-deploy.serviceConfig.ExecStartPost
    && !(host.systemd.services.t3os-deploy-verify.serviceConfig ? ExecStartPost)
    && host.systemd.services.t3os-update.serviceConfig.User == host.t3os.user
    && host.systemd.services.t3os-update.serviceConfig.NoNewPrivileges
    && !host.systemd.services.t3os-update.restartIfChanged
    && !host.systemd.services.t3os-update.unitConfig.X-StopOnRemoval
    && host.systemd.services.t3os-update.environment.XDG_RUNTIME_DIR == "/run/user/1001"
  )
  [
    atlas
    fleet.nova.config
  ];
assert !(bare.systemd.services ? t3os-update);
assert lib.all
  (
    host:
    !(host.systemd.services ? t3os-update)
    && !(host.systemd.services.t3os-deploy.serviceConfig ? ExecStartPost)
  )
  [
    (withoutUpdate { enable = false; })
    (withoutUpdate { autoUpdate = false; })
  ];
assert fleet.nova.config.systemd.timers ? t3os-deploy;
assert signed.approval == "ssh" && signed.signingKeys == [ testSigner ] && signed.approvers == [ ];
assert atlas.t3os.deployment.approval == "github" && atlas.t3os.deployment.signingKeys == [ ];
assert
  (builtins.fromJSON atlas.environment.etc."t3os/deployment.json".text).healthUnits == [
    "sshd.service"
    "nix-daemon.socket"
    "example.service"
  ];
assert !(builtins.fromJSON atlas.environment.etc."t3os/fleet.json".text ? deployment);
assert machine.t3os.adminUser == null && !(machine.users.users ? operator);
assert machine.users.users.agent.uid == 1001;
assert lib.all (u: u.uid != 1000) (builtins.attrValues machine.users.users);
assert !(builtins.elem "wheel" machine.users.users.agent.extraGroups);
assert !(builtins.elem "agent" machine.nix.settings.trusted-users);
assert !machine.services.openssh.settings.PasswordAuthentication;
assert machine.services.openssh.settings.PermitRootLogin == "no";
assert machine.systemd.user.services.t3os.unitConfig.ConditionUser == "agent";
assert lib.hasInfix "--host 127.0.0.1" machine.systemd.user.services.t3os.serviceConfig.ExecStart;
assert machine.programs.nix-ld.enable;
assert machine.services.qemuGuest.enable && machine.hardware.graphics.enable;
assert builtins.elem "agent" machine.users.groups.render.members;
assert lib.all (p: builtins.elem p machine.hardware.graphics.extraPackages) [
  pkgs.intel-media-driver
  pkgs.vpl-gpu-rt
];
assert atlas.services.qemuGuest.enable && !bare.services.qemuGuest.enable;
assert builtins.elem "mira" atlas.users.groups.render.members;
assert builtins.elem "bochs" atlas.boot.initrd.kernelModules;
assert builtins.elem "xe" atlas.boot.initrd.kernelModules;
assert !(builtins.elem "i915" atlas.boot.initrd.kernelModules);
assert builtins.elem "i915.force_probe=!46a6" atlas.boot.kernelParams;
assert builtins.elem "xe.force_probe=46a6" atlas.boot.kernelParams;
assert builtins.elem "i915" bare.boot.initrd.kernelModules;
assert
  !(lib.any (lib.hasInfix "force_probe") (bare.boot.kernelParams ++ machine.boot.kernelParams));
assert !(fleet.nova.config.t3os.graphics.intelMedia);
assert sunshine.DeviceAllow == [ "char-drm rw" ];
assert builtins.elem "-/dev/dri/renderD129" sunshine.BindPaths;
assert lib.all (lib.hasPrefix "-/dev/dri/renderD") sunshine.BindPaths;
assert bare.systemd.services.t3os-sunshine.serviceConfig.BindPaths == [ ];
assert machine.systemd.services.t3os-sunshine.serviceConfig.User == "agent";
assert machine.systemd.services.t3os-sunshine.serviceConfig.PrivateDevices;
assert machine.systemd.services.t3os-sunshine.serviceConfig.NoNewPrivileges;
assert sunshine.StateDirectoryMode == "0700" && sunshine.UMask == "0077";
assert sunshine.Type == "notify" && sunshine.Restart == "on-failure";
assert machine.systemd.services.t3os-sunshine.wantedBy == [ "multi-user.target" ];
assert builtins.elem machine.environment.etc."t3os/streaming.json".source
  machine.systemd.services.t3os-sunshine.restartTriggers;
assert desktop.autoStart && desktop.interfaces == [ "tailscale0" ];
assert desktop.resolution == "1920x1080";
assert
  desktop.apps == [
    "Desktop"
    "Terminal"
    "Chromium"
    "T3 Code"
  ];
assert firewall.enable;
assert lib.all (
  port: builtins.elem port firewall.interfaces.tailscale0.allowedTCPPorts
) streamingTCP;
assert lib.all (
  port: builtins.elem port firewall.interfaces.tailscale0.allowedUDPPorts
) streamingUDP;
assert lib.intersectLists streamingTCP firewall.allowedTCPPorts == [ ];
assert lib.intersectLists streamingUDP firewall.allowedUDPPorts == [ ];
assert bare.systemd.services.t3os-sunshine.wantedBy == [ ];
assert (builtins.fromJSON bare.environment.etc."t3os/streaming.json".text).resolution == "1600x900";
assert lib.all (
  rule:
  lib.intersectLists streamingTCP rule.allowedTCPPorts == [ ]
  && lib.intersectLists streamingUDP rule.allowedUDPPorts == [ ]
) (builtins.attrValues bare.networking.firewall.interfaces);
assert !(fleet.nova.config.systemd.services ? t3os-sunshine);
assert !(fleet.nova.config.environment.etc ? "t3os/streaming.json");
assert !(off.systemd.user.services ? t3os-spaced) && !(on.systemd.user.services ? t3os-spaced);
assert !(live.systemd.user.services ? t3os-spaced);
assert !(fleet.nova.config.systemd.user.services ? t3os-spaced);
assert !(fleet.nova.config.systemd.user.sockets ? t3os-spaced);
assert !(fleet.nova.config.environment.etc ? "t3os/spaces.json");
assert customSpaces.t3os.spaces.enable && !customSpaces.t3os.streaming.enable;
assert customSpaces.systemd.user.sockets.t3os-spaced.unitConfig.ConditionUser == "worker";
assert customSpaces.systemd.user.services.t3os-spaced.unitConfig.ConditionUser == "worker";
assert lib.any (p: p.name == "t3os-space") customSpaces.users.users.worker.packages;
assert customSpaces.networking.firewall.allowedTCPPorts == [ 22 ];
assert customSpaces.networking.firewall.interfaces == { };
assert machine.t3os.spaces.enable;
assert machine.systemd.user.sockets.t3os-spaced.unitConfig.ConditionUser == "agent";
assert machine.systemd.user.sockets.t3os-spaced.socketConfig.ListenStream == "%t/t3os-spaces/ctl.sock";
assert machine.systemd.user.sockets.t3os-spaced.socketConfig.SocketMode == "0600";
assert machine.systemd.user.sockets.t3os-spaced.socketConfig.DirectoryMode == "0700";
assert machine.systemd.user.services.t3os-spaced.unitConfig.ConditionUser == "agent";
assert machine.systemd.user.services.t3os-spaced.serviceConfig.NoNewPrivileges;
assert machine.systemd.user.units."t3os-space-.slice".overrideStrategy == "asDropin";
assert lib.hasInfix "MemoryMax=6G" machine.systemd.user.units."t3os-space-.slice".text;
assert lib.hasInfix "MemorySwapMax=1G" machine.systemd.user.units."t3os-space-.slice".text;
assert spaces.resolution == "1440x900" && spaces.graceSeconds == 1800;
assert spaces.maxSpaces == 40 && spaces.maxWaiting == 3 && spaces.displayBase == 101;
assert bareSpaces.graceSeconds == 900 && bareSpaces.maxWaiting == 2;
assert bareSpaces.memoryMax == "4G" && bareSpaces.memorySwapMax == "512M";
assert bare.systemd.user.slices."t3os-space".sliceConfig.MemoryMax == "8G";
assert !machine.boot.tmp.useTmpfs && !machine.boot.tmp.cleanOnBoot;
assert !(lib.any (lib.hasInfix " /tmp ") machine.systemd.tmpfiles.rules);
assert builtins.elem "systemd-tmpfiles-clean.timer" machine.systemd.additionalUpstreamSystemUnits;
assert !machine.services.tailscale.enable;
assert machine.services.tailscale.extraSetFlags == [ ];
assert !(machine.systemd.services ? tailscaled-set);
assert lib.all
  (
    target:
    target.services.tailscale.extraSetFlags == [ "--operator=agent" ]
    && target.systemd.services ? tailscaled-set
    && target.security.sudo.wheelNeedsPassword
  )
  [
    targets.plain-tailnet
    targets.encrypted-tailnet
  ];
assert fleet.atlas.pkgs.stdenv.hostPlatform.system == "x86_64-linux";
assert fleet.atlas.config.users.users.mira.isNormalUser;
assert fleet.atlas.config.users.users.mira.uid == 1000;
assert fleet.atlas.config.users.users.agent.uid == 1001;
assert builtins.elem "wheel" fleet.atlas.config.users.users.mira.extraGroups;
assert !(fleet.atlas.config.users.users ? operator);
assert !(fleet.nova.config.users.users ? mira);
assert builtins.elem "wheel" fleet.nova.config.users.users.dev-user.extraGroups;
assert fleet.nova.config.users.users.dev-user.uid == 1000;
assert fleet.nova.pkgs.stdenv.hostPlatform.system == "aarch64-linux";
assert fleet.nova.config.networking.hostName == "nova";
assert fleet.nova.config.t3os.fleet.repository == "example-org/fleet";
assert
  (builtins.fromJSON fleet.nova.config.environment.etc."t3os/server.json".text).version == "0.1.18";
pkgs.runCommand "t3os-module-policy" { } ''touch "$out"''
