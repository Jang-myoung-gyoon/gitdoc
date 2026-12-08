"""Saved Hangul layout: cache identity, memory sessions, fallback reasons and engine contracts.

Unit cases inject an in-process engine double; they must not reach SQLite, processes or the network.
The contract case runs the same checks against the native worker when a built worker and the
synthetic fixtures are configured (DOCVERS_NATIVE_HANGUL_WORKER, DOCVERS_NATIVE_HANGUL_QA_FIXTURES).
"""

import hashlib
import os
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

import gitdoc_src  # noqa: F401
from gitdoc.application.ports.layout import LayoutEngineError
from gitdoc.application.use_cases.layout import SavedPageLayouts
from gitdoc.domain.layout import (
    CONVERTER_ENGINE, NATIVE_ENGINE, LayoutFallback, RenderedPage, geometry_matches,
)

A4 = (595.2, 841.92)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def png(width=8, height=11, color="white"):
    output = BytesIO()
    Image.new("RGB", (width, height), color).save(output, format="PNG")
    return output.getvalue()


class FakeSession:
    def __init__(self, engine, pages):
        self.engine, self.pages, self.closed = engine, pages, False

    def render(self, number):
        self.engine.calls.append(("render", number))
        if self.engine.fail_render:
            raise LayoutEngineError("synthetic render failure")
        # Like the worker, a page past the end returns the last page.
        page = min(number, len(self.pages))
        width, height = self.pages[page - 1]
        return RenderedPage(page, len(self.pages), width, height, 8, 11, png())

    def close(self):
        self.closed = True
        self.engine.calls.append(("close",))

    def saved_pdf(self):
        self.engine.calls.append(("saved_pdf",))
        if self.engine.fail_render:
            raise LayoutEngineError("synthetic PDF failure")
        return b"%PDF-test"


class FakeEngine:
    def __init__(self, pages=(A4,), *, accepts=True, fail_open=False, fail_render=False, policy="p1"):
        self.pages, self._accepts, self.fail_open, self.fail_render = list(pages), accepts, fail_open, fail_render
        self._policy = policy
        self.calls = []
        self.sessions = []

    def policy(self):
        return self._policy

    def accepts(self, extension, content):
        return self._accepts

    def open(self, extension, content, sha256):
        self.calls.append(("open", extension, sha256))
        if self.fail_open:
            raise LayoutEngineError("synthetic open failure")
        session = FakeSession(self, self.pages)
        self.sessions.append(session)
        return session


class Loader:
    def __init__(self, data):
        self.data, self.count = data, 0

    def __call__(self):
        self.count += 1
        return self.data


