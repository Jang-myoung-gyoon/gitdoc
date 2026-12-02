import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from formats import EXTENSIONS


CHECK = Path(__file__).resolve().parents[1] / "packaging" / "check-installed-text-qa.py"
CASES = runpy.run_path(str(CHECK))["REQUIRED_CASES"]


class InstalledTextQaTests(unittest.TestCase):
    def test_required_cases_cover_every_supported_extension(self):
        self.assertEqual(set(CASES), set(EXTENSIONS))

    def test_requires_both_app_versions_both_exact_packages_and_every_result(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            commit, version = "a" * 40, "1.2.3"
            command = [sys.executable, str(CHECK), "--commit", commit, "--version", version]
            reports = {}
            for platform in ("macos", "windows"):
                package = folder / f"{platform}.package"
                package.write_bytes(platform.encode())
                report = folder / f"{platform}.json"
                reports[platform] = (report, {
                    "platform": platform, "commit": commit, "version": version,
                    "package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                    "cases": {f"{extension}/{case}": "pass"
                              for extension, cases in CASES.items() for case in cases},
                })
                report.write_text(json.dumps(reports[platform][1]), encoding="utf-8")
                command.extend([f"--{platform}-package", str(package), f"--{platform}-report", str(report)])

            def check():
                return subprocess.run(command, capture_output=True, text=True, check=False)

            result = check()
            self.assertEqual(result.returncode, 0, result.stderr)
            for platform, field, value in (
                ("macos", "package_sha256", "0" * 64),
                ("macos", "commit", "b" * 40),
                ("windows", "version", "1.2.2"),
                ("windows", "cases", {"pdf/range-color": "pass"}),
            ):
                with self.subTest(platform=platform, field=field):
                    path, report = reports[platform]
                    path.write_text(json.dumps({**report, field: value}), encoding="utf-8")
                    result = check()
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(platform, result.stderr)
                    self.assertIn("hwp/body-enter" if field == "cases" else field, result.stderr)
                    path.write_text(json.dumps(report), encoding="utf-8")
