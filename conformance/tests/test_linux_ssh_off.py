"""Check that SSH is off, and that a Session Manager session counts as busy.

The containers run systemd. Each system is tried as it comes, after a boot script that closes SSH,
and without an SSH server. A program with the name of the SSM agent's session process stands in
for a session.
"""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from test_linux_idle_stop import idle_stop_script


PLAYBOOK = Path(__file__).resolve().parents[2] / "linux/furnish.yml"
# Images that start systemd and have python3 and an SSH server, separated by spaces.
IMAGES = os.environ.get("SSH_TEST_IMAGES", "").split()
CLOSE = "for unit in {}; do systemctl disable --now $unit; systemctl mask $unit; done"
CLOSED_AT_BOOT = dict.fromkeys(("ubuntu", "amzn"), CLOSE.format("ssh.socket ssh.service sshd.socket sshd.service"))
NOT_INSTALLED = {
    "ubuntu": "systemctl stop ssh.socket ssh.service; dpkg --purge --force-depends openssh-server",
    "amzn": "systemctl stop sshd.service; rpm -e --nodeps openssh-server",
}
UNITS = {"ubuntu": ("ssh.socket", "ssh.service"), "amzn": ("sshd.service",)}


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, **kwargs)


class Containers(unittest.TestCase):
    def setUp(self):
        if not (shutil.which("docker") and shutil.which("ansible-playbook") and IMAGES):
            self.skipTest("docker, ansible-playbook and SSH_TEST_IMAGES are required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def start(self, image):
        self.container = docker(
            "run", "--detach", "--privileged", "--cgroupns", "private", "--tmpfs", "/run",
            "--tmpfs", "/tmp", "--network", "none", image,
        ).stdout.strip()
        self.addCleanup(docker, "rm", "--force", self.container)
        self.booted()
        self.system = self.inside(". /etc/os-release; echo $ID").stdout.strip()

    def inside(self, command, **kwargs):
        return docker("exec", "--interactive", self.container, "bash", "-c", command, **kwargs)

    def booted(self):
        for _ in range(60):
            if self.inside("systemctl is-system-running").stdout.strip() in ("running", "degraded"):
                return
            time.sleep(1)
        self.fail("systemd did not start")


class SshOffTests(Containers):
    def furnish(self):
        source = PLAYBOOK.read_text()
        section = source[source.index("    # ---- SSH"):source.index("    # ---- tailnet")]
        (self.root / "play.yml").write_text("- hosts: all\n  gather_facts: false\n  tasks:\n" + section)
        run = subprocess.run(
            ["ansible-playbook", "-i", f"{self.container},", "-c", "community.docker.docker", str(self.root / "play.yml")],
            capture_output=True, text=True, timeout=120,
            env={
                **os.environ, "ANSIBLE_LOCAL_TEMP": str(self.root / "local"), "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "no_proxy": "*",
            },
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout

    def answers(self):
        return self.inside("exec 3<>/dev/tcp/127.0.0.1/22").returncode == 0

    def assert_off(self):
        self.assertFalse(self.answers())
        self.assertEqual(self.inside("ss -Hltn '( sport = :22 )'").stdout, "")
        for unit in UNITS[self.system]:
            self.assertEqual(self.inside(f"systemctl is-enabled {unit}").stdout.strip(), "masked", unit)
            self.assertNotEqual(self.inside(f"systemctl is-active {unit}").stdout.strip(), "active", unit)
        wanted = self.inside("ls /etc/systemd/system/*.wants /etc/systemd/system/*.requires").stdout
        self.assertNotIn("ssh", wanted)

    def check(self, prepare):
        for image in IMAGES:
            with self.subTest(image):
                self.start(image)
                self.assertTrue(self.answers(), "SSH must be on before the test")
                self.inside(prepare.get(self.system, "true"))
                self.furnish()
                self.assert_off()
                self.assertIn("changed=0", self.furnish())
                self.inside("systemctl daemon-reexec")
                self.assert_off()
                docker("restart", self.container)
                self.booted()
                self.assert_off()
                self.assertIn("changed=0", self.furnish())

    def test_a_machine_as_it_comes(self):
        self.check({})

    def test_after_a_boot_script_that_closes_ssh(self):
        self.check(CLOSED_AT_BOOT)

    def test_without_an_ssh_server(self):
        self.check(NOT_INSTALLED)


class SessionTests(Containers):
    def idle_check(self):
        script = idle_stop_script()
        for name, value in (("idle_stop_minutes }}", "30"), ("(idle_stop_minutes / 5) | int }}", "6"), ("busy_check_cmd }}", "true")):
            script = script.replace("{{ " + name, value)
        # The container has the uptime of this computer, and no journal to read.
        script = script.replace("up=$(cut -d. -f1 /proc/uptime)", "up=7200")
        self.inside("cat > /usr/local/sbin/logger; chmod +x /usr/local/sbin/logger", input="#!/bin/sh\necho \"$*\"\n")
        return self.inside("bash -s", input=script).stdout

    def test_a_session_is_busy_until_it_ends(self):
        for image in IMAGES:
            with self.subTest(image):
                self.start(image)
                self.assertIn("idle 1/6", self.idle_check())
                self.inside("cp $(readlink -f /usr/bin/python3) /opt/ssm-session-worker")
                for count in (1, 2):
                    docker("exec", "--detach", self.container, "/opt/ssm-session-worker", "-c", "import time; time.sleep(300)")
                    time.sleep(1)
                    self.assertIn(f"busy uptime=7200s sessions={count} ", self.idle_check())
                self.inside("kill $(grep -lx ssm-session-wor /proc/[0-9]*/comm | cut -d/ -f3)")
                time.sleep(1)
                self.assertIn("idle 1/6", self.idle_check())


if __name__ == "__main__":
    unittest.main()