class SavedLayoutUnitTests(unittest.TestCase):
    def setUp(self):
        guards = (
            patch("sqlite3.connect", side_effect=AssertionError("SQLite was invoked")),
            patch("subprocess.Popen", side_effect=AssertionError("a process was started")),
            patch("subprocess.run", side_effect=AssertionError("a process was started")),
            patch("socket.socket", side_effect=AssertionError("the network was used")),
        )
        self.guards = [self.enterContext(guard) for guard in guards]

    def tearDown(self):
        for guard in self.guards:
            guard.assert_not_called()

    def test_saved_pages_cache_by_sha_and_policy_and_reuse_the_memory_session(self):
        engine = FakeEngine(pages=(A4, A4, A4))
        layouts = SavedPageLayouts(engine, sha)
        data = b"synthetic hwpx"
        load = Loader(data)
        first = layouts.render_page("hwpx", sha(data), load, 1)
        self.assertEqual((first.engine, first.fallback), (NATIVE_ENGINE, None))
        self.assertEqual((first.page.number, first.page.page_count), (1, 3))
        self.assertIs(layouts.render_page("hwpx", sha(data), load, 1).page, first.page)
        self.assertEqual(layouts.render_page("hwpx", sha(data), load, 3).page.number, 3)
        self.assertEqual(load.count, 1)
        self.assertEqual(layouts.stats, {"open": 1, "render": 2, "cache_hit": 1, "close": 0})
        self.assertEqual(first.describe(), {"engine": NATIVE_ENGINE, "page_count": 3})

        # A new engine policy (worker build or font set) is a different layout.
        engine._policy = "p2"
        layouts.render_page("hwpx", sha(data), load, 1)
        self.assertEqual(layouts.stats["open"], 2)
        self.assertEqual(load.count, 2)

    def test_page_range_is_enforced_from_the_engine_page_count(self):
        layouts = SavedPageLayouts(FakeEngine(pages=(A4, A4)), sha)
        data = b"two pages"
        with self.assertRaisesRegex(ValueError, "1~2"):
            layouts.render_page("hwp", sha(data), Loader(data), 3)
        with self.assertRaisesRegex(ValueError, "1~2"):
            layouts.render_page("hwp", sha(data), Loader(data), 5)

    def test_pdf_and_png_share_the_session_and_drop_it_on_failure(self):
        engine = FakeEngine(pages=(A4, A4))
        layouts = SavedPageLayouts(engine, sha)
        load = Loader(b"two pages")
        digest = sha(load.data)
        self.assertEqual(layouts.export_pdf("hwp", digest, load).pdf, b"%PDF-test")
        self.assertEqual(layouts.render_page("hwp", digest, load, 2).page.number, 2)
        self.assertEqual(load.count, 1)
        self.assertEqual(layouts.stats["open"], 1)
        engine.fail_render = True
        result = layouts.export_pdf("hwp", digest, load)
        self.assertEqual(result.fallback, LayoutFallback.ENGINE_FAILED)
        self.assertTrue(engine.sessions[0].closed)

    def test_fallback_reasons_protect_the_original_and_skip_the_engine(self):
        data = b"original bytes"
        cases = [
            ("docx", FakeEngine(), data, LayoutFallback.NOT_HANGUL, 0),
            ("hwp", None, data, LayoutFallback.ENGINE_UNAVAILABLE, 0),
            ("hwp", FakeEngine(), b"tampered bytes", LayoutFallback.DIGEST_MISMATCH, 1),
            ("hwpx", FakeEngine(accepts=False), data, LayoutFallback.OUTSIDE_LIMITS, 1),
            ("hwpx", FakeEngine(fail_open=True), data, LayoutFallback.ENGINE_FAILED, 1),
        ]
        for extension, engine, content, reason, loads in cases:
            with self.subTest(reason=reason):
                load = Loader(content)
                outcome = SavedPageLayouts(engine, sha).render_page(extension, sha(data), load, 1)
                self.assertEqual((outcome.engine, outcome.page, outcome.fallback), (CONVERTER_ENGINE, None, reason))
                self.assertEqual(outcome.describe()["fallback_reason"], reason.value)
                self.assertEqual(load.count, loads)
                self.assertEqual(load.data, content)
                if engine is not None and reason is not LayoutFallback.ENGINE_FAILED:
                    self.assertNotIn("open", [call[0] for call in engine.calls])

    def test_render_failure_closes_the_session_and_reports_the_reason(self):
        engine = FakeEngine(fail_render=True)
        layouts = SavedPageLayouts(engine, sha)
        outcome = layouts.render_page("hwp", sha(b"x"), Loader(b"x"), 1)
        self.assertEqual(outcome.fallback, LayoutFallback.ENGINE_FAILED)
        self.assertIn("synthetic render failure", outcome.detail)
        self.assertTrue(engine.sessions[0].closed)
        self.assertEqual(layouts.sessions, {})
        self.assertEqual(layouts.fallbacks, {"engine_failed": 1})

    def test_matching_mode_falls_back_when_the_page_list_disagrees(self):
        data = b"geometry"
        layouts = SavedPageLayouts(FakeEngine(pages=(A4, A4)), sha)
        same = layouts.render_matching_page("hwpx", sha(data), Loader(data), 2, [A4, A4])
        self.assertEqual(same.engine, NATIVE_ENGINE)
        for dimensions in ([A4], [A4, A4, A4], [A4, (841.92, 595.2)]):
            with self.subTest(dimensions=dimensions):
                outcome = layouts.render_matching_page("hwpx", sha(data), Loader(data), 2, dimensions)
                self.assertEqual(outcome.fallback, LayoutFallback.GEOMETRY_MISMATCH)
        # Positions beyond the engine page count fall back instead of raising.
        beyond = layouts.render_matching_page("hwpx", sha(data), Loader(data), 3, [A4, A4, A4])
        self.assertEqual(beyond.fallback, LayoutFallback.GEOMETRY_MISMATCH)
        self.assertTrue(geometry_matches(RenderedPage(1, 1, A4[0] + .5, A4[1] - .5, 1, 1, b""), [A4]))

    def test_least_recently_used_sessions_close(self):
        engine = FakeEngine(pages=(A4, A4))
        layouts = SavedPageLayouts(engine, sha, max_sessions=2, max_pages=2)
        for data, number in ((b"a", 1), (b"b", 1), (b"a", 2), (b"c", 1)):
            layouts.render_page("hwp", sha(data), Loader(data), number)
        self.assertEqual([session.closed for session in engine.sessions], [False, True, False])
        self.assertEqual(len(layouts.pages), 2)
        layouts.close()
        self.assertTrue(all(session.closed for session in engine.sessions))


