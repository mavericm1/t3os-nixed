{ nixpkgs, sops-nix }:
{
  hosts,
  common ? [ ],
  specialArgs ? { },
  # Existing fleets already pass ./common.nix. Discover their instructions
  # without requiring a new fleet flake when the OS input is updated.
  instructionsDir ?
    let
      file = nixpkgs.lib.findFirst (
        entry: builtins.isPath entry && builtins.baseNameOf entry == "common.nix"
      ) null common;
    in
    if file == null then null else builtins.dirOf file + "/instructions",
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
        t3os.agentInstructionFiles = nixpkgs.lib.optionals (instructionsDir != null) (
          builtins.filter builtins.pathExists [
            (instructionsDir + "/fleet.md")
            (instructionsDir + "/hosts/${name}.md")
          ]
        );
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
