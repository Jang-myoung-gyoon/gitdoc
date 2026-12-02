from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import installed
from verify import CATALOG, read_json, required_cases


class InstalledRunnerTests(unittest.TestCase):
    def test_installed_driver_assignments_match_the_gate(self):
        catalog = read_json(CATALOG)
        assigned = ["install.identity", *(case for cases in installed.DRIVERS.values() for case in cases)]
        for target in ("macos", "windows"):
            self.assertCountEqual(assigned, required_cases(catalog, target))

    def test_missing_driver_records_an_environment_block_with_evidence(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            build = {"target": "macos", "commit": "1" * 40, "version": "0.1.9",
                     "package_sha256": "2" * 64}
            with patch.object(installed, "ROOT", folder):
                results = installed.drive("desktop", installed.DRIVERS["desktop"], folder / "context.json",
                                          folder, {}, build)
            self.assertEqual(len(results), 1)
            result = results[0]
            self.assertEqual((result["status"], result["failure_kind"]), ("blocked", "environment"))
            self.assertIn("missing installed desktop driver", result["observed"])
            self.assertEqual(installed.sha256(folder / "desktop.log"), result["evidence"][0]["sha256"])

    def test_package_selection_rejects_more_than_one_installer(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            current = folder / "GitDoc-0.1.9-windows-x64-setup.exe"
            current.touch()
            self.assertEqual(installed.package_path(folder, "windows", "0.1.9"), current)
            (folder / "GitDoc-0.1.8-windows-x64-setup.exe").touch()
            with self.assertRaisesRegex(ValueError, "expected exactly one"):
                installed.package_path(folder, "windows", "0.1.9")
