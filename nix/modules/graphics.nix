{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os.graphics;
  ids = lib.unique cfg.xeDeviceIds;
  admin = config.t3os.adminUser;
  cards = config.hardware.facter.report.hardware.graphics_card or [ ];
  # Preserve working DRM modules, except when an operator selected Xe for
  # this PCI ID. Do not add arbitrary kernel modules from device metadata.
  drivers = lib.unique (
    lib.concatMap (
      card:
      if (card.vendor.hex or "") == "8086" && builtins.elem (card.device.hex or "") ids then
        [ "xe" ]
      else
        card.driver_modules or [ ]
    ) cards
  );
in
{
  options.t3os.graphics = {
    xeDeviceIds = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[0-9a-f]{4}");
      default = [ ];
      example = [ "46a6" ];
      description = "Intel PCI device IDs explicitly assigned to xe instead of i915. Affects all matching functions.";
    };
    intelMedia = lib.mkOption {
      type = lib.types.bool;
      default = pkgs.stdenv.hostPlatform.isx86_64;
      defaultText = lib.literalExpression "pkgs.stdenv.hostPlatform.isx86_64";
      description = "Include Intel VA-API and oneVPL drivers, including for headless and later attached GPUs.";
    };
  };

  config = {
    # The four offline first-boot systems and older enrolled hosts have no
    # report at evaluation time. Ship a working graphics stack in both cases.
    hardware.graphics.enable = lib.mkDefault true;
    hardware.graphics.extraPackages = lib.optionals cfg.intelMedia [
      pkgs.intel-media-driver
      pkgs.intel-vaapi-driver
      pkgs.vpl-gpu-rt
    ];
    environment.systemPackages = [
      (import ../hardware-tool.nix { inherit pkgs; })
      pkgs.pciutils
      pkgs.libva-utils
    ];
    users.groups.render.members = [ config.t3os.user ] ++ lib.optional (admin != null) admin;

    # Facter normally keys graphics off a monitor. A VF may have none.
    hardware.facter.detected.graphics.enable = lib.mkIf (cards != [ ]) (lib.mkDefault true);
    hardware.facter.detected.boot.graphics.kernelModules = lib.mkIf (cards != [ ]) (
      lib.mkDefault (
        lib.intersectLists [
          "i915"
          "xe"
          "amdgpu"
          "radeon"
          "bochs"
          "virtio_gpu"
          "qxl"
          "vmwgfx"
          "ast"
          "mgag200"
        ] drivers
      )
    );
    boot.kernelParams = lib.optionals (ids != [ ]) [
      "i915.force_probe=${lib.concatMapStringsSep "," (id: "!" + id) ids}"
      "xe.force_probe=${lib.concatStringsSep "," ids}"
    ];
    boot.kernelModules = lib.optional (ids != [ ]) "xe";
  };
}
