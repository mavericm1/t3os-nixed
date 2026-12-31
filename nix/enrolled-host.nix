# The agent may add data for a new host. Executable configuration comes
# from the operator's locked OS input and any later operator-owned modules.
name: dir:
{
  config,
  lib,
  modulesPath,
  ...
}:
let
  layout = import ../installer/layout.nix;
  json = file: builtins.fromJSON (builtins.readFile (dir + "/${file}"));
  data = json "enrollment.json";
  hw = data.hardware;
  profiles = {
    "/profiles/qemu-guest.nix" = modulesPath + "/profiles/qemu-guest.nix";
    "/installer/scan/not-detected.nix" = modulesPath + "/installer/scan/not-detected.nix";
    "/hardware/network/broadcom-43xx.nix" = modulesPath + "/hardware/network/broadcom-43xx.nix";
  };
  exactKeys = attrs: keys: builtins.attrNames attrs == builtins.sort builtins.lessThan keys;
  modules = lib.types.listOf (lib.types.strMatching "[a-zA-Z0-9_][a-zA-Z0-9_+-]{0,63}");
  uuid = "/dev/disk/by-uuid/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";
  matches = pattern: value: builtins.isString value && builtins.match pattern value != null;
  validDisks =
    exactKeys hw.mounts (map (p: p.mount) layout)
    && lib.all (
      p:
      if p.mount == "/boot" then
        matches "/dev/disk/by-uuid/[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}" hw.mounts."/boot"
      else if hw.luks != { } then
        hw.mounts.${p.mount} == "/dev/mapper/${p.label}"
      else
        matches uuid hw.mounts.${p.mount}
    ) layout
    && (
      hw.luks == { }
      || exactKeys hw.luks (map (p: p.label) (builtins.filter (p: p.mount != "/boot") layout))
    )
    && lib.all (matches uuid) (builtins.attrValues hw.luks);
  keys = lib.filter (x: x != "") (lib.splitString "\n" (builtins.readFile (dir + "/admin.pub")));
  valid =
    exactKeys data [
      "version"
      "host"
      "adminUser"
      "tailscale"
      "xeDeviceIds"
      "hardware"
    ]
    && data.version == 1
    && data.host == name
    && matches "[a-z][a-z0-9_-]{0,30}" data.adminUser
    && !(builtins.elem data.adminUser [
      "root"
      "agent"
      "nobody"
    ])
    && !(lib.hasPrefix "nixbld" data.adminUser)
    && builtins.isBool data.tailscale
    && (lib.types.listOf (lib.types.strMatching "[0-9a-f]{4}")).check data.xeDeviceIds
    && exactKeys hw [
      "profiles"
      "mounts"
      "luks"
      "available"
      "initrd"
      "modules"
      "microcode"
      "intelNpu"
      "intel2200"
      "intel3945"
      "hyperv"
      "virtualbox"
      "parallels"
    ]
    && lib.all modules.check [
      hw.available
      hw.initrd
      hw.modules
    ]
    && lib.all (
      cpu:
      builtins.elem cpu [
        "amd"
        "intel"
      ]
    ) hw.microcode
    && lib.all (p: builtins.hasAttr p profiles) hw.profiles
    && validDisks
    && keys != [ ]
    && builtins.length keys <= 16
    && lib.all (matches "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}") keys
    && matches "age1[a-z0-9]+" (lib.removeSuffix "\n" (builtins.readFile (dir + "/age.pub")));
in
assert lib.assertMsg valid "Invalid installer enrollment data for ${name}.";
{
  imports = [ ../installer/machine.nix ] ++ map (p: profiles.${p}) hw.profiles;
  nixpkgs.hostPlatform = lib.mkDefault "x86_64-linux";
  hardware.facter.reportPath = dir + "/facter.json";
  networking.useDHCP = lib.mkDefault true;
  boot.initrd.availableKernelModules = hw.available;
  boot.initrd.kernelModules = hw.initrd;
  boot.kernelModules = hw.modules;
  boot.initrd.luks.devices = lib.mapAttrs (_: device: { inherit device; }) hw.luks;
  fileSystems = builtins.listToAttrs (
    map (
      p:
      lib.nameValuePair p.mount {
        device = hw.mounts.${p.mount};
        fsType = p.fs;
        options = lib.optional (p.mount == "/boot") "umask=0077";
      }
    ) layout
  );
  hardware.cpu.amd.updateMicrocode = lib.mkIf (builtins.elem "amd" hw.microcode) (
    lib.mkDefault config.hardware.enableRedistributableFirmware
  );
  hardware.cpu.intel.updateMicrocode = lib.mkIf (builtins.elem "intel" hw.microcode) (
    lib.mkDefault config.hardware.enableRedistributableFirmware
  );
  hardware.cpu.intel.npu.enable = lib.mkIf hw.intelNpu true;
  networking.enableIntel2200BGFirmware = lib.mkIf hw.intel2200 true;
  networking.enableIntel3945ABGFirmware = lib.mkIf hw.intel3945 true;
  virtualisation.hypervGuest.enable = lib.mkIf hw.hyperv true;
  virtualisation.virtualbox.guest.enable = lib.mkIf hw.virtualbox true;
  hardware.parallels.enable = lib.mkIf hw.parallels true;
  nixpkgs.config = lib.mkIf hw.parallels { allowUnfreePackages = [ "prl-tools" ]; };
  t3os.adminUser = data.adminUser;
  t3os.graphics.xeDeviceIds = lib.mkDefault data.xeDeviceIds;
  services.tailscale.enable = lib.mkDefault data.tailscale;
  users.users.${config.t3os.adminUser}.openssh.authorizedKeys.keys = keys;
  users.users.${config.t3os.user}.openssh.authorizedKeys.keys = keys;
  sops.age.keyFile = "/var/lib/sops-nix/key.txt";
  sops.age.sshKeyPaths = [ ];
  sops.gnupg.sshKeyPaths = [ ];
}
