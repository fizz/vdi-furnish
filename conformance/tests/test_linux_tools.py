"""Check the Linux command-line tools: the list, the lock, the order of the tasks, and a real install."""

import importlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
TASKS = REPO / "linux/tasks/tools.yml"
PLAYBOOK = REPO / "linux/furnish.yml"
MISE = REPO / "linux/vars/mise.yml"
LIST = REPO / "tools/mise.toml"
LOCK = REPO / "tools/mise.lock"
IMAGE = "amazonlinux:2023"
FILES = os.environ.get("TOOL_FILES")
# The stand-in for GitHub runs inside the container, which has no network.
STAND_IN = "http://127.0.0.1:8000"


def listed_tools():
    return tomllib.loads(LIST.read_text(encoding="utf-8"))["tools"]


class ToolListTests(unittest.TestCase):
    def test_every_tool_is_locked_for_every_platform(self):
        lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))["tools"]
        for name, version in listed_tools().items():
            entry = next((e for e in lock.get(name, []) if e["version"] == version), {})
            for platform in ("linux-x64", "linux-arm64", "windows-x64"):
                with self.subTest(name, platform=platform):
                    locked = entry.get(f"platforms.{platform}", {})
                    self.assertRegex(locked.get("url", ""), r"^https://")
                    self.assertRegex(locked.get("checksum", ""), r"^sha256:[0-9a-f]{64}$")

    def test_the_tasks_name_no_tool(self):
        tasks = TASKS.read_text(encoding="utf-8")
        for name in listed_tools():
            with self.subTest(name):
                self.assertNotRegex(tasks, rf"\b{re.escape(name)}\b")

    def assert_in_order(self, path, *texts):
        source = path.read_text(encoding="utf-8")
        places = [source.index(text) for text in texts]
        self.assertEqual(places, sorted(places), texts)

    def test_tools_come_after_the_packages_and_before_telemetry(self):
        self.assert_in_order(
            PLAYBOOK, "tasks/{{ os_key }}.yml'", "tasks/tools.yml", "tasks/telemetry.yml"
        )

    def test_install_then_shims_then_look(self):
        self.assert_in_order(
            TASKS, "checksum:", "mise.lock", "install --system --locked", "reshim --system",
            "Check that every tool answers",
        )


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=300)


def missing_for_a_real_run():
    if not (shutil.which("docker") and shutil.which("ansible-playbook")):
        return "docker and ansible-playbook are required"
    try:
        importlib.import_module("ansible_collections.community.docker")
    except ImportError:
        return "this Python must have Ansible and the community.docker collection"
    if docker("image", "inspect", IMAGE).returncode:
        return f"the image {IMAGE} is required"
    if not FILES:
        return "TOOL_FILES is not set"
    return None


