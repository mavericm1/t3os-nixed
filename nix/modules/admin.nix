{
  config,
  lib,
  pkgs,
  ...
}:
let
  name = config.t3os.adminUser;
  ids = import ../account-ids.nix;
  packages = [
    (pkgs.callPackage ../operator { })
    (import ../management.nix { inherit pkgs; }).manage
    pkgs.gh
    pkgs.git
  ];
in
{
  options.t3os.adminUser = lib.mkOption {
    type = lib.types.nullOr (lib.types.strMatching "[a-z][a-z0-9_-]{0,30}");
    example = "mira";
    description = "Human login with password-protected sudo. Only the prebuilt installer target uses null.";
  };

  config = {
    # The offline system is built before the login is known. The installer
    # creates it locally, then the host record declares it on the next rebuild.
    environment.systemPackages = lib.mkIf (name == null) packages;
    users.users = {
      ${config.t3os.user}.uid = ids.agent;
    }
    // lib.optionalAttrs (name != null) {
      ${name} = {
        uid = ids.admin;
        isNormalUser = true;
        extraGroups = [ "wheel" ];
        inherit packages;
      };
    };
    assertions = [
      {
        assertion =
          name == null || (name != "root" && name != config.t3os.user && !(lib.hasPrefix "nixbld" name));
        message = "Choose a separate human account for t3os.adminUser.";
      }
    ];
  };
}
