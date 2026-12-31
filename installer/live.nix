{
  lib,
  pkgs,
  modulesPath,
  target,
  tailnetTarget,
  ...
}:
let
  source = import ../nix/source.nix lib;
  layout = import ./layout.nix;
  definitions = pkgs.linkFarm "t3os-repart" (
    lib.imap1 (i: p: {
      name = "${toString (10 * i)}-${p.label}.conf";
      path = pkgs.writeText "${p.label}.conf" (
        lib.generators.toINI { } {
          Partition = {
            Type = p.type;
            Label = p.label;
            Format = p.fs;
            SizeMinBytes = "${toString p.min}G";
            Weight = if p.mount == "/home" then 4000 else 1000;
          }
          // lib.optionalAttrs (p ? max) { SizeMaxBytes = "${toString p.max}G"; };
        }
      );
    }) layout
  );
  installer = pkgs.writeShellApplication {
    name = "t3os-install";
    runtimeInputs = with pkgs; [
      age
      coreutils
      openssh
      tailscale
      iproute2
      util-linux
      systemd
      dosfstools
      e2fsprogs
      xfsprogs
    ];
    text = ''
      exec ${pkgs.python3}/bin/python3 -I ${./install.py} \
        ${target} ${tailnetTarget} ${source} ${definitions} ${pkgs.writeText "layout.json" (builtins.toJSON layout)}
    '';
  };
in
{
  imports = [ (modulesPath + "/installer/cd-dvd/installation-cd-minimal.nix") ];
  networking.hostName = "t3os-live";
  services.openssh.enable = false;
  nix.settings.experimental-features = [
    "nix-command"
    "flakes"
  ];
  system.installer.channel.enable = false;
  nix.settings.flake-registry = "";
  programs.nix-ld.enable = true;
  environment.localBinInPath = true;

  boot.kernelParams = [
    "console=ttyS0,115200n8"
    "console=tty0"
  ];
  boot.loader.timeout = lib.mkForce 5;
  image.baseName = lib.mkForce "t3os-nixed-x86_64-linux";
  isoImage = {
    volumeID = "T3OS_NIXED";
    prependToMenuLabel = "T3OS Nixed • ";
    squashfsCompression = "zstd -Xcompression-level 6";
    storeContents = [
      target
      tailnetTarget
    ];
  };

  environment.systemPackages = [
    installer
    (lib.lowPrio (import ../nix/tools { inherit pkgs; }).portable)
  ];
  services.getty.helpLine = lib.mkForce ''
    T3OS Nixed | Live USB
    Try the tools with 't3os doctor' or read 't3os guide'.
    Run 'sudo t3os-install' to install to a blank internal disk (UEFI).
    Booting alone does not install anything. SSH is disabled on this USB.
  '';
}
