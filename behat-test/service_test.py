import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


HERE = Path(__file__).resolve().parent


class ServiceStartupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, BEHAT_RUN_DIR=temp.name, GITHUB_ACTION_PATH=str(HERE),
                        BEHAT_WORKERS="4", DBTYPE="pgsql", DB_IMAGE_VERSION="17",
                        PATH=temp.name + ":" + os.environ["PATH"])
        self.command("docker", '''
case "$1" in
  image) exit 1 ;;
  pull)
    touch "$BEHAT_RUN_DIR/pulling"
    while [ ! -e "$BEHAT_RUN_DIR/release" ]; do sleep 0.05; done
    ;;
  run)
    echo "$@" > "$BEHAT_RUN_DIR/container"
    while [ "$1" != "--cidfile" ]; do shift; done
    printf '%064d' 1 > "$2" ;;
  exec) echo "$@" >> "$BEHAT_RUN_DIR/queries" ;;
  container)
    test "$2" = ls && test "$6" = "id=$(printf '%064d' 1)" || exit 2
    if [ -e "$BEHAT_RUN_DIR/daemon-down" ]; then echo "daemon unavailable" >&2; exit 1; fi
    if [ -f "$BEHAT_RUN_DIR/container" ]; then printf '%064d\\n' 1; fi ;;
  inspect) echo false ;;
  logs) echo 'container diagnostics' ;;
  rm) test "$3" = "$(printf '%064d' 1)" && rm "$BEHAT_RUN_DIR/container" ;;
esac''')
        self.command("curl", '''cat "$BEHAT_RUN_DIR/status"''')
        self.addCleanup(self.service, "stop")

    def command(self, name, script):
        path = self.root / name
        path.write_text("#!/bin/sh\n" + script)
        path.chmod(0o755)

    def service(self, command, service="selenium", check=True):
        return subprocess.run(["bash", HERE / "service.sh", service, command], env=self.env, text=True,
                              capture_output=True, timeout=10, check=check)

    def test_setup_overlaps_pull_and_gate_checks_all_slots(self):
        self.service("start")  # Must return even though the pull is blocked.
        self.assertFalse((self.root / "selenium.ready").exists())
        chrome = {"stereotype": {"browserName": "chrome"}, "session": None}
        node = {"availability": "UP", "maxSessions": 4, "slots": [chrome] * 4}
        status = self.root / "status"
        status.write_text(json.dumps({"value": {"ready": True, "nodes": [node]}}))
        (self.root / "release").touch()
        self.service("wait")
        self.assertIn("SE_NODE_MAX_SESSIONS=4", (self.root / "container").read_text())
        # A previously ready Grid can lose slots while Moodle is being prepared.
        firefox = {"stereotype": {"browserName": "firefox"}, "session": None}
        for change in ({"availability": "DOWN"}, {"maxSessions": 3},
                       {"slots": [chrome] * 3 + [firefox]},
                       {"slots": [chrome] * 3 + [dict(chrome, session={})]},
                       {"slots": [chrome] * 4 + [dict(firefox, session={})]}):
            status.write_text(json.dumps({"value": {"ready": True, "nodes": [dict(node, **change)]}}))
            failure = self.service("wait", check=False)
            self.assertNotEqual(failure.returncode, 0, change)
            self.assertIn("container diagnostics", failure.stderr)
        self.service("stop")
        self.assertFalse((self.root / "container").exists())

    def test_database_wait_requires_seed_and_live_php_connection(self):
        self.addCleanup(self.service, "stop", "db")
        self.command("php", 'grep -q "CREATE DATABASE ci_behat_0000" "$BEHAT_RUN_DIR/queries"')
        self.service("start", "db")
        self.assertFalse((self.root / "db.ready").exists())
        (self.root / "release").touch()
        self.service("wait", "db")
        self.command("php", "exit 1")
        self.assertNotEqual(self.service("wait", "db", check=False).returncode, 0)
        self.service("stop", "db")
        self.assertFalse((self.root / "container").exists())

    def test_failed_background_start_reaches_gate(self):
        self.command("docker", 'echo "image unavailable" >&2; exit 1')
        self.service("start")
        failure = self.service("wait", check=False)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("image unavailable", failure.stderr)

    def test_stop_accepts_confirmed_absence(self):
        (self.root / "selenium.cid").write_text(f"{1:064d}")
        self.service("stop")

    def test_stop_propagates_docker_lookup_failure(self):
        (self.root / "selenium.cid").write_text(f"{1:064d}")
        container = self.root / "container"
        container.touch()
        unavailable = self.root / "daemon-down"
        unavailable.touch()
        self.addCleanup(unavailable.unlink)
        failure = self.service("stop", check=False)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("daemon unavailable", failure.stderr)
        self.assertTrue(container.exists())

    def test_cancel_during_pull_cannot_create_a_late_container(self):
        self.service("start", "db")
        deadline = time.monotonic() + 5
        while not (self.root / "pulling").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue((self.root / "pulling").exists())
        self.service("stop", "db")
        (self.root / "release").touch()
        result = self.service("prepare", "db", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "container").exists())
