import json
import tempfile
import unittest
from pathlib import Path

from conformance.run import ProfileError, evaluate


class ConformanceRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def put(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_capability_checks_are_reported_independently(self):
        self.put("config.txt", "metadata_tokens = required\n")
        profile = {"version": 1, "checks": [
            {"capability": "aws.imdsv2", "name": "tokens required", "root": "src",
             "file": "config.txt", "kind": "contains", "pattern": r"metadata_tokens\s*=\s*required"},
            {"capability": "network.private", "name": "no public listener", "root": "src",
             "file": "config.txt", "kind": "not_contains", "pattern": "0\\.0\\.0\\.0/0"},
        ]}
        result = evaluate(profile, {"src": self.root})
        self.assertEqual([item.ok for item in result], [True, True])
        self.assertEqual([item.capability for item in result], ["aws.imdsv2", "network.private"])

    def test_json_equals_supports_plan_attributes(self):
        self.put("plan.json", json.dumps({"resource": {"metadata_options": {"http_tokens": "required"}}}))
        profile = {"version": 1, "checks": [
            {"capability": "aws.imdsv2", "name": "plan requires v2", "root": "plan",
             "file": "plan.json", "kind": "json_equals",
             "json_path": "resource.metadata_options.http_tokens", "expected": "required"},
        ]}
        self.assertTrue(evaluate(profile, {"plan": self.root})[0].ok)

    def test_source_contains_composes_checks_across_files(self):
        self.put("infra/main.tf", 'metadata_options { http_tokens = "required" }')
        self.put("infra/storage.tf", 'kms_master_key_id = "customer-key"')
        profile = {"version": 1, "checks": [
            {"capability": "aws.baseline", "name": "secure source", "root": "src",
             "files": ["infra/**/*.tf"], "kind": "source_contains",
             "patterns": [r'http_tokens\s*=\s*"required"', r'kms_master_key_id']},
        ]}
        self.assertTrue(evaluate(profile, {"src": self.root})[0].ok)

    def test_source_contains_fails_when_any_required_signal_is_missing(self):
        self.put("infra/main.tf", 'metadata_options { http_tokens = "optional" }')
        profile = {"version": 1, "checks": [
            {"capability": "aws.imdsv2", "name": "secure metadata", "root": "src",
             "files": ["infra/**/*.tf"], "kind": "source_contains",
             "patterns": [r'http_tokens\s*=\s*"required"']},
        ]}
        self.assertFalse(evaluate(profile, {"src": self.root})[0].ok)

    def test_missing_file_fails_instead_of_skipping(self):
        profile = {"version": 1, "checks": [
            {"capability": "audit", "name": "collector exists", "root": "src",
             "file": "collector.sh", "kind": "exists"},
        ]}
        result = evaluate(profile, {"src": self.root})
        self.assertFalse(result[0].ok)

    def test_path_escape_is_rejected(self):
        profile = {"version": 1, "checks": [
            {"capability": "test", "name": "escape", "root": "src",
             "file": "../outside", "kind": "exists"},
        ]}
        with self.assertRaises(ProfileError):
            evaluate(profile, {"src": self.root})

    def test_unknown_root_is_rejected(self):
        profile = {"version": 1, "checks": [
            {"capability": "test", "name": "missing root", "root": "other",
             "file": "x", "kind": "exists"},
        ]}
        with self.assertRaises(ProfileError):
            evaluate(profile, {"src": self.root})

    def test_catalog_rejects_unknown_capability(self):
        profile = {"version": 1, "checks": [
            {"capability": "aws.made_up", "name": "not cataloged", "root": "src",
             "file": "x", "kind": "exists"},
        ]}
        with self.assertRaises(ProfileError):
            evaluate(profile, {"src": self.root}, {"aws.imdsv2"})


if __name__ == "__main__":
    unittest.main()
