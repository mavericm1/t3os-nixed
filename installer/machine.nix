# Kept with each machine record. It also applies to the prebuilt first generation.
{ config, ... }:
{
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = false;
  boot.loader.systemd-boot.configurationLimit = 8;
  zramSwap.enable = true;

  # Worktrees and caches share /home. T3 Code can keep writing when it fills up.
  systemd.tmpfiles.rules = [
    "d /var/lib/t3 0700 ${config.t3os.user} t3os-agent -"
    "L /home/${config.t3os.user}/.t3 - root root - /var/lib/t3"
  ];

  system.stateVersion = "26.11";
}