class LayoutEngineContractTests(unittest.TestCase):
    """The double and the native worker answer open/render the same way."""

    def check_engine(self, engine, extension, data):
        self.assertIsInstance(engine.policy(), str)
        self.assertTrue(engine.accepts(extension, data))
        session = engine.open(extension, data, sha(data))
        try:
            first = session.render(1)
            self.assertEqual(first.number, 1)
            self.assertGreaterEqual(first.page_count, 1)
            self.assertTrue(first.png.startswith(b"\x89PNG\r\n\x1a\n"))
            with Image.open(BytesIO(first.png)) as image:
                self.assertEqual(image.size, (first.width_px, first.height_px))
            self.assertGreater(first.width_pt, 0)
            self.assertGreater(first.height_pt, 0)
            last = session.render(first.page_count + 1)
            self.assertEqual(last.number, first.page_count)
        finally:
            session.close()

    def test_double_contract(self):
        self.check_engine(FakeEngine(pages=(A4, A4)), "hwpx", b"synthetic")

    def test_installed_worker_discovery_honors_an_explicit_override(self):
        from gitdoc.adapters.documents import hangul_worker

        bundled = Path("/synthetic/GitDoc.app/Contents/MacOS/gitdoc-hangul-native")
        with patch.object(hangul_worker.sys, "platform", "darwin"), \
                patch("store.packaged_tool", return_value=bundled) as packaged:
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(hangul_worker.native_worker(), bundled)
                packaged.assert_called_once_with("gitdoc-hangul-native")
            with patch.dict(os.environ, {"DOCVERS_NATIVE_HANGUL_WORKER": "relative"}):
                self.assertIsNone(hangul_worker.native_worker())
                packaged.assert_called_once()

    def test_signed_package_falls_back_before_opening_the_worker(self):
        from gitdoc.adapters.documents.hangul_layout import NativeLayoutEngine

        buffer = BytesIO()
        with ZipFile(buffer, "w") as package:
            package.writestr("META-INF/signatures.xml", "<synthetic/>")
        data = buffer.getvalue()
        engine = NativeLayoutEngine("/synthetic/gitdoc-hangul-native")
        with patch.object(engine, "policy", return_value="synthetic"), patch.object(engine, "open") as open_:
            result = SavedPageLayouts(engine, sha).export_pdf("hwpx", sha(data), Loader(data))
        self.assertEqual(result.fallback, LayoutFallback.OUTSIDE_LIMITS)
        self.assertEqual(buffer.getvalue(), data)
        open_.assert_not_called()

    def test_native_worker_contract(self):
        from gitdoc.adapters.documents.hangul_layout import native_layout_engine

        fixtures = os.environ.get("DOCVERS_NATIVE_HANGUL_QA_FIXTURES")
        engine = native_layout_engine()
        if engine is None or not fixtures:
            self.skipTest("set DOCVERS_NATIVE_HANGUL_WORKER and DOCVERS_NATIVE_HANGUL_QA_FIXTURES on macOS")
        for extension in ("hwp", "hwpx"):
            single = Path(fixtures) / f"single.{extension}"
            multi = Path(fixtures) / f"multi.{extension}"
            if not multi.is_file():
                multi = Path(fixtures) / f"table-shape.{extension}"
            for path in (single, multi):
                with self.subTest(fixture=path.name):
                    self.check_engine(engine, extension, path.read_bytes())


