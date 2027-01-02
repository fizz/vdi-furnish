"""Check the AWS CLI's tab completion in Git Bash: the list, the scripts, and a real Tab."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_windows_installers import STUB, WINDOWS


TASKS = WINDOWS / "tasks/aws-completion.yml"
LIST = WINDOWS / "vars/aws-completion.yml"
LOADER = WINDOWS / "files/aws-completion.sh"
RELEASES = "https://github.com/fizz/aws-static-complete/releases/download/"
GIT = "C:\\Program Files\\Git"
COMPLETION = GIT + "\\usr\\local\\share\\bash-completion\\completions\\aws"
SIGN_IN = GIT + "\\etc\\profile.d\\aws-completion.sh"
OPTIONS = {
    "win_powershell": ["script"],
    "win_file": ["path", "state"],
    "win_get_url": ["url", "dest", "checksum", "checksum_algorithm"],
    "win_copy": ["src", "dest"],
}


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is required")
class TaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        stubs = self.root / "collections/ansible_collections/ansible/windows/plugins/modules"
        stubs.mkdir(parents=True)
        for module, options in OPTIONS.items():
            spec = ", ".join(f'{option}=dict(type="raw")' for option in options)
            (stubs / f"{module}.py").write_text(STUB % (spec, module, module, module))

    def run_tasks(self, found):
        (self.root / "play.json").write_text(json.dumps([{
            "hosts": "localhost", "gather_facts": False, "connection": "local",
            "vars_files": [str(LIST)],
            "tasks": [{"ansible.builtin.include_tasks": str(TASKS)}],
        }]))
        (self.root / "calls").write_text("")
        (self.root / "answers.json").write_text(json.dumps({"win_powershell": {"output": found}}))
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(self.root / "play.json")],
            capture_output=True, text=True, timeout=120,
            env={
                **os.environ,
                "ANSIBLE_COLLECTIONS_PATH": str(self.root / "collections"),
                "ANSIBLE_LOCAL_TEMP": str(self.root / "local"),
                "ANSIBLE_REMOTE_TEMP": str(self.root / "remote"),
                "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
                "no_proxy": "*",
                "STUB_CALLS": str(self.root / "calls"),
                "STUB_ANSWERS": str(self.root / "answers.json"),
            },
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        calls = [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]
        return run.stdout, calls

    def test_the_cli_that_is_installed_chooses_the_file(self):
        for version, name in (("2.44.8", "_aws_static_complete"), ("2.44.1", "_aws_move_outtamyway"),
                              ("2.44.10", "_aws_static_complete")):
            with self.subTest(version):
                _, calls = self.run_tasks([version, GIT])
                download, = [call["args"] for call in calls if call["module"] == "win_get_url"]
                self.assertEqual(download["url"], f"{RELEASES}{version}/{name}.bash")
                self.assertRegex(LIST.read_text(), rf"(?m)^  {re.escape(version)}: {download['checksum']}$")
                self.assertEqual(download["checksum_algorithm"], "sha256")
                self.assertEqual(download["dest"], COMPLETION)
                copied, = [call["args"] for call in calls if call["module"] == "win_copy"]
                self.assertEqual(copied["dest"], SIGN_IN)

    def test_a_version_that_is_not_listed_gets_no_completion_and_the_play_says_so(self):
        output, calls = self.run_tasks(["9.8.7", GIT])
        self.assertEqual(
            [call["args"] for call in calls if call["module"] != "win_powershell"],
            [{"path": SIGN_IN, "state": "absent"}, {"path": COMPLETION, "state": "absent"}],
        )
        self.assertIn("AWS CLI 9.8.7 is not in vars/aws-completion.yml", output)

    def test_nothing_happens_without_git_or_the_cli(self):
        for found in (["2.44.8", "none"], ["none", GIT], ["none", "none"]):
            with self.subTest(found):
                _, calls = self.run_tasks(found)
                self.assertEqual([call["module"] for call in calls], ["win_powershell"])


class ListTests(unittest.TestCase):
    def test_every_version_has_one_checksum(self):
        rows = re.findall(r"(?m)^  (.+): (.+)$", LIST.read_text().split("aws_completers:\n")[1])
        self.assertGreater(len(rows), 0)
        self.assertEqual(len(rows), len(dict(rows)))
        for version, checksum in rows:
            with self.subTest(version):
                self.assertRegex(version, r"^2\.\d+\.\d+$")
                # A letter other than e, so that YAML cannot read it as a number.
                self.assertRegex(checksum, r"^(?=.*[abcdf])[0-9a-f]{64}$")

    def test_the_cli_that_the_playbook_installs_is_listed(self):
        cli = re.search(r"(?m)^  aws_cli:\n(?:    .+\n)*?    version: (.+)$",
                        (WINDOWS / "vars/installers.yml").read_text())[1]
        self.assertRegex(LIST.read_text(), rf"(?m)^  {re.escape(cli)}: ")

    def test_it_comes_after_the_programs(self):
        play = (WINDOWS / "furnish.yml").read_text()
        self.assertIn("vars/aws-completion.yml", play)
        self.assertLess(play.index("tasks/signed-installer.yml"), play.index("tasks/aws-completion.yml"))


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell Core (pwsh) is required")
class FindTests(unittest.TestCase):
    def find(self, programs):
        """Run the script with only these programs on the PATH: {path: what it prints}."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            for path, says in programs.items():
                program = folder / path
                program.parent.mkdir(parents=True, exist_ok=True)
                program.write_text(f"#!/bin/sh\necho '{says}'\n")
                program.chmod(0o755)
            paths = os.pathsep.join(str((folder / path).parent) for path in programs)
            run = subprocess.run(
                [shutil.which("pwsh"), "-NoProfile", "-NonInteractive", "-Command",
                 f"$env:PATH = '{paths}'; & '{WINDOWS / 'files/find-aws-and-git.ps1'}'"],
                capture_output=True, text=True, timeout=60, env={**os.environ, "NO_COLOR": "1"},
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            return run.stdout.replace(str(folder), "FOLDER").splitlines()

    def test_it_prints_the_version_and_the_git_folder(self):
        aws = {"aws/aws": "aws-cli/2.44.8 Python/3.14.10 Windows/11 exe/AMD64"}
        for git in ("Git/cmd/git", "Git/bin/git", "Git/mingw64/bin/git"):
            with self.subTest(git):
                found = self.find({**aws, git: "git", "Git/bin/bash.exe": "bash"})
                self.assertEqual(found, ["2.44.8", "FOLDER/Git"])

    def test_it_prints_none_for_what_is_missing(self):
        self.assertEqual(self.find({"other/thing": ""}), ["none", "none"])
        self.assertEqual(self.find({"aws/aws": "broken", "mingit/cmd/git": "git"}), ["none", "none"])


@unittest.skipUnless(shutil.which("docker"), "docker is required")
class TabTests(unittest.TestCase):
    """Bash 5 in a container, set up as Git Bash is: no bash-completion package."""

    def test_the_first_tab_loads_the_file_and_sign_in_does_not(self):
        image = os.environ.get("GIT_BASH_TEST_IMAGE")
        if not image:
            self.skipTest("GIT_BASH_TEST_IMAGE is required")
        completion = (
            "echo loaded >> ~/loads\n"
            "_fake() { COMPREPLY=($(compgen -W list-multipart-uploads -- \"$2\")); }\n"
            "complete -F _fake aws\n"
        )
        script = (
            "mkdir -p /usr/local/share/bash-completion/completions\n"
            "rm -f /etc/profile.d/bash_completion.sh\n"
            f"cat > /usr/local/share/bash-completion/completions/aws <<'END'\n{completion}END\n"
            f"cat > /etc/profile.d/aws-completion.sh <<'END'\n{LOADER.read_text()}END\n"
            "bash --login -i -c true; test -e ~/loads && echo loaded-at-sign-in\n"
            "printf 'aws() { echo \"GOT <$*>\"; }\\naws list-m\\t\\naws list-mu\\t\\nexit\\n' | bash --login -i\n"
            "cat ~/loads\n"
        )
        run = subprocess.run(["docker", "run", "--rm", "-i", "--network", "none", image, "bash"],
                             input=script, capture_output=True, text=True, timeout=60)
        self.assertNotIn("loaded-at-sign-in", run.stdout)
        self.assertEqual(run.stdout.count("GOT <list-multipart-uploads>"), 2, run.stdout + run.stderr)
        self.assertEqual(run.stdout.splitlines().count("loaded"), 1)


if __name__ == "__main__":
    unittest.main()
