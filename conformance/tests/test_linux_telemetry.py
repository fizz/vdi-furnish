"""Check who can read the process history that linux/tasks/telemetry.yml records."""

import re
import unittest
from pathlib import Path


TASKS = Path(__file__).resolve().parents[2] / "linux/tasks/telemetry.yml"


class AtopHistoryTests(unittest.TestCase):
    """The files contain command lines, which can contain secrets."""

    def setUp(self):
        self.tasks = re.split(r"(?m)^(?=- name: )", TASKS.read_text(encoding="utf-8"))[1:]

    def place(self, text):
        places = [number for number, task in enumerate(self.tasks) if text in task]
        self.assertEqual(len(places), 1, text)
        return places[0]

    def test_new_files_are_for_root_only(self):
        task = self.tasks[self.place("dest: /etc/systemd/system/atop.service.d/")]
        self.assertIn("UMask=0077", task)

    def test_the_folder_and_the_files_in_it_are_for_root_only(self):
        task = self.tasks[self.place('path: "{{ telemetry_atop_log_dir }}"')]
        self.assertIn("mode: u=rwX,go=", task)
        self.assertIn("recurse: true", task)

    def test_the_recorder_starts_after_both(self):
        start = self.place("- name: Run the atop recorder")
        self.assertLess(self.place("UMask=0077"), start)
        self.assertLess(self.place("mode: u=rwX,go="), start)
        self.assertIn("atop_umask is changed", self.tasks[start])


if __name__ == "__main__":
    unittest.main()