class LayoutEntrypointTests(unittest.TestCase):
    """MCP render_document_page and get_preview_info take Hangul pages from the use case."""

    def setUp(self):
        import gitdoc.bootstrap as bootstrap
        from gitdoc.adapters.documents import hangul_layout

        self.data = b"saved hwpx version"
        self.engine = FakeEngine(pages=(A4, A4))
        self.enterContext(patch.object(hangul_layout, "native_layout_engine", return_value=None))
        self.enterContext(patch.dict(bootstrap._SAVED_LAYOUTS, {
            "layouts": SavedPageLayouts(self.engine, sha), "worker": None}, clear=True))
        self.enterContext(patch.object(bootstrap, "read_original", return_value=self.data))
        import document_render
        self.enterContext(patch.object(document_render, "use_pdfium", return_value=True))
        self.record = {"document_id": 1, "id": 2, "extension": "hwpx", "sha256": sha(self.data),
                       "version_label": "v1"}

    def layout(self, dimensions, records=None):
        records = records or [self.record]
        pairs = [[page] for page in range(1, len(dimensions) + 1)]
        return records, (Path("v.pdf"),), [dimensions], pairs, ["single"] * len(pairs), [None] * len(pairs)

    def test_render_page_uses_the_shared_layout_and_reports_fallbacks(self):
        import document_render

        converter_page = Image.new("RGB", (8, 11), "black")
        with patch.object(document_render, "preview_layout", return_value=self.layout([A4, A4])), \
                patch.object(document_render, "page_images", side_effect=AssertionError("converter raster")):
            info, image = document_render.render_page(1, [2], 2, 512)
        self.assertEqual(info["layout"], {"engine": NATIVE_ENGINE, "page_count": 2})
        with Image.open(BytesIO(image)) as page:
            self.assertEqual(page.getpixel((0, 0)), (255, 255, 255))

        with patch.object(document_render, "preview_layout", return_value=self.layout([A4, A4, A4])), \
                patch.object(document_render, "page_images", return_value=[converter_page]) as raster:
            info, _ = document_render.render_page(1, [2], 3, 512)
        raster.assert_called_once()
        self.assertEqual(info["layout"]["fallback_reason"], LayoutFallback.GEOMETRY_MISMATCH.value)

        docx = dict(self.record, extension="docx")
        with patch.object(document_render, "preview_layout", return_value=self.layout([A4], [docx])), \
                patch.object(document_render, "page_images", return_value=[converter_page]):
            info, _ = document_render.render_page(1, [2], 1, 512)
        self.assertNotIn("layout", info)

    def test_preview_info_reports_the_layout_engine(self):
        from gitdoc.entrypoints.mcp import server

        with patch.object(server, "preview_layout", return_value=self.layout([A4, A4])):
            info = server.get_preview_info(1, 2)
        self.assertEqual(info["page_counts"], [2])
        self.assertEqual(info["layout"], {"engine": NATIVE_ENGINE, "page_count": 2})
        base = dict(self.record, id=1)
        records, paths, dims, pairs, sources, footers = self.layout([A4])
        pairs = [[1, 1]]
        with patch.object(server, "preview_layout",
                          return_value=([base, self.record], paths * 2, dims * 2, pairs, sources, footers)):
            info = server.get_preview_info(1, 2, 1)
        self.assertEqual(info["layout"]["fallback_reason"], LayoutFallback.COMPARISON.value)


if __name__ == "__main__":
    unittest.main()
