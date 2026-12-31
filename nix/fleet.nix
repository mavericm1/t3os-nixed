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
      (
        { config, ... }:
        let
          admin = config.t3os.adminUser;
          authorized = config.users.users.${admin}.openssh.authorizedKeys;
        in
        {
          assertions = [
            {
              assertion = admin != null && (authorized.keys != [ ] || authorized.keyFiles != [ ]);
              message = "Fleet host ${name} requires t3os.adminUser and an SSH public key for that user.";
            }
          ];
        }
      )
    ]
    ++ common
    ++ [ host ];
  }
) hosts
