"""Check that the accounts have passwordless sudo, in a container for each operating system."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


PLAYBOOK = Path(__file__).resolve().parents[2] / "linux/furnish.yml"
# Images with python3, sudo and a docker group, separated by spaces.
IMAGES = os.environ.get("SUDO_TEST_IMAGES", "").split()
NAMES = ("Create the accounts", "Give the accounts passwordless sudo", "Remove the sudo file when there are no accounts")
FILE = "/etc/sudoers.d/vdi-furnish"


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)


class SudoTests(unittest.TestCase):
    def setUp(self):
        if not (shutil.which("docker") and shutil.which("ansible-playbook") and IMAGES):
            self.skipTest("docker, ansible-playbook and SUDO_TEST_IMAGES are required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def start(self, image):
        container = docker("run", "--detach", "--network", "none", image, "sleep", "600").stdout.strip()
        self.addCleanup(docker, "rm", "--force", container)
        return container

    def run_tasks(self, container, users, names=NAMES):
        source = PLAYBOOK.read_text()
        tasks = []
        for name in names:
            start = source.index(f"    - name: {name}\n")
            tasks.append(source[start:source.index("\n\n", start)])
        play = "- hosts: all\n  gather_facts: false\n  become: true\n  tasks:\n" + "\n".join(tasks) + "\n"
        (self.root / "play.yml").write_text(play)
        return subprocess.run(
            [
                "ansible-playbook", "-i", f"{container},", "-c", "community.docker.docker",
                "-e", json.dumps({"workspace_users": [{"name": name} for name in users]}),
                str(self.root / "play.yml"),
            ],
            capture_output=True, text=True, timeout=120,
            env={
                **os.environ, "ANSIBLE_LOCAL_TEMP": str(self.root / "local"), "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "no_proxy": "*",
            },
        )

    def sudo(self, container, user):
        return docker("exec", "--user", user, container, "sudo", "-n", "true").returncode

    def test_every_account_has_sudo_without_a_password(self):
        for image in IMAGES:
            with self.subTest(image):
                container = self.start(image)
                docker("exec", container, "useradd", "outsider")
                run = self.run_tasks(container, ["alice", "bob.smith"])
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                for user in ("alice", "bob.smith"):
                    self.assertEqual(self.sudo(container, user), 0, user)
                    self.assertIn("docker", docker("exec", container, "id", "-nG", user).stdout.split())
                self.assertNotEqual(self.sudo(container, "outsider"), 0)
                owner = docker("exec", container, "stat", "-c", "%U %G %a", FILE).stdout.strip()
                self.assertEqual(owner, "root root 440")
                self.assertIn("changed=0", self.run_tasks(container, ["alice", "bob.smith"]).stdout)

    def test_a_broken_line_is_refused_and_the_old_file_stays(self):
        for image in IMAGES:
            with self.subTest(image):
                container = self.start(image)
                self.run_tasks(container, ["alice"])
                before = docker("exec", container, "cat", FILE).stdout
                self.assertIn("alice", before)
                run = self.run_tasks(container, ["alice", "broken ALL=("], names=NAMES[1:])
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("failed to validate", run.stdout)
                self.assertEqual(docker("exec", container, "cat", FILE).stdout, before)
                self.assertEqual(self.sudo(container, "alice"), 0)

    def test_no_accounts_means_no_file(self):
        for image in IMAGES:
            with self.subTest(image):
                container = self.start(image)
                self.run_tasks(container, ["alice"])
                self.assertEqual(docker("exec", container, "test", "-e", FILE).returncode, 0)
                run = self.run_tasks(container, [])
                self.assertEqual(run.returncode, 0, run.stdout)
                self.assertNotEqual(docker("exec", container, "test", "-e", FILE).returncode, 0)


if __name__ == "__main__":
    unittest.main()
