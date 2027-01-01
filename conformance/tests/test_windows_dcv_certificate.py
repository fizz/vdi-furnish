"""Exercise the Windows certificate hook on a host with PowerShell Core."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / "windows/files/dcv-deploy-cert.ps1"


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell Core (pwsh) is required")
class WindowsDcvCertificateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "issued"
        self.source.mkdir()
        # DCV creates private\ itself, for its self-signed pair.
        self.folder = self.root / "dcv"
        (self.folder / "private").mkdir(parents=True)
        self.log = self.root / "deploy.log"
        self.restarts = self.root / "restarts"

        script = SCRIPT.read_text(encoding="utf-8")
        script, folders = re.subn(
            r"'C:\\Windows\\System32\\config\\systemprofile\\AppData\\Local\\NICE\\dcv",
            lambda _: f"'{self.folder}",
            script,
        )
        self.assertEqual(folders, 1)
        script = script.replace(r"C:\dcv-deploy.log", str(self.log)).replace("\\", "/")
        self.script = self.root / "deploy.ps1"
        self.script.write_text(script, encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def _issue(self, *names):
        for name in names:
            (self.source / name).write_text(name, encoding="utf-8")

    def _run(self):
        stand_in = f"function Restart-Service {{ Add-Content '{self.restarts}' \"$args\" }}"
        return subprocess.run(
            ["pwsh", "-NoProfile", "-Command", f"{stand_in}; & '{self.script}' -Src '{self.source}'; exit $LASTEXITCODE"],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_both_files_go_in_the_folder_that_dcv_reads(self):
        self._issue("host-chain.pem", "host-chain-only.pem", "host-key.pem")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.folder / "dcv.pem").read_text(), "host-chain.pem")
        self.assertEqual((self.folder / "dcv.key").read_text(), "host-key.pem")
        self.assertEqual(list((self.folder / "private").iterdir()), [])
        self.assertIn("dcvserver", self.restarts.read_text())

    def test_a_missing_key_fails_and_restarts_nothing(self):
        self._issue("host-chain.pem")
        self.assertNotEqual(self._run().returncode, 0)
        self.assertFalse(self.restarts.exists())

    def test_a_failed_copy_fails_and_restarts_nothing(self):
        self._issue("host-chain.pem", "host-key.pem")
        shutil.rmtree(self.folder)
        self.folder.write_text("a file where the folder belongs", encoding="utf-8")
        self.assertNotEqual(self._run().returncode, 0)
        self.assertFalse(self.restarts.exists())


if __name__ == "__main__":
    unittest.main()
