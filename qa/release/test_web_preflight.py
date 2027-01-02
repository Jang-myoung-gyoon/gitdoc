from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from verify import sha256, verify_evidence
from web import run

# The installed driver imports run as a top-level module from its own directory.
with patch.dict(sys.modules, run=run):
    from web import print_check


class PrintEvidenceTests(unittest.TestCase):
    def test_every_print_response_and_scroll_result_is_required(self):
        for kind in ("pdf", "hwp", "xlsx"):
            self.assertIn(f"{kind}-b-viewer-print-dialog.pdf", print_check.OUTPUTS)
        with TemporaryDirectory(prefix="gitdoc-qa-print-") as folder:
            directory = Path(folder)
            names = [*print_check.OUTPUTS, "hwp-comparison-scroll.json"]
            for name in names:
                (directory / name).write_bytes(b"synthetic")
            print_check.check_outputs(directory)
            for name in names:
                with self.subTest(name=name):
                    (directory / name).write_bytes(b"")
                    with self.assertRaisesRegex(ValueError, name):
                        print_check.check_outputs(directory)
                    (directory / name).unlink()
                    with self.assertRaisesRegex(ValueError, name):
                        print_check.check_outputs(directory)
                    (directory / name).write_bytes(b"synthetic")


class PreviewHostTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="gitdoc-qa-preview-")
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.log = self.folder / "preview-preflight.log"
        self.env = run.isolated_env(self.folder, self.folder / "synthetic.sqlite3")

    def check_host(self):
        return run.check_preview_host(sys.executable, self.folder, self.env, self.folder)

    def test_silent_success_produces_verifiable_evidence(self):
        with patch.object(run.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as child:
            self.assertIsNone(self.check_host())
        self.assertEqual(child.call_args.args[0], [sys.executable, "-E", "-s", "-B", "-c", run.PREVIEW_HOST_CHECK])
        self.assertEqual(child.call_args.kwargs["env"], self.env)
        log = self.log.read_text(encoding="utf-8")
        self.assertTrue(log.startswith("Starting preview host preflight\n"))
        self.assertTrue(log.endswith("Preview host preflight exit code: 0\n"))
        evidence = [{"path": self.log.name, "sha256": sha256(self.log)}]
        self.assertEqual(verify_evidence(self.folder, evidence, "preview preflight"), {".log"})
        self.log.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "unreadable or empty evidence"):
            verify_evidence(self.folder, [{**evidence[0], "sha256": sha256(self.log)}], "preview preflight")

    def test_nonzero_exits_preserve_diagnostics_and_only_code_three_blocks_preview(self):
        for code, diagnostic, blocker in (
            (3, "Configured LibreOffice executable is unavailable",
             "LibreOffice or the converter sandbox is unavailable. See preview-preflight.log"),
            (1, "Unexpected preflight failure", None),
        ):
            with self.subTest(code=code):
                def finish(command, *, stdout, **kwargs):
                    stdout.write(diagnostic.encode("utf-8"))
                    return subprocess.CompletedProcess(command, code)

                with patch.object(run.subprocess, "run", side_effect=finish):
                    self.assertEqual(self.check_host(), blocker)
                log = self.log.read_text(encoding="utf-8")
                self.assertIn(f"{diagnostic}\nPreview host preflight exit code: {code}\n", log)

    def test_timeout_preserves_partial_diagnostics_without_reporting_an_exit(self):
        def time_out(command, *, stdout, timeout, **kwargs):
            stdout.write(b"Partial preflight diagnostic")
            raise subprocess.TimeoutExpired(command, timeout)

        with patch.object(run.subprocess, "run", side_effect=time_out) as child:
            self.assertIsNone(self.check_host())
        self.assertEqual(child.call_args.kwargs["timeout"], 10)
        self.assertEqual(self.log.read_text(encoding="utf-8"),
                         "Starting preview host preflight\nPartial preflight diagnostic\n"
                         "Preview host preflight timed out\n")
