{
  config,
  lib,
  pkgs,
  ...
}:
let
  tools = import ../tools { inherit pkgs; };
in
{
  imports = [ ./host.nix ];

  t3os.enable = true;
  t3os.extraPackages = tools.workstation;
  users.users.operator = {
    isNormalUser = true;
    extraGroups = [ "wheel" ];
    packages = [
      (pkgs.callPackage ../operator { })
      pkgs.gh
      pkgs.git
    ];
  };
  security.sudo.wheelNeedsPassword = true;

  services.openssh = {
    enable = true;
    openFirewall = true;
    authorizedKeysInHomedir = false;
    settings = {
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitRootLogin = "no";
    };
  };
  networking.firewall.enable = true;
  # Use the pinned system registry even when the global registry is unreachable.
  nix.settings.flake-registry = lib.mkDefault "";
  networking.networkmanager.enable = lib.mkDefault true;
  networking.networkmanager.wifi.powersave = lib.mkDefault false;
  services.avahi = {
    enable = lib.mkDefault true;
    settings.publish = {
      disable-publishing = false;
      publish-addresses = true;
    };
  };

  # The hardware, boot loader, mounts and release of the original install belong to each host.
  hardware.enableRedistributableFirmware = lib.mkDefault true;
  boot.tmp.useTmpfs = lib.mkDefault false;
  boot.kernel.sysctl = {
    "kernel.panic" = lib.mkDefault 10;
    "kernel.panic_on_oops" = lib.mkDefault 1;
  };
  services.logind.settings.Login = {
    HandleLidSwitch = "ignore";
    HandleLidSwitchExternalPower = "ignore";
    IdleAction = "ignore";
  };
  systemd.sleep.settings.Sleep = {
    AllowSuspend = false;
    AllowHibernation = false;
    AllowHybridSleep = false;
    AllowSuspendThenHibernate = false;
  };
  systemd.user.settings.Manager.DefaultLimitNOFILE = "65536:1048576";
  systemd.settings.Manager = {
    RuntimeWatchdogSec = lib.mkDefault "30s";
    RebootWatchdogSec = lib.mkDefault "2min";
  };
  security.pam.loginLimits = [
    {
      domain = config.t3os.user;
      type = "soft";
      item = "nofile";
      value = "65536";
    }
    {
      domain = config.t3os.user;
      type = "hard";
      item = "nofile";
      value = "1048576";
    }
  ];
}
