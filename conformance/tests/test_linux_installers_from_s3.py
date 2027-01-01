"""Check the installers that come from S3: the list, the copy to the bucket, and a furnish with no network."""

import hashlib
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

from aws_stand_in import ACCOUNT, INSTALLERS, OTHER_ACCOUNT, REGION, Aws


REPO = Path(__file__).resolve().parents[2]
LINUX = REPO / "linux"
IMAGE = os.environ.get("INSTALLER_TEST_IMAGE", "vdi-furnish-test:al2023")
FILES = os.environ.get("TOOL_FILES")
PROCESSORS = {"x86_64": "linux-x64", "aarch64": "linux-arm64"}

# Runs inside the container, in front of the same folder as the bucket below. Like S3, it
# refuses a request with no signature, and a HEAD request on a link that was signed for GET.
MACHINE_SIDE = """
import http.server, os, sys
class Bucket(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if "X-Amz-Signature=" not in self.path: return self.send_error(403)
        super().do_GET()
    def do_HEAD(self): self.send_error(403)
os.chdir("/bucket")
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Bucket).serve_forever()
"""


def key(installer):
    return f"installers/{installer['sha256']}/{installer['url'].rsplit('/', 1)[1]}"


class BucketTest(unittest.TestCase):
    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("ansible-playbook is required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        shutil.copytree(LINUX, self.root / "linux")
        shutil.copytree(REPO / "tools", self.root / "tools")
        shutil.copytree(REPO / "s3", self.root / "s3")
        self.aws = Aws(self)

    def playbook(self, *args):
        return self.aws.run(self.root, "ansible-playbook", *args)

    def stock(self, **settings):
        settings = {
            "installer_cache": str(self.root / "cache"),
            **settings,
        }
        return self.playbook(str(self.root / "linux/stock.yml"), "-e", json.dumps(settings))

    def list_for(self, processor, **settings):
        """The list, as the playbooks see it."""
        play = [{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars_files": ["vars/mise.yml", "vars/al2023.yml"],
            "vars": {"installer_processor": processor, "tailnet_enabled": False, **settings},
            "tasks": [{"ansible.builtin.copy": {
                "content": "{{ installers | to_json }}", "dest": str(self.root / "list.json"), "mode": "0644",
            }}],
        }]
        (self.root / "linux/list.json").write_text(json.dumps(play))
        run = self.playbook(str(self.root / "linux/list.json"))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads((self.root / "list.json").read_text())


class InstallerListTests(BucketTest):
    def test_the_list_has_every_tool_in_the_lock(self):
        lock = tomllib.loads((REPO / "tools/mise.lock").read_text())["tools"]
        for processor, platform in PROCESSORS.items():
            with self.subTest(processor):
                listed = {item["url"]: item["sha256"] for item in self.list_for(processor)}
                for name, entries in lock.items():
                    for entry in entries:
                        tool = entry[f"platforms.{platform}"]
                        self.assertEqual("sha256:" + listed.get(tool["url"], ""), tool["checksum"], name)
                # mise, Compose, Buildx and the AWS CLI's tab completion
                self.assertEqual(len(listed), 4 + sum(map(len, lock.values())))

    def test_everything_listed_is_pinned(self):
        for processor in PROCESSORS:
            for item in self.list_for(processor, tailnet_enabled=True):
                with self.subTest(processor, url=item["url"]):
                    self.assertRegex(item["url"], r"^https://[^{} ]+$")
                    self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")

    def test_tailscale_is_listed_only_with_the_tailnet_on(self):
        for enabled in (False, True):
            with self.subTest(enabled):
                urls = [item["url"] for item in self.list_for("x86_64", tailnet_enabled=enabled)]
                self.assertEqual(any("tailscale" in url for url in urls), enabled)


class OperatingSystemTests(BucketTest):
    def test_ubuntu_stops_only_with_the_setting_on(self):
        source = (LINUX / "furnish.yml").read_text()
        name = "Stop if the installers cannot come from S3 on this operating system"
        task = source[source.index(f"    - name: {name}"):source.index("    - name: Load the operating system's")]
        for system, from_s3, stops in (("ubuntu", True, True), ("ubuntu", False, False), ("al2023", True, False)):
            with self.subTest(system, from_s3=from_s3):
                play = f"- hosts: localhost\n  gather_facts: false\n  tasks:\n{task}"
                (self.root / "play.yml").write_text(play)
                settings = json.dumps({"os_key": system, "installers_from_s3": from_s3})
                run = self.playbook(str(self.root / "play.yml"), "-e", settings)
                self.assertEqual(run.returncode != 0, stops, run.stdout + run.stderr)
                self.assertEqual("Amazon Linux 2023 only" in run.stdout, stops)


class StockTests(BucketTest):
    def serve(self, name, body, sha256=None):
        self.aws.source[name] = body
        return {
            "url": f"{self.aws.url}/source/{name}",
            "sha256": sha256 or hashlib.sha256(body).hexdigest(),
        }

    def test_files_go_to_the_bucket_under_their_checksums(self):
        files = [self.serve("one.tar.gz", b"one"), self.serve("two", b"two")]
        run = self.stock(installers=files)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.aws.objects(INSTALLERS), sorted(map(key, files)))

    def test_a_second_run_changes_nothing(self):
        files = [self.serve("small", b"small"), self.serve("large", bytes(20_000_000))]
        self.stock(installers=files)
        self.assertIn("changed=0", self.stock(installers=files).stdout)

    def test_a_file_that_does_not_match_its_checksum_never_reaches_the_bucket(self):
        files = [self.serve("good", b"good"), self.serve("altered", b"altered", sha256="0" * 64)]
        run = self.stock(installers=files)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("did not match", run.stdout)
        self.assertEqual(self.aws.owners, {})

    def test_another_accounts_bucket_gets_no_files(self):
        self.aws.add_bucket(INSTALLERS, OTHER_ACCOUNT)
        run = self.stock(installers=[self.serve("one", b"one")])
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(f"Your credentials cannot use {INSTALLERS}", run.stdout + run.stderr)
        self.assertEqual(self.aws.objects(INSTALLERS), [])

    def test_every_call_names_the_expected_owner(self):
        self.stock(installers=[self.serve("one", b"one")])
        self.assertEqual(self.aws.without_owner, [])


