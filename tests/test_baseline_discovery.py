"""The baseline timing launcher changes the renderer of exactly one historical check."""

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop import paged_editor

SCRIPT = Path(__file__).resolve().parents[1] / "qa/perf/baseline_discovery.py"


def load_launcher():
    spec = importlib.util.spec_from_file_location("baseline_discovery", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BaselineDiscoveryTests(unittest.TestCase):
    def run_synthetic_case(self, module_name):
        launcher = load_launcher()
        seen = {}

        def observe(name):
            return lambda case: seen.update({name: paged_editor.docx_layout_worker()})

        # A synthetic stand-in with the historical names; the archived tests are not imported here.
        case = type(launcher.CASE, (unittest.TestCase,), {
            "__module__": module_name,
            launcher.METHOD: observe("libreoffice"),
            "test_other": observe("other"),
        })
        loader = launcher.BaselineLoader()
        with patch.object(paged_editor, "docx_layout_worker", return_value="rust-worker"):
            for _ in range(2):  # Loading twice must not stack the patch.
                suite = loader.loadTestsFromTestCase(case)
            result = unittest.TestResult()
            suite.run(result)
        self.assertEqual((result.testsRun, result.errors, result.failures), (2, [], []))
        return seen

    def test_only_the_libreoffice_check_loses_the_rust_worker(self):
        self.assertEqual(self.run_synthetic_case("test_paged_editor_rendering"),
                         {"libreoffice": None, "other": "rust-worker"})

    def test_same_names_in_another_module_are_untouched(self):
        self.assertEqual(self.run_synthetic_case("test_unrelated"),
                         {"libreoffice": "rust-worker", "other": "rust-worker"})


if __name__ == "__main__":
    unittest.main()
