"""Unit tests for per-agent X11 space lifecycle, concurrency, validation, and Unix RPC."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "nix/spaces"))

import cli  # noqa: E402
import daemon  # noqa: E402


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeBackend:
    def __init__(self) -> None:
        self.busy_displays: set[int] = set()
        self.alive_units: set[str] = set()
        self.started_sessions: list[tuple[int, str, str]] = []
        self.launched_apps: list[tuple[int, list[str], str]] = []
        self.stopped_slices: list[str] = []
        self.stopped_all_count = 0
        self.fail_next_start = False
        self.fail_stop_slices: set[str] = set()
        self.stop_all_result: dict[str, bool] | None = {}
        self.indeterminate_units: set[str] = set()
        self.probe_error: Exception | None = None
        self.start_hook: Any = None
        self.run_hook: Any = None

    def is_slot_busy(self, _slot: int, disp_num: int) -> bool:
        if self.probe_error is not None:
            exc = self.probe_error
            self.probe_error = None
            raise exc
        return disp_num in self.busy_displays

    def start_session(self, space: daemon.Space, resolution: str) -> None:
        if self.start_hook is not None:
            self.start_hook(space)
        if self.fail_next_start:
            self.fail_next_start = False
            raise RuntimeError("simulated Xvnc startup failure")
        space.xauthority.write_text("cookie")
        space.view_socket.write_text("fake-sock")
        self.alive_units.add(space.session_unit)
        self.started_sessions.append((space.slot, space.display, resolution))

    def is_alive(self, space: daemon.Space) -> bool | None:
        if space.session_unit in self.indeterminate_units:
            return None
        return space.session_unit in self.alive_units

    def run_app(self, space: daemon.Space, argv: list[str], cwd: str) -> str:
        if self.run_hook is not None:
            self.run_hook(space, argv)
        unit = f"t3os-space-{space.slot}-app-test.service"
        self.launched_apps.append((space.slot, list(argv), cwd))
        return unit

    def stop_slices(self, slice_names: list[str]) -> dict[str, bool]:
        results: dict[str, bool] = {}
        for slice_name in slice_names:
            self.stopped_slices.append(slice_name)
            if slice_name in self.fail_stop_slices:
                results[slice_name] = False
                continue
            prefix = slice_name.removesuffix(".slice") + "-"
            self.alive_units = {u for u in self.alive_units if not u.startswith(prefix)}
            results[slice_name] = True
        return results

    def stop_slice(self, slice_name: str) -> bool:
        return self.stop_slices([slice_name])[slice_name]

    def stop_all_slices(self) -> dict[str, bool] | None:
        self.stopped_all_count += 1
        if self.stop_all_result is None:
            return None
        if self.stop_all_result:
            return dict(self.stop_all_result)
        self.alive_units.clear()
        return {}


class SpacesManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.runtime = base / "runtime"
        self.cache = base / "cache"
        self.downloads = base / "downloads"
        self.clock = FakeClock()
        self.backend = FakeBackend()
        self.config = {
            "resolution": "1440x900",
            "graceSeconds": 1800,
            "maxSpaces": 5,
            "maxWaiting": 3,
            "displayBase": 101,
            "memoryMax": "6G",
            "memorySwapMax": "1G",
            "tasksMax": 512,
            "browser": "/nix/store/fake/bin/chromium",
        }
        self.manager = daemon.SpaceManager(
            self.config,
            self.runtime,
            self.cache,
            self.downloads,
            self.backend,
            clock=self.clock,
        )
        self.manager.reconcile_startup()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_manager(self, **overrides: Any) -> daemon.SpaceManager:
        cfg = self.config | overrides
        mgr = daemon.SpaceManager(
            cfg, self.runtime, self.cache, self.downloads, self.backend, clock=self.clock
        )
        mgr.reconcile_startup()
        return mgr

    def test_startup_reconciliation_only_removes_recognized_alloc_dirs(self) -> None:
        orphan_rt = self.runtime / "spaces" / "s1-abcdef012345"
        orphan_cache = self.cache / "s1-abcdef012345" / "chromium"
        orphan_rt.mkdir(parents=True)
        orphan_cache.mkdir(parents=True)

        unexpected_dir = self.cache / "keep-unrelated"
        unexpected_dir.mkdir(parents=True)
        (unexpected_dir / "note.txt").write_text("do not delete")
        unexpected_file = self.cache / "manual.txt"
        unexpected_file.write_text("keep")

        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        link = self.cache / "s2-abcdef012345"
        link.symlink_to(outside)

        dl_dir = self.downloads / "screen-1"
        dl_dir.mkdir(parents=True)
        report = dl_dir / "keep.txt"
        report.write_text("important")

        self.manager.reconcile_startup()

        self.assertGreaterEqual(self.backend.stopped_all_count, 2)
        self.assertFalse(orphan_rt.exists())
        self.assertFalse((self.cache / "s1-abcdef012345").exists())
        self.assertTrue((unexpected_dir / "note.txt").exists())
        self.assertTrue(unexpected_file.exists())
        self.assertTrue(outside.exists())
        self.assertEqual(report.read_text(), "important")

    def test_hold_disconnect_reconnect_and_30_minute_expiry(self) -> None:
        info, lease = self.manager.acquire(key="thread-1", label="alpha", hold=True)
        self.assertEqual(lease, (1, info["alloc_id"]))
        self.assertEqual(info["display"], ":101")
        self.assertEqual(info["state"], "active")
        self.assertIsNone(info["expires_in_seconds"])

        prefs = json.loads((Path(info["profile_dir"]) / "Default/Preferences").read_text())
        self.assertEqual(prefs["download"]["default_directory"], info["downloads_dir"])
        saved = Path(info["downloads_dir"]) / "artifact.pdf"
        saved.write_text("keep me")

        self.clock.advance(7200)
        self.assertEqual(self.manager.sweep_once(), [])
        self.assertEqual(len(self.manager.list_spaces()["spaces"]), 1)

        self.manager.release(*lease)
        waiting = self.manager.info(key="thread-1")
        self.assertEqual(waiting["state"], "waiting")
        self.assertEqual(waiting["expires_in_seconds"], 1800.0)

        self.clock.advance(1200)
        self.assertEqual(self.manager.sweep_once(), [])
        reconnected, lease2 = self.manager.acquire(key="thread-1", hold=True)
        self.assertEqual(lease2, (1, info["alloc_id"]))
        self.assertTrue(reconnected["reused"])
        self.assertEqual(reconnected["alloc_id"], info["alloc_id"])
        self.assertEqual(reconnected["state"], "active")

        self.manager.release(*lease2)
        self.clock.advance(1799)
        self.assertEqual(self.manager.sweep_once(), [])
        self.clock.advance(1)
        self.assertEqual(self.manager.sweep_once(), [1])

        self.assertEqual(self.manager.list_spaces()["spaces"], [])
        self.assertIn("t3os-space-1.slice", self.backend.stopped_slices)
        self.assertFalse(Path(info["profile_dir"]).parent.exists())
        self.assertFalse(Path(info["xauthority"]).parent.exists())
        self.assertEqual(saved.read_text(), "keep me")

    def test_stale_lease_cannot_release_reused_slot_allocation(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        first, lease_a = mgr.acquire(key="client-a", hold=True)
        assert lease_a is not None
        mgr.stop(slot=1)

        second, lease_b = mgr.acquire(key="client-b", hold=True)
        assert lease_b is not None
        self.assertEqual(second["slot"], 1)
        self.assertNotEqual(second["alloc_id"], first["alloc_id"])

        # Stale disconnect from Client A must NOT affect Client B's active lease.
        mgr.release(*lease_a)
        current = mgr.info(key="client-b")
        self.assertEqual(current["state"], "active")
        self.assertEqual(current["leases"], 1)

        mgr.release(*lease_b)
        self.assertEqual(mgr.info(key="client-b")["state"], "waiting")

    def test_launch_and_stop_are_serialized_without_race(self) -> None:
        info, _ = self.manager.acquire(key="race-app", hold=False)
        started_run = threading.Event()
        allow_run_finish = threading.Event()
        events: list[str] = []

        def run_hook(_space: daemon.Space, _argv: list[str]) -> None:
            events.append("run-start")
            started_run.set()
            allow_run_finish.wait(timeout=5.0)
            events.append("run-end")

        orig_stop_slices = self.backend.stop_slices

        def tracked_stop(slice_names: list[str]) -> dict[str, bool]:
            events.append("stop-slice")
            return orig_stop_slices(slice_names)

        self.backend.run_hook = run_hook
        self.backend.stop_slices = tracked_stop  # type: ignore[method-assign]

        run_thread = threading.Thread(
            target=lambda: self.manager.run(key="race-app", argv=["xterm"]),
        )
        run_thread.start()
        self.assertTrue(started_run.wait(timeout=2.0))

        stop_thread = threading.Thread(target=lambda: self.manager.stop(key="race-app"))
        stop_thread.start()
        threading.Event().wait(0.05)
        # Teardown must wait for the in-flight launch to settle before stopping the slice.
        self.assertEqual(events, ["run-start"])

        allow_run_finish.set()
        run_thread.join(timeout=2.0)
        stop_thread.join(timeout=2.0)
        self.assertEqual(events, ["run-start", "run-end", "stop-slice"])
        self.assertEqual(self.manager.list_spaces()["spaces"], [])
        self.assertFalse(Path(info["profile_dir"]).parent.exists())

    def test_shutdown_during_inflight_start_cleans_up_session(self) -> None:
        entered_start = threading.Event()
        allow_start_finish = threading.Event()

        def start_hook(_space: daemon.Space) -> None:
            entered_start.set()
            allow_start_finish.wait(timeout=5.0)

        self.backend.start_hook = start_hook
        errors: list[Exception] = []

        def worker() -> None:
            try:
                self.manager.acquire(key="late-start", hold=True)
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(entered_start.wait(timeout=2.0))

        shutdown_thread = threading.Thread(target=self.manager.shutdown)
        shutdown_thread.start()
        threading.Event().wait(0.05)
        allow_start_finish.set()

        t.join(timeout=3.0)
        shutdown_thread.join(timeout=3.0)

        self.assertEqual(len(errors), 1)
        self.assertIn("shutting down", str(errors[0]))
        self.assertEqual(self.manager.list_spaces()["spaces"], [])
        self.assertEqual(self.backend.alive_units, set())
        # Single destroy path: t3os-space-1.slice stopped exactly once during abort.
        self.assertEqual(self.backend.stopped_slices.count("t3os-space-1.slice"), 1)

        # Subsequent acquires after shutdown are rejected immediately.
        with self.assertRaises(RuntimeError):
            self.manager.acquire(key="after-shutdown")

    def test_failed_teardown_stays_cleanup_pending_until_retry_succeeds(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        info, _ = mgr.acquire(key="sticky-1", hold=False)
        self.backend.fail_stop_slices.add("t3os-space-1.slice")

        res = mgr.stop(slot=1)
        self.assertFalse(res["clean"])
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [1])

        # Slot 1 must NOT be returned to free while cleanup is still pending.
        with self.assertRaises(RuntimeError):
            mgr.acquire(key="should-fail")

        # Once systemd stop succeeds, sweep_once cleans dirs and releases slot 1.
        self.backend.fail_stop_slices.clear()
        mgr.sweep_once(check_liveness=False)
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [])
        self.assertFalse(Path(info["profile_dir"]).parent.exists())

        reborn, _ = mgr.acquire(key="after-retry", hold=False)
        self.assertEqual(reborn["slot"], 1)

    def test_concurrent_same_key_starts_only_one_session(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        entered = threading.Event()
        release_start = threading.Event()

        def start_hook(_space: daemon.Space) -> None:
            entered.set()
            release_start.wait(timeout=5.0)

        self.backend.start_hook = start_hook
        results: list[dict[str, Any]] = []
        errors: list[Exception] = []

        def caller() -> None:
            try:
                info, _ = mgr.acquire(key="shared-key", hold=True)
                results.append(info)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=caller)
        t2 = threading.Thread(target=caller)
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))
        t2.start()
        threading.Event().wait(0.05)
        release_start.set()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len(self.backend.started_sessions), 1)
        self.assertEqual(results[0]["alloc_id"], results[1]["alloc_id"])
        self.assertEqual(mgr.info(key="shared-key")["leases"], 2)

    def test_max_waiting_validation_and_eviction(self) -> None:
        with self.assertRaises(ValueError):
            self._make_manager(maxWaiting=0)

        created = []
        for idx in range(1, 5):
            info, lease = self.manager.acquire(key=f"k{idx}", hold=False)
            self.assertIsNone(lease)
            created.append(info)
            self.clock.advance(10)

        live_keys = [s["key"] for s in self.manager.list_spaces()["spaces"]]
        self.assertEqual(live_keys, ["k2", "k3", "k4"])
        self.assertIn("t3os-space-1.slice", self.backend.stopped_slices)
        self.assertFalse(Path(created[0]["profile_dir"]).parent.exists())

    def test_occupied_display_is_skipped_and_fifo_lock_never_blocks(self) -> None:
        self.backend.busy_displays.add(101)
        info, _ = self.manager.acquire(key="skip-test", hold=True)
        self.assertEqual(info["slot"], 2)
        self.assertEqual(info["display"], ":102")

        # FIFO and symlink X11 lock files must be treated as occupied without blocking.
        fake_tmp = Path(self.tmp.name) / "fake-tmp"
        fake_tmp.mkdir()
        os.mkfifo(fake_tmp / ".X150-lock")
        self.assertTrue(daemon.display_occupied(150, tmp_dir=fake_tmp))

        real_file = fake_tmp / "target"
        real_file.write_text("999999\n")
        (fake_tmp / ".X151-lock").symlink_to(real_file)
        self.assertTrue(daemon.display_occupied(151, tmp_dir=fake_tmp))

        # Stale regular file owned by current user with dead PID is NOT occupied.
        (fake_tmp / ".X152-lock").write_text("999999999\n")
        self.assertFalse(daemon.display_occupied(152, tmp_dir=fake_tmp))

    def test_dead_x_server_is_recovered_on_next_acquire(self) -> None:
        first, _ = self.manager.acquire(key="crash-test", hold=False)
        self.backend.alive_units.discard(first["session_unit"])

        second, _ = self.manager.acquire(key="crash-test", hold=True)
        self.assertNotEqual(second["alloc_id"], first["alloc_id"])
        self.assertTrue(second.get("recovered"))
        self.assertFalse(Path(first["profile_dir"]).parent.exists())

    def test_failed_start_cleans_up_and_frees_slot(self) -> None:
        self.backend.fail_next_start = True
        with self.assertRaises(RuntimeError):
            self.manager.acquire(key="bad-start", hold=True)
        self.assertEqual(self.manager.list_spaces()["spaces"], [])
        self.assertEqual(list((self.runtime / "spaces").iterdir()), [])
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_browser_enforces_url_scheme_and_separator(self) -> None:
        res = self.manager.launch_browser(key="web", url="https://example.com")
        self.assertEqual(res["slot"], 1)
        _slot, argv, _cwd = self.backend.launched_apps[-1]
        self.assertEqual(argv[0], "/nix/store/fake/bin/chromium")
        self.assertIn(f"--user-data-dir={res['profile_dir']}", argv)
        self.assertNotIn("--no-sandbox", argv)
        self.assertEqual(argv[-2:], ["--", "https://example.com"])

        for bad_url in (
            "--no-sandbox",
            "-no-sandbox",
            "--user-data-dir=/tmp/bad",
            "javascript:alert(1)",
            "https://example.com/a b",
        ):
            with self.assertRaises(ValueError):
                self.manager.launch_browser(key="web", url=bad_url)

    def test_input_validation_numeric_keys_cwd_and_safe_rmtree(self) -> None:
        for bad_key in ("../escape", "has space", "1", "123"):
            with self.assertRaises(ValueError):
                self.manager.acquire(key=bad_key)

        # Unicode superscript digit must not crash parse_target().
        self.assertEqual(cli.parse_target("²"), {"key": "²"})
        self.assertEqual(cli.parse_target("2"), {"slot": 2})

        with self.assertRaises(ValueError):
            self.manager.run(argv=[], key="ok")
        with self.assertRaises(ValueError):
            self.manager.run(argv=["echo", "hi"], key="ok", cwd="relative/path")
        with self.assertRaises(ValueError):
            self.manager.run(argv=["echo", "hi"], key="ok", cwd="/definitely/missing/dir")

        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        link = self.cache / "escape-link"
        link.symlink_to(outside)
        with self.assertRaises(ValueError):
            daemon.safe_rmtree(link, self.cache)
        with self.assertRaises(ValueError):
            daemon.safe_rmtree(outside, self.cache)
        self.assertTrue(outside.exists())

    def test_unix_socket_rpc_dedup_and_cli_hold_disconnect(self) -> None:
        sock_path = self.runtime / "ctl.sock"
        server = daemon.ControlServer(sock_path, self.manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with cli.ControlClient(sock_path) as client:
                held = client.request({"op": "acquire", "key": "rpc-1", "hold": True})
                self.assertEqual(held["state"], "active")
                self.assertEqual(held["leases"], 1)
                # Duplicate hold on same connection must not leak an extra lease.
                dup = client.request({"op": "acquire", "key": "rpc-1", "hold": True})
                self.assertEqual(dup["leases"], 1)
                self.assertEqual(self.manager.info(key="rpc-1")["leases"], 1)
                # Custom browser args over RPC must be rejected.
                with self.assertRaises(RuntimeError):
                    client.request({"op": "browser", "key": "rpc-1", "args": ["--no-sandbox"]})

            for _ in range(50):
                if self.manager.info(key="rpc-1")["state"] == "waiting":
                    break
                threading.Event().wait(0.02)
            self.assertEqual(self.manager.info(key="rpc-1")["state"], "waiting")

            # Verify `cmd_hold` exits non-zero promptly when the server drops the connection.
            s_client, s_peer = socket.socketpair()
            try:
                fake_reply = json.dumps(self.manager.info(key="rpc-1") | {"state": "active"}) + "\n"
                s_peer.sendall(fake_reply.encode())

                def close_peer() -> None:
                    threading.Event().wait(0.05)
                    s_peer.close()

                closer = threading.Thread(target=close_peer, daemon=True)
                closer.start()

                class FakeClientCtx:
                    def __enter__(self_ctx) -> Any:
                        self_ctx.sock = s_client
                        return self_ctx

                    def __exit__(self_ctx, *_exc: Any) -> None:
                        s_client.close()

                    def request(self_ctx, _payload: dict[str, Any]) -> dict[str, Any]:
                        return json.loads(s_client.makefile("rb").readline().decode())

                args = cli.build_parser().parse_args(["hold", "--key", "rpc-1", "--json"])
                err_buf = io.StringIO()
                out_buf = io.StringIO()
                with (
                    mock.patch.object(cli, "ControlClient", return_value=FakeClientCtx()),
                    redirect_stdout(out_buf),
                    redirect_stderr(err_buf),
                ):
                    rc = cli.cmd_hold(args)
                self.assertEqual(rc, 1)
                self.assertIn("lost connection", err_buf.getvalue())
            finally:
                s_client.close()
                s_peer.close()

            with cli.ControlClient(sock_path) as client:
                stopped = client.request({"op": "stop", "key": "rpc-1"})
                self.assertEqual(stopped["stopped"], [1])
        finally:
            server.shutdown()
            server.server_close()

    def test_reaper_thread_wakes_and_stops_cleanly(self) -> None:
        thread = threading.Thread(
            target=self.manager.reaper_loop, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            self.manager.acquire(key="reap-me", hold=False)
            self.clock.advance(1800)
            for _ in range(50):
                if not self.manager.list_spaces()["spaces"]:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(self.manager.list_spaces()["spaces"], [])
        finally:
            self.manager.shutdown()
            thread.join(timeout=2.0)
            self.assertFalse(thread.is_alive())

    def test_startup_defers_cleanup_when_slice_stop_unconfirmed(self) -> None:
        stale_rt = self.runtime / "spaces" / "s1-abcdef012345"
        stale_cache = self.cache / "s1-abcdef012345" / "chromium"
        stale_rt.mkdir(parents=True)
        stale_cache.mkdir(parents=True)
        self.backend.stop_all_result = {"t3os-space-1.slice": False}

        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        self.assertTrue(stale_rt.exists())
        self.assertTrue(stale_cache.exists())
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [1])
        with self.assertRaises(RuntimeError):
            mgr.acquire(key="blocked-by-pending")

        # Once the slice stops on retry, dirs are cleaned and slot 1 becomes free.
        self.backend.stop_all_result = {}
        mgr.sweep_once(check_liveness=False)
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [])
        self.assertFalse(stale_rt.exists())
        self.assertFalse((self.cache / "s1-abcdef012345").exists())
        info, _ = mgr.acquire(key="now-free", hold=False)
        self.assertEqual(info["slot"], 1)

    def test_startup_defers_cleanup_when_slice_discovery_fails(self) -> None:
        stale_rt = self.runtime / "spaces" / "s1-abcdef012345"
        stale_cache = self.cache / "s1-abcdef012345" / "chromium"
        stale_rt.mkdir(parents=True)
        stale_cache.mkdir(parents=True)
        self.backend.stop_all_result = None

        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        self.assertTrue(stale_rt.exists())
        self.assertTrue(stale_cache.exists())
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [1])
        with self.assertRaises(RuntimeError):
            mgr.acquire(key="blocked-by-discovery-failure")

        # Also verify SystemdBackend.stop_all_slices returns None on list-units failure/timeout.
        sb = daemon.SystemdBackend(Path("/fake/daemon.py"))
        with mock.patch.object(
            daemon.subprocess,
            "run",
            side_effect=daemon.subprocess.TimeoutExpired(["systemctl"], 10.0),
        ):
            self.assertIsNone(sb.stop_all_slices())

        class FailedList:
            returncode = 1
            stdout = ""

        with mock.patch.object(daemon.subprocess, "run", return_value=FailedList()):
            self.assertIsNone(sb.stop_all_slices())

    def test_failed_start_atomically_clears_starting_slot_before_free(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        observed_starting_on_replacement: list[bool] = []
        first_entered = threading.Event()
        allow_first_fail = threading.Event()
        replacement_entered = threading.Event()
        release_replacement = threading.Event()

        def start_hook(space: daemon.Space) -> None:
            if space.key == "first-fail":
                first_entered.set()
                allow_first_fail.wait(timeout=5.0)
                raise RuntimeError("boom")
            if space.key == "replacement":
                with mgr.lock:
                    observed_starting_on_replacement.append(space.slot in mgr.starting_slots)
                replacement_entered.set()
                release_replacement.wait(timeout=5.0)

        self.backend.start_hook = start_hook
        first_errors: list[Exception] = []

        def run_first() -> None:
            try:
                mgr.acquire(key="first-fail", hold=True)
            except Exception as exc:
                first_errors.append(exc)

        def run_replacement() -> None:
            for _ in range(200):
                try:
                    mgr.acquire(key="replacement", hold=True)
                    return
                except RuntimeError:
                    threading.Event().wait(0.005)

        t_first = threading.Thread(target=run_first)
        t_first.start()
        self.assertTrue(first_entered.wait(timeout=2.0))

        t_rep = threading.Thread(target=run_replacement)
        t_rep.start()
        allow_first_fail.set()
        t_first.join(timeout=2.0)

        self.assertEqual(len(first_errors), 1)
        self.assertEqual(str(first_errors[0]), "boom")
        self.assertTrue(replacement_entered.wait(timeout=2.0))
        with mgr.lock:
            # Replacement's starting_slots entry must STILL be intact after first-fail exited.
            self.assertIn(1, mgr.starting_slots)
        release_replacement.set()
        t_rep.join(timeout=2.0)
        self.assertEqual(observed_starting_on_replacement, [True])

    def test_indeterminate_liveness_preserves_healthy_session(self) -> None:
        info, lease = self.manager.acquire(key="healthy", hold=True)
        assert lease is not None
        self.backend.indeterminate_units.add(info["session_unit"])

        # Reaper must NOT kill a held space when systemctl query is indeterminate (None).
        self.assertEqual(self.manager.sweep_once(check_liveness=True), [])
        self.assertEqual(len(self.manager.list_spaces()["spaces"]), 1)

        reused, lease2 = self.manager.acquire(key="healthy", hold=True)
        self.assertEqual(reused["alloc_id"], info["alloc_id"])
        self.assertEqual(lease2, lease)

    def test_destroy_defers_while_in_flight_op_still_active(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        info, _ = mgr.acquire(key="busy-op", hold=False)
        space = mgr.live[1]
        space.in_flight_ops = 1
        detached = mgr._detach_locked(1)
        assert detached is not None

        res = mgr._destroy_many([detached], wait_timeout=0.05)
        self.assertEqual(res, {1: False})
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [1])
        self.assertEqual(self.backend.stopped_slices, [])
        self.assertTrue(Path(info["profile_dir"]).exists())

        space.in_flight_ops = 0
        mgr.sweep_once(check_liveness=False)
        self.assertEqual(mgr.list_spaces()["cleanup_pending"], [])
        self.assertIn("t3os-space-1.slice", self.backend.stopped_slices)
        self.assertFalse(Path(info["profile_dir"]).parent.exists())

    def test_probe_exception_restores_capacity_on_single_slot_manager(self) -> None:
        mgr = self._make_manager(maxSpaces=1, maxWaiting=1)
        self.backend.probe_error = OSError("transient probe error")
        with self.assertRaises(OSError):
            mgr.acquire(key="first-try")
        self.assertEqual(mgr.probing_slots, set())
        self.assertEqual(mgr.free, [1])

        ok, _ = mgr.acquire(key="second-try", hold=False)
        self.assertEqual(ok["slot"], 1)

    def test_systemd_backend_deactivating_waits_for_inactive_with_shared_deadline(self) -> None:
        backend = daemon.SystemdBackend(Path("/fake/daemon.py"))
        states = iter(["deactivating", "deactivating", "inactive"])

        class FakeCompleted:
            def __init__(self, stdout: str, returncode: int) -> None:
                self.stdout = stdout
                self.returncode = returncode

        def fake_run(cmd: list[str], **_kwargs: Any) -> FakeCompleted:
            if "is-active" in cmd:
                st = next(states)
                return FakeCompleted(st + "\n", 0 if st == "active" else 3)
            return FakeCompleted("", 0)

        with mock.patch.object(daemon.subprocess, "run", side_effect=fake_run):
            self.assertIsNone(backend._systemctl_is_active("t3os-space-1.slice"))
            # Remaining states: deactivating -> inactive.
            res = backend.stop_slices(["t3os-space-1.slice"], timeout=2.0)
            self.assertEqual(res, {"t3os-space-1.slice": True})

        # Shared deadline must bound polling when every query returns deactivating.
        with mock.patch.object(
            daemon.subprocess,
            "run",
            return_value=FakeCompleted("deactivating\n", 3),
        ):
            t0 = daemon.time.monotonic()
            res = backend.stop_slices(["t3os-space-1.slice", "t3os-space-2.slice"], timeout=0.15)
            elapsed = daemon.time.monotonic() - t0
            self.assertEqual(res, {"t3os-space-1.slice": False, "t3os-space-2.slice": False})
            self.assertLess(elapsed, 1.0)

    def test_cli_stop_rejects_ambiguous_args_and_reports_pending_cleanup(self) -> None:
        args_both = cli.build_parser().parse_args(["stop", "1", "--all"])
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.cmd_stop(args_both), 2)

        class PendingClient:
            def __enter__(self) -> "PendingClient":
                return self

            def __exit__(self, *_exc: Any) -> None:
                pass

            def request(self, _req: dict[str, Any]) -> dict[str, Any]:
                return {"stopped": [1], "clean": False}

        args_one = cli.build_parser().parse_args(["stop", "1"])
        err2 = io.StringIO()
        with mock.patch.object(cli, "ControlClient", return_value=PendingClient()), redirect_stderr(err2):
            rc = cli.cmd_stop(args_one)
        self.assertEqual(rc, 1)
        self.assertIn("Cleanup pending", err2.getvalue())

    def test_cli_ssh_forward_instructions_escape_paths_and_view_only(self) -> None:
        instructions = cli.ssh_forward_instructions(
            "/run/user/1001/t3os-spaces/spaces/s1-abc/view.sock", view_only=True
        )
        self.assertIn("ssh -N -o ExitOnForwardFailure=yes", instructions)
        self.assertIn("/run/user/1001/t3os-spaces/spaces/s1-abc/view.sock", instructions)
        self.assertIn("-ViewOnly", instructions)
        self.assertIn('[ -S "$viewer_dir/view" ]', instructions)
        self.assertIn("trap ", instructions)


if __name__ == "__main__":
    unittest.main()
