"""Check the two S3 buckets: their names, how they are created, and their settings."""

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from aws_stand_in import ACCOUNT, INSTALLERS, OTHER_ACCOUNT, REGION, TRANSFER, Aws


REPO = Path(__file__).resolve().parents[2]
SYSTEMS = ("linux", "windows")


class BucketsTest(unittest.TestCase):
    def setUp(self):
        if not shutil.which("ansible-playbook"):
            self.skipTest("ansible-playbook is required")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.aws = Aws(self)

    def playbook(self, *args, **variables):
        return self.aws.run(self.root, "ansible-playbook", *args, **variables)

    def in_ansibles_python(self, code):
        """Run code where boto3 is, after code that puts s3/buckets.py in `buckets`."""
        load = f"import runpy, sys; buckets = runpy.run_path({str(REPO / 's3/buckets.py')!r})\n"
        (self.root / "code.py").write_text(load + code)
        (self.root / "code.yml").write_text(
            "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
            f"    - ansible.builtin.command: '{{{{ ansible_playbook_python }}}} {self.root / 'code.py'}'\n"
        )
        return self.playbook("-v", str(self.root / "code.yml"))


class InventoryTests(BucketsTest):
    def test_the_inventory_computes_the_transfer_bucket(self):
        # The real inventory plugin reads one instance from the stand-in for EC2.
        for system in SYSTEMS:
            with self.subTest(system):
                inventory = REPO / system / "inventory.aws_ec2.yml"
                run = self.aws.run(self.root, "ansible-inventory", "-i", str(inventory), "--host", "i-0abc")
                self.assertEqual(run.returncode, 0, run.stderr)
                host = json.loads(run.stdout)
                self.assertEqual(host["ansible_aws_ssm_bucket_name"], TRANSFER)
                self.assertEqual(host["ansible_aws_ssm_region"], REGION)
                self.assertEqual(host["owner_id"], ACCOUNT)
                self.assertEqual(host["placement"]["region"], REGION)