class PlaybookTests(unittest.TestCase):
    def test_it_is_off_by_default(self):
        self.assertRegex((LINUX / "furnish.yml").read_text(), r"(?m)^    installers_from_s3: false$")


class LinkTests(BucketTest):
    def test_links_use_the_regional_address_and_expire(self):
        # An S3 gateway endpoint routes only the addresses of its own Region.
        code = (
            "import buckets; "
            "print(buckets.link(buckets.client('s3', 'us-west-2'), 'name', 'a/b'))"
        )
        python = (Path(shutil.which("ansible-playbook")).read_text().splitlines()[0]).removeprefix("#!")
        run = subprocess.run(
            [python, "-c", code], capture_output=True, text=True,
            env={"PYTHONPATH": str(REPO / "s3"), "AWS_ACCESS_KEY_ID": "not-a-real-key", "AWS_SECRET_ACCESS_KEY": "not-a-real-secret"},
        )
        self.assertRegex(run.stdout, r"^https://name\.s3\.us-west-2\.amazonaws\.com/a/b\?", run.stderr)
        self.assertIn("X-Amz-Expires=3600", run.stdout)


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


class OfflineFurnishTests(BucketTest):
    """Stock a stand-in bucket, then run the real tasks in a container that has no network."""

    @classmethod
    def setUpClass(cls):
        if reason := missing_for_a_real_run():
            raise unittest.SkipTest(reason)

    def setUp(self):
        super().setUp()
        self.processor = docker("run", "--rm", "--network", "none", IMAGE, "uname", "-m").stdout.strip()
        self.installers = self.list_for(self.processor, tailnet_enabled=True)
        for item in self.installers:
            name = item["url"].rsplit("/", 1)[1]
            if not Path(FILES, name).is_file():
                self.skipTest(f"{name} is required in TOOL_FILES")
            target = self.root / "cache" / item["sha256"] / name
            target.parent.mkdir(parents=True)
            shutil.copy(Path(FILES, name), target)
        run = self.stock(installer_processor=self.processor, tailnet_enabled=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.aws.objects(INSTALLERS), sorted(map(key, self.installers)))
        for path in self.aws.root.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        started = docker(
            "run", "--detach", "--network", "none", "--volume", f"{self.aws.root}:/bucket:ro",
            IMAGE, "python3", "-c", MACHINE_SIDE, str(self.aws.port),
        )
        self.assertEqual(started.returncode, 0, started.stderr)
        self.container = started.stdout.strip()
        self.addCleanup(docker, "rm", "--force", self.container)
        probe = f"import socket; socket.create_connection(('127.0.0.1', {self.aws.port}))"
        for _ in range(100):
            if not docker("exec", self.container, "python3", "-c", probe).returncode:
                return
            time.sleep(0.1)
        self.fail("the stand-in for the bucket did not start")

    def run_tasks(self, tasks, **settings):
        import yaml

        defaults = yaml.safe_load((LINUX / "furnish.yml").read_text())[0]["vars"]
        play = [{
            "hosts": "all", "gather_facts": False,
            "vars_files": ["vars/mise.yml", "vars/al2023.yml"],
            "vars": {
                **defaults, "installers_from_s3": True, "tailnet_enabled": True, "os_key": "al2023",
                **settings,
            },
            "tasks": tasks,
        }]
        (self.root / "linux/play.json").write_text(json.dumps(play))
        # The interpreter is set for the container only. localhost makes the links.
        (self.root / "hosts.json").write_text(json.dumps({"all": {"hosts": {self.container: {
            "ansible_connection": "community.docker.docker",
            "ansible_python_interpreter": "/usr/bin/python3",
            # From the inventory, for a real workspace.
            "owner_id": ACCOUNT, "placement": {"region": REGION},
        }}}}))
        run = self.playbook("-i", str(self.root / "hosts.json"), str(self.root / "linux/play.json"))
        self.assertIn("PLAY RECAP", run.stdout, run.stdout + run.stderr)
        return run

    def furnish(self, **settings):
        return self.run_tasks(
            [{"ansible.builtin.include_tasks": f"tasks/{name}.yml"} for name in ("al2023", "aws-completion", "tools")],
            **settings,
        )

    def inside(self, command):
        return docker("exec", self.container, "bash", "-lc", command)

    def stored(self, part):
        """The bucket's copy of the one installer whose link has this text in it."""
        [item] = [item for item in self.installers if part in item["url"]]
        return self.aws.root / INSTALLERS / key(item)

    def assert_refused(self, part, message):
        path = self.stored(part)
        path.write_bytes(path.read_bytes()[:-1] + b"x")
        run = self.furnish()
        self.assertNotEqual(run.returncode, 0, run.stdout)
        self.assertRegex(run.stdout, message)

    def test_everything_installs_with_no_network(self):
        self.assertNotEqual(self.inside("curl -sS --max-time 5 https://github.com").returncode, 0)
        run = self.furnish()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        tools = tomllib.loads((REPO / "tools/mise.toml").read_text())["tools"]
        for name, version in tools.items():
            with self.subTest(name):
                self.assertIn(version, self.inside(f"{name} --version").stdout)
        for command in ("docker compose version", "docker buildx version", "tailscale version"):
            with self.subTest(command):
                answer = self.inside(command)
                self.assertEqual(answer.returncode, 0, answer.stderr)
        version = self.inside("aws --version").stdout.split("/")[1].split()[0]
        completion = self.inside("bash -lic '_completion_loader aws; complete -p aws; head -3 /usr/local/share/bash-completion/completions/aws'")
        self.assertRegex(completion.stdout, r"complete -F \w+ aws\n")
        self.assertIn(f"AWS CLI {version} |", completion.stdout)
        again = self.furnish()
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn("changed=0", again.stdout)

    def test_an_altered_mise_is_refused(self):
        self.assert_refused("/jdx/mise/", "did not match")
        self.assertNotEqual(self.inside("test -e /usr/local/bin/mise").returncode, 0)

    def test_an_altered_tool_is_refused(self):
        self.assert_refused("/casey/just/", "Checksum mismatch")
        self.assertNotEqual(self.inside("just --version").returncode, 0)

    def test_an_altered_compose_plugin_is_refused(self):
        self.assert_refused("/docker/compose/", "did not match")
        self.assertNotEqual(self.inside("docker compose version").returncode, 0)

    def test_an_altered_tab_completion_is_refused(self):
        self.assert_refused("/aws-static-complete/", "did not match")

    def test_an_altered_tailscale_package_is_refused(self):
        self.assert_refused("tailscale", "did not match")
        self.assertNotEqual(self.inside("rpm -q tailscale").returncode, 0)

    def test_a_file_that_is_not_in_the_bucket_stops(self):
        self.stored("/docker/buildx/").unlink()
        run = self.furnish()
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Run stock.yml", run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
