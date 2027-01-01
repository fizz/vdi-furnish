"""Exercise the Windows idle-stop decision logic on a host with PowerShell Core."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


WINDOWS = Path(__file__).resolve().parents[2] / "windows"
SCRIPT = WINDOWS / "files/idle-stop.ps1"


def split_like_windows(command_line):
    """Split a command line the way a Windows program does (CommandLineToArgvW)."""
    arguments, current, quoted, started = [], "", False, False
    for slashes, character in re.findall(r'(\\*)([^\\]|$)', command_line, re.DOTALL):
        if character == '"':
            current += "\\" * (len(slashes) // 2)
            started = True
            if len(slashes) % 2:
                current += '"'
            else:
                quoted = not quoted
            continue
        current += slashes
        started = started or bool(slashes)
        if character in " \t\n" and not quoted:
            if started:
                arguments.append(current)
            current, started = "", False
        else:
            current += character
            started = True
    return arguments


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell Core (pwsh) is required")
class WindowsIdleStopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.aws_log = self.root / "aws.log"
        self.dcv_clients = self.root / "dcv-clients"
        self.dcv_exit = self.root / "dcv-exit"
        self.work_result = self.root / "work-result"
        self.work_calls = self.root / "work-calls"
        self._executable("aws", f"printf '%s\\n' \"$*\" >> '{self.aws_log}'\n")
        self._executable("dcv", self._dcv_body())
        self._executable("work-check", self._work_body())

        source = SCRIPT.read_text(encoding="utf-8")
        source = re.sub(
            r"(?m)^\$Dcv\s*=.*$",
            f"$Dcv = '{self.dcv_path}'",
            source,
            count=1,
        )
        self.script = self.root / "idle-stop.ps1"
        self.script.write_text(source, encoding="utf-8")
        self._write(self.dcv_clients, "0\n")
        self._write(self.dcv_exit, "0\n")
        self._write(self.work_result, "0\n")

    def tearDown(self):
        self.temp.cleanup()

    @property
    def dcv_path(self):
        return str(self.bin / "dcv")

    def _write(self, path, value):
        path.write_text(value, encoding="utf-8")

    def _executable(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def _dcv_body(self):
        return f"cat '{self.dcv_clients}'\nexit \"$(cat '{self.dcv_exit}')\"\n"

    def _work_body(self):
        return f"echo called >> '{self.work_calls}'\ncat '{self.work_result}'\n"

    def run_gate(self, *, armed=True, checks=1, wsl_distro="", env=None):
        state_root = self.root / "state"
        state_root.mkdir(exist_ok=True)
        if armed:
            (state_root / "idle-stop-armed").touch()
        harness = self.root / "run.ps1"
        harness.write_text(
            "function Invoke-RestMethod {\n"
            "  param($Method, $Uri, $Headers, $TimeoutSec)\n"
            "  if ($env:FAIL_IMDS -eq '1') { throw 'mock IMDS failure' }\n"
            "  if ($Uri -like '*api/token') {\n"
            "    if ($Method -ne 'Put' -or $Headers['X-aws-ec2-metadata-token-ttl-seconds'] -ne '120') { throw 'invalid IMDSv2 token request' }\n"
            "    return 'test-token'\n"
            "  }\n"
            "  if ($Uri -like '*instance-id' -or $Uri -like '*availability-zone') {\n"
            "    if ($Headers['X-aws-ec2-metadata-token'] -ne 'test-token') { throw 'metadata request omitted IMDSv2 token' }\n"
            "    if ($Uri -like '*instance-id') { return 'i-test123' }\n"
            "    return 'us-east-1a'\n"
            "  }\n"
            "  throw \"unexpected metadata URI: $Uri\"\n"
            "}\n"
            "function Get-CimInstance { [pscustomobject]@{ LastBootUpTime = (Get-Date).AddHours(-1) } }\n"
            f"& '{self.script}' -Root '{state_root}' -GraceMinutes 0 "
            f"-IdleChecksToStop {checks} -WslDistro '{wsl_distro}' "
            f"-BusyCheck '{self.bin / 'work-check'}'\n",
            encoding="utf-8",
        )
        child_env = os.environ.copy()
        child_env["PATH"] = f"{self.bin}{os.pathsep}{child_env.get('PATH', '')}"
        if env:
            child_env.update(env)
        result = subprocess.run(
            [shutil.which("pwsh"), "-NoProfile", "-File", str(harness)],
            env=child_env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = state_root / "logs/idle-stop.log"
        return log.read_text(encoding="utf-8") if log.exists() else ""

    def aws_calls(self):
        return self.aws_log.read_text(encoding="utf-8") if self.aws_log.exists() else ""

    def test_armed_idle_machine_issues_instance_stop_with_imds_identity(self):
        log = self.run_gate()
        self.assertIn("i-test123", self.aws_calls())
        self.assertIn("us-east-1", self.aws_calls())
        self.assertIn('"event":"stop_issued"', log)

    def test_attached_dcv_client_prevents_stop(self):
        self._write(self.dcv_clients, "Connected client\n")
        log = self.run_gate()
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"client_attached"', log)

    def test_dcv_probe_failure_fails_closed_and_resets_idle_counter(self):
        self._write(self.dcv_exit, "1\n")
        log = self.run_gate()
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"dcv_query_failed"', log)
        self.assertEqual((self.root / "state/idle-stop.state").read_text().strip(), "0")

    def test_work_in_flight_prevents_stop(self):
        self._write(self.work_result, "2\n")
        log = self.run_gate()
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"work_in_flight"', log)

    def test_work_probe_failure_fails_closed(self):
        # A non-numeric result cannot prove that no work is running.
        self._write(self.work_result, "unknown\n")
        log = self.run_gate()
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"work_query_failed"', log)

    def test_disarmed_machine_logs_would_stop_without_stopping(self):
        log = self.run_gate(armed=False)
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"would_stop"', log)

    def wsl(self, *lines):
        # wsl.exe prints UTF-16.
        listing = self.root / "wsl-listing"
        listing.write_bytes("".join(f"{line}\r\n" for line in lines).encode("utf-16-le"))
        self._executable("wsl.exe", f"cat '{listing}'\n")

    def test_work_in_a_running_distro_prevents_stop(self):
        self.wsl("docker-desktop", "Ubuntu")
        self._write(self.work_result, "2\n")
        log = self.run_gate(wsl_distro="Ubuntu")
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"work_in_flight"', log)

    def test_a_stopped_distro_has_no_work_and_is_not_started(self):
        self.wsl("docker-desktop")
        self.run_gate(wsl_distro="Ubuntu")
        self.assertIn("i-test123", self.aws_calls())
        self.assertFalse(self.work_calls.exists())

    def test_wsl_that_refuses_to_answer_fails_closed(self):
        self.wsl(
            "Running WSL as local system is not supported.",
            "Error code: Wsl/WSL_E_LOCAL_SYSTEM_NOT_SUPPORTED",
        )
        log = self.run_gate(wsl_distro="Ubuntu")
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"work_query_failed"', log)

    def test_idle_threshold_requires_consecutive_samples(self):
        self.run_gate(checks=2)
        self.assertEqual(self.aws_calls(), "")
        self.run_gate(checks=2)
        self.assertIn("i-test123", self.aws_calls())

    def test_imds_failure_fails_closed(self):
        log = self.run_gate(env={"FAIL_IMDS": "1"})
        self.assertEqual(self.aws_calls(), "")
        self.assertIn('"event":"imds_failed"', log)


@unittest.skipUnless(
    shutil.which("pwsh") and shutil.which("ansible-playbook"),
    "PowerShell Core (pwsh) and ansible-playbook are required",
)
class ScheduledTaskTests(unittest.TestCase):
    def test_the_script_receives_the_busy_check_unchanged(self):
        playbook = (WINDOWS / "furnish.yml").read_text(encoding="utf-8")
        arguments = re.search(r"arguments: >-\n((?: {14}.*\n)+)", playbook)[1]
        arguments = " ".join(line.strip() for line in arguments.splitlines())
        busy_check = re.search(r"idle_stop_busy_check: '(.*)'\n", playbook)[1]
        self.assertIn('"', busy_check)
        with tempfile.TemporaryDirectory() as folder:
            rendered = Path(folder, "rendered")
            play = [{
                "hosts": "localhost", "gather_facts": False, "connection": "local",
                "vars": {
                    "root_dir": folder, "idle_stop_busy_check": busy_check,
                    "idle_stop_wsl_distro": "Ubuntu",
                },
                "tasks": [{"ansible.builtin.copy": {"content": arguments, "dest": str(rendered)}}],
            }]
            Path(folder, "play.json").write_text(json.dumps(play))
            run = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", str(Path(folder, "play.json"))],
                capture_output=True, text=True, timeout=120,
                env={
                    **os.environ, "ANSIBLE_LOCAL_TEMP": folder, "ANSIBLE_REMOTE_TEMP": folder,
                    "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "no_proxy": "*",
                },
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            passed = split_like_windows(rendered.read_text())
            self.assertEqual(passed[passed.index("-File") + 1], f"{folder}\\idle-stop.ps1")
            show = Path(folder, "show.ps1")
            header = re.search(r"(?ms)^param\(.*?^\)", SCRIPT.read_text(encoding="utf-8"))[0]
            show.write_text(header + "\n$BusyCheck\n$WslDistro\n")
            shown = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(show), *passed[passed.index("-File") + 2:]],
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(shown.stdout.splitlines(), [busy_check, "Ubuntu"], shown.stderr)


if __name__ == "__main__":
    unittest.main()
