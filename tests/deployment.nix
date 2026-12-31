# Exercise real profile selection, activation, rollback and systemd-boot.
# Supply prebuilt VM generations instead of contacting a live GitHub fleet.
{ pkgs }:
let
  driver = pkgs.writeText "test-reviewed-input.py" ''
    import sys
    from pathlib import Path
    sys.path.insert(0, "${../nix/deployment}")
    import activate, deploy
    from approved import Revision

    commit, target = Path("/run/test-input").read_text().split()
    class Reviewed:
        def __init__(self, config, root):
            pass
        def tip(self):
            return commit
        def approved(self, revision):
            return Revision(commit, "a"*40, 1, "b"*40)
        def checkout(self, approved, dest):
            pass

    deploy.GitHub = Reviewed
    deploy.build = lambda *args: activate.generation(target)
    deploy.main("pull")
  '';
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
        approvers = [ "test-admin" ];
      };
      systemd.services.t3os-deploy.serviceConfig.ExecStart =
        lib.mkForce "${pkgs.python3}/bin/python3 -Esu ${driver}";
      systemd.timers.t3os-deploy.timerConfig.OnBootSec = lib.mkForce "1h";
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

    def candidate(rev: str, variant: str) -> str:
        path = machine.succeed(f"readlink -e {original}/specialisation/{variant}").strip()
        machine.succeed(f"echo '{rev * 40} {path}' > /run/test-input")
        return path

    with subtest("A successful trial becomes the boot default"):
        good = candidate("1", "good")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed("grep -Fx good /etc/activated")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed(f"grep -q active {state}/status.json && test ! -e {state}/pending.json")

    with subtest("Unhealthy generation restores the previous live system"):
        candidate("2", "bad")
        machine.fail("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")

    with subtest("A kernel change waits for a reboot and passes the boot verifier"):
        staged = candidate("3", "staged")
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
