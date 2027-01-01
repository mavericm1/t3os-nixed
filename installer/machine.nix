# Kept with each machine record. It also applies to the prebuilt first generation.
{ config, lib, ... }:
{
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = false;
  # Older fleet snapshots predate t3os.gc and still import this machine record.
  boot.loader.systemd-boot.configurationLimit = lib.mkDefault (config.t3os.gc.keepGenerations or 8);
  zramSwap.enable = true;

  # Linux tailscaled has one operator. The human uses password-protected
  # sudo. Reapply on startup even when the USB could not reach the tailnet.
  services.tailscale.extraSetFlags = lib.mkIf config.services.tailscale.enable [
    "--operator=${config.t3os.user}"
  ];

  # Worktrees and caches share /home. T3 Code can keep writing when it fills up.
  systemd.tmpfiles.rules = [
    "d /var/lib/t3 0700 ${config.t3os.user} t3os-agent -"
    "L /home/${config.t3os.user}/.t3 - root root - /var/lib/t3"
  ];

  system.stateVersion = "26.11";
}