class ToolInstallTests(unittest.TestCase):
    """Run the real tasks against a fresh container, with a stand-in for GitHub."""

    @classmethod
    def setUpClass(cls):
        if reason := missing_for_a_real_run():
            raise unittest.SkipTest(reason)
        import yaml

        cls.settings = {
            **yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]["vars"],
            **yaml.safe_load(MISE.read_text(encoding="utf-8")),
        }
        machine = docker("run", "--rm", "--network", "none", IMAGE, "uname", "-m").stdout.strip()
        platform = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}[machine]
        lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))["tools"]
        urls = [cls.settings["mise_downloads"][machine]["url"]]
        urls += [e[f"platforms.{platform}"]["url"] for entries in lock.values() for e in entries]
        cls.www = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.www.cleanup)
        for url in urls:
            source = Path(FILES, url.rsplit("/", 1)[1])
            if not source.is_file():
                raise unittest.SkipTest(f"{source} is required")
            target = Path(cls.www.name, url.removeprefix("https://github.com/"))
            target.parent.mkdir(parents=True)
            shutil.copy(source, target)
        os.chmod(cls.www.name, 0o755)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "linux").mkdir()
        shutil.copytree(REPO / "tools", self.root / "tools")
        started = docker(
            "run", "--detach", "--network", "none", "--volume", f"{self.www.name}:/www:ro", IMAGE,
            "python3", "-m", "http.server", "8000", "--bind", "127.0.0.1", "--directory", "/www",
        )
        self.assertEqual(started.returncode, 0, started.stderr)
        self.container = started.stdout.strip()
        self.addCleanup(docker, "rm", "--force", self.container)
        probe = f"import urllib.request; urllib.request.urlopen('{STAND_IN}')"
        for _ in range(50):
            if not docker("exec", self.container, "python3", "-c", probe).returncode:
                return
            time.sleep(0.1)
        self.fail("the stand-in for GitHub did not start")

    def furnish(self, **settings):
        downloads = {
            machine: {**download, "url": download["url"].replace("https://github.com", STAND_IN)}
            for machine, download in self.settings["mise_downloads"].items()
        }
        play = [{
            "hosts": "all",
            "gather_facts": False,
            "vars": {**self.settings, "mise_downloads": downloads, **settings},
            "environment": {
                "MISE_URL_REPLACEMENTS": json.dumps({"https://github.com": STAND_IN}),
            },
            "tasks": [{"ansible.builtin.include_tasks": str(TASKS)}],
        }]
        (self.root / "linux/play.json").write_text(json.dumps(play))
        run = subprocess.run(
            [
                "ansible-playbook", "-i", f"{self.container},", "-c", "community.docker.docker",
                "-e", "ansible_python_interpreter=/usr/bin/python3",
                str(self.root / "linux/play.json"),
            ],
            capture_output=True, text=True, timeout=600,
            env={
                **os.environ,
                "ANSIBLE_LOCAL_TEMP": str(self.root / "local"),
                "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
                "no_proxy": "*",
            },
        )
        self.assertIn("PLAY RECAP", run.stdout, run.stdout + run.stderr)
        return run

    def assert_stops(self, run, message):
        self.assertNotEqual(run.returncode, 0, run.stdout)
        self.assertIn(message, run.stdout)

    def inside(self, command, user="root"):
        return docker("exec", "--user", user, self.container, "bash", "-lc", command)

    def changed(self, run):
        self.assertEqual(run.returncode, 0, run.stdout)
        return int(re.search(r"changed=(\d+)", run.stdout)[1])

    def test_a_first_run_installs_and_a_second_changes_nothing(self):
        self.assertGreater(self.changed(self.furnish()), 0)
        self.assertEqual(self.changed(self.furnish()), 0)

    def test_an_ordinary_account_runs_every_tool_from_a_login_shell(self):
        self.changed(self.furnish())
        self.inside("echo 'dev:x:1000:1000::/tmp:/bin/bash' >> /etc/passwd")
        for name, version in listed_tools().items():
            with self.subTest(name):
                run = self.inside(f"cd && {name} --version", user="dev")
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn(version, run.stdout)

    def test_a_wrong_checksum_for_mise_stops(self):
        downloads = {
            machine: {"url": download["url"].replace("https://github.com", STAND_IN), "sha256": "0" * 64}
            for machine, download in self.settings["mise_downloads"].items()
        }
        self.assert_stops(self.furnish(mise_downloads=downloads), "checksum")
        self.assertNotEqual(self.inside("test -e /usr/local/bin/mise").returncode, 0)

    def test_a_wrong_checksum_for_a_tool_stops(self):
        lock = self.root / "tools/mise.lock"
        lock.write_text(re.sub(r"sha256:[0-9a-f]{64}", "sha256:" + "0" * 64, lock.read_text()))
        self.assert_stops(self.furnish(), "Checksum mismatch")

    def test_a_tool_without_a_lock_entry_stops(self):
        with (self.root / "tools/mise.toml").open("a") as tools:
            tools.write('jq = "1.8.1"\n')
        self.assert_stops(self.furnish(), "jq@1.8.1 is not in the lockfile")

    def test_a_tool_that_answers_with_another_version_stops(self):
        self.changed(self.furnish())
        name, version = next(iter(listed_tools().items()))
        broken = self.inside(
            f"f=$(mise which {name}) && printf '#!/bin/sh\\necho 1{version}\\n' > \"$f\""
        )
        self.assertEqual(broken.returncode, 0, broken.stderr)
        self.assert_stops(self.furnish(), f"{name} does not answer with version {version}")

    def test_only_the_program_named_for_a_tool_is_asked_for_version(self):
        # `uvx version` would download a package called version and run it.
        self.changed(self.furnish())
        replaced = self.inside(
            "for p in uv uvx; do f=$(mise which $p) && rm \"$f\" && "
            "printf '#!/bin/sh\\necho \"${0##*/} $*\" >> /tmp/asked\\n' > \"$f\" && "
            "chmod 755 \"$f\"; done"
        )
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assert_stops(self.furnish(), "uv does not answer with version")
        asked = self.inside("cat /tmp/asked").stdout.splitlines()
        self.assertIn("uv version", asked)
        self.assertNotIn("uvx version", asked)

    def test_another_processor_stops(self):
        self.assert_stops(self.furnish(mise_downloads={}), "Unsupported processor")


if __name__ == "__main__":
    unittest.main()
