"""Check the signed Windows installers: the list, the scripts, and the order of the tasks."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


WINDOWS = Path(__file__).resolve().parents[2] / "windows"
TASKS = WINDOWS / "tasks/signed-installer.yml"
LIST = WINDOWS / "vars/installers.yml"

# A stand-in for every ansible.windows module the tasks call. It records the call, and
# answers from the STUB_ANSWERS file.
STUB = '''#!/usr/bin/python
import json, os, sys
from ansible.module_utils.basic import AnsibleModule

def main():
    name = os.path.basename(__file__).replace("AnsiballZ_", "").split(".")[0]
    module = AnsibleModule(argument_spec=dict(%s))
    call = {"module": "%s", "args": {key: value for key, value in module.params.items() if value is not None}}
    with open(os.environ["STUB_CALLS"], "a") as calls:
        calls.write(json.dumps(call) + "\\n")
    with open(os.environ["STUB_ANSWERS"]) as handle:
        answers = json.load(handle)
    answer = answers.get("%s", {})
    if isinstance(answer, list):
        with open(os.environ["STUB_CALLS"]) as calls:
            seen = sum(json.loads(line)["module"] == "%s" for line in calls)
        answer = answer[min(seen, len(answer)) - 1]
    if answer.get("failed"):
        module.fail_json(msg=answer.get("msg", "stub failure"))
    module.exit_json(**answer)

main()
'''

OPTIONS = {
    "win_tempfile": ["state", "path", "prefix", "suffix"],
    "win_get_url": ["url", "dest", "checksum", "checksum_algorithm"],
    "win_powershell": ["script", "parameters"],
    "win_package": ["path", "arguments", "checksum", "checksum_algorithm", "creates_path", "state"],
    "win_path": ["elements", "scope", "state"],
    "win_file": ["path", "state"],
}


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is required")
class SignedInstallerTaskTests(unittest.TestCase):
    PROGRAM = {
        "name": "Example",
        "url": "https://example.com/example.exe",
        "file": "example.exe",
        "sha256": "a" * 64,
        "publisher": "Example Inc",
        "arguments": "/quiet",
        "creates_path": "C:\\Program Files\\Example\\example.exe",
        "command": "example",
    }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        stubs = self.root / "collections/ansible_collections/ansible/windows/plugins/modules"
        stubs.mkdir(parents=True)
        for module, options in OPTIONS.items():
            spec = ", ".join(
                f'{option}=dict(type="{"dict" if option == "parameters" else "raw"}")'
                for option in options
            )
            (stubs / f"{module}.py").write_text(STUB % (spec, module, module, module))

    def tearDown(self):
        self.temp.cleanup()

    def run_tasks(self, powershell, program=None, **answers):
        play = [{
            "hosts": "localhost",
            "gather_facts": False,
            "connection": "local",
            "tasks": [{
                "ansible.builtin.include_tasks": str(TASKS),
                "vars": {"installer": {**self.PROGRAM, **(program or {})}},
            }],
        }]
        (self.root / "play.json").write_text(json.dumps(play))
        calls = self.root / "calls"
        calls.write_text("")
        answers = {
            "win_tempfile": {"path": "C:\\Windows\\Temp\\random", "changed": True},
            "win_powershell": powershell,
            **answers,
        }
        (self.root / "answers.json").write_text(json.dumps(answers))
        run = subprocess.run(
            ["ansible-playbook", "-i", "localhost,", str(self.root / "play.json")],
            capture_output=True, text=True, timeout=180,
            env={
                **os.environ,
                "ANSIBLE_COLLECTIONS_PATH": str(self.root / "collections"),
                "ANSIBLE_LOCAL_TEMP": str(self.root / "local"),
                "ANSIBLE_REMOTE_TEMP": str(self.root / "remote"),
                "ANSIBLE_NOCOLOR": "1",
                "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
                "no_proxy": "*",
                "STUB_CALLS": str(calls),
                "STUB_ANSWERS": str(self.root / "answers.json"),
            },
        )
        self.assertIn("PLAY RECAP", run.stdout, run.stdout + run.stderr)
        return run, [json.loads(line) for line in calls.read_text().splitlines()]

    @staticmethod
    def names(calls):
        return [call["module"] for call in calls]

    def test_a_program_that_is_present_is_left_alone(self):
        run, calls = self.run_tasks([{"output": ["present"]}])
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(self.names(calls), ["win_powershell"])

    def test_download_then_signature_then_install_then_look_again(self):
        run, calls = self.run_tasks(
            [{"output": ["absent"]}, {"output": ["signed by Example Inc"]}, {"output": ["present"]}]
        )
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertEqual(self.names(calls), [
            "win_powershell", "win_tempfile", "win_get_url", "win_powershell",
            "win_package", "win_file", "win_powershell",
        ])
        download, package, cleanup = calls[2]["args"], calls[4]["args"], calls[5]["args"]
        self.assertEqual(download["checksum"], "a" * 64)
        self.assertEqual(download["checksum_algorithm"], "sha256")
        self.assertEqual(calls[3]["args"]["parameters"], {
            "Path": "C:\\Windows\\Temp\\random\\example.exe", "Publisher": "Example Inc",
        })
        self.assertEqual(package["path"], "C:\\Windows\\Temp\\random\\example.exe")
        self.assertEqual((package["checksum"], package["checksum_algorithm"]), ("a" * 64, "sha256"))
        self.assertEqual(package["arguments"], "/quiet")
        self.assertEqual(cleanup, {"path": "C:\\Windows\\Temp\\random", "state": "absent"})

    def test_a_bad_signature_stops_the_install_and_removes_the_download(self):
        run, calls = self.run_tasks(
            [{"output": ["absent"]}, {"failed": True, "msg": "the signature is NotSigned"}]
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("the signature is NotSigned", run.stdout)
        self.assertNotIn("win_package", self.names(calls))
        self.assertEqual(self.names(calls)[-1], "win_file")

    def test_a_bad_checksum_stops_before_the_signature(self):
        run, calls = self.run_tasks(
            [{"output": ["absent"]}], win_get_url={"failed": True, "msg": "checksum mismatch"}
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(
            self.names(calls), ["win_powershell", "win_tempfile", "win_get_url", "win_file"]
        )

    def test_an_installer_that_reports_success_and_installs_nothing_fails(self):
        for found in ("absent", "unfinished"):
            with self.subTest(found):
                run, _ = self.run_tasks(
                    [{"output": ["absent"]}, {"output": ["signed"]}, {"output": [found]}]
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(f"Example is {found} after its installer ran", run.stdout)

    def test_an_unfinished_install_is_run_again(self):
        # win_package skips its installer while creates_path exists.
        run, calls = self.run_tasks(
            [{"output": ["unfinished"]}, {"output": ["signed"]}, {"output": ["present"]}]
        )
        self.assertEqual(run.returncode, 0, run.stdout)
        names = self.names(calls)
        removed = [call["args"] for call in calls[:names.index("win_package")]
                   if call["module"] == "win_file"]
        self.assertEqual(removed, [
            {"path": "C:\\Program Files\\Example\\example.exe", "state": "absent"}
        ])

    def test_a_folder_is_added_to_the_machine_path(self):
        run, calls = self.run_tasks(
            [{"output": ["absent"]}, {"output": ["signed"]}, {"output": ["present"]}],
            program={"add_to_path": "C:\\Program Files\\Example\\cmd"},
        )
        self.assertEqual(run.returncode, 0, run.stdout)
        added = [call["args"] for call in calls if call["module"] == "win_path"]
        self.assertEqual(added, [
            {"elements": ["C:\\Program Files\\Example\\cmd"], "scope": "machine", "state": "present"}
        ])


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell Core (pwsh) is required")
class InstallerScriptTests(unittest.TestCase):
    def pwsh(self, source):
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", source],
            capture_output=True, text=True, timeout=60, env={**os.environ, "NO_COLOR": "1"},
        )

    def signature(self, status, signer, publisher="Example Inc"):
        # Get-AuthenticodeSignature exists on Windows only, so a function stands in for it.
        certificate = (
            "$cert = [pscustomobject]@{}; "
            "$cert | Add-Member ScriptMethod GetNameInfo { param($type, $issuer) "
            f"if ($type -ne 'SimpleName' -or $issuer) {{ throw 'wrong name' }}; '{signer}' }}; "
            if signer else "$cert = $null; "
        )
        return self.pwsh(
            f"{certificate}"
            "function Get-AuthenticodeSignature { param($LiteralPath) "
            f"[pscustomobject]@{{ Status = '{status}'; SignerCertificate = $cert }} }}; "
            f"& '{WINDOWS / 'files/check-signature.ps1'}' -Path 'x.exe' -Publisher '{publisher}'"
        )

    def test_the_named_publisher_passes(self):
        run = self.signature("Valid", "Example Inc")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("signed by Example Inc", run.stdout)

    def test_every_other_signature_is_refused(self):
        for status, signer in (
            ("Valid", "Somebody Else"), ("Valid", "Example Inc Fake"), ("Valid", "example inc"),
            ("HashMismatch", "Example Inc"), ("NotTrusted", "Example Inc"), ("NotSigned", ""),
            ("Valid", ""),
        ):
            with self.subTest(status=status, signer=signer):
                run = self.signature(status, signer)
                self.assertNotEqual(run.returncode, 0)
                self.assertNotIn("signed by", run.stdout)

    def test_find_program(self):
        script = WINDOWS / "files/find-program.ps1"
        with tempfile.TemporaryDirectory() as folder:
            program, leftover = Path(folder, "program.exe"), Path(folder, "post-install.bat")
            look = f"& '{script}' -Path '{program}' -Command 'no-such-program' -Unfinished '{leftover}'"
            self.assertEqual(self.pwsh(look).stdout.strip(), "absent")
            program.touch()
            self.assertEqual(self.pwsh(look).stdout.strip(), "present")
            leftover.touch()
            self.assertEqual(self.pwsh(look).stdout.strip(), "unfinished")
            on_path = f"& '{script}' -Path '{folder}/nothing' -Command 'pwsh'"
            self.assertEqual(self.pwsh(on_path).stdout.strip(), "present")


class InstallerListTests(unittest.TestCase):
    """The list is plain YAML with one level of programs, read here without a YAML library."""

    def setUp(self):
        self.programs, name = {}, None
        for line in LIST.read_text(encoding="utf-8").splitlines():
            if program := re.fullmatch(r"  (\w+):", line):
                name = program[1]
                self.programs[name] = {}
            elif name and (field := re.fullmatch(r"    (\w+): (.+)", line)):
                self.programs[name][field[1]] = field[2].strip("'\"")

    def test_every_program_is_pinned(self):
        self.assertEqual(set(self.programs), {"docker_desktop", "git", "aws_cli", "tailscale"})
        for name, program in self.programs.items():
            with self.subTest(name):
                self.assertRegex(program["url"], r"^https://")
                self.assertRegex(program["sha256"], r"^[0-9a-f]{64}$")
                self.assertRegex(program["file"], r"^[\w.-]+\.(exe|msi)$")
                self.assertTrue(program["publisher"])
                self.assertTrue(program["creates_path"].startswith("C:\\Program Files\\"))

    def test_nothing_uses_a_public_package_feed(self):
        feeds = r"choco|winget (install|upgrade)|\bpip3? install|\bnpm (install|i)\b|install-(module|package)"
        for folder in ("windows", "linux", "tools"):
            for path in sorted((WINDOWS.parent / folder).rglob("*")):
                if path.is_file() and ".collections" not in path.parts and path.name != ".DS_Store":
                    with self.subTest(str(path)):
                        self.assertNotRegex(path.read_text(encoding="utf-8").lower(), feeds)


if __name__ == "__main__":
    unittest.main()