class CreateTests(BucketsTest):
    def create(self, **variables):
        return self.playbook(str(REPO / "buckets.yml"), **variables)

    def test_both_buckets_are_created_and_closed(self):
        run = self.create()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(set(self.aws.owners), {INSTALLERS, TRANSFER})
        for bucket in (INSTALLERS, TRANSFER):
            with self.subTest(bucket):
                self.assertEqual(self.aws.settings[bucket, "publicAccessBlock"].count(">true<"), 4)
                self.assertIn("BucketOwnerEnforced", self.aws.settings[bucket, "ownershipControls"])
                self.assertIn("AES256", self.aws.settings[bucket, "encryption"])
        self.assertIn("<Expiration><Days>1</Days></Expiration>", self.aws.settings[TRANSFER, "lifecycle"])
        self.assertNotIn((INSTALLERS, "lifecycle"), self.aws.settings)

    def test_a_second_run_changes_nothing(self):
        self.create()
        self.aws.calls.clear()
        run = self.create()
        self.assertIn("changed=0", run.stdout)
        self.assertEqual([call for call in self.aws.calls if call[0] not in ("GET", "HEAD")], [])

    def test_a_bucket_that_appears_late_is_not_an_error(self):
        # S3 can answer that a new bucket does not exist, and then that you already own it.
        self.create()
        self.aws.seen_late.update((INSTALLERS, TRANSFER))
        run = self.create()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("changed=0", run.stdout)

    def test_a_region_without_reserved_names_stops(self):
        for region in ("me-south-1", "me-central-1"):
            with self.subTest(region):
                self.aws.calls.clear()
                run = self.create(AWS_REGION=region)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(f"{region} does not have bucket names that are reserved", run.stdout + run.stderr)
                self.assertNotIn("Traceback", run.stdout + run.stderr)
                self.assertEqual(self.aws.calls, [])

    def test_an_old_boto3_stops_with_the_version_to_install(self):
        run = self.in_ansibles_python(
            "import botocore.loaders\n"
            "load = botocore.loaders.Loader.load_service_model\n"
            "def old(self, service, *args, **kwargs):\n"
            "    model = load(self, service, *args, **kwargs)\n"
            "    if service == 's3' and 'shapes' in model:\n"
            "        model['shapes']['CreateBucketRequest']['members'].pop('BucketNamespace', None)\n"
            "    return model\n"
            "botocore.loaders.Loader.load_service_model = old\n"
            "buckets['create']('transfer')\n"
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Install boto3 1.42.67 or newer", run.stdout)
        self.assertNotIn("Traceback", run.stdout)
        self.assertEqual(self.aws.owners, {})

    def test_a_kms_key_and_other_expiry_rules_stay(self):
        self.aws.add_bucket(TRANSFER)
        key = (
            "<ServerSideEncryptionConfiguration><Rule><ApplyServerSideEncryptionByDefault>"
            "<SSEAlgorithm>aws:kms</SSEAlgorithm></ApplyServerSideEncryptionByDefault></Rule>"
            "</ServerSideEncryptionConfiguration>"
        )
        self.aws.settings[TRANSFER, "encryption"] = key
        self.aws.settings[TRANSFER, "lifecycle"] = (
            "<LifecycleConfiguration><Rule><ID>mine</ID><Filter><Prefix>x/</Prefix></Filter>"
            "<Status>Enabled</Status><Expiration><Days>9</Days></Expiration></Rule></LifecycleConfiguration>"
        )
        self.assertEqual(self.create().returncode, 0)
        self.assertEqual(self.aws.settings[TRANSFER, "encryption"], key)
        self.assertIn("<ID>mine</ID>", self.aws.settings[TRANSFER, "lifecycle"])
        self.assertIn("<Days>1</Days>", self.aws.settings[TRANSFER, "lifecycle"])

    def test_a_bucket_that_the_credentials_cannot_use_is_left_alone(self):
        for bucket in (TRANSFER, INSTALLERS):
            with self.subTest(bucket):
                self.aws.owners.clear()
                shutil.rmtree(self.aws.root / bucket, ignore_errors=True)
                self.aws.add_bucket(bucket, OTHER_ACCOUNT)
                self.aws.calls.clear()
                run = self.create()
                self.assertNotEqual(run.returncode, 0)
                self.assertRegex(run.stdout + run.stderr, rf"Your credentials cannot use {bucket}")
                self.assertEqual([call for call in self.aws.calls if call[1] == bucket and call[0] == "PUT"], [])

    def test_every_call_names_the_expected_owner(self):
        self.create()
        self.create()
        self.assertEqual(self.aws.without_owner, [])


class FurnishTests(BucketsTest):
    def check(self, system):
        """Run the first task of a playbook, for a workspace in the stand-in's account and Region."""
        source = (REPO / system / "furnish.yml").read_text()
        name = "Check the transfer bucket"
        start = source.index(f"    - name: {name}")
        self.assertEqual(source.index("  tasks:\n") < start, True)
        self.assertEqual(source.index("    - name: ", source.index("  tasks:\n")), start)
        task = re.split(r"\n\n", source[start:])[0].replace("{{ playbook_dir }}/..", str(REPO))
        (self.root / "play.yml").write_text(f"- hosts: localhost\n  gather_facts: false\n  tasks:\n{task}\n")
        workspace = json.dumps({"owner_id": ACCOUNT, "placement": {"region": REGION}})
        return self.playbook(str(self.root / "play.yml"), "-e", workspace)

    def test_a_furnish_stops_if_the_credentials_cannot_use_the_bucket(self):
        for system in SYSTEMS:
            with self.subTest(system):
                self.aws.owners[TRANSFER] = OTHER_ACCOUNT
                run = self.check(system)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(f"Your credentials cannot use {TRANSFER}", run.stdout + run.stderr)
                self.aws.owners[TRANSFER] = ACCOUNT
                run = self.check(system)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_a_missing_bucket_says_what_to_run(self):
        run = self.check("linux")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Run buckets.yml", run.stdout + run.stderr)


class LengthTests(BucketsTest):
    def test_both_names_fit_in_every_region(self):
        run = self.in_ansibles_python(
            "import botocore.session\n"
            "session = botocore.session.get_session()\n"
            "regions = [region for partition in session.get_available_partitions()\n"
            "           for region in session.get_available_regions('s3', partition)]\n"
            "assert len(regions) > 30\n"
            "names = [buckets['bucket_name'](purpose, '012345678901', region)\n"
            "         for purpose in ('transfer', 'installers') for region in regions]\n"
            "print('longest', max(map(len, names)))\n"
        )
        self.assertEqual(run.returncode, 0, run.stdout)
        longest = int(re.search(r"longest (\d+)", run.stdout)[1])
        self.assertLessEqual(longest, 63)


class NameTests(unittest.TestCase):
    def test_nobody_is_told_to_choose_a_bucket_name(self):
        files = [REPO / "README.md", REPO / "buckets.yml", REPO / "docs/troubleshooting.md"]
        files += [path for system in SYSTEMS for path in (REPO / system).rglob("*.yml")]
        for path in files:
            with self.subTest(str(path.relative_to(REPO))):
                self.assertNotRegex(path.read_text(), r"installer_bucket|installer_region|transfer-bucket'|<bucket>")

    def test_no_playbook_variable_contains_a_name(self):
        for path in [REPO / "buckets.yml", *(REPO / "linux").rglob("*.yml"), *(REPO / "windows").rglob("*.yml")]:
            if not path.name.startswith("inventory"):
                with self.subTest(str(path.relative_to(REPO))):
                    self.assertNotRegex(path.read_text(), r"vdi-furnish-(installers|transfer)")


if __name__ == "__main__":
    unittest.main()
