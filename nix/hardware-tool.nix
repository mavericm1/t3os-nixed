{ pkgs }:
pkgs.writeShellApplication {
  name = "t3os-hardware";
  runtimeInputs = with pkgs; [
    ffmpeg
    nixos-facter
    kmod
    systemd
  ];
  text = ''
    exec ${pkgs.python3}/bin/python3 -I ${../installer/hardware.py} "$@"
  '';
}
