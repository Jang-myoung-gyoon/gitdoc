"""Simple ODP decks open and compare without a converter; other ODPs keep the existing path."""

import hashlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from pptx import Presentation
from pptx.util import Inches

import store
from qa.engine_contracts.document_repository import document_repository
from desktop import bridge
from editing import ODP_NATIVE_BLOCK, editable_office_blocks, modify_document, office_blocks, open_package
from extract import ODP_HIDDEN_MARKER, UnsupportedOdp, extract_for_version, odp_slides
from uploads import MAX_FILE

NAMESPACES = " ".join(
    f'xmlns:{prefix}="urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"' for prefix, name in (
        ("office", "office"), ("style", "style"), ("text", "text"), ("draw", "drawing"),
        ("presentation", "presentation"), ("svg", "svg-compatible"), ("table", "table")))


def odp(slides, *, extra="", styles_hidden=False):
    """Synthetic ODP: slides are (name, hidden, [paragraph XML]) in stored order."""
    pages = []
    for name, hidden, paragraphs in slides:
        body = "".join(f"<text:p>{paragraph}</text:p>" for paragraph in paragraphs)
        pages.append(
            f'<draw:page draw:name="{name}" draw:style-name="{"dp2" if hidden else "dp1"}" '
            'draw:master-page-name="Default">'
            '<draw:frame presentation:class="outline" svg:width="20cm" svg:height="10cm">'
            f"<draw:text-box>{body}</draw:text-box></draw:frame>{extra}"
            "<presentation:notes><draw:page-thumbnail/><draw:frame><draw:text-box>"
            "<text:p>발표자 메모</text:p></draw:text-box></draw:frame></presentation:notes>"
            "</draw:page>")
    page_styles = (
        '<style:style style:name="dp1" style:family="drawing-page">'
        '<style:drawing-page-properties presentation:visibility="visible"/></style:style>'
        '<style:style style:name="dp2" style:family="drawing-page">'
        '<style:drawing-page-properties presentation:visibility="hidden"/></style:style>')
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NAMESPACES} office:version="1.3">'
               f'<office:automatic-styles>{"" if styles_hidden else page_styles}</office:automatic-styles>'
               f'<office:body><office:presentation>{"".join(pages)}</office:presentation></office:body>'
               "</office:document-content>")
    styles = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NAMESPACES} office:version="1.3">'
              f'<office:automatic-styles>{page_styles if styles_hidden else ""}</office:automatic-styles>'
              "</office:document-styles>")
    result = io.BytesIO()
    with ZipFile(result, "w") as package:
        package.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        package.writestr("content.xml", content, compress_type=ZIP_DEFLATED)
        package.writestr("styles.xml", styles, compress_type=ZIP_DEFLATED)
        package.writestr("META-INF/manifest.xml", (
            '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
            '<manifest:file-entry manifest:full-path="/" '
            'manifest:media-type="application/vnd.oasis.opendocument.presentation"/></manifest:manifest>'))
    return result.getvalue()


# Version 1 -> 2: slide 1 text edit, slides 2 and 3 swap, and both swap hidden state.
FIRST = odp([("page1", False, ["제목 하나", "<text:span>본문</text:span> 하나"]),
             ("page2", False, ["둘째 슬라이드"]),
             ("page3", True, ["셋째<text:s/>슬라이드"])])
SECOND = odp([("page1", False, ["제목 하나", "본문 하나 수정"]),
              ("page3", False, ["셋째 슬라이드"]),
              ("page2", True, ["둘째 슬라이드"])])
EXPECTED = [("page1", False, ["제목 하나", "본문 하나 수정"]),
            ("page3", False, ["셋째 슬라이드"]),
            ("page2", True, ["둘째 슬라이드"])]
OUT_OF_SCOPE = odp([("page1", False, ["표가 있는 슬라이드"])],
                   extra='<draw:frame><table:table><table:table-row><table:table-cell>'
                         '<text:p>셀</text:p></table:table-cell></table:table-row></table:table></draw:frame>')


def pptx(texts):
    """Synthetic converted copy with one text box paragraph list per slide."""
    deck = Presentation()
    for paragraphs in texts:
        frame = deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_textbox(
            Inches(1), Inches(1), Inches(6), Inches(2)).text_frame
        frame.text = paragraphs[0]
        for text in paragraphs[1:]:
            frame.add_paragraph().text = text
    output = io.BytesIO()
    deck.save(output)
    return output.getvalue()


