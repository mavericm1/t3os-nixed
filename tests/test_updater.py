"""Mock the vendor command, HTTP download and user service to exercise offline failures."""

import json
import os
import pwd
import shutil
import sqlite3
import subprocess
import sys
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nix/deployment"))
import update_t3

SCRIPT = Path(__file__).resolve().parents[1] / "nix/tools/install-t3.sh"


class UpdaterFixture(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.home))
        bindir = self.home / ".local/bin"
        bindir.mkdir(parents=True)
        self.env = {"HOME": str(self.home), "PATH": f"{bindir}:{os.environ['PATH']}"}
        # Exercise the installed logic without reading any actual host policy.
        Path("wrapper").write_text(
            SCRIPT.read_text().replace(
                "server=/etc/t3os/server.json", "server=./policy"
            )
        )
        self.launcher = bindir / "t3"
        self.write_tool(
            self.launcher,
            """
if [[ $1 == --version ]]; then
  echo "t3 v$(cat version)"
  exit 0
fi
echo "$*" >>updates
[[ ! -t 0 && -z ${GITHUB_TOKEN:-} && -z ${GH_TOKEN:-} ]] || exit 10
if [[ -e fail ]]; then exit 20; fi
if [[ $2 == --channel ]]; then echo 1.2.4 >version; else echo "$2" >version; fi
""",
        )
        self.write_tool(bindir / "systemctl", 'echo "$*" >>service')
        self.write_tool(
            bindir / "curl",
            """
if [[ "$*" == *https:* ]]; then echo 'echo ran >bad-script' >"${!#}"; fi
""",
        )
        Path("version").write_text("1.2.3")

    def write_tool(self, path, script):
        path.write_text("#!" + shutil.which("bash") + "\nset -eu\n" + script + "\n")
        path.chmod(0o700)

    def policy(self, version):
        Path("policy").write_text(
            json.dumps(
                {
                    "user": pwd.getpwuid(os.getuid()).pw_name,
                    "port": 3773,
                    "version": version,
                    "autoUpdate": True,
                }
            )
        )

    def command(self, *args, expect=0, **env):
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "wrapper", *args],
            text=True,
            capture_output=True,
            check=False,
            env=self.env | env,
        )
        self.assertEqual(result.returncode, expect, result.stderr)
        return result.stdout


class Updater(UpdaterFixture):
    def test_ensure_offline_and_explicit_restart(self):
        self.policy(None)
        self.command("--ensure")
        self.assertFalse(Path("updates").exists())
        self.command("update")
        self.assertEqual(Path("updates").read_text().strip(), "update --channel stable")
        self.assertFalse(Path("service").exists())
        self.command("update", "--restart")
        self.assertIn("--user restart t3os.service", Path("service").read_text())

    def test_pin_and_failure_preserve_service(self):
        self.policy("1.2.3")
        self.command("update", T3CODE_VERSION="8.0.0", expect=1)
        self.assertIn("Pinned to 1.2.3", self.command("update"))
        self.assertFalse(Path("updates").exists())
        self.policy("1.2.5")
        Path("fail").touch()
        self.command("update", "--restart", expect=20)
        self.assertFalse(Path("service").exists())
        Path("fail").unlink()
        self.command("--ensure")
        self.assertEqual(Path("version").read_text().strip(), "1.2.5")

    def test_portable_restart_and_bad_installer_are_rejected(self):
        self.command("update", "--restart", expect=2)
        self.command("install", T3CODE_VERSION="../invalid", expect=2)
        self.launcher.unlink()
        self.command("install", expect=1)
        self.assertFalse(Path("bad-script").exists())
        self.assertFalse(Path("service").exists())


