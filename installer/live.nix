{
  lib,
  pkgs,
  modulesPath,
  targets,
  ...
}:
let
  source = import ../nix/source.nix lib;
  systems = lib.mapAttrs (_: target: target.system.build.toplevel) targets;
  reservedUsers = lib.unique (
    lib.concatMap (t: builtins.attrNames t.users.users) (builtins.attrValues targets)
  );
  layout = import ./layout.nix;
  definitions =
    encrypted:
    pkgs.linkFarm "t3os-repart" (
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
            // lib.optionalAttrs (p ? max) { SizeMaxBytes = "${toString p.max}G"; }
            // lib.optionalAttrs (encrypted && p.mount != "/boot") { Encrypt = "key-file"; };
          }
        );
      }) layout
    );
  manifest = pkgs.writeText "t3os-installer.json" (
    builtins.toJSON {
      inherit systems layout reservedUsers;
      adminUid = (import ../nix/account-ids.nix).admin;
      definitions = {
        plain = definitions false;
        encrypted = definitions true;
      };
    }
  );
  installer = pkgs.writeShellApplication {
    name = "t3os-install";
    runtimeInputs = with pkgs; [
      age
      nixos-facter
      kmod
      cryptsetup
      coreutils
      dialog
      networkmanager
      openssh
      sops
      tailscale
      iproute2
      util-linux
      systemd
      dosfstools
      e2fsprogs
      xfsprogs
    ];
    text = ''
      exec ${pkgs.python3}/bin/python3 -Es ${source}/installer/install.py ${manifest} "$@"
    '';
  };
in
{
  imports = [ (modulesPath + "/installer/cd-dvd/installation-cd-minimal.nix") ];
  networking.hostName = "t3os-live";
  services.openssh.enable = false;
  # Like the offline target, let udev detect the QEMU guest channel at boot.
  services.qemuGuest.enable = true;
  nix.settings.experimental-features = [
    "nix-command"
    "flakes"
  ];
  system.installer.channel.enable = false;
  nix.settings.flake-registry = "";
  programs.nix-ld.enable = true;
  environment.localBinInPath = true;
  # Make the same VA-API checks usable before committing to an installation.
  hardware.graphics = {
    enable = true;
    extraPackages = targets.plain.hardware.graphics.extraPackages;
  };
  users.groups.render.members = [ "nixos" ];

  boot.kernelParams = [
    "console=ttyS0,115200n8"
    "console=tty0"
  ];
  boot.loader.timeout = lib.mkForce 5;
  image.baseName = lib.mkForce "t3os-nixed-x86_64-linux";
  isoImage = {
    volumeID = "T3OS_NIXED";
    contents = [
      {
        source = pkgs.writeText "t3os-profile" (builtins.toJSON { version = 1; });
        target = "/t3os-profile";
      }
      # Keep the empty profile compatible with earlier customization tools.
      {
        source = pkgs.writeText "t3os-wifi-presets" "Supports encrypted Wi-Fi presets.\n";
        target = "/t3os-wifi-presets";
      }
    ];
    prependToMenuLabel = "T3OS Nixed • ";
    squashfsCompression = "zstd -Xcompression-level 6";
    storeContents = builtins.attrValues systems;
  };

  environment.systemPackages = [
    installer
    (import ../nix/hardware-tool.nix { inherit pkgs; })
    pkgs.pciutils
    pkgs.libva-utils
    (lib.lowPrio (import ../nix/tools { inherit pkgs; }).portable)
  ];
  services.getty.helpLine = lib.mkForce ''
    T3OS Nixed | Live USB
    Try the tools with 't3os doctor' or read 't3os guide'.
    Run 'sudo t3os-install' to choose a disk (UEFI) and set up optional Wi-Fi.
    Confirming installation erases the selected disk. Offline installs work too.
    Booting alone does not install anything. SSH is disabled on this USB.
  '';
}
