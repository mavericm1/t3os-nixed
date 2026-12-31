"""Mock the vendor command, HTTP download and user service to exercise offline failures."""

import json
import os
import pwd
import shutil
import subprocess
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "nix/tools/install-t3.sh"


class Updater(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
