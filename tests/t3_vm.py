"""Offline T3 launcher for the deployment VM. No provider or network download."""

import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


class UI(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()


home = Path.home()
assert os.geteuid() == 1001 and home == Path("/home/agent")
assert not os.access("/run/secrets/t3os-deploy", os.R_OK)
installed = home / "installed"
if sys.argv[1:] == ["--version"]:
    print("t3 v" + installed.read_text())
elif sys.argv[1:] == ["update", "--channel", "stable"]:
    assert sys.stdin.read() == ""
    if (home / "offline").exists():
        sys.exit("Simulated release server outage")
    installed.write_text("1.0.1")
else:
    assert sys.argv[1:] == ["serve"]
    if not installed.exists():
        installed.write_text("1.0.0")
    data = home / ".t3/userdata"
    data.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(data / "statev2.sqlite")
    for name in (
        "runs",
        "nodes",
        "provider_sessions",
        "provider_turns",
        "runtime_requests",
        "subagents",
        "provider_threads",
    ):
        db.execute(
            f"CREATE TABLE IF NOT EXISTS orchestration_v2_projection_{name} (status, payload_json)"
        )
    db.execute(
        "CREATE TABLE IF NOT EXISTS orchestration_v2_projection_turn_items (type, status)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS orchestration_v2_effect_outbox (status)")
    db.execute("CREATE TABLE IF NOT EXISTS workflow_runs (status)")
    if not (home / "starts").exists():
        db.execute(
            "INSERT INTO orchestration_v2_projection_runs (status) VALUES ('running')"
        )
        db.commit()
    server = HTTPServer(("127.0.0.1", 3773), UI)
    (data / "server-runtime.json").write_text(
        json.dumps(
            {
                "version": 1,
                "pid": os.getpid(),
                "origin": "http://127.0.0.1:3773",
                "port": 3773,
                "serverVersion": installed.read_text(),
            }
        )
    )
    (home / "serving").write_text(installed.read_text())
    with (home / "starts").open("a") as log:
        print(os.getpid(), file=log)
    server.serve_forever()