class NoConverter:
    """Fails a test if converter discovery or any external process starts."""

    def __enter__(self):
        self.patches = [patch("preview.executable", side_effect=AssertionError("converter discovery")),
                        patch.object(subprocess, "Popen", side_effect=AssertionError("external process")),
                        patch("editing.convert_for_edit", side_effect=AssertionError("conversion")),
                        patch("desktop.bridge.inspect_preview", side_effect=AssertionError("page preview"))]
        self.mocks = [item.start() for item in self.patches]
        return self

    def __exit__(self, *error):
        for item in self.patches:
            item.stop()
        for mock in self.mocks:
            mock.assert_not_called()


class NativeOdpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        database = patch.object(store, "DATABASE", self.folder / "odp.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        # The optional Rust version reader is a separate process; keep the reference Python reader.
        reader = patch.dict(os.environ, {"GITDOC_VERSION_READER": "python"})
        reader.start()
        self.addCleanup(reader.stop)
        self.enterContext(document_repository())

    def write(self, name, data):
        path = self.folder / name
        path.write_bytes(data)
        return path

    def test_parser_reads_stored_order_hidden_state_and_slide_text_only(self):
        self.assertEqual([(slide["name"], slide["hidden"], slide["paragraphs"]) for slide in odp_slides(SECOND)],
                         EXPECTED)
        self.assertEqual([slide["hidden"] for slide in odp_slides(FIRST)], [False, False, True])
        # Page styles may live in styles.xml as well as content.xml.
        self.assertEqual([slide["hidden"] for slide in odp_slides(odp(
            [("a", True, ["가"]), ("b", False, ["나"])], styles_hidden=True))], [True, False])
        extracted, warning = extract_for_version("odp", SECOND)
        self.assertEqual(warning, "")
        self.assertEqual(extracted.splitlines(), [
            "[슬라이드 1]", "제목 하나", "본문 하나 수정", "[슬라이드 2]", "셋째 슬라이드",
            "[슬라이드 3]", f"{ODP_HIDDEN_MARKER} 둘째 슬라이드", "둘째 슬라이드"])
        self.assertNotIn("발표자 메모", extracted)

    def test_open_and_compare_two_versions_without_converter(self):
        first, second = self.write("deck.odp", FIRST), self.write("deck-v2.odp", SECOND)
        with NoConverter():
            doc = bridge.register(str(first), "합성 ODP")
            base = bridge.detail(doc)["branch"]["head_id"]
            after = bridge.submit(doc, "main", base, str(second), "순서·숨김·텍스트 변경")["id"]
            blocks = bridge.edit_contents(doc, after)
            result = bridge.view(doc, [base, after])
        self.assertEqual([(block["section"], block["text"]) for block in blocks], [
            ("슬라이드 1", "제목 하나"), ("슬라이드 1", "본문 하나 수정"),
            ("슬라이드 2", "셋째 슬라이드"), ("슬라이드 3 · 숨김", "둘째 슬라이드")])
        self.assertTrue(all(block["id"] > ODP_NATIVE_BLOCK for block in blocks))
        self.assertEqual(result["pages"], 0)
        self.assertEqual([[(slide["name"], slide["hidden"], slide["text"]) for slide in deck]
                          for deck in result["slides"]], [
            [("page1", False, "제목 하나\n본문 하나"), ("page2", False, "둘째 슬라이드"),
             ("page3", True, "셋째 슬라이드")],
            [(name, hidden, "\n".join(texts)) for name, hidden, texts in EXPECTED]])
        diff = result["diff"].splitlines()
        for line in ("-본문 하나", "+본문 하나 수정", f"-{ODP_HIDDEN_MARKER} 셋째 슬라이드",
                     f"+{ODP_HIDDEN_MARKER} 둘째 슬라이드"):
            self.assertIn(line, diff)
        self.assertEqual((first.read_bytes(), second.read_bytes()), (FIRST, SECOND))
        self.assertEqual((bridge.content(doc, base), bridge.content(doc, after)), (FIRST, SECOND))

    def test_text_and_slide_order_are_detected_independently(self):
        first = self.write("deck.odp", FIRST)
        text_only = self.write("text.odp", odp([
            ("page1", False, ["제목 하나", "본문 하나 수정"]),
            ("page2", False, ["둘째 슬라이드"]), ("page3", True, ["셋째 슬라이드"])]))
        order_only = self.write("order.odp", odp([
            ("page1", False, ["제목 하나", "본문 하나 수정"]),
            ("page3", True, ["셋째 슬라이드"]), ("page2", False, ["둘째 슬라이드"])]))
        with NoConverter():
            doc = bridge.register(str(first), "독립 변경 비교")
            base = bridge.detail(doc)["branch"]["head_id"]
            text = bridge.submit(doc, "main", base, str(text_only), "본문 변경")["id"]
            order = bridge.submit(doc, "main", text, str(order_only), "순서 변경")["id"]
            text_result = bridge.view(doc, [base, text])
            order_result = bridge.view(doc, [text, order])

        self.assertEqual([line for line in text_result["diff"].splitlines() if line.startswith(("+", "-"))],
                         ["-본문 하나", "+본문 하나 수정"])
        before, after = order_result["slides"]
        self.assertEqual([slide["name"] for slide in before], ["page1", "page2", "page3"])
        self.assertEqual([slide["name"] for slide in after], ["page1", "page3", "page2"])
        self.assertEqual({slide["name"]: (slide["text"], slide["hidden"]) for slide in before},
                         {slide["name"]: (slide["text"], slide["hidden"]) for slide in after})
        self.assertIn("-둘째 슬라이드", order_result["diff"].splitlines())
        self.assertIn("+둘째 슬라이드", order_result["diff"].splitlines())

    def test_save_as_odp_and_reopen_in_a_clean_database(self):
        source = self.write("source.odp", SECOND)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        target = self.folder / "saved.odp"
        with NoConverter(), patch("gitdoc.entrypoints.formats.convert_format", side_effect=AssertionError("export conversion")):
            doc = bridge.register(str(source), "저장할 합성 ODP")
            head = bridge.detail(doc)["branch"]["head_id"]
            self.assertEqual(bridge.save_file(doc, head, str(target), "odp"), "odp")

            with patch.object(store, "DATABASE", self.folder / "reopen.sqlite3"), document_repository():
                reopened = bridge.register(str(target), "다시 연 합성 ODP")
                head = bridge.detail(reopened)["branch"]["head_id"]
                result = bridge.view(reopened, [head])

        self.assertEqual(result["pages"], 0)
        self.assertEqual([(slide["name"], slide["hidden"], slide["text"].splitlines())
                          for slide in result["slides"][0]], EXPECTED)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.assertEqual(target.read_bytes(), SECOND)

    def test_out_of_scope_odp_keeps_existing_handling_and_original(self):
        self.assertRaises(UnsupportedOdp, odp_slides, OUT_OF_SCOPE)
        digest = hashlib.sha256(OUT_OF_SCOPE).hexdigest()
        source = self.write("table.odp", OUT_OF_SCOPE)
        doc = bridge.register(str(source), "범위 밖 ODP")
        base = bridge.detail(doc)["branch"]["head_id"]
        with patch("editing.convert_for_edit", side_effect=ValueError("LibreOffice 필요")) as convert, \
                patch("desktop.bridge.inspect_preview", return_value=(0, "미리보기 없음", None, [], None)) as preview:
            with self.assertRaisesRegex(ValueError, "LibreOffice"):
                bridge.edit_contents(doc, base)
            result = bridge.view(doc, [base])
        convert.assert_called_once()
        preview.assert_called_once()
        self.assertNotIn("slides", result)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.assertEqual(bridge.content(doc, base), OUT_OF_SCOPE)
        self.assertIn("셀", extract_for_version("odp", OUT_OF_SCOPE)[0])
        for broken in (b"not a zip", OUT_OF_SCOPE.replace(b"presentation", b"presentatiom", 1)):
            with self.subTest(broken=broken[:12]):
                self.assertRaises(UnsupportedOdp, odp_slides, broken)

    def test_native_block_ids_map_to_the_matching_converted_paragraph(self):
        native = editable_office_blocks("odp", SECOND)
        target = next(block for block in native if block["text"] == "셋째 슬라이드")
        converted = pptx([["제목 하나", "본문 하나 수정"], ["셋째 슬라이드"], ["둘째 슬라이드"]])
        saved = []

        def convert(extension, destination, data):
            if extension == "odp":
                return converted
            saved.append(data)
            return b"converted odp"

        fields = {"operation": "edit_blocks", "changes": [{"id": target["id"], "text": "셋째 수정"}]}
        with patch("editing.convert_for_edit", side_effect=convert):
            self.assertEqual(modify_document("odp", SECOND, fields, MAX_FILE), b"converted odp")
        with open_package(saved[0]) as archive:
            texts = ["".join(run.text or "" for run in runs)
                     for *_, runs in office_blocks(archive, "pptx", include_empty=True)]
        self.assertEqual(texts, ["제목 하나", "본문 하나 수정", "셋째 수정", "둘째 슬라이드"])
        saved.clear()
        mismatch = pptx([["다른 제목"], ["셋째 슬라이드"], ["둘째 슬라이드"]])
        with patch("editing.convert_for_edit", side_effect=lambda *args: mismatch if args[0] == "odp" else b"x"), \
                self.assertRaisesRegex(ValueError, "원본은 바뀌지 않았습니다"):
            modify_document("odp", SECOND, fields, MAX_FILE)


if __name__ == "__main__":
    unittest.main()
