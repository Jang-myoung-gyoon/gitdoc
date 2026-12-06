import functools
import importlib.util
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("ci_scope", Path(__file__).resolve().parents[1] / ".github/scripts/ci_scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)


class CIScopeTests(unittest.TestCase):
    def test_changed_areas_select_their_checks(self):
        for paths, checks in (
            ({"README.md", "docs/browser-viewport.md"}, set()),
            ({"templates/viewer.html", "static/app.css"}, {"browser"}),
            ({"app.py"}, {"browser"}),
            (set(scope.BROWSER_IMAGE_ONLY_FILES), {"browser"}),
            ({"desktop/native/src/screen.rs"}, {"desktop"}),
            ({"desktop/native/src/bin/gitdoc-pdf.rs"}, {"desktop", "native_pdf"}),
            ({"desktop/bug_report.py"}, {"core"}),
            ({"desktop/hangul_cells.py"}, {"hangul"}),
            ({"tests/test_docx_tracked_changes.py"}, {"office"}),
            ({"desktop/document_objects.py"}, {"office", "hangul"}),
            ({"pdf_objects.py"}, {"pdf", "native_pdf"}),
            ({"requirements.txt"}, set(scope.CHECKS)),
            ({"store.py"}, set(scope.CHECKS)),
            ({"mcp_server.py"}, set(scope.CHECKS)),
            ({"dev/langgraph/gitdoc_dev_graph/github_release.py"}, {"graph"}),
            ({"desktop/native/src/updates.rs", "desktop/update_windows.py", "tests/test_desktop_updates.py"}, set()),
            ({".github/workflows/document-objects.yml"}, set(scope.CHECKS)),
            ({"static/viewer.js", "desktop/native/src/screen.rs"}, {"browser", "desktop"}),
            ({"new-shared-tool.sh"}, set(scope.CHECKS)),
            (None, set(scope.CHECKS)),
        ):
            with self.subTest(paths=paths):
                self.assertEqual({key for key, enabled in scope.select(paths).items() if enabled}, checks)

    def test_office_matrix_runs_each_selected_family_in_a_separate_job(self):
        self.assertEqual(scope.document_matrix(["core", "office"], ["word", "slides", "spreadsheet"]), {
            "include": [
                {"suite": "core", "group": "", "cache_writer": False},
                {"suite": "office", "group": "word-objects", "cache_writer": True},
                {"suite": "office", "group": "word-docx", "cache_writer": False},
                {"suite": "office", "group": "word-formats", "cache_writer": False},
                {"suite": "office", "group": "word-pixels", "cache_writer": False},
                {"suite": "office", "group": "slides", "cache_writer": False},
                {"suite": "office", "group": "spreadsheet", "cache_writer": False},
            ],
        })
        self.assertEqual(scope.document_matrix([], []), {"include": []})

    def test_office_matrix_keeps_all_word_jobs_in_scope_and_has_one_cache_writer(self):
        word_jobs = ("word-objects", "word-docx", "word-formats", "word-pixels")
        for paths, expected_jobs in (
            ({"tests/test_docx_tracked_changes.py"}, word_jobs),
            ({"tests/test_office_blocks.py", "desktop/presentation.py"}, (*word_jobs, "slides")),
            ({"desktop/presentation.py"}, ("slides",)),
            ({"workbook.py"}, ("spreadsheet", "shared")),
            ({"tests/test_hangul_cells.py"}, ()),
            ({"desktop/document_objects.py"}, (*word_jobs, "slides", "spreadsheet", "shared")),
            (None, (*word_jobs, "slides", "spreadsheet", "shared")),
        ):
            with self.subTest(paths=paths):
                suites = [suite for suite in scope.SUITES if scope.select(paths)[suite]]
                matrix = scope.document_matrix(suites, scope.office_groups(paths))["include"]
                self.assertEqual(tuple(row["group"] for row in matrix if row["suite"] == "office"), expected_jobs)
                self.assertEqual(tuple(row["group"] for row in matrix if row["cache_writer"]), expected_jobs[:1])

    def test_office_groups_preserve_shared_consumers(self):
        for paths, expected in (
            ({"desktop/presentation.py"}, ("slides",)),
            ({"tests/test_docx_tracked_changes.py", "desktop/presentation.py", "README.md"}, ("word", "slides")),
            ({"workbook.py", "static/viewer.js"}, ("spreadsheet", "shared")),
            ({"tests/test_hangul_cells.py"}, ()),
            ({"pdf_text_edit.py"}, ()),
            ({"desktop/document_objects.py", "desktop/presentation.py"}, scope.OFFICE_GROUPS),
            ({"editing.py"}, scope.OFFICE_GROUPS),
            ({"desktop/bridge.py"}, scope.OFFICE_GROUPS),
            (None, scope.OFFICE_GROUPS),
        ):
            with self.subTest(paths=paths):
                self.assertEqual(scope.office_groups(paths), expected)

    def test_pull_request_uses_merge_base_and_push_uses_before_range(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()

            def commit(name):
                (root / name).write_text(name)
                git("add", name)
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")

            git("init", "-q")
            git("config", "user.name", "GitDoc CI fixture")
            git("config", "user.email", "ci@example.invalid")
            base = commit("baseline.md")
            changed_main = commit("concurrent main change.py")
            git("checkout", "-q", "--detach", base)
            intermediate = commit("removed by rename.md")
            git("mv", "removed by rename.md", "renamed.md")
            git("commit", "-qm", "rename")
            head = git("rev-parse", "HEAD")
            run = functools.partial(subprocess.check_output, cwd=root)
            with patch.object(scope.subprocess, "check_output", side_effect=run):
                pr = {"pull_request": {"base": {"sha": changed_main}, "head": {"sha": head}}}
                self.assertEqual(scope.changed_paths("pull_request", pr), ["renamed.md"])
                push = {"before": intermediate, "after": head}
                self.assertCountEqual(scope.changed_paths("push", push), ["removed by rename.md", "renamed.md"])
                self.assertIsNone(scope.changed_paths("push", {"before": "1" * 40, "after": head}))

    def test_invalid_events_request_conservative_fallback(self):
        self.assertIsNone(scope.changed_paths("push", {"before": "0" * 40, "after": "1" * 40}))
        self.assertIsNone(scope.changed_paths("pull_request", {}))
        self.assertIsNone(scope.changed_paths("workflow_dispatch", {}))