class FleetUpdate(UpdaterFixture):
    listener = (
        " sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n"
        "  0: 0100007F:0EBD 00000000:0000 0A 0:0 00:0 0 1001 0 123\n"
    )

    def setUp(self):
        super().setUp()
        self.policy(None)
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.enterContext(patch.object(update_t3, "POLICY", self.home / "policy"))
        self.enterContext(patch.object(update_t3, "PROC", self.home / "proc"))
        self.clock = self.enterContext(patch.object(update_t3, "time"))
        self.clock.monotonic.side_effect = [0, 121]
        self.http = self.enterContext(
            patch.object(update_t3.http.client, "HTTPConnection")
        )
        self.http.return_value.getresponse.return_value.status = 200

        self.data = self.home / ".t3/userdata"
        self.data.mkdir(parents=True)
        self.state = self.data / "server-runtime.json"
        self.state.write_text(
            json.dumps(
                {
                    "version": 1,
                    "pid": 321,
                    "serverVersion": "1.2.3",
                    "origin": "http://127.0.0.1:3773",
                    "port": 3773,
                }
            )
        )
        self.db = sqlite3.connect(self.data / "statev2.sqlite", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(Path(__file__).with_name("t3_activity.sql").read_text())
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_provider_threads (thread_id, status) VALUES ('t', 'idle')"
        )
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_runs (status) VALUES ('completed')"
        )

        proc = update_t3.PROC / "321"
        (proc / "fd").mkdir(parents=True)
        (proc / "fd/4").symlink_to("socket:[123]")
        (proc / "fd/5").symlink_to(self.data / "statev2.sqlite")
        (proc / "net").mkdir()
        self.tcp = proc / "net/tcp"
        self.tcp.write_text(self.listener)
        self.write_tool(Path("wrapper"), Path("wrapper").read_text())
        self.write_tool(
            self.launcher.parent / "systemctl",
            """
state=.t3/userdata/server-runtime.json
case "$*" in
  "--user show t3os.service -p MainPID -p ActiveState")
    if [[ -e stopped ]]; then echo ActiveState=inactive; echo MainPID=0; exit; fi
    echo "ActiveState=active"
    if [[ -e service ]]; then echo MainPID=654; else echo MainPID=321; fi
    ;;
  "--user --job-mode=fail try-restart t3os.service")
    echo "$*" >>service
    jq --arg version "$(cat version)" '.pid = 654 | .serverVersion = $version' "$state" >new
    mv new "$state"
    ;;
  *) exit 31 ;;
esac
""",
        )

    def check(self):
        update_t3.check(self.home / "wrapper")

    def no_restart(self):
        self.assertFalse(Path("service").exists())
        self.http.assert_not_called()

    def test_idle_updates_and_checks_new_process_and_ui_once(self):
        os.environ.update(GITHUB_TOKEN="test", GH_TOKEN="test")
        self.check()
        self.assertEqual(Path("updates").read_text(), "update --channel stable\n")
        self.http.assert_called_once_with("127.0.0.1", 3773, timeout=3)
        self.http.return_value.request.assert_called_once_with("GET", "/")
        self.check()
        self.assertEqual(len(Path("service").read_text().splitlines()), 1)

    def test_pinned_current_and_changed_pin(self):
        self.policy("1.2.3")
        self.check()
        self.no_restart()
        self.assertFalse(Path("updates").exists())
        self.policy("1.2.10")
        self.check()
        self.assertEqual(Path("updates").read_text(), "update 1.2.10\n")
        self.assertTrue(Path("service").exists())

    def test_work_in_wal_without_browser_then_idle_even_offline(self):
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_runs (status) VALUES ('running')"
        )
        self.check()
        self.no_restart()
        self.assertEqual(Path("version").read_text().strip(), "1.2.4")
        Path("fail").touch()
        self.db.execute(
            "UPDATE orchestration_v2_projection_runs SET status='completed'"
        )
        self.check()
        self.assertEqual(Path("updates").read_text(), "update --channel stable\n")
        self.assertTrue(Path("service").exists())

    def test_connected_client_and_open_terminal(self):
        self.connect()
        self.check()
        self.no_restart()
        self.tcp.write_text(self.listener)
        (update_t3.PROC / "321/fd/6").symlink_to("/dev/pts/ptmx")
        self.check()
        self.no_restart()

    def connect(self):
        self.tcp.write_text(
            self.listener + " 1: 0100007F:0EBD 0100007F:BBBB 01 0:0 00:0 0 1001 0 456\n"
        )

    def test_client_arriving_during_idle_recheck(self):
        self.clock.sleep.side_effect = lambda _: self.connect()
        self.check()
        self.no_restart()

    def test_launcher_replaced_during_idle_recheck(self):
        self.clock.sleep.side_effect = lambda _: Path("version").write_text("1.2.5")
        self.check()
        self.no_restart()

    def test_changed_policy_cancels_restart_and_future_updates(self):
        def disable(_):
            policy = json.loads(Path("policy").read_text())
            Path("policy").write_text(json.dumps(policy | {"autoUpdate": False}))

        self.clock.sleep.side_effect = disable
        self.check()
        self.no_restart()
        self.launcher.unlink()
        self.check()
        self.no_restart()

    def test_active_and_unrecognized_activity(self):
        for table, status in [
            ("orchestration_v2_projection_runs", "queued"),
            ("orchestration_v2_projection_runs", "waiting"),
            ("orchestration_v2_projection_runs", "new-status"),
            ("orchestration_v2_projection_nodes", "pending"),
            ("orchestration_v2_projection_provider_sessions", "starting"),
            ("orchestration_v2_projection_provider_turns", "running"),
            ("orchestration_v2_projection_runtime_requests", "pending"),
            ("orchestration_v2_projection_subagents", "running"),
            ("orchestration_v2_effect_outbox", "pending"),
            ("workflow_runs", "running"),
        ]:
            with self.subTest(table=table, status=status):
                self.db.execute(f"INSERT INTO {table} (status) VALUES (?)", (status,))
                self.assertFalse(update_t3.idle(self.data, 321, 3773))
                self.db.execute(f"DELETE FROM {table} WHERE status=?", (status,))
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_turn_items (type, status) VALUES ('command_execution','running')"
        )
        self.assertFalse(update_t3.idle(self.data, 321, 3773))
        self.db.execute("DELETE FROM orchestration_v2_projection_turn_items")
        self.db.execute(
            "UPDATE orchestration_v2_projection_provider_threads SET payload_json=?",
            (json.dumps({"pendingBackgroundTasks": [{"taskId": "test"}]}),),
        )
        self.assertFalse(update_t3.idle(self.data, 321, 3773))

    def test_deleted_thread_with_stale_background_tasks(self):
        self.db.execute(
            "UPDATE orchestration_v2_projection_provider_threads SET payload_json=?",
            (json.dumps({"pendingBackgroundTasks": [{"taskId": "test"}]}),),
        )
        self.assertFalse(update_t3.idle(self.data, 321, 3773))
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_threads (thread_id, deleted_at) VALUES ('t', '2026-01-01')"
        )
        self.assertTrue(update_t3.idle(self.data, 321, 3773))

    def test_rolled_back_run_with_stale_node_and_turn_item(self):
        self.db.executescript("""
            INSERT INTO orchestration_v2_projection_threads (thread_id) VALUES ('t');
            INSERT INTO orchestration_v2_projection_nodes VALUES ('t', 'r', 'running');
            INSERT INTO orchestration_v2_projection_turn_items VALUES ('t','r','dynamic_tool','pending');
        """)
        self.assertFalse(update_t3.idle(self.data, 321, 3773))
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES ('r','t','completed')"
        )
        self.assertFalse(update_t3.idle(self.data, 321, 3773))
        self.db.execute(
            "UPDATE orchestration_v2_projection_runs SET status='rolled_back' WHERE run_id='r'"
        )
        self.assertTrue(update_t3.idle(self.data, 321, 3773))

    def test_parked_worker_handoff_and_queued_settle_script(self):
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_subagents VALUES ('t','idle',?)",
            (json.dumps({"parked": True}),),
        )
        self.assertFalse(update_t3.idle(self.data, 321, 3773))
        self.db.execute("DELETE FROM orchestration_v2_projection_subagents")
        for state in ("pending", "departing", "unknown", "departed", "failed"):
            with self.subTest(state=state):
                self.db.execute(
                    "INSERT OR REPLACE INTO orchestration_v2_projection_threads (thread_id,payload_json) VALUES ('t',?)",
                    (json.dumps({"handoff": {"state": state}}),),
                )
                self.assertEqual(
                    update_t3.idle(self.data, 321, 3773),
                    state in ("departed", "failed"),
                )
        self.db.execute("INSERT INTO pending_settle_scripts VALUES ('t')")
        self.assertFalse(update_t3.idle(self.data, 321, 3773))

    def test_transient_fd_close_still_requires_listener_and_database(self):
        readlink = os.readlink

        def disappearing(fd):
            if fd.name == "6":
                raise FileNotFoundError
            return readlink(fd)

        files = update_t3.PROC / "321/fd"
        (files / "6").symlink_to("socket:[456]")
        with patch.object(update_t3.os, "readlink", side_effect=disappearing):
            self.assertTrue(update_t3.idle(self.data, 321, 3773))
            (files / "5").unlink()
            with self.assertRaisesRegex(ValueError, "database"):
                update_t3.idle(self.data, 321, 3773)

    def test_stopped_service_without_runtime_file_is_skipped(self):
        Path("stopped").touch()
        self.state.unlink()
        self.check()
        self.assertFalse(Path("updates").exists())
        self.no_restart()

    def test_health_retries_transient_startup_errors(self):
        self.clock.monotonic.side_effect = [0, 1, 12, 70]
        with patch.object(
            update_t3,
            "running",
            side_effect=[
                KeyError("serverVersion"),
                subprocess.TimeoutExpired("systemctl", 10),
                None,
                (654, "1.2.4"),
            ],
        ):
            update_t3.healthy(self.data, 3773, 321, "1.2.4")
        self.http.return_value.request.assert_called_once_with("GET", "/")

    def test_unknown_listener_or_missing_table_fails_closed(self):
        for rows in (
            "",
            self.listener.splitlines()[0],
            self.listener.replace("123", "789"),
        ):
            self.tcp.write_text(rows)
            with self.assertRaises(ValueError):
                self.check()
            self.no_restart()
        self.tcp.write_text(self.listener)
        self.db.execute("DROP TABLE orchestration_v2_projection_runs")
        with self.assertRaises(sqlite3.Error):
            self.check()
        self.no_restart()

    def test_unconfirmed_process_and_root_are_rejected(self):
        with (
            patch.object(update_t3.os, "geteuid", return_value=0),
            self.assertRaises(ValueError),
        ):
            self.check()
        self.state.write_text(
            json.dumps(json.loads(self.state.read_text()) | {"pid": 42})
        )
        with self.assertRaises(ValueError):
            self.check()
        self.assertFalse(Path("updates").exists())
        self.no_restart()

    def test_failed_update_and_downgrade_do_not_restart(self):
        Path("fail").touch()
        with self.assertRaises(subprocess.CalledProcessError):
            self.check()
        Path("version").write_text("1.2.2")
        with self.assertRaisesRegex(ValueError, "older"):
            self.check()
        self.no_restart()

    def test_unhealthy_restart_reports_failure_without_restarting_again(self):
        self.http.return_value.getresponse.return_value.status = 503
        with self.assertRaisesRegex(RuntimeError, "health check"):
            self.check()
        self.assertEqual(len(Path("service").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
