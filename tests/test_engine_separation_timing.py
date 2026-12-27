import contextlib
import importlib.util
import io
import json
import sys
import tarfile
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("measure_engine_separation", ROOT / "qa/perf/measure_engine_separation.py")
measure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measure)


def write_archive(path):
    """Create a synthetic archive with an old commit time, as ``git archive`` does."""
    with tarfile.open(path, "w") as packed:
        for name, content in (("app.py", b"entry"), ("apps/native/Cargo.toml", b"[package]")):
            member = tarfile.TarInfo(name)
            member.size, member.mtime = len(content), 1_000_000_000
            packed.addfile(member, io.BytesIO(content))


class BaselineTreeTests(unittest.TestCase):
    def test_extracted_files_have_current_times(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_archive(root / "baseline.tar")
            (root / "tree").mkdir()
            started = time.time()
            files = measure.extract_baseline(root / "baseline.tar", root / "tree")
            self.assertEqual(files, {"app.py": 5, "apps/native/Cargo.toml": 9})
            for name in files:
                with self.subTest(name=name):
                    status = (root / "tree" / name).stat()
                    self.assertGreater(status.st_atime, started - 60)
                    self.assertGreater(status.st_mtime, started - 60)

    def test_missing_and_resized_files_are_reported(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_archive(root / "baseline.tar")
            tree = root / "tree"
            tree.mkdir()
            files = measure.extract_baseline(root / "baseline.tar", tree)
            (tree / "added-build-output").write_text("ignored")
            self.assertEqual(measure.changed_files(tree, files), [])
            (tree / "app.py").unlink()
            (tree / "apps/native/Cargo.toml").write_text("short")
            self.assertEqual(measure.changed_files(tree, files), ["app.py", "apps/native/Cargo.toml"])

    def run_measurement(self, damage_on):
        """Run ``main`` with product trials and Git replaced by synthetic results."""
        runs = []

        def trial(profile, source, workspace, selection, log, prepared_pdf=False):
            runs.append(workspace.name)
            if workspace.name == damage_on:
                (workspace.parent / "baseline/app.py").unlink()
            return {"seconds": 1.0, "exit": 0, "passed": True}

        with TemporaryDirectory() as folder:
            output = Path(folder) / "timings.json"
            with (patch.object(sys, "argv", ["measure", "--repeats", "2", "--output", str(output)]),
                  patch.object(measure.subprocess, "check_output", return_value="candidate\n"),
                  patch.object(measure.subprocess, "run", side_effect=lambda command, **_: write_archive(command[3])),
                  patch.object(measure.platform, "platform", return_value="synthetic"),
                  patch.object(measure, "trial", trial),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
                status = measure.main()
            return status, runs, json.loads(output.read_text(encoding="utf-8"))

    def test_intact_baseline_completes_every_trial(self):
        status, runs, report = self.run_measurement(None)
        self.assertEqual((status, runs), (0, ["before-1", "after-1", "after-2", "before-2"]))
        self.assertEqual(report["baseline_tree"], {"files": 2, "checked_after": "before-2", "changed": []})
        self.assertEqual(report["percentiles"]["before"], {"p50": 1.0, "p95": 1.0})

    def test_damaged_baseline_stops_timing_without_percentiles(self):
        for damage_on, expected_runs, before_passed in (
            ("before-1", ["before-1"], [False]),
            ("after-1", ["before-1", "after-1"], [True]),
            ("before-2", ["before-1", "after-1", "after-2", "before-2"], [True, False]),
        ):
            with self.subTest(damage_on=damage_on):
                status, runs, report = self.run_measurement(damage_on)
                self.assertEqual((status, runs), (1, expected_runs))
                self.assertEqual(report["baseline_tree"]["checked_after"], damage_on)
                self.assertEqual(report["baseline_tree"]["changed"], ["app.py"])
                self.assertNotIn("percentiles", report)
                self.assertEqual([sample["passed"] for sample in report["profiles"]["before"]], before_passed)


if __name__ == "__main__":
    unittest.main()
