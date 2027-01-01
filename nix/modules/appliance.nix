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
  imports = [
    ./host.nix
    ./admin.nix
    ./deployment.nix
    ./garbage-collection.nix
    ./github.nix
    ./graphics.nix
    ./spaces.nix
    ./streaming.nix
  ];

  t3os.enable = true;
  t3os.extraPackages = tools.workstation;
  security.sudo.wheelNeedsPassword = true;

  # The bootstrap and older hosts have no report. The NixOS module starts
  # qemu-ga only when the hypervisor presents org.qemu.guest_agent.0.
  services.qemuGuest.enable = lib.mkDefault (
    !(config.hardware.facter.report ? virtualisation)
    || config.hardware.facter.detected.virtualisation.qemu.enable
  );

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
