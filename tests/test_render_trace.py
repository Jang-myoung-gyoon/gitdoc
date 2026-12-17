"""Render-path trace events stay content-free and join one request across layers."""
from contextlib import closing
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdfium2 import PdfiumError

from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, detail, register
from desktop.paged_editor import PagedEditor, docx_navigation_blocks
import preview
import render_trace
import store
from gitdoc.adapters.documents import external_tools
from qa.engine_contracts.document_repository import document_repository

ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"


def harness():
    spec = importlib.util.spec_from_file_location("docx_confirmed_frame", ROOT / "qa/perf/docx_confirmed_frame.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_page(editor, data, number, **_):
    objects = docx_navigation_blocks(data)
    editor.locations = [objects]
    editor.current_key = hashlib.sha256(data).hexdigest()
    return {"objects": objects, "edit_digest": editor.current_key, "page": number, "count": 1}


class RenderTraceTest(unittest.TestCase):
    def setUp(self):
        render_trace.events(clear=True)

    def test_office_converter_boundary_records_the_attempt_without_paths(self):
        profile = ROOT / "synthetic-profile"
        with patch.object(external_tools, "run_converter", return_value=b"synthetic") as run:
            external_tools.run_office_converter("synthetic-soffice", ["--headless"], profile, ROOT)
        run.assert_called_once()
        event, = render_trace.events(clear=True)
        self.assertEqual(event["name"], "office_converter_called")
        self.assertEqual(event["converter"], "soffice")
        self.assertEqual(set(event), {"request", "name", "ms", "end_wall_ms", "converter"})

    def test_events_keep_scalars_and_append_json_lines(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trace.jsonl"
            with patch.dict(os.environ, {render_trace.ENVIRONMENT: str(path)}):
                render_trace.record("convert", 12.5, extension="docx", text=["본문"], path="x" * 200, ok=True)
            line = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(line["name"], "convert")
        self.assertEqual(line["ms"], 12.5)
        self.assertEqual(line["extension"], "docx")
        self.assertNotIn("text", line)
        self.assertNotIn("path", line)
        self.assertEqual(render_trace.events(), [line])

    def test_nested_spans_share_the_request(self):
        with render_trace.request("deck_page") as trace:
            with render_trace.span("pdf_ready", cache_hit=False):
                pass
            trace["version"] = render_trace.version("a" * 64)
        inner, outer = render_trace.events()
        self.assertEqual((inner["name"], outer["name"]), ("pdf_ready", "deck_page"))
        self.assertIsNotNone(outer["request"])
        self.assertEqual(inner["request"], outer["request"])
        self.assertEqual(outer["version"], "a" * 12)
        self.assertIsNone(render_trace.current_request())

    def test_pdf_trace_uses_the_cache_state_returned_to_the_editor(self):
        with TemporaryDirectory() as directory, patch.object(preview, "CACHE", Path(directory)):
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            content = io.BytesIO()
            writer.write(content)
            with render_trace.request("deck_page"):
                path, initial = preview.preview_with_cache_state("pdf", "a" * 64, content.getvalue)
                with patch.object(content, "getvalue", side_effect=AssertionError("cache hit")) as load:
                    reused_path, reused = preview.preview_with_cache_state("pdf", "a" * 64, load)
            first, second, request = render_trace.events(clear=True)
            self.assertEqual(path, reused_path)
            self.assertEqual((initial, reused), (False, True))
            for event, cache_hit in ((first, initial), (second, reused)):
                self.assertEqual(event["name"], "pdf_ready")
                self.assertEqual(event["request"], request["request"])
                self.assertEqual(event["version"], "a" * 12)
                self.assertIs(event["cache_hit"], cache_hit)

    def test_raster_events_name_operating_backend_and_fallback(self):
        with TemporaryDirectory() as directory:
            pdf = Path(directory) / "page.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            with pdf.open("wb") as stream:
                writer.write(stream)
            preview.cached_png.cache_clear()
            preview.requires_poppler.cache_clear()
            self.assertTrue(preview.preview_png(pdf, 1, prefer_pdfium=True).startswith(PNG[:8]))
            data, pdfium = preview.preview_raster(pdf, 1, prefer_pdfium=True)
            self.assertTrue(data.startswith(PNG[:8]))
            self.assertTrue(pdfium)
            raster, first, second = render_trace.events(clear=True)
            self.assertEqual((raster["backend"], raster["fallback"]), ("pdfium", None))
            self.assertEqual((first["cache_hit"], second["cache_hit"]), (False, True))

            preview.cached_png.cache_clear()
            with patch.object(preview, "pdfium_png", side_effect=PdfiumError("forced")), \
                    patch.object(preview, "executable", return_value="pdftoppm"), \
                    patch.object(preview, "font_environment", return_value={}), \
                    patch.object(preview, "run_converter", return_value=PNG):
                self.assertEqual(preview.preview_raster(pdf, 1, prefer_pdfium=True), (PNG, False))
            raster = render_trace.events(clear=True)[0]
            self.assertEqual((raster["backend"], raster["fallback"]), ("pdftoppm", "PdfiumError"))
            preview.cached_png.cache_clear()

    def test_canvas_requests_trace_open_edit_and_save(self):
        with TemporaryDirectory() as directory, patch.object(
            store, "DATABASE", Path(directory) / "synthetic.sqlite3"
        ), patch.object(PagedEditor, "render", source_page), closing(CanvasSession()) as canvas:
            folder = Path(directory)
            self.enterContext(document_repository())
            store.set_desktop_review(False)
            source = folder / "trace.docx"
            source.write_bytes(harness().fixture(1))
            doc = register(str(source), "Synthetic DOCX trace")
            base = detail(doc, "main")["branch"]["head_id"]
            opened = canvas.open(doc, "main", base, 1)
            self.assertNotIn("trace", opened)
            target = next(item for item in opened["objects"] if item["text"])
            render_trace.events(clear=True)
            path = folder / "trace.jsonl"
            with patch.dict(os.environ, {render_trace.ENVIRONMENT: str(path)}):
                changed = canvas.page(number=1, text_edit={"target": {"id": target["id"]},
                                                           "text": target["text"] + " edit"})
            events = {event["name"]: event for event in render_trace.events(clear=True)}
            request = events["deck_page"]["request"]
            self.assertEqual(changed["trace"], {"request": request})
            self.assertEqual(events["edit_apply"]["request"], request)
            self.assertEqual(events["frame_ready"]["request"], request)
            self.assertTrue(events["deck_page"]["text_edit"])
            self.assertEqual(events["deck_page"]["version"], changed["edit_digest"][:12])
            self.assertEqual(events["frame_ready"]["version"], changed["edit_digest"][:12])
            self.assertEqual(events["deck_page"]["extension"], "docx")
            written = [json.loads(line)["name"] for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(written[-1], "deck_page")
            text = target["text"] + " final"
            saved = canvas.save("Synthetic trace", 1, text_edit={"target": {"id": target["id"]}, "text": text})
            events = {event["name"]: event for event in render_trace.events(clear=True)}
            self.assertEqual(events["frame_ready"]["request"], events["deck_save"]["request"])
            self.assertEqual(events["deck_page"]["request"], events["deck_save"]["request"])
            self.assertEqual(canvas.open(doc, "main", saved["id"], 1)["objects"][0]["text"], text)


class HarnessTest(unittest.TestCase):
    def test_percentiles_and_target_verdict(self):
        module = harness()
        summary = module.summarize([float(value) for value in range(1, 21)])
        self.assertEqual((summary["n"], summary["p50"], summary["p95"], summary["max"]), (20, 10.5, 19.0, 20.0))
        self.assertEqual(module.verdict(module.summarize([]))["status"], "not-measured")
        missed = module.verdict(module.summarize([250.0] * 18 + [900.0, 950.0]))
        self.assertEqual((missed["status"], missed["misses"]), ("fail", {"p95_ms": 900.0}))
        self.assertEqual(missed["basis"], "frame-ready lower bound")
        fast = module.summarize([120.0] * 20)
        self.assertEqual(module.verdict(fast)["status"], "undetermined-display-not-observed")
        self.assertEqual(module.verdict(fast, display_observed=True)["status"], "pass")

    def test_fixture_is_deterministic_and_multi_page(self):
        module = harness()
        data = module.fixture(3)
        self.assertEqual(data, module.fixture(3))
        texts = [item["text"] for item in docx_navigation_blocks(data)]
        self.assertIn("합성 3쪽 6문단 Synthetic page 3 paragraph 6", texts)
        self.assertNotEqual(data, blank_bytes("docx"))


if __name__ == "__main__":
    unittest.main()
