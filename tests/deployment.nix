# Exercise real profile selection, activation, rollback and systemd-boot.
# Supply prebuilt VM generations instead of contacting a live GitHub fleet.
{ pkgs }:
let
  driver = "${pkgs.python3}/bin/python3 -Esu ${./deployment_vm.py} ${../nix/deployment}";
in
pkgs.testers.runNixOSTest {
  name = "t3os-reviewed-deployment";
  nodes.machine = { lib, ... }: {
    imports = [ ../nix/modules/deployment.nix ];
    # Isolate the deployment module from the workstation's large tool profile.
    options.t3os = {
      adminUser = lib.mkOption { default = "mira"; };
      fleet = lib.mkOption {
        default = {
          repository = "test-owner/fleet";
          baseBranch = "main";
          tokenFile = null;
        };
      };
      graphics = lib.mkOption {
        default = {
          xeDeviceIds = [ ];
          intelMedia = false;
        };
      };
    };
    config = {
      nix.enable = true;
      environment.systemPackages = [
        pkgs.gitMinimal
        pkgs.openssh
      ];
      system.switch.enable = true;
      virtualisation = {
        useBootLoader = true;
        useEFIBoot = true;
        memorySize = 3072;
        diskSize = 8192;
      };
      boot.loader.systemd-boot.enable = true;
      boot.loader.efi.canTouchEfiVariables = true;
      boot.loader.timeout = 1;
      services.openssh.enable = true;
      t3os.deployment = {
        mode = "automatic";
        approval = "ssh";
        signingKeys = [
          ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + lib.concatStrings (lib.replicate 43 "A"))
        ];
      };
      systemd.services.t3os-deploy.serviceConfig.ExecStart = lib.mkForce "${driver} pull";
      systemd.timers.t3os-deploy = {
        wantedBy = lib.mkForce [ ];
        timerConfig = {
          OnBootSec = lib.mkForce "1h";
          OnActiveSec = "2s";
          RandomizedDelaySec = lib.mkForce "0s";
        };
      };
      specialisation = {
        good.configuration.environment.etc."activated".text = "good";
        bad.configuration.t3os.deployment.extraHealthUnits = [ "missing-test.service" ];
        staged.configuration = {
          boot.kernelParams = [ "t3ostest=staged" ];
          environment.etc."activated".text = "staged";
        };
      };
    };
  };
  testScript = ''
    machine.start()
    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("sshd.service")
    machine.wait_for_unit("nix-daemon.socket")
    original = machine.succeed("readlink -e /run/current-system").strip()
    state = "/var/lib/t3os-deploy"
    profile = "/nix/var/nix/profiles/system"

    driver = "${driver}"
    machine.succeed(f"{driver} prepare")

    def candidate(variant: str) -> str:
        path = machine.succeed(f"readlink -e {original}/specialisation/{variant}").strip()
        machine.succeed(f"{driver} commit {path}")
        return path

    with subtest("A merged PR on an unprotected branch waits for a signature"):
        good = candidate("good")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed("journalctl -u t3os-deploy | grep 'Waiting for an SSH approval'")
        machine.succeed(f"test $(readlink -e /run/current-system) = {original}")
        machine.succeed(f"test ! -e {state}/last-signed.json")

    with subtest("A real timer picks up a signed Git tag and activates a healthy trial"):
        machine.succeed(f"{driver} sign")
        machine.succeed("systemctl start t3os-deploy.timer")
        machine.wait_until_succeeds(f"grep -q active {state}/status.json", timeout=90)
        machine.succeed("systemctl stop t3os-deploy.timer")
        machine.succeed(f"grep -q t3os/approvals {state}/last-signed.json")
        machine.succeed("grep -Fx good /etc/activated")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed(f"grep -q active {state}/status.json && test ! -e {state}/pending.json")

    with subtest("Unhealthy generation restores the previous live system"):
        candidate("bad")
        machine.succeed(f"{driver} sign")
        machine.fail("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")

    with subtest("A kernel change waits for a reboot and passes the boot verifier"):
        staged = candidate("staged")
        machine.succeed(f"{driver} sign")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {staged}")
        machine.succeed(f"grep -q staged {state}/pending.json")
        machine.shutdown()
        machine.start()
        machine.wait_for_unit("multi-user.target")
        machine.succeed("grep -q t3ostest=staged /proc/cmdline")
        machine.succeed("grep -Fx staged /etc/activated")
        machine.succeed(f"grep -q verified {state}/status.json && test ! -e {state}/pending.json")
  '';
}
