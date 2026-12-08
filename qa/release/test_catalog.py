"""Check the catalog against the surfaces registered by the current source tree."""

import ast
import asyncio
import importlib
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from verify import CATALOG, read_json, required_cases

ROOT = CATALOG.parents[2]


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = read_json(CATALOG)
        cls.cases = cls.catalog["cases"]

    def covered(self, surface):
        entries = [entry for case in self.cases for entry in case["coverage"].get(surface, [])]
        self.assertEqual(len(entries), len(set(entries)), surface)
        return set(entries)

    def test_registered_surfaces(self):
        with TemporaryDirectory(prefix="gitdoc-catalog-") as tmp, patch.dict(
            os.environ, {"DOCVERS_DB": str(Path(tmp) / "catalog.sqlite3")}
        ):
            from app import app
            from desktop.bridge import OPERATIONS
            from mcp_server import server
            import store

            with patch.object(store, "DATABASE", Path(tmp) / "catalog.sqlite3"):
                store.initialize()
                self.assertEqual(app.test_client().get("/healthz").status_code, 200)
                self.assertEqual(app.test_client().get("/").status_code, 200)
            tools = asyncio.run(server.list_tools())
            self.assertEqual(self.covered("mcp"), {tool.name for tool in tools})
            routes = {
                f"{method} {rule.rule}"
                for rule in app.url_map.iter_rules() if rule.endpoint != "static"
                for method in rule.methods - {"HEAD", "OPTIONS"}
            }
            self.assertEqual(self.covered("routes"), routes)
            self.assertEqual(self.covered("bridge"), set(OPERATIONS))

    def test_launchers_delegate_to_product_entry_points(self):
        import gitdoc_src  # noqa: F401

        for launcher, entry_point in (
            ("app", "web.app"),
            ("desktop.bridge", "desktop_bridge.server"),
            ("docvers", "cli.commands"),
            ("mcp_server", "mcp.server"),
        ):
            with self.subTest(launcher=launcher):
                module = importlib.import_module(f"gitdoc.entrypoints.{entry_point}")
                self.assertIs(importlib.import_module(launcher), module)
                source = ROOT / "src/gitdoc/entrypoints"
                self.assertEqual(Path(module.main.__code__.co_filename).resolve(),
                                 (source / entry_point.replace(".", "/")).with_suffix(".py"))

    def test_formats_and_cli(self):
        from blank_documents import BLANK_FORMATS
        from desktop.exporting import export_formats
        from editing import MODES
        from formats import EXTENSIONS, WORKBOOK_EXTENSIONS

        self.assertEqual(len(self.catalog["formats"]), len(set(self.catalog["formats"])))
        self.assertEqual(set(self.catalog["formats"]), set(EXTENSIONS))
        cases = {case["id"]: case for case in self.cases}
        for case_id, formats in (
            ("library.import", EXTENSIONS),
            ("library.blank", BLANK_FORMATS),
            ("editor.grid.cells", WORKBOOK_EXTENSIONS),
        ):
            self.assertCountEqual(cases[case_id]["formats"], formats)
        profiles = self.catalog["format_profiles"]
        self.assertEqual(set(profiles), set(EXTENSIONS))
        screen = (ROOT / "apps/desktop/native/src/screen.rs").read_text(encoding="utf-8")
        blank_ui = screen.split("fn blank_format(", 1)[1].split("fn ", 1)[0]
        self.assertCountEqual(re.findall(r'\("([a-z0-9]+)", "', blank_ui), BLANK_FORMATS)
        canvas_ui = screen.split("fn open_canvas_editor(", 1)[1].split("fn ", 1)[0]
        canvas = {
            extension: kind.lower()
            for extensions, kind in re.findall(r'(.+) => Some\(presentation::Format::(\w+)\)', canvas_ui)
            for extension in re.findall(r'"([a-z0-9]+)"', extensions)
        }
        for extension, profile in profiles.items():
            with self.subTest(extension=extension):
                self.assertEqual(profile["blank"], extension in BLANK_FORMATS)
                self.assertEqual(profile["desktop_canvas"], canvas.get(extension))
                self.assertEqual(profile["direct_service_mode"], MODES.get(extension))
                self.assertEqual(profile["export_formats"], export_formats(extension))

        cli_source = ast.parse((ROOT / "src/gitdoc/entrypoints/cli/commands.py").read_text(encoding="utf-8"))
        commands = {node.args[0].value for node in ast.walk(cli_source) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and node.func.attr == "add_parser"}
        self.assertEqual(self.covered("cli"), commands)

    def test_cases_and_ui_mappings(self):
        ids = set()
        for case in self.cases:
            with self.subTest(case=case["id"]):
                self.assertRegex(case["id"], r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)+$")
                self.assertNotIn(case["id"], ids)
                ids.add(case["id"])
                self.assertLessEqual(set(case["formats"]), set(self.catalog["formats"]))
                self.assertLessEqual(set(case["platforms"]), {"macos", "windows", "linux"})
                for key in ("surface", "platforms", "entry_point", "fixture", "steps",
                            "expected_target", "expected_unchanged_neighbor", "evidence", "source_evidence"):
                    self.assertTrue(case[key], key)
                for reference in case["source_evidence"] + case.get("regression_sources", []):
                    self.assertTrue((ROOT / reference.split("#", 1)[0]).is_file(), reference)
                self.assertEqual(case["current_execution"], "unverified")
                self.assertLessEqual(set(case["required_targets"]), set(case["platforms"]))
                if case["automation"] == "release_required":
                    self.assertTrue(case["required_targets"])
                    self.assertTrue(all(case["pass_evidence_suffixes"]))
                else:
                    self.assertEqual(case["required_targets"], [])
                    self.assertTrue(case["backlog"]["owner"])
                    self.assertTrue(case["backlog"]["automation_task"])
        self.assertTrue(self.catalog["ui_mappings"])
        for entry in self.catalog["ui_mappings"]:
            self.assertIn(entry["case_id"], ids)
            source = (ROOT / entry["source"]).read_text(encoding="utf-8")
            for token in entry["tokens"]:
                self.assertIn(token, source, entry["case_id"])
        for target in ("macos", "windows"):
            self.assertIn("install.identity", required_cases(self.catalog, target))


if __name__ == "__main__":
    unittest.main()
