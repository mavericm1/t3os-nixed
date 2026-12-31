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
      atlas = { };
      nova = { lib, ... }: {
        nixpkgs.hostPlatform = lib.mkDefault "aarch64-linux";
        t3os.server.version = "0.1.18";
      };
    };
  };
in
assert !off.t3os.enable && !(off.users.users ? worker);
assert !(off.environment.etc ? "t3os/AGENTS.md");
assert !(off.systemd.user.services ? t3os);
assert on.users.users.worker.isNormalUser && on.networking.hostName == "existing";
assert !(on.users.users ? operator) && !on.services.openssh.enable;
assert !(on.systemd.user.services ? t3os);
assert !live.services.openssh.enable;
assert machine.security.sudo.wheelNeedsPassword;
assert !(builtins.elem "wheel" machine.users.users.agent.extraGroups);
assert !(builtins.elem "agent" machine.nix.settings.trusted-users);
assert !machine.services.openssh.settings.PasswordAuthentication;
assert machine.services.openssh.settings.PermitRootLogin == "no";
assert machine.systemd.user.services.t3os.unitConfig.ConditionUser == "agent";
assert lib.hasInfix "--host 127.0.0.1" machine.systemd.user.services.t3os.serviceConfig.ExecStart;
assert machine.programs.nix-ld.enable;
assert !machine.services.tailscale.enable;
assert fleet.atlas.pkgs.stdenv.hostPlatform.system == "x86_64-linux";
assert fleet.nova.pkgs.stdenv.hostPlatform.system == "aarch64-linux";
assert fleet.nova.config.networking.hostName == "nova";
assert fleet.nova.config.t3os.fleet.repository == "example-org/fleet";
assert
  (builtins.fromJSON fleet.nova.config.environment.etc."t3os/server.json".text).version == "0.1.18";
pkgs.runCommand "t3os-module-policy" { } ''touch "$out"''
