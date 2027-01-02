# Exercise per-agent X11 spaces (lifecycle, cgroup limits, Unix-only VNC,
# detached apps & Chromium isolation, cross-namespace viewing from t3os-sunshine,
# post-use cleanup) and verify inherited NixOS /tmp 10-day aging.
{ pkgs }:
pkgs.testers.runNixOSTest {
  name = "t3os-spaces-and-tmp-cleanup";
  nodes.machine = { lib, ... }: {
    imports = [
      ../nix/modules/host.nix
      ../nix/modules/spaces.nix
      ../nix/modules/streaming.nix
    ];

    networking.hostName = "spaces-vm";
    networking.firewall.enable = true;
    boot.tmp.useTmpfs = false;
    system.stateVersion = "26.11";

    t3os = {
      enable = true;
      server.enable = false;
      agentInstructionFiles = [
        (builtins.toFile "fleet.md" "Fleet instruction for the test VM.")
        (builtins.toFile "spaces-vm.md" "Host instruction for the test VM.")
      ];
      streaming = {
        enable = true;
        autoStart = true;
        hardwareEncoding = false;
        interfaces = [ ];
      };
      spaces = {
        enable = true;
        maxWaiting = 2;
        memoryMax = "2G";
        memorySwapMax = "512M";
        aggregateMemoryMax = "3G";
        tasksMax = 256;
      };
    };

    # Keep grace short for fast expiry checks while fixture spaces stay explicitly held
    # during earlier subtests so slower builders cannot flake.
    systemd.user.services.t3os-spaced.environment.T3OS_SPACES_GRACE_SECONDS = "6";

    users.users.other.isNormalUser = true;
    environment.systemPackages = with pkgs; [
      iproute2
      procps
      xdpyinfo
      xprop
    ];

    virtualisation = {
      memorySize = 2048;
      diskSize = 4096;
    };
  };

  testScript = ''
    import json
    import shlex
    import time

    machine.start()
    machine.wait_for_unit("multi-user.target")
    machine.wait_for_unit("t3os-sunshine.service")

    uid = machine.succeed("id -u agent").strip()
    agent_path = "/etc/profiles/per-user/agent/bin:/run/current-system/sw/bin"
    user_env = f"PATH={agent_path} XDG_RUNTIME_DIR=/run/user/{uid} DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"

    def agent(cmd: str) -> str:
        status, out = machine.execute(f"runuser -u agent -- env {user_env} bash -lc {shlex.quote(cmd)}")
        if status != 0:
            logs = machine.execute(
                f"runuser -u agent -- env {user_env} journalctl --user --no-pager -n 80"
            )[1]
            raise AssertionError(f"Command failed ({status}): {cmd}\nOutput:\n{out}\nUser journal:\n{logs}")
        return out

    def agent_json(cmd: str):
        return json.loads(agent(cmd))

    with subtest("The managed guide and all protected home links agree"):
        agent("""
            set -eu
            guide=/etc/t3os/AGENTS.md
            grep -Fx 'Fleet instruction for the test VM.' "$guide"
            grep -Fx 'Host instruction for the test VM.' "$guide"
            for file in ~/AGENTS.md ~/.codex/AGENTS{,.override}.md ~/.claude/CLAUDE.md ~/.config/opencode/AGENTS.md; do
                test "$(readlink "$file")" = "$guide"
                test ! -w "$file"
            done
            t3os guide | cmp - "$guide"
        """)

    def tcp_listeners() -> set[str]:
        out = machine.succeed("ss -Htlpn")
        return {line.split()[3] for line in out.splitlines() if len(line.split()) >= 4}

    machine.wait_until_succeeds(
        f"runuser -u agent -- env {user_env} systemctl --user is-active t3os-spaced.socket",
        timeout=30,
    )

    listeners_before = tcp_listeners()

    with subtest("Socket activation allocates two isolated spaces with no new TCP listeners"):
        # Hold both fixture spaces so slow builders cannot expire them mid-subtest.
        agent("t3os space hold --key session-a --label 'Agent A' --json </dev/null >/tmp/hold-a.json 2>/tmp/hold-a.err & echo $! >/tmp/hold-a.pid")
        agent("t3os space hold --key session-b --label 'Agent B' --json </dev/null >/tmp/hold-b.json 2>/tmp/hold-b.err & echo $! >/tmp/hold-b.pid")
        machine.wait_until_succeeds("test -s /tmp/hold-a.json && test -s /tmp/hold-b.json", timeout=30)
        a = json.loads(machine.succeed("cat /tmp/hold-a.json").splitlines()[0])
        b = json.loads(machine.succeed("cat /tmp/hold-b.json").splitlines()[0])
        assert {a["slot"], b["slot"]} == {1, 2}, (a, b)
        assert a["display"] != b["display"] and ":90" not in (a["display"], b["display"]), (a, b)
        assert a["xauthority"] != b["xauthority"]
        assert a["profile_dir"] != b["profile_dir"]
        assert a["view_socket"].startswith(f"/run/user/{uid}/t3os-spaces/spaces/"), a
        assert a["profile_dir"].startswith("/home/agent/.cache/t3os/spaces/"), a

        # Verify restrictive permissions on control socket, space runtime dir, Xauthority, and viewer socket.
        assert machine.succeed(f"stat -c %a /run/user/{uid}/t3os-spaces").strip() == "700"
        assert machine.succeed(f"stat -c %a /run/user/{uid}/t3os-spaces/ctl.sock").strip() == "600"
        assert machine.succeed(f"stat -c %a {a['xauthority']}").strip() == "600"
        assert machine.succeed(f"stat -c %a {a['view_socket']}").strip() == "600"

        # Both displays answer authenticated xdpyinfo, reject wrong Xauthority, and run Openbox.
        for item, other in ((a, b), (b, a)):
            agent(f"DISPLAY={item['display']} XAUTHORITY={item['xauthority']} xdpyinfo >/dev/null")
            machine.fail(
                f"runuser -u agent -- env {user_env} DISPLAY={item['display']} "
                f"XAUTHORITY={other['xauthority']} xdpyinfo >/dev/null 2>&1"
            )
            wm_id = agent(
                f"DISPLAY={item['display']} XAUTHORITY={item['xauthority']} xprop -root _NET_SUPPORTING_WM_CHECK"
            ).split()[-1]
            wm = agent(
                f"DISPLAY={item['display']} XAUTHORITY={item['xauthority']} xprop -id {wm_id} _NET_WM_NAME"
            )
            assert '"Openbox"' in wm, wm

        # No new TCP listeners (including X11 :6101+ or RFB :6001+) were added.
        assert tcp_listeners() == listeners_before, (listeners_before, tcp_listeners())

        # Another local user cannot access the control or viewer socket.
        machine.fail(f"runuser -u other -- test -r /run/user/{uid}/t3os-spaces/ctl.sock")
        machine.fail(f"runuser -u other -- test -r {a['view_socket']}")

    with subtest("Slice cgroup limits, literal exec arguments, detached run, and Chromium launch work"):
        slice_a = a["slice"]
        mem_max = agent(f"systemctl --user show {slice_a} -p MemoryMax --value").strip()
        swap_max = agent(f"systemctl --user show {slice_a} -p MemorySwapMax --value").strip()
        tasks_max = agent(f"systemctl --user show {slice_a} -p TasksMax --value").strip()
        agg_max = agent("systemctl --user show t3os-space.slice -p MemoryMax --value").strip()
        assert mem_max == str(2 * 1024**3), mem_max
        assert swap_max == str(512 * 1024**2), swap_max
        assert tasks_max == "256", tasks_max
        assert agg_max == str(3 * 1024**3), agg_max

        cgroup = agent("t3os space exec --key session-a -- cat /proc/self/cgroup")
        assert slice_a in cgroup, cgroup

        # Foreground exec must preserve literal $HOME arguments (--expand-environment=no).
        literal = agent("t3os space exec --key session-a -- sh -c 'printf \"%s\" \"$1\"' _ '$HOME'")
        assert literal == "$HOME", literal

        # Detached `t3os space run` launches inside the space slice with DISPLAY/XAUTHORITY set.
        agent("t3os space run --key session-a -- sh -c 'cat /proc/self/cgroup > /tmp/run-cgroup && xdpyinfo >/tmp/run-xdpy'")
        machine.wait_until_succeeds("test -s /tmp/run-cgroup && test -s /tmp/run-xdpy", timeout=15)
        assert slice_a in machine.succeed("cat /tmp/run-cgroup")

        # `t3os space browser` starts Chromium inside the space slice with its isolated profile.
        agent("t3os space browser --key session-a about:blank --json")
        machine.wait_until_succeeds(
            f"test -e {a['profile_dir']}/SingletonLock || ls {a['profile_dir']} | grep -q 'Local State'",
            timeout=20,
        )

    with subtest("RFB viewer socket works both normally and from inside t3os-sunshine's PrivateTmp namespace"):
        def check_rfb(prefix: str, sock: str) -> None:
            py = (
                "import socket; s=socket.socket(socket.AF_UNIX); "
                f"s.connect({sock!r}); b=s.recv(12); assert b.startswith(b'RFB '), b"
            )
            machine.succeed(f"{prefix} ${pkgs.python3}/bin/python3 -c {py!r}")

        check_rfb("runuser -u agent --", a["view_socket"])
        sunshine_pid = machine.succeed("systemctl show -p MainPID --value t3os-sunshine.service").strip()
        check_rfb(f"nsenter -t {sunshine_pid} -m -- runuser -u agent --", a["view_socket"])
        inside = machine.succeed(
            f"nsenter -t {sunshine_pid} -m -- runuser -u agent -- "
            f"env PATH={agent_path} XDG_RUNTIME_DIR=/run/t3os-sunshine t3os space list --json"
        )
        assert len(json.loads(inside)["spaces"]) == 2, inside

    with subtest("Disconnect, maxWaiting=2 eviction, Downloads preservation, reconnect, and grace cleanup"):
        # Release hold on session-b first (making it oldest waiting), while session-a stays held.
        dl_file = f"{b['downloads_dir']}/saved.txt"
        agent(f"echo keep-download > {dl_file}")
        agent("kill $(cat /tmp/hold-b.pid)")
        machine.wait_until_succeeds(
            f"runuser -u agent -- env {user_env} t3os space info session-b --json | grep -q '\"waiting\"'",
            timeout=10,
        )

        # Create two waiting spaces (session-c, session-d); maxWaiting=2 must evict session-b.
        c = agent_json("t3os space ensure --key session-c --json")
        d = agent_json("t3os space ensure --key session-d --json")
        assert c["slot"] != d["slot"], (c, d)
        machine.wait_until_succeeds(
            f"test ! -e {b['profile_dir']} && test ! -e {b['view_socket']} && "
            f"! runuser -u agent -- env {user_env} systemctl --user is-active {b['slice']}",
            timeout=15,
        )
        machine.succeed(f"grep -Fx keep-download {dl_file}")

        # session-a is STILL held; wait past the 6s grace so session-c & session-d expire while session-a survives.
        time.sleep(8)
        machine.wait_until_succeeds(
            f"test ! -e {c['profile_dir']} && test ! -e {d['profile_dir']}",
            timeout=15,
        )
        listing = agent_json("t3os space list --json")["spaces"]
        assert [s["key"] for s in listing] == ["session-a"], listing
        assert listing[0]["state"] == "active", listing

        # Release session-a; reconnect immediately reuses exact alloc_id; then let grace reap everything cleanly.
        agent("kill $(cat /tmp/hold-a.pid)")
        machine.wait_until_succeeds(
            f"runuser -u agent -- env {user_env} t3os space info session-a --json | grep -q '\"waiting\"'",
            timeout=10,
        )
        reused = agent_json("t3os space ensure --key session-a --json")
        assert reused["reused"] is True and reused["alloc_id"] == a["alloc_id"], (reused, a)

        machine.wait_until_succeeds(
            f"! runuser -u agent -- env {user_env} systemctl --user is-active {a['slice']} && "
            f"test ! -e {a['profile_dir']} && test ! -e {a['view_socket']}",
            timeout=25,
        )
        assert agent_json("t3os space list --json")["spaces"] == []

    with subtest("Inherited NixOS /tmp 10-day aging and /var/tmp 30-day aging work on disk-backed /tmp"):
        fstype = machine.succeed("findmnt -n -o FSTYPE --target /tmp").strip()
        assert fstype != "tmpfs", fstype
        tmp_conf = machine.succeed("cat /etc/tmpfiles.d/tmp.conf")
        assert "q /tmp 1777 root root 10d" in tmp_conf, tmp_conf
        assert "q /var/tmp 1777 root root 30d" in tmp_conf, tmp_conf
        machine.succeed("systemctl is-enabled systemd-tmpfiles-clean.timer")
        machine.succeed("systemctl is-active systemd-tmpfiles-clean.timer")

        now = int(machine.succeed("date -u +%s").strip())
        machine.succeed("echo aged > /tmp/t3os-aged-probe")
        machine.succeed("echo vartmp > /var/tmp/t3os-vartmp-probe")

        # Day 9: below 10-day threshold, both probes must survive (check with test -f without updating atime).
        machine.succeed(f"date -u -s @{now + 9 * 86400}")
        machine.succeed("systemd-tmpfiles --clean")
        machine.succeed("test -f /tmp/t3os-aged-probe")
        machine.succeed("test -f /var/tmp/t3os-vartmp-probe")

        # Day 11: past 10-day /tmp threshold, /tmp probe is deleted while fresh /tmp and /var/tmp survive.
        machine.succeed(f"date -u -s @{now + 11 * 86400}")
        machine.succeed("echo fresh > /tmp/t3os-fresh-probe")
        machine.succeed("systemd-tmpfiles --clean")
        machine.succeed("test ! -e /tmp/t3os-aged-probe")
        machine.succeed("test -f /tmp/t3os-fresh-probe")
        machine.succeed("test -f /var/tmp/t3os-vartmp-probe")
  '';
}
