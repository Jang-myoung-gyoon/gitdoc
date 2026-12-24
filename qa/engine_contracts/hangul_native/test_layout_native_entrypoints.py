"""Cross-entrypoint parity with synthetic fixtures and a built macOS Hangul worker."""

import base64
import hashlib
import io
import json
import math
import os
import select
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path

from PIL import Image, ImageChops
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[3]


def generate_fixtures(folder, converter):
    from desktop.hangul_format import HANGUL
    from editing import open_package, parse_part, rewrite_package
    from qa.engine_contracts.hwpx_ranges import SECTION, rendered_sample

    def run(*args):
        subprocess.run([converter, *map(str, args)], cwd=folder, check=True,
                       env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"), timeout=30)

    def convert(source):
        run("convert", source, source.with_suffix(".hwp"), "--verify", "--verify-pages")

    blank = folder / "blank.hwpx"
    spec = folder / "blank.json"
    spec.write_text('{"version":"1","blocks":[]}', encoding="utf-8")
    run("scaffold", spec, "--format", "hwpx", "-o", blank)
    seed = blank.read_bytes()
    for kind, earlier, separator, height in (
        ("break", 2, "\n", None), ("wrap", 12, " ", None), ("reflow", 1, "\n", 23500),
    ):
        sizes = (30,) if kind == "reflow" else (7, 30)
        body = ("윗줄 A12 " * earlier).rstrip() + separator + "대상 B34 / 뒤 C56"
        for size in sizes:
            source = folder / f"hwp-{kind}-{size}.hwpx"
            source.write_bytes(rendered_sample(seed, body, page_height=height))
            convert(source)
            if kind != "reflow":
                (folder / f"hwpx-{kind}-{size}.hwpx").write_bytes(source.read_bytes())

    source = folder / "single.hwpx"
    source.write_bytes(rendered_sample(seed, "한글 A12 공통 조판"))
    convert(source)
    with open_package(source.read_bytes()) as package:
        section = parse_part(package, SECTION)
        section.findall(HANGUL + "p")[-1].set("pageBreak", "1")
        multipage = rewrite_package(package, {SECTION: section})
    source = folder / "objects-seed.hwpx"
    source.write_bytes(multipage)
    table = folder / "objects-table.hwpx"
    run("edit", "insert-table", source, "--para", "2", "--rows", "2", "--cols", "2", "-o", table)
    source = folder / "multi.hwpx"
    run("edit", "insert-shape", table, "--para", "1", "--offset", "3", "--width", "3000",
        "--height", "1800", "--treat-as-char", "-o", source)
    convert(source)


@contextmanager
def stdio(env, command, *, cwd):
    with subprocess.Popen(command, cwd=cwd, env=env, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        def request(payload, response=True):
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
            if response:
                if not select.select([process.stdout], [], [], 45)[0]:
                    raise TimeoutError(f"{command} did not answer")
                return json.loads(process.stdout.readline())

        try:
            yield request
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
            if process.returncode != 0:
                raise RuntimeError(f"{command} exited with code {process.returncode}")


def rgb(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.size, image.convert("RGB").tobytes()


class NativeEntrypointParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine_root = ROOT
        cls.desktop = [sys.executable, "-B", "-m", "desktop.bridge"]
        if app := os.environ.get("DOCVERS_NATIVE_HANGUL_QA_APP"):
            contents = Path(app).resolve(strict=True) / "Contents"
            cls.engine_root = contents / "Resources" / "app"
            if not (cls.engine_root / "PACKAGED").is_file():
                raise ValueError(f"Missing installed engine in {contents}")
            cls.desktop = [str(contents / "MacOS" / "gitdoc-desktop"), "--headless-bridge"]
        cls.fixtures = os.environ.get("DOCVERS_NATIVE_HANGUL_QA_FIXTURES")
        cls.ranges = os.environ.get("DOCVERS_NATIVE_HANGUL_QA_RANGE_FIXTURES")
        converter = os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER")
        if sys.platform == "darwin" and os.environ.get("DOCVERS_NATIVE_HANGUL_WORKER") and converter:
            folder = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="gitdoc-hangul-fixtures-")))
            generate_fixtures(folder, converter)
            cls.fixtures = cls.ranges = folder

    def isolated_profile(self, tmp):
        # Keep the override executable so a failed native path is observable even
        # when a fallback manages to return a usable page.
        marker = Path(tmp) / "converter-invoked"
        converter = Path(tmp) / "unexpected-converter"
        converter.write_text('#!/bin/sh\n: > "${0%/*}/converter-invoked"\nexit 1\n')
        converter.chmod(0o700)
        self.addCleanup(lambda: self.assertFalse(marker.exists(), "invoked the legacy Hangul converter"))
        profile = dict(os.environ, DOCVERS_DB=str(Path(tmp) / "qa.sqlite3"), TMPDIR=tmp,
                       DOCVERS_REQUIRE_NATIVE_HANGUL="1", DOCVERS_RHWP=str(converter),
                       GITDOC_VERSION_READER="python")
        profile.pop("DOCVERS_ROOT", None)
        profile.pop("PYTHONPATH", None)
        return profile

    def bridge_request(self, request):
        def bridge(op, **params):
            result = request(dict(op=op, params=params))
            self.assertIn("result", result)
            return result["result"]
        return bridge

    def test_native_worker_contract(self):
        import gitdoc_src  # noqa: F401
        from gitdoc.adapters.documents.hangul_layout import native_layout_engine
        from qa.engine_contracts.layout_cases import check_engine

        if not self.fixtures or not os.environ.get("DOCVERS_NATIVE_HANGUL_WORKER"):
            self.skipTest("requires the macOS native worker and synthetic single/multi HWP/HWPX fixtures")
        engine = native_layout_engine()
        self.assertIsNotNone(engine)
        for extension in ("hwp", "hwpx"):
            single = Path(self.fixtures) / f"single.{extension}"
            multi = Path(self.fixtures) / f"multi.{extension}"
            if not multi.is_file():
                multi = Path(self.fixtures) / f"table-shape.{extension}"
            for path in (single, multi):
                with self.subTest(fixture=path.name):
                    data = path.read_bytes()
                    check_engine(self, engine, extension, data)
                    print(json.dumps({"backend": "hangul-native", "fixture": path.name,
                                      "input_sha256": hashlib.sha256(data).hexdigest(), "result": "passed"}),
                          flush=True)

    def test_synthetic_saved_web_mcp_and_desktop_use_one_layout(self):
        fixtures = self.fixtures
        if sys.platform != "darwin" or not fixtures or not os.environ.get("DOCVERS_NATIVE_HANGUL_WORKER"):
            self.skipTest("requires the macOS native worker and synthetic single/multi HWP/HWPX fixtures")
        source_files = [(Path(fixtures) / f"{name}.{extension}").resolve()
                        for name in ("single", "multi") for extension in ("hwp", "hwpx")]
        for source in source_files:
            self.assertTrue(source.is_file(), source)
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="gitdoc-layout-parity-"))
        env = self.isolated_profile(tmp)
        with stdio(env, self.desktop, cwd=self.engine_root) as bridge_stdio, \
                stdio(env, [sys.executable, "-B", "mcp_server.py"], cwd=self.engine_root) as mcp_stdio:
            bridge = self.bridge_request(bridge_stdio)

            request_id = 0

            def rpc(method, **params):
                nonlocal request_id
                request_id += 1
                reply = mcp_stdio(dict(jsonrpc="2.0", id=request_id, method=method, params=params))
                self.assertIn("result", reply)
                return reply["result"]

            def tool(name, **arguments):
                result = rpc("tools/call", name=name, arguments=arguments)
                self.assertFalse(result.get("isError"), result)
                return result

            rpc("initialize", protocolVersion="2025-03-26", capabilities={},
                clientInfo={"name": "gitdoc-layout-parity", "version": "1"})
            mcp_stdio(dict(jsonrpc="2.0", method="notifications/initialized"), response=False)
            results = {}
            for source in source_files:
                with self.subTest(source=source.name):
                    results[source.name] = self.check_document(source, env, bridge, tool)
            for name in ("single", "multi"):
                if f"{name}.hwp" in results and f"{name}.hwpx" in results:
                    self.assertEqual(results[f"{name}.hwp"], results[f"{name}.hwpx"])

    def test_range_resize_preserves_earlier_lines_and_reflows_hwp(self):
        fixtures = self.ranges
        if sys.platform != "darwin" or not fixtures or not os.environ.get("DOCVERS_NATIVE_HANGUL_WORKER"):
            self.skipTest("requires the macOS native worker and synthetic range resize fixtures")
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="gitdoc-layout-resize-"))
        env = self.isolated_profile(tmp)
        cases = [(f"{ext}-{line_break}-{size}.{ext}", size, False)
                 for ext in ("hwp", "hwpx") for line_break in ("break", "wrap") for size in (7, 30)]
        cases.append(("hwp-reflow-30.hwp", 30, True))
        with stdio(env, self.desktop, cwd=self.engine_root) as request:
            bridge = self.bridge_request(request)
            for filename, size, reflow in cases:
                with self.subTest(source=filename):
                    source = Path(fixtures).resolve() / filename
                    original = source.read_bytes()
                    doc = bridge("register", file=str(source), title=source.name)
                    version = bridge("detail", doc=doc)["versions"][0]["id"]
                    self.check_size_edit(source, doc, version, bridge, size=size, reflow=reflow)
                    self.assertEqual(source.read_bytes(), original)

    def check_document(self, source, env, bridge, tool):
        original = source.read_bytes()
        doc = bridge("register", file=str(source), title=source.name)
        version = bridge("detail", doc=doc)["versions"][0]["id"]
        expected_pages = 1 if source.stem == "single" else 2
        saved = bridge("view", doc=doc, ids=[version])
        self.assertEqual(saved["pages"], expected_pages, saved)
        self.assertTrue(saved["native_hangul"], saved)
        args = dict(document_id=doc, version_id=version)
        metadata = tool("get_preview_info", **args)["structuredContent"]
        self.assertEqual(metadata["page_counts"], [expected_pages])
        self.assertEqual(metadata["layout"]["engine"], "hangul-native")
        prefix = f"/documents/{doc}/versions/{version}/preview"
        web_probe = """
import base64, json, sys
from app import app
client = app.test_client()
responses = [client.get(path) for path in sys.argv[1:]]
print(json.dumps([[r.status_code, r.headers.get("X-GitDoc-Layout"),
                   base64.b64encode(r.data).decode()] for r in responses]))
"""
        routes = [prefix, prefix + "/export.pdf", *(f"{prefix}/{n}.png" for n in range(1, expected_pages + 1))]
        completed = subprocess.run([sys.executable, "-B", "-c", web_probe, *routes], cwd=self.engine_root, env=env,
                                   capture_output=True, text=True, timeout=90, check=True)
        responses = json.loads(completed.stdout)
        self.assertEqual([item[0] for item in responses], [200] * len(routes), responses[0])
        web_meta = json.loads(base64.b64decode(responses[0][2]))
        self.assertEqual(web_meta["dimensions"], [page["dimensions_pt"][0] for page in metadata["pages"]])
        self.assertEqual(web_meta["layout"]["engine"], "hangul-native")
        self.assertEqual(responses[1][1], "hangul-native")
        pdf_bytes = base64.b64decode(responses[1][2])
        pdf = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(pdf.pages), expected_pages)
        page_text = [page.extract_text().strip() for page in pdf.pages]
        self.assertTrue(all(page_text))
        if os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
            text = "보호 R78\n한글 A12 공통 조판"
            self.assertEqual(page_text, [text, "후속 S90"] if expected_pages == 2 else
                             [text + "\n후속 S90"])

        live = bridge("deck_open", doc=doc, branch="main", base=version, number=1)
        page_results = []
        for number, (_, engine, web_png) in enumerate(responses[2:], 1):
            self.assertEqual(engine, "hangul-native")
            if number != 1:
                live = bridge("deck_page", number=number, operation="page")
            frame = live["native_frame"]
            dimensions = web_meta["dimensions"][number - 1]
            pdf_box = pdf.pages[number - 1].mediabox
            self.assertAlmostEqual(float(pdf_box.width), dimensions[0], delta=1)
            self.assertAlmostEqual(float(pdf_box.height), dimensions[1], delta=1)
            self.assertAlmostEqual(live["width"], dimensions[0], delta=1)
            self.assertAlmostEqual(live["height"], dimensions[1], delta=1)
            self.assertEqual(live["count"], expected_pages)
            if number == 1:
                legacy_png = bridge("font_raster", path=saved["paths"][0], number=number)
                self.assertGreater(len(rgb(Path(legacy_png).read_bytes())[1]), 0)
            desktop_png = bridge("font_raster", path=saved["paths"][0], number=number, doc=doc, version=version)
            saved_pixels = rgb(base64.b64decode(web_png))
            self.assertEqual(saved_pixels, rgb(Path(desktop_png).read_bytes()))
            frame_size = frame["width"], frame["height"]
            live_image = Image.frombytes("RGBA", frame_size, Path(frame["path"]).read_bytes()).convert("RGB")
            self.assertEqual(saved_pixels, (frame_size, live_image.tobytes()))
            if output := os.environ.get("DOCVERS_NATIVE_HANGUL_QA_OUTPUT"):
                self.record_page(Path(output), source, number, live, live_image, pdf_bytes)
            if expected_pages == 2 and number == 1 and os.environ.get("DOCVERS_NATIVE_HANGUL_QA_CONVERTER"):
                self.assertTrue(live["tables"])
                self.assertIn("rectangle", [shape["kind"] for shape in live["shapes"]])
            page_results.append((dimensions, hashlib.sha256(saved_pixels[1]).hexdigest(),
                                 [item.get("glyph_boxes", []) for item in live["objects"]],
                                 [item["box"] for item in live["object_moves"]]))
            rendered = tool("render_document_page", page=number, max_side=1650, **args)
            mcp_png = next(part for part in rendered["content"] if part["type"] == "image")
            live_image.thumbnail((1650, 1650), Image.Resampling.LANCZOS)
            self.assertEqual(rgb(base64.b64decode(mcp_png["data"])), (live_image.size, live_image.tobytes()))
        bridge("deck_close")
        if source.name == "single.hwp":
            self.check_size_edit(source, doc, version, bridge)
        self.assertEqual(source.read_bytes(), original)
        return page_text, page_results

    def record_page(self, output, source, number, live, image, pdf_bytes):
        from pypdfium2 import PdfDocument

        output.mkdir(parents=True, exist_ok=True)
        prefix = output / f"{source.name}-{number}"
        with PdfDocument(pdf_bytes) as document:
            with closing(document[number - 1]) as page:
                width, _ = page.get_size()
                with closing(page.render(scale=image.width / width)) as bitmap:
                    pdf_image = bitmap.to_pil().convert("RGB")
        raster = pdf_image.resize(image.size) if pdf_image.size != image.size else pdf_image
        difference = ImageChops.difference(image, raster)
        red, green, blue = difference.split()
        changed = ImageChops.lighter(red, ImageChops.lighter(green, blue))
        image.save(f"{prefix}-native.png")
        pdf_image.save(f"{prefix}-pdf.png")
        (output / f"{source.name}.pdf").write_bytes(pdf_bytes)
        Path(f"{prefix}.json").write_text(json.dumps({
            "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "native_rgb_sha256": hashlib.sha256(image.tobytes()).hexdigest(),
            "page": number, "native_size": image.size, "pdf_raster_size": pdf_image.size,
            "pdf_rgb_difference_bounds": changed.getbbox(),
            "pdf_rgb_changed_pixels": image.width * image.height - changed.histogram()[0],
            "pdf_rgb_max_channel_difference": changed.getextrema()[1],
            "width_pt": live["width"], "height_pt": live["height"],
            "objects": live["objects"], "tables": live["tables"], "shapes": live["shapes"],
        }, ensure_ascii=False), encoding="utf-8")

    def check_size_edit(self, source, doc, version, bridge, *, size=None, reflow=False):
        opened = bridge("deck_open", doc=doc, branch="main", base=version, number=1)
        marker = "대상 B34"
        target = next(item for item in opened["objects"]
                      if item.get("hangul_format") and (marker in item["text"] if size else item["text"]))
        text = target["text"]
        first = text.index(marker) if size else 0
        last = first + (len(marker) if size else 1)

        def pixels(result):
            return Path(result["native_frame"]["path"]).read_bytes()

        original_pixels = pixels(opened)
        size = size or (29 if target["size"] == 30 else 30)
        changed = bridge("deck_page", number=1, text_edit={
            "target": {"id": target["id"]}, "text": text, "sizes": [[first, last, size]],
        })
        changed_pixels = pixels(changed)
        protected = {}
        if source.suffix == ".hwp":
            self.assertEqual(changed["native_frame"]["calls"]["sizes"], 1)
            self.assertEqual(changed["native_frame"]["calls"]["open"], 1)
        if reflow:
            self.assertEqual((opened["count"], changed["count"]), (2, 3))
            third = bridge("deck_page", number=3, operation="page")
            self.assertIn("후속 S90", [item["text"] for item in third["objects"]])
        elif first:
            before = dict(target["glyph_boxes"])
            after = dict(next(item for item in changed["objects"] if item["id"] == target["id"])["glyph_boxes"])
            protected = {offset: box for offset, box in before.items()
                         if offset < first and box[1] + .003 < before[first][1]}
            self.assertTrue(protected)
            self.assertEqual(protected, {offset: after.get(offset) for offset in protected})
            width, height = (opened["native_frame"][axis] for axis in ("width", "height"))
            with (Image.frombytes("RGBA", (width, height), original_pixels) as before_frame,
                  Image.frombytes("RGBA", (width, height), changed_pixels) as after_frame):
                for x0, y0, x1, y1 in protected.values():
                    box = (math.floor(x0 * width), math.floor(y0 * height),
                           math.ceil(x1 * width), math.ceil(y1 * height))
                    self.assertEqual(before_frame.crop(box).tobytes(), after_frame.crop(box).tobytes(), box)
        self.assertNotEqual(changed_pixels, original_pixels)
        self.assertEqual(pixels(bridge("deck_page", number=1, operation="undo")), original_pixels)
        self.assertEqual(pixels(bridge("deck_page", number=1, operation="redo")), changed_pixels)
        saved = bridge("deck_save", reason="Synthetic range size edit", number=1)["id"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / source.name
            bridge("save", doc=doc, version=saved, path=str(path), format=source.suffix[1:])
            imported = bridge("register", file=str(path), title=f"Reopened {source.name}")
            head = bridge("detail", doc=imported)["versions"][0]["id"]
            reopened = bridge("deck_open", doc=imported, branch="main", base=head, number=1)
            self.assertEqual(pixels(reopened), changed_pixels)
            number = 3 if reflow else 1
            current = bridge("deck_page", number=number, operation="page") if reflow else reopened
            target = next(item for item in current["objects"] if item["text"] == ("후속 S90" if reflow else text))
            current_pixels = pixels(current)
            edited_again = bridge("deck_page", number=number, text_edit={
                "target": {"id": target["id"]}, "text": target["text"],
                "sizes": [[0, 1, 30]] if reflow else [[first, last, 30 if size == 7 else 7]],
            })
            self.assertNotEqual(pixels(edited_again), current_pixels)
            bridge("deck_close")
        if output := os.environ.get("DOCVERS_NATIVE_HANGUL_QA_OUTPUT"):
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            (output / f"{source.name}-size-edit.json").write_text(json.dumps({
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "initial_frame_sha256": hashlib.sha256(original_pixels).hexdigest(),
                "edited_frame_sha256": hashlib.sha256(changed_pixels).hexdigest(),
                "pages": [opened["count"], changed["count"]],
                "matched_protected_glyphs": len(protected), "native_calls": changed["native_frame"]["calls"],
                "undo_redo_reopen_reedit": "passed",
            }), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
