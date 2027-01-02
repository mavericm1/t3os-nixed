# Exercise real profile selection, activation, rollback and systemd-boot.
# Supply prebuilt VM generations instead of contacting a live GitHub fleet.
{ pkgs }:
let
  python = pkgs.python3.withPackages (p: [ p.pexpect ]);
  source = import ../nix/source.nix pkgs.lib;
  driver = "${python}/bin/python3 -Esu ${./deployment_vm.py} ${source}/nix/deployment";
  t3 = pkgs.writeScript "test-t3" ''
    #!${pkgs.python3}/bin/python3
    ${builtins.readFile ./t3_vm.py}
  '';
in
pkgs.testers.runNixOSTest {
  name = "t3os-reviewed-deployment";
  nodes.machine = { lib, ... }: {
    imports = [
      ../nix/modules/deployment.nix
      ../nix/modules/garbage-collection.nix
    ];
    # Isolate the deployment module from the workstation's large tool profile.
    options.t3os = {
      adminUser = lib.mkOption { default = "mira"; };
      user = lib.mkOption { default = "agent"; };
      server = lib.mkOption {
        default = {
          enable = true;
          autoUpdate = true;
        };
      };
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
      # The entire VM disk is 8 GiB. Keep low-space GC from collecting the
      # unreferenced timer probe before its scheduled 15-day deadline.
      nix.settings.min-free = 0;
      # Exercise the real timer on demand, only against the VM's disk.
      nix.gc.dates = "*-*-* *:*:00/5 UTC";
      systemd.timers.nix-gc = {
        wantedBy = lib.mkForce [ ];
        timerConfig.AccuracySec = "100ms";
      };
      environment.systemPackages = [
        pkgs.gitMinimal
        pkgs.openssh
      ];
      system.switch.enable = true;
      virtualisation = {
        useBootLoader = true;
        mountHostNixStore = false;
        useEFIBoot = true;
        memorySize = 3072;
        diskSize = 8192;
      };
      boot.loader.systemd-boot.enable = true;
      boot.loader.efi.canTouchEfiVariables = true;
      boot.loader.timeout = 1;
      services.openssh.enable = true;
      users.users.mira = {
        isNormalUser = true;
        extraGroups = [ "wheel" ];
      };
      users.users.agent = {
        isNormalUser = true;
        uid = 1001;
        linger = true;
      };
      environment.etc."t3os/server.json".text = builtins.toJSON {
        user = "agent";
        port = 3773;
        version = null;
        autoUpdate = true;
      };
      systemd.user.tmpfiles.users.agent.rules = [ "L+ %h/.local/bin/t3 - - - - ${t3}" ];
      systemd.user.services.t3os = {
        unitConfig.ConditionUser = "agent";
        wantedBy = [ "default.target" ];
        after = [ "systemd-tmpfiles-setup.service" ];
        environment.T3_TEST_SCHEMA = "${./t3_activity.sql}";
        serviceConfig.ExecStart = "%h/.local/bin/t3 serve";
      };
      users.users.other = {
        isNormalUser = true;
        extraGroups = [ "wheel" ];
      };
      security.sudo.wheelNeedsPassword = true;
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
          t3os.deployment.passwordlessCheck = false;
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

    def generations(path: str) -> list[int]:
        lines = machine.succeed(f"nix-env -p {path} --list-generations").splitlines()
        return [int(line.split()[0]) for line in lines]

    def unreferenced(name: str) -> str:
        path = machine.succeed(f"echo {name} > /tmp/{name} && nix-store --add /tmp/{name}").strip()
        machine.succeed(f"test -s {path}")
        return path

    with subtest("The collector keeps eight system generations and leaves other profiles alone"):
        other = "/nix/var/nix/profiles/per-user/root/test"
        machine.succeed("mkdir -p /nix/var/nix/profiles/per-user/root")
        alternate = machine.succeed(f"readlink -e {original}/specialisation/good").strip()
        for path in (profile, other):
            machine.succeed(f"""
                set -e
                for n in 1 2 3 4 5; do
                    nix-env -p {path} --set {alternate}
                    nix-env -p {path} --set {original}
                done
            """)
        before = generations(profile)
        untouched = generations(other)
        assert len(before) > 8 and len(untouched) > 8, (before, untouched)
        unused = unreferenced("unused-before-gc")
        machine.succeed("systemctl start nix-gc.timer")
        machine.wait_until_succeeds(f"test ! -e {unused} && test $(systemctl is-active nix-gc.service) = inactive", timeout=45)
        machine.succeed("systemctl stop nix-gc.timer")
        assert generations(profile) == before[-8:], generations(profile)
        assert generations(other) == untouched
        machine.succeed(f"test $(readlink -e {profile}) = {original}")

    with subtest("Another check on the same day skips collection"):
        first = int(machine.succeed("date -u +%s"))
        later = unreferenced("unused-after-gc")
        machine.succeed("systemctl start nix-gc.service")
        machine.succeed(f"test -e {later}")

    driver = "${driver}"
    machine.succeed(f"{driver} prepare")
    machine.succeed("install -d -m700 /root/.ssh && ssh-keygen -q -t ed25519 -N \"\" -f /root/.ssh/id_ed25519")
    machine.succeed("install -d -m700 -o mira /home/mira/.ssh && install -m600 -o mira /root/.ssh/id_ed25519.pub /home/mira/.ssh/authorized_keys")
    machine.succeed("echo 127.0.0.1 $(cat /etc/ssh/ssh_host_ed25519_key.pub) > /root/.ssh/known_hosts")

    def candidate(variant: str) -> str:
        path = machine.succeed(f"readlink -e {original}/specialisation/{variant}").strip()
        machine.succeed(f"{driver} commit {path}")
        return path

    with subtest("Only the administrator can queue a check and a paused timer stays paused"):
        check = "sudo -n /etc/t3os/check-now"
        machine.succeed("test -x /etc/t3os/check-now")
        assert machine.execute(f"runuser -u mira -- {check}")[0] == 20
        assert machine.execute(f"runuser -u mira -- {check} extra")[0] == 1
        assert machine.execute(f"runuser -u agent -- {check}")[0] == 1
        assert machine.execute(f"runuser -u other -- {check}")[0] == 1
        machine.fail("runuser -u mira -- sudo -n systemctl start --no-block t3os-deploy.service")
        machine.fail("runuser -u mira -- sudo -n true")
        machine.succeed(f"test ! -e {state}/status.json")

    with subtest("A merged PR on an unprotected branch waits for a signature"):
        good = candidate("good")
        machine.succeed(f"{driver} trigger paused")
        machine.fail("systemctl is-active t3os-deploy.timer")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed("journalctl -u t3os-deploy | grep 'Waiting for an SSH approval'")
        machine.succeed(f"test $(readlink -e /run/current-system) = {original}")
        machine.succeed(f"test ! -e {state}/last-signed.json")
        machine.succeed("grep -Fx 1.0.1 /home/agent/installed && grep -Fx 1.0.0 /home/agent/serving")

    with subtest("A real timer picks up a signed Git tag and activates a healthy trial"):
        machine.succeed(f"{driver} sign")
        machine.succeed("systemctl start t3os-deploy.timer")
        machine.wait_until_succeeds(f"grep -q active {state}/status.json", timeout=90)
        machine.succeed(f"grep -q t3os/approvals {state}/last-signed.json")
        machine.succeed("grep -Fx good /etc/activated")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed(f"grep -q active {state}/status.json && test ! -e {state}/pending.json")
        machine.wait_until_succeeds("test $(systemctl is-active t3os-deploy) = inactive", timeout=30)
        machine.succeed("grep -Fx 1.0.0 /home/agent/serving")

    with subtest("An SSH check at the same revision applies the idle T3 Code update once"):
        machine.succeed("runuser -u agent -- ${pkgs.python3}/bin/python3 -m sqlite3 /home/agent/.t3/userdata/statev2.sqlite 'DELETE FROM orchestration_v2_projection_runs'")
        machine.succeed(f"{driver} trigger now")
        machine.wait_until_succeeds("test $(systemctl is-active t3os-update) = activating", timeout=10)
        machine.succeed("systemctl start t3os-deploy")
        machine.wait_until_succeeds("journalctl -u t3os-update | grep '1.0.1 is responding'", timeout=60)
        machine.succeed("grep -Fx 1.0.1 /home/agent/serving")
        machine.succeed("test $(wc -l < /home/agent/starts) = 2")
        machine.succeed("journalctl -u t3os-deploy | grep 'already processed'")
        machine.succeed("test $(journalctl -u t3os-update | grep -c '1.0.1 is responding') = 1")

    with subtest("Unhealthy generation restores the previous live system"):
        candidate("bad")
        machine.succeed(f"{driver} sign")
        machine.fail("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {good}")
        machine.succeed("systemctl start t3os-deploy")
        machine.succeed(f"grep -q rolled-back {state}/status.json")

    with subtest("An immediate SSH check stages a kernel change before the next timer"):
        staged = candidate("staged")
        machine.succeed(f"{driver} sign")
        machine.succeed(f"{driver} trigger now")
        machine.wait_until_succeeds(f"grep -q staged {state}/pending.json", timeout=60)
        machine.succeed("systemctl is-active t3os-deploy.timer")
        machine.succeed(f"test $(readlink -e /run/current-system) = {good}")
        machine.succeed(f"test $(readlink -e {profile}) = {staged}")

    with subtest("A T3 Code failure leaves the staged OS transaction intact"):
        machine.wait_until_succeeds("test $(systemctl is-active t3os-deploy) = inactive", timeout=30)
        machine.succeed("touch /home/agent/offline && systemctl start t3os-deploy")
        machine.succeed("systemctl is-failed t3os-update")
        machine.succeed("journalctl -u t3os-update | grep 'Simulated release server outage'")
        machine.succeed(f"grep -q staged {state}/pending.json")
        machine.succeed(f"test $(readlink -e {profile}) = {staged}")

    with subtest("A kernel change waits for a reboot and passes the boot verifier"):
        machine.shutdown()
        machine.start()
        machine.wait_for_unit("multi-user.target")
        machine.succeed("grep -q t3ostest=staged /proc/cmdline")
        machine.succeed("grep -Fx staged /etc/activated")
        machine.succeed("test ! -e /etc/t3os/check-now")
        machine.succeed(f"grep -q verified {state}/status.json && test ! -e {state}/pending.json")

    with subtest("The 15-day interval survives a reboot and a staged update"):
        machine.succeed(f"date -u -s @{first + 14 * 86400}")
        machine.succeed("systemctl start nix-gc.service")
        machine.succeed(f"test -e {later}")
        machine.succeed(f"date -u -s @{first + 15 * 86400}")
        machine.succeed("systemctl start nix-gc.timer")
        machine.wait_until_succeeds(f"test ! -e {later}", timeout=30)
        machine.succeed(f"test $(readlink -e {profile}) = {staged}")
        assert len(generations(profile)) == 8
        assert generations(other) == untouched
  '';
}
