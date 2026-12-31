# Project the installer's own nixos-generate-config output to data. Never
# evaluate Nix supplied by the proposing account to construct this record.
hardware:
let
  m = hardware {
    config.hardware.enableRedistributableFirmware = true;
    lib.mkDefault = x: x;
    pkgs = { };
    modulesPath = "";
  };
  devices = builtins.mapAttrs (_: v: v.device);
in
{
  profiles = m.imports;
  mounts = devices m.fileSystems;
  luks = devices (m.boot.initrd.luks.devices or { });
  available = m.boot.initrd.availableKernelModules;
  initrd = m.boot.initrd.kernelModules;
  modules = m.boot.kernelModules;
  microcode = builtins.filter (cpu: m.hardware.cpu.${cpu}.updateMicrocode or false) [
    "amd"
    "intel"
  ];
  intelNpu = m.hardware.cpu.intel.npu.enable or false;
  intel2200 = m.networking.enableIntel2200BGFirmware or false;
  intel3945 = m.networking.enableIntel3945ABGFirmware or false;
  hyperv = m.virtualisation.hypervGuest.enable or false;
  virtualbox = m.virtualisation.virtualbox.guest.enable or false;
  parallels = m.hardware.parallels.enable or false;
}
