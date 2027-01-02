"""Check the AWS CLI's tab completion: its version, and a real Tab in a login shell."""

import json
import os
import pty
import re
import select
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


LINUX = Path(__file__).resolve().parents[2] / "linux"
RELEASES = "https://github.com/fizz/aws-static-complete/releases/download/"
COMPLETION = "/usr/local/share/bash-completion/completions/aws"
PACKAGED = "/usr/share/bash-completion/completions/aws"
# Images with python3, bash-completion and the AWS CLI, separated by spaces.
IMAGES = os.environ.get("COMPLETION_TEST_IMAGES", "").split()
# A folder with the releases in it: <version>/<file>.
FILES = os.environ.get("COMPLETION_FILES")
SYSTEMS = {"amzn": "al2023", "ubuntu": "ubuntu"}


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)


class CompletionTest(unittest.TestCase):
    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("ansible-playbook is required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def playbook(self, *args):
        return subprocess.run(
            ["ansible-playbook", *args], capture_output=True, text=True, timeout=120,
            env={
                **os.environ, "ANSIBLE_LOCAL_TEMP": str(self.root / "local"), "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "no_proxy": "*",
            },
        )

    def pinned(self, system, **settings):
        """aws_completers and aws_cli_version, as the playbook sees them."""
        (self.root / "pins.yml").write_text(
            "- hosts: localhost\n  gather_facts: false\n"
            f"  vars_files: ['{LINUX}/vars/mise.yml', '{LINUX}/vars/{system}.yml']\n  tasks:\n"
            "    - ansible.builtin.copy:\n"
            "        content: '{{ [aws_completers, aws_cli_version | default(none)] | to_json }}'\n"
            f"        dest: {self.root}/pins.json\n        mode: '0644'\n"
        )
        run = self.playbook(str(self.root / "pins.yml"), "-e", json.dumps(settings))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads((self.root / "pins.json").read_text())


class PinTests(CompletionTest):
    def test_each_completion_is_for_its_own_version(self):
        for system in SYSTEMS.values():
            completers, _ = self.pinned(system)
            self.assertGreater(len(completers), 0)
            for version, completer in completers.items():
                with self.subTest(system, version=version):
                    self.assertRegex(completer["url"], rf"^{re.escape(RELEASES + version)}/_aws_\w+\.bash$")
                    self.assertRegex(completer["sha256"], r"^[0-9a-f]{64}$")

    def test_on_ubuntu_it_follows_the_cli_that_the_playbook_installs(self):
        completers, cli = self.pinned("ubuntu")
        self.assertEqual(list(completers), [cli])
        completers, _ = self.pinned("ubuntu", aws_cli_version="9.8.7")
        self.assertEqual(list(completers), ["9.8.7"])
        self.assertTrue(completers["9.8.7"]["url"].endswith("/9.8.7/_aws_static_complete.bash"))

    def test_both_systems_install_what_loads_it(self):
        for system in SYSTEMS.values():
            with self.subTest(system):
                packages = (LINUX / f"tasks/{system}.yml").read_text().split("state: present")[0]
                self.assertIn("bash-completion", packages)

    def test_it_comes_after_the_cli(self):
        play = (LINUX / "furnish.yml").read_text()
        self.assertLess(play.index("'tasks/{{ os_key }}.yml'"), play.index("tasks/aws-completion.yml"))


class TabTests(CompletionTest):
    def setUp(self):
        super().setUp()
        if not (shutil.which("docker") and IMAGES and FILES):
            self.skipTest("docker, COMPLETION_TEST_IMAGES and COMPLETION_FILES are required")

    def each(self, case):
        for image in IMAGES:
            with self.subTest(image):
                self.container = docker(
                    "run", "--detach", "--network", "none", "--volume", f"{FILES}:/releases:ro", image, "sleep", "600",
                ).stdout.strip()
                try:
                    self.system = SYSTEMS[self.inside(". /etc/os-release; echo $ID").stdout.strip()]
                    self.version = self.inside("aws --version").stdout.split("/")[1].split()[0]
                    self.inside("useradd --create-home --shell /bin/bash alice")
                    case()
                finally:
                    docker("rm", "--force", self.container)

    def inside(self, command):
        return docker("exec", self.container, "bash", "-c", command)

    def furnish(self, **settings):
        completers, _ = self.pinned(self.system)
        for completer in completers.values():
            completer["url"] = completer["url"].replace(RELEASES, "file:///releases/")
        shutil.copytree(LINUX / "tasks", self.root / "tasks", dirs_exist_ok=True)
        (self.root / "play.yml").write_text(
            "- hosts: all\n  gather_facts: false\n  tasks:\n"
            "    - ansible.builtin.include_tasks: tasks/aws-completion.yml\n"
        )
        return self.playbook(
            "-i", f"{self.container},", "-c", "community.docker.docker", str(self.root / "play.yml"),
            "-e", json.dumps({"aws_completers": completers, "installers_from_s3": False, **settings}),
        )

    def tab(self, typed, wanted):
        """Type in alice's login shell, press Tab, and return the screen."""
        ours, theirs = pty.openpty()
        shell = subprocess.Popen(
            ["docker", "exec", "--interactive", "--tty", "--user", "alice", "--workdir", "/home/alice",
             self.container, "bash", "--login", "-i"],
            stdin=theirs, stdout=theirs, stderr=theirs,
        )
        os.close(theirs)
        screen = ""
        try:
            for send, until in (("", "$ "), (typed + "\t", wanted)):
                os.write(ours, send.encode())
                deadline = time.monotonic() + 5
                while until not in screen and time.monotonic() < deadline:
                    if select.select([ours], [], [], 0.2)[0]:
                        screen += re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]|\x07", "", os.read(ours, 4096).decode())
        finally:
            shell.kill()
            shell.wait()
            os.close(ours)
        return screen

    def assert_completes(self):
        for typed, wanted in (
            ("aws s3 pres", "aws s3 presign"),
            ("aws ec2 wait instance-ru", "aws ec2 wait instance-running"),
        ):
            self.assertIn(wanted, self.tab(typed, wanted))

    def test_a_login_shell_completes_with_no_network_and_no_python(self):
        def case():
            packaged = self.inside(f"sha256sum {PACKAGED}").stdout
            run = self.furnish()
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("changed=0", self.furnish().stdout)
            self.assertEqual(self.inside(f"sha256sum {PACKAGED}").stdout, packaged)
            self.inside("chmod a-x $(readlink -f $(command -v python3 aws aws_completer))")
            denied = docker("exec", "--user", "alice", self.container, "python3", "--version")
            self.assertNotEqual(denied.returncode, 0)
            self.assert_completes()
        self.each(case)

    def test_the_image_has_the_version_that_is_pinned(self):
        def case():
            self.assertIn(self.version, self.pinned(self.system)[0])
        self.each(case)

    def test_another_cli_version_gets_no_completion_and_the_play_says_so(self):
        def case():
            self.assertEqual(self.furnish().returncode, 0)
            self.inside("printf '#!/bin/sh\\necho aws-cli/9.8.7 Python/3\\n' > $(readlink -f $(command -v aws))")
            run = self.furnish()
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("AWS CLI 9.8.7 is not in aws_completers", run.stdout)
            self.assertNotEqual(self.inside(f"test -e {COMPLETION}").returncode, 0)
        self.each(case)

    def test_a_file_for_another_version_stops_the_play(self):
        def case():
            other = next(path for path in Path(FILES).glob("*/*.bash") if path.parent.name != self.version)
            digest = subprocess.run(["shasum", "-a", "256", str(other)], capture_output=True, text=True).stdout.split()[0]
            run = self.furnish(aws_completers={self.version: {
                "url": f"file:///releases/{other.relative_to(FILES)}", "sha256": digest,
            }})
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(f"is not for AWS CLI {self.version}", run.stdout)
        self.each(case)

    def test_an_altered_file_is_refused(self):
        def case():
            completers, _ = self.pinned(self.system)
            completer = completers[self.version]
            run = self.furnish(aws_completers={self.version: {
                "url": completer["url"].replace(RELEASES, "file:///releases/"), "sha256": "0" * 64,
            }})
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("did not match", run.stdout)
            self.assertNotEqual(self.inside(f"test -e {COMPLETION}").returncode, 0)
        self.each(case)


if __name__ == "__main__":
    unittest.main()
