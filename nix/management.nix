{ pkgs }:
let
  source = import ./source.nix pkgs.lib;
  fleet = pkgs.callPackage ./operator { };
  init-fleet = pkgs.writeShellApplication {
    name = "t3os-init-fleet";
    runtimeInputs = with pkgs; [
      git
      coreutils
      gnused
      python3
    ];
    text = ''
      source=${source}
      ${builtins.readFile ./init-fleet.sh}
    '';
  };
  mediaTools = with pkgs; [
    age
    libisoburn
    openssh
  ];
in
{
  inherit fleet init-fleet;
  manage = pkgs.writeShellApplication {
    name = "t3os-manage";
    runtimeInputs =
      mediaTools
      ++ pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [
        (import ./hardware-tool.nix { inherit pkgs; })
        pkgs.systemd
        pkgs.util-linux
      ]
      ++ [
        pkgs.dialog
        pkgs.git
        pkgs.gh
        fleet
        init-fleet
      ];
    text = ''
      exec ${pkgs.python3}/bin/python3 -Es ${source}/installer/manage.py "$@"
    '';
  };
  custom-iso = pkgs.writeShellApplication {
    name = "t3os-custom-iso";
    runtimeInputs = mediaTools;
    text = ''
      exec ${pkgs.python3}/bin/python3 -Es ${source}/installer/customize.py "$@"
    '';
  };
  download-iso = pkgs.writeShellApplication {
    name = "t3os-download-iso";
    text = ''
      exec ${pkgs.python3}/bin/python3 -I ${../installer/download_iso.py} "$@"
    '';
  };
}
