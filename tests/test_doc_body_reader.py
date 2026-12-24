"""Desktop body reader coverage for generated binary Word and ODT files.

Binary DOC is the newly connected read-only body. ODT keeps its existing single-version
reader (``odt_body_paragraphs``); these checks only confirm that each format reaches its own reader.
"""

from io import BytesIO
import os
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import store
from blank_documents import blank_bytes
from desktop import bridge
from extract import ODF_OFFICE, ODF_TEXT, extract_for_version, matches_format, odf_lines, odt_body_paragraphs
from formats import ODF_MIMETYPES
from gitdoc.adapters.documents import native_doc_body
from gitdoc.adapters.documents.oxide import doc_body_lines
from qa.engine_contracts.document_repository import document_repository

DOC_BODY = "첫 문단\n둘째 문단\n마지막 문단"
ODT_PARAGRAPHS = ["첫 문단", "둘째  문단", "", "마지막 문단"]
FORMAT_ERROR = "파일 내용이 확장자와 일치하지 않거나 파일이 손상되었습니다."
DOC_READ_ERROR = "이 바이너리 DOC의 본문을 읽을 수 없습니다."
QA_GATE = "DOCVERS_NATIVE_DOC_SAVE_QA"


def synthetic_doc(paragraphs, *, damaged=False):
    """A Word 97 FIB and a single UTF-16 piece in an OLE v3 container."""
    body = ("\r".join(paragraphs) + "\r").encode("utf-16le")
    word = bytearray(4096)
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    pack_into("<H", word, 12, 0x00BF)
    pack_into("<II", word, 24, 1024, 1024 + len(body))
    pack_into("<H", word, 32, 14)   # FibRgW length
    pack_into("<H", word, 62, 22)   # FibRgLw length
    pack_into("<I", word, 64, len(word))
    pack_into("<I", word, 76, len(body) // 2)  # ccpText
    pack_into("<H", word, 152, 93)  # FibRgFcLcb length
    piece_table = pack("<BIIIHIH", 0xFF if damaged else 2, 16, 0, len(body) // 2, 0, 1024, 0)
    pack_into("<II", word, 154 + 33 * 8, 0, len(piece_table))  # fcClx/lcbClx
    word[1024:1024 + len(body)] = body

    free, end, fat_sector = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    pack_into("<5H", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, end, 0, end, 0)
    pack_into("<109I", header, 76, 0, *([free] * 108))
    entries = bytearray(512)
    for index, (name, kind, left, child, start, size) in enumerate((
        ("Root Entry", 5, free, 1, end, 0),
        ("WordDocument", 2, 2, free, 2, 4096),
        ("0Table", 2, free, free, 10, 4096),
    )):
        offset = index * 128
        name = (name + "\0").encode("utf-16le")
        entries[offset:offset + len(name)] = name
        pack_into("<HBB3I", entries, offset + 64, len(name), kind, 1, left, free, child)
        pack_into("<IQ", entries, offset + 116, start, size)
    allocation = [fat_sector, end, *range(3, 10), end, *range(11, 18), end]
    fat = pack("<128I", *allocation, *([free] * (128 - len(allocation))))
    return bytes(header) + fat + entries + word + piece_table.ljust(4096, b"\0")


def zip_bytes(entries):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return output.getvalue()


def synthetic_odt(body=None):
    if body is None:
        body = """<office:text><text:p>첫 문단</text:p>
        <text:p>둘째<text:s text:c="2"/>문단</text:p>
        <text:p/><text:p>마지막 문단</text:p></office:text>"""
    with ZipFile(BytesIO(blank_bytes("odt"))) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["content.xml"] = f"""<office:document-content xmlns:office="{ODF_OFFICE[1:-1]}"
        xmlns:text="{ODF_TEXT[1:-1]}" office:version="1.3">
        <office:body>{body}</office:body></office:document-content>"""
    return zip_bytes(entries)


class BodyReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(store, "DATABASE", self.folder / "body-reader.sqlite3"))
        # Physical persistence is checked by the isolated SQLite contract.
        self.enterContext(document_repository())
        self.enterContext(patch.dict("os.environ"))
        os.environ.pop(QA_GATE, None)
        self.converters = [
            self.enterContext(patch(f"{module}.run_office_converter",
                                    side_effect=AssertionError("Unexpected Office conversion")))
            for module in ("preview", "gitdoc.adapters.documents.conversion")
        ]
        self.process = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected process")))

    def tearDown(self):
        for converter in self.converters:
            converter.assert_not_called()
        self.process.assert_not_called()

    def register(self, filename, payload):
        path = self.folder / filename
        path.write_bytes(payload)
        doc = bridge.OPERATIONS["register"](str(path), filename)
        version = bridge.OPERATIONS["detail"](doc)["branch"]["head_id"]
        return path, doc, version

    def readers(self):
        return (patch.object(native_doc_body, "read_body", wraps=native_doc_body.read_body),
                patch.object(bridge, "odt_body_paragraphs", wraps=odt_body_paragraphs))

    def test_open_routes_doc_and_odt(self):
        samples = {"doc": synthetic_doc(DOC_BODY.splitlines()), "odt": synthetic_odt()}
        for extension, source in samples.items():
            with self.subTest(extension=extension):
                other = "odt" if extension == "doc" else "doc"
                self.assertTrue(matches_format(extension, source))
                self.assertFalse(matches_format(other, source))
                with (
                    patch("uploads.extract_for_version", wraps=extract_for_version) as extract,
                    patch("extract.doc_body_lines", wraps=doc_body_lines) as doc_lines,
                    patch("extract.odf_lines", wraps=odf_lines) as odt_lines,
                    patch("preview.executable", side_effect=AssertionError("Unexpected converter lookup")) as lookup,
                ):
                    _, doc, version = self.register(f"synthetic.{extension}", source)
                    extract.assert_called_once_with(extension, source)
                    lookup.assert_not_called()
                    if extension == "doc":
                        doc_lines.assert_called_once_with(source)
                        odt_lines.assert_not_called()
                    else:
                        doc_lines.assert_not_called()
                        odt_lines.assert_called_once_with(source, native_text=True)
                self.assertEqual(bridge.versions(doc, [version])[0]["extension"], extension)
                doc_reader, odt_reader = self.readers()
                with (
                    patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")),
                    doc_reader as doc_reader, odt_reader as odt_reader,
                ):
                    response = bridge.OPERATIONS["view"](doc, [version])
                self.assertEqual(response["pages"], 0)
                if extension == "doc":
                    self.assertEqual((response["body_format"], response["doc_body"]), ("DOC", DOC_BODY))
                    self.assertNotIn("odt_body", response)
                    doc_reader.assert_called_once_with(source)
                    odt_reader.assert_not_called()
                else:
                    self.assertEqual(response["odt_body"], ODT_PARAGRAPHS)
                    self.assertNotIn("doc_body", response)
                    doc_reader.assert_not_called()
                    odt_reader.assert_called_once_with(source)

    def test_readonly_view_preserves_paragraph_order(self):
        _, doc, version = self.register("synthetic.doc", synthetic_doc(DOC_BODY.splitlines()))
        with patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")):
            response = bridge.OPERATIONS["view"](doc, [version])
        self.assertEqual(response["doc_body"].split("\n"), ["첫 문단", "둘째 문단", "마지막 문단"])
        # Outside the installed-app QA gate the bridge never offers the native DOC editor.
        self.assertNotIn("doc_body_editable", response)
        self.assertNotIn("doc_body_note", response)

    def test_reopen_preserves_source_without_conversion(self):
        source = synthetic_doc(DOC_BODY.splitlines())
        with (
            patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")),
            patch("preview.executable", side_effect=AssertionError("Unexpected converter lookup")),
        ):
            path, doc, version = self.register("synthetic.doc", source)
            shown = []
            for _ in range(2):
                head = bridge.OPERATIONS["detail"](doc)["branch"]["head_id"]
                self.assertEqual(head, version)
                response = bridge.OPERATIONS["view"](doc, [head])
                shown.append((response["body_format"], response["doc_body"], response["pages"]))
                self.assertEqual(bridge.content(doc, head), source)
                self.assertEqual(path.read_bytes(), source)
        self.assertEqual(shown, [("DOC", DOC_BODY, 0)] * 2)
        self.assertEqual([row["id"] for row in bridge.detail(doc)["versions"]], [version])

    def test_qa_gate_keeps_native_editability_on_the_same_body(self):
        source = synthetic_doc(["First ALPHA paragraph", "둘째 문단"])
        _, doc, version = self.register("synthetic.doc", source)
        with patch.dict("os.environ", {QA_GATE: "1"}):
            gated = bridge.OPERATIONS["view"](doc, [version])
        plain = bridge.OPERATIONS["view"](doc, [version])
        self.assertEqual(gated["doc_body"], plain["doc_body"])
        self.assertTrue(gated["doc_body_editable"])
        self.assertNotIn("doc_body_editable", plain)
        _, damaged, damaged_version = self.register("damaged.doc", synthetic_doc(["ALPHA"], damaged=True))
        with patch.dict("os.environ", {QA_GATE: "1"}):
            failed = bridge.OPERATIONS["view"](damaged, [damaged_version])
        self.assertEqual((failed["doc_body"], failed["doc_body_note"], failed["doc_body_editable"]),
                         ("", DOC_READ_ERROR, False))

    def test_page_mode_still_uses_page_preview(self):
        _, doc, version = self.register("synthetic.doc", synthetic_doc(DOC_BODY.splitlines()))
        doc_reader, _ = self.readers()
        with (
            patch.object(bridge, "inspect_preview", return_value=(0, "", None, [], None)) as preview,
            doc_reader as doc_reader,
        ):
            paged = bridge.view(doc, [version], mode="pages")
        self.assertNotIn("doc_body", paged)
        self.assertNotIn("doc_body_note", paged)
        doc_reader.assert_not_called()
        self.assertEqual(preview.call_count, 1)

    def test_unsupported_open(self):
        observed = {}
        for filename, source in (
            ("invalid.odt", zip_bytes({"other.txt": "a generic ZIP"})),
            ("invalid.doc", b"arbitrary non-Word bytes"),
            ("renamed.doc", synthetic_odt()),
            ("renamed.odt", synthetic_doc(["Binary Word"])),
        ):
            extension = filename.rsplit(".", 1)[1]
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, FORMAT_ERROR):
                self.assertFalse(matches_format(extension, source))
                self.register(filename, source)
            observed[filename] = "registration rejected"
        self.assertEqual(bridge.OPERATIONS["library"](), [])

        _, doc, version = self.register("damaged.doc", synthetic_doc(DOC_BODY.splitlines(), damaged=True))
        with patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")):
            result = bridge.OPERATIONS["view"](doc, [version])
        self.assertEqual((result["body_format"], result["doc_body"], result["doc_body_note"], result["pages"]),
                         ("DOC", "", DOC_READ_ERROR, 0))
        observed["damaged.doc"] = result["doc_body_note"]

        # ODT bodies that the existing ODT reader cannot show leave the single view to page preview.
        for name, source in (
            ("wrong-body.odt", synthetic_odt("<office:presentation/>")),
            ("broken-xml.odt", zip_bytes({"mimetype": ODF_MIMETYPES["odt"], "content.xml": "<broken"})),
        ):
            with self.subTest(filename=name):
                _, odt_doc, odt_version = self.register(name, source)
                self.assertIsNone(odt_body_paragraphs(source))
                with patch.object(bridge, "inspect_preview", return_value=(0, "", None, [], None)) as preview:
                    result = bridge.OPERATIONS["view"](odt_doc, [odt_version])
                self.assertNotIn("odt_body", result)
                self.assertNotIn("doc_body", result)
                self.assertTrue(preview.called)
                observed[name] = "page preview"

        # The same entry point opens the next valid fixtures normally.
        _, doc, version = self.register("valid.doc", synthetic_doc(DOC_BODY.splitlines()))
        self.assertEqual(bridge.OPERATIONS["view"](doc, [version])["doc_body"], DOC_BODY)
        _, doc, version = self.register("valid.odt", synthetic_odt())
        self.assertEqual(bridge.OPERATIONS["view"](doc, [version])["odt_body"], ODT_PARAGRAPHS)
        self.assertEqual(observed, {
            "invalid.odt": "registration rejected", "invalid.doc": "registration rejected",
            "renamed.doc": "registration rejected", "renamed.odt": "registration rejected",
            "damaged.doc": DOC_READ_ERROR, "wrong-body.odt": "page preview", "broken-xml.odt": "page preview",
        })


if __name__ == "__main__":
    unittest.main()
