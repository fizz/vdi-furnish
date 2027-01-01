"""Exercise the Linux idle-stop check that linux/furnish.yml installs."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


PLAYBOOK = Path(__file__).resolve().parents[2] / "linux/furnish.yml"


def idle_stop_script():
    """The script as the playbook writes it, before Ansible fills in the variables."""
    source = PLAYBOOK.read_text(encoding="utf-8")
    task = source[source.index("dest: /usr/local/sbin/idle-stop\n"):]
    body = task[task.index("content: |\n") + len("content: |\n"):]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line)
    return textwrap.dedent("\n".join(lines)) + "\n"


@unittest.skipUnless(shutil.which("bash"), "bash is required")
class LinuxIdleStopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "bin").mkdir()
        self.log = self.root / "log"
        self.stops = self.root / "stops"
        self.program("logger", f"echo \"$*\" >> '{self.log}'")
        self.program("systemctl", f"echo \"$*\" >> '{self.stops}'")
        self.program("busy-check", ":")
        self.program("python3", f"exec '{sys.executable}' \"$@\"")
        (self.root / "uptime").write_text("7200.00 7200.00\n")
        (self.root / "armed").touch()
        self.process(1, "systemd")
        self.process(700, "amazon-ssm-agen")
        self.process(710, "ssm-agent-worke")

        script = idle_stop_script()
        for pattern, value in (
            (r"\{\{ idle_stop_minutes \}\}", "10"),
            (r"\{\{ \(idle_stop_minutes / 5\) \| int \}\}", "2"),
            (r"\{\{ busy_check_cmd \}\}", "busy-check"),
            (r"/proc/uptime", str(self.root / "uptime")),
            (r"/proc/\[0-9\]\*/comm", str(self.root / "proc") + "/[0-9]*/comm"),
            (r"/run/idle-stop\.count", str(self.root / "count")),
            (r"/etc/idle-stop-armed", str(self.root / "armed")),
        ):
            script, found = re.subn(pattern, value, script)
            self.assertGreater(found, 0, pattern)
        self.assertNotIn("{{", script)
        self.script = self.root / "idle-stop"
        self.script.write_text(script)

    def program(self, name, body):
        path = self.root / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def process(self, number, name):
        """A running process. The kernel cuts its name at 15 characters."""
        folder = self.root / "proc" / str(number)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "comm").write_text(f"{name}\n")

    def dcv(self, answer, code=0):
        self.program("dcv", f"echo '{answer}'; exit {code}")

    def check(self, times=2):
        for _ in range(times):
            run = subprocess.run(
                ["bash", str(self.script)], capture_output=True, text=True, timeout=20,
                env={"PATH": f"{self.root / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin"},
            )
            self.assertEqual(run.returncode, 0, run.stderr)
        return self.log.read_text()

    def assert_stays_up(self, reason):
        self.assertIn(reason, self.check())
        self.assertFalse(self.stops.exists())

    def test_a_machine_without_dcv_stops_when_it_is_idle(self):
        self.check(times=1)
        self.assertFalse(self.stops.exists())
        self.check(times=1)
        self.assertEqual(self.stops.read_text(), "poweroff\n")

    def test_a_dcv_desktop_with_no_client_stops(self):
        self.dcv('{"id": "console", "num-of-connections": 0}')
        self.check()
        self.assertEqual(self.stops.read_text(), "poweroff\n")

    def test_a_connected_dcv_client_keeps_it_up(self):
        self.dcv('{"id": "console", "num-of-connections": 1}')
        self.assert_stays_up("dcv=1")

    def test_an_unknown_dcv_state_keeps_it_up(self):
        for answer, code in (
            ("", 1), ("not json", 0), ("{}", 0), ('{"num-of-connections": "0"}', 0),
            ('{"num-of-connections": -1}', 0),
        ):
            with self.subTest(answer=answer, code=code):
                self.dcv(answer, code)
                self.assert_stays_up("dcv=unknown")

    def test_a_session_manager_session_keeps_it_up(self):
        self.process(720, "ssm-session-wor")
        self.assert_stays_up("sessions=1")

    def test_processes_that_cannot_be_read_keep_it_up(self):
        shutil.rmtree(self.root / "proc")
        self.assert_stays_up("sessions=unknown")

    def test_work_in_flight_keeps_it_up(self):
        self.program("busy-check", "echo 0123456789ab")
        self.assert_stays_up("work=1")

    def test_a_busy_check_that_fails_keeps_it_up(self):
        self.program("busy-check", "exit 1")
        self.assert_stays_up("work=1")

    def test_a_machine_that_just_started_stays_up(self):
        (self.root / "uptime").write_text("60.00 60.00\n")
        self.assert_stays_up("uptime=60s")

    def test_a_disarmed_machine_only_logs(self):
        (self.root / "armed").unlink()
        self.assert_stays_up("disarmed")


if __name__ == "__main__":
    unittest.main()
