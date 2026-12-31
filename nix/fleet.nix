{ nixpkgs, sops-nix }:
{
  hosts,
  common ? [ ],
  specialArgs ? { },
}:
# Inventory values are ordinary NixOS modules. Use imports for roles and hardware.
builtins.mapAttrs (
  name: host:
  nixpkgs.lib.nixosSystem {
    inherit specialArgs;
    modules = [
      ./modules/appliance.nix
      sops-nix.nixosModules.sops
      {
        networking.hostName = name;
        nixpkgs.hostPlatform = nixpkgs.lib.mkOptionDefault "x86_64-linux";
      }
      ({ config, ... }: {
        assertions = [
          {
            assertion =
              config.users.users.operator.openssh.authorizedKeys.keys != [ ]
              || config.users.users.operator.openssh.authorizedKeys.keyFiles != [ ];
            message = "Fleet host ${name} requires at least one SSH public key for operator.";
          }
        ];
      })
    ]
    ++ common
    ++ [ host ];
  }
) hosts
