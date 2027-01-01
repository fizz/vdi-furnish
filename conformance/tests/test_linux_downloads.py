"""Check that the Linux playbook runs no download that it has not checked."""

import re
import unittest
from pathlib import Path


LINUX = Path(__file__).resolve().parents[2] / "linux"


class LinuxDownloadTests(unittest.TestCase):
    def setUp(self):
        files = [LINUX / "furnish.yml", LINUX / "stock.yml", *sorted((LINUX / "tasks").glob("*.yml"))]
        self.tasks = [
            (path.name, task)
            for path in files
            for task in re.split(r"(?m)^(?= *- name: )", path.read_text(encoding="utf-8"))
        ]

    def test_every_download_has_a_pinned_checksum(self):
        downloads = [(name, task) for name, task in self.tasks if "get_url:" in task]
        self.assertGreater(len(downloads), 0)
        for name, task in downloads:
            with self.subTest(name, task=task.splitlines()[0].strip()):
                self.assertRegex(task, r"checksum: 'sha256:\{\{ ")

    def test_no_task_downloads_in_a_shell(self):
        for name, task in self.tasks:
            code = "\n".join(line for line in task.splitlines() if not line.strip().startswith("#"))
            with self.subTest(name, task=task.splitlines()[0].strip() if task.strip() else ""):
                self.assertNotRegex(code, r"\b(curl|wget) +\S")

    def test_every_program_is_pinned_for_both_processors(self):
        for system, names in (("ubuntu", ["aws_cli"]), ("al2023", ["docker_compose", "docker_buildx"])):
            settings = (LINUX / f"vars/{system}.yml").read_text(encoding="utf-8")
            for name in names:
                with self.subTest(name):
                    self.assertRegex(settings, rf"(?m)^{name}_version: v?\d+\.\d+\.\d+$")
                    self.assertRegex(
                        settings,
                        rf"(?m)^{name}_sha256:\n  x86_64: [0-9a-f]{{64}}\n  aarch64: [0-9a-f]{{64}}$",
                    )

    def test_no_download_link_names_a_processor(self):
        for name, task in self.tasks:
            for link in re.findall(r"get_url:\n +url: (.*)", task):
                with self.subTest(name, link=link):
                    self.assertNotRegex(link, r"x86_64|amd64|aarch64|arm64")

if __name__ == "__main__":
    unittest.main()
