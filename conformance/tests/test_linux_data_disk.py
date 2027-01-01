"""Check which disk becomes the data volume, and that no disk with anything on it is formatted.

The disks are loop devices, made from files inside a container. A stand-in for lsblk lists only
them, as EBS volumes, so the tests never look at another disk.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


LINUX = Path(__file__).resolve().parents[2] / "linux"
# Images with python3, util-linux, sfdisk, e2fsprogs and xfsprogs, separated by spaces.
IMAGES = os.environ.get("DISK_TEST_IMAGES", "").split()
EBS = "Amazon Elastic Block Store"
INSTANCE_STORE = "Amazon EC2 NVMe Instance Storage"
MIB = 1024 * 1024
NAMES = ("Find the data volume", "Format the data volume", "Mount the data volume")


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=180, **kwargs)


class DataDiskTests(unittest.TestCase):
    def setUp(self):
        if not (shutil.which("docker") and shutil.which("ansible-playbook") and IMAGES):
            self.skipTest("docker, ansible-playbook and DISK_TEST_IMAGES are required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def each(self, case):
        for image in IMAGES:
            with self.subTest(image):
                self.container = docker(
                    "run", "--detach", "--privileged", "--network", "none", "--volume", "/dev:/dev",
                    image, "sleep", "900",
                ).stdout.strip()
                self.disks = []
                try:
                    case()
                finally:
                    self.inside("umount /srv/data; umount /mnt; swapoff -a 2>/dev/null; true")
                    for device, _, _ in self.disks:
                        self.inside(f"losetup -d {device}")
                    docker("rm", "--force", self.container)

    def inside(self, command):
        return docker("exec", self.container, "bash", "-c", command)

    def disk(self, prepare="true", size=64 * MIB, model=EBS):
        """Add a disk. `prepare` is a shell command that gets the disk as $disk."""
        file = f"/disk{len(self.disks)}"
        made = self.inside(f"truncate -s {size} {file} && losetup --find --show {file}")
        self.assertEqual(made.returncode, 0, made.stderr)
        device = made.stdout.strip()
        self.disks.append((device, size, model))
        prepared = self.inside(f"set -e; disk={device}; {prepare}; sync")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        listed = {"blockdevices": [
            {"name": name, "size": size, "type": "disk", "model": model, "ro": False}
            for name, size, model in self.disks
        ]}
        (self.root / "lsblk").write_text(f"#!/bin/sh\ncat <<'END'\n{json.dumps(listed)}\nEND\n")
        (self.root / "lsblk").chmod(0o755)
        docker("cp", str(self.root / "lsblk"), f"{self.container}:/usr/local/sbin/lsblk")
        return device

    def content(self, device):
        return self.inside(f"sha256sum < {device}").stdout

    def run_tasks(self, size=0):
        source = (LINUX / "furnish.yml").read_text()
        tasks = []
        for name in NAMES:
            start = source.index(f"    - name: {name}\n")
            tasks.append(source[start:source.index("\n\n", start)])
        play = "- hosts: all\n  gather_facts: false\n  tasks:\n" + "\n".join(tasks) + "\n"
        shutil.copytree(LINUX / "files", self.root / "files", dirs_exist_ok=True)
        (self.root / "play.yml").write_text(play)
        return subprocess.run(
            [
                "ansible-playbook", "-i", f"{self.container},", "-c", "community.docker.docker",
                "-e", json.dumps({"data_volume_bytes": size, "data_mount": "/srv/data"}),
                str(self.root / "play.yml"),
            ],
            capture_output=True, text=True, timeout=180,
            env={
                **os.environ, "ANSIBLE_LOCAL_TEMP": str(self.root / "local"), "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES", "no_proxy": "*",
            },
        )

    def assert_mounted(self, device, run):
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.inside("findmnt -no SOURCE /srv/data").stdout.strip(), device)

    def assert_refused(self, message, **settings):
        before = [self.content(device) for device, _, _ in self.disks]
        run = self.run_tasks(**settings)
        self.assertNotEqual(run.returncode, 0, run.stdout)
        self.assertIn(message, run.stdout + run.stderr)
        self.assertEqual([self.content(device) for device, _, _ in self.disks], before)

    def test_the_one_empty_disk_is_used_and_its_data_stays(self):
        def case():
            self.disk("echo 'label: gpt' | sfdisk -q $disk")
            empty = self.disk()
            self.assert_mounted(empty, self.run_tasks())
            self.inside("echo kept > /srv/data/file")
            again = self.run_tasks()
            self.assert_mounted(empty, again)
            self.assertIn("changed=0", again.stdout)
            self.assertEqual(self.inside("cat /srv/data/file").stdout, "kept\n")
        self.each(case)

    def test_a_data_volume_from_an_earlier_furnish_wins_over_an_empty_disk(self):
        def case():
            self.disk()
            old = self.disk("mkfs.ext4 -q -L data $disk; mount $disk /mnt; echo kept > /mnt/file; umount /mnt")
            self.assert_mounted(old, self.run_tasks())
            self.assertEqual(self.inside("cat /srv/data/file").stdout, "kept\n")
        self.each(case)

    def test_a_disk_with_anything_on_it_is_never_formatted(self):
        contents = {
            "a partition table": "echo 'label: gpt' | sfdisk -q $disk",
            "another ext4": "mkfs.ext4 -q $disk",
            "xfs": "truncate -s 400M /disk0; losetup -c $disk; mkfs.xfs -q $disk",
            "swap": "mkswap -q $disk 2>/dev/null || mkswap $disk",
            "raw data": "echo something | dd of=$disk bs=1M seek=30 conv=notrunc",
        }
        for content, prepare in contents.items():
            for size in (0, 64 * MIB):
                with self.subTest(content, size=size):
                    def case():
                        self.disk(prepare)
                        self.assert_refused("No empty", size=size)
                    self.each(case)

    def test_a_disk_in_use_is_never_formatted(self):
        def case():
            self.disk("mkfs.ext4 -q -L other $disk; mount $disk /mnt")
            self.assert_refused("No empty", size=64 * MIB)
        self.each(case)

    def test_two_empty_disks_stop(self):
        def case():
            self.disk()
            self.disk()
            self.assert_refused("More than one empty disk")
            self.assert_refused("More than one empty disk", size=64 * MIB)
        self.each(case)

    def test_two_volumes_with_the_data_label_stop(self):
        def case():
            self.disk("mkfs.ext4 -q -L data $disk")
            self.disk("mkfs.ext4 -q -L data $disk")
            self.assert_refused("More than one file system has the label data")
        self.each(case)

    def test_the_size_chooses_between_empty_disks(self):
        def case():
            self.disk()
            wanted = self.disk(size=80 * MIB)
            self.assert_mounted(wanted, self.run_tasks(size=80 * MIB))
        self.each(case)

    def test_a_wrong_size_stops(self):
        def case():
            self.disk()
            self.assert_refused("No empty", size=80 * MIB)
        self.each(case)

    def test_storage_that_is_erased_on_a_stop_is_not_used_without_its_size(self):
        def case():
            self.disk(model=INSTANCE_STORE)
            self.disk(model=None)
            self.assert_refused("not an EBS volume")
        self.each(case)


class SettingTests(unittest.TestCase):
    def test_the_size_is_optional(self):
        self.assertRegex((LINUX / "furnish.yml").read_text(), r"(?m)^    data_volume_bytes: 0$")


if __name__ == "__main__":
    unittest.main()
