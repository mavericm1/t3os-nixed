{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.t3os.gc;
  # Calendar day-of-month steps restart each month. Check the last success
  # on disk instead so reboots and the duration of a run don't shift the day.
  due = pkgs.writeShellScript "nix-gc-due" ''
    set -eu
    stamp="$STATE_DIRECTORY/last-success"
    [[ -e "$stamp" ]] || exit 0
    now=$(${pkgs.coreutils}/bin/date +%s)
    last=$(${pkgs.coreutils}/bin/stat -c %Y "$stamp")
    (( now / 86400 - last / 86400 >= ${toString cfg.intervalDays} ))
  '';
in
{
  options.t3os.gc = {
    intervalDays = lib.mkOption {
      type = lib.types.ints.positive;
      default = 15;
      description = "UTC days between successful automatic Nix garbage collections.";
    };
    keepGenerations = lib.mkOption {
      type = lib.types.ints.positive;
      default = 8;
      description = "Number of system profile generations to keep, including the current one.";
    };
  };

  config.nix.gc = {
    automatic = lib.mkDefault config.nix.enable;
    dates = lib.mkDefault "03:15 UTC";
  };

  # Prune only the system profile. NixOS then runs nix-collect-garbage,
  # which respects user profiles and the deployment service's rollback root.
  config.systemd.services.nix-gc = lib.mkIf config.nix.gc.automatic {
    serviceConfig = {
      StateDirectory = "t3os-nix-gc";
      ExecCondition = due;
    };
    preStart = ''
      ${config.nix.package.out}/bin/nix-env --profile /nix/var/nix/profiles/system \
        --delete-generations +${toString cfg.keepGenerations}
    '';
    postStart = ''
      ${pkgs.coreutils}/bin/touch "$STATE_DIRECTORY/last-success"
    '';
  };
}
