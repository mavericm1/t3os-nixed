{
  self,
  nixpkgs,
  pkgs,
}:
let
  inherit (pkgs) lib;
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
  machine = self.nixosConfigurations.bootstrap.config;
  live = self.nixosConfigurations.live.config;
  fleet = self.lib.mkFleet {
    common = [
      {
        t3os.fleet.repository = "example-org/fleet";
        system.stateVersion = "26.11";
      }
    ];
    hosts = {
      atlas.t3os.adminUser = "mira";
      nova = { lib, ... }: {
        nixpkgs.hostPlatform = lib.mkDefault "aarch64-linux";
        t3os.streaming.enable = false;
        t3os.adminUser = "dev-user";
        t3os.server.version = "0.1.18";
      };
    };
  };
in
assert !off.t3os.enable && !(off.users.users ? worker);
assert !(off.environment.etc ? "t3os/AGENTS.md");
assert !(off.systemd.user.services ? t3os);
assert on.users.users.worker.isNormalUser && on.networking.hostName == "existing";
assert on.users.users.worker.uid == null;
assert !(on.users.users ? operator) && !on.services.openssh.enable;
assert !(on.systemd.user.services ? t3os);
assert !live.services.openssh.enable;
assert machine.security.sudo.wheelNeedsPassword;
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
assert machine.systemd.services.t3os-sunshine.serviceConfig.User == "agent";
assert machine.systemd.services.t3os-sunshine.serviceConfig.PrivateDevices;
assert machine.systemd.services.t3os-sunshine.serviceConfig.NoNewPrivileges;
assert machine.systemd.services.t3os-sunshine.wantedBy == [ ];
assert !(builtins.elem 47990 machine.networking.firewall.interfaces.tailscale0.allowedTCPPorts);
assert !(builtins.elem 47989 machine.networking.firewall.allowedTCPPorts);
assert !(fleet.nova.config.systemd.services ? t3os-sunshine);
assert !machine.services.tailscale.enable;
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
