"""Desktop ODT reader coverage using generated ODF and binary Word files."""

from io import BytesIO
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import store
from blank_documents import blank_bytes
from desktop import bridge
from extract import ODF_OFFICE, ODF_TEXT, extract_for_version, matches_format, odf_lines
from formats import ODF_MIMETYPES

BODY = "첫 문단\n둘째  문단\n\n마지막 문단"
FORMAT_ERROR = "파일 내용이 확장자와 일치하지 않거나 파일이 손상되었습니다."


def synthetic_doc(paragraphs):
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
    piece_table = pack("<BIIIHIH", 2, 16, 0, len(body) // 2, 0, 1024, 0)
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
        body = """<office:text><text:h>첫 문단</text:h>
        <text:p>둘째<text:s text:c="2"/>문단</text:p>
        <text:p/><text:p>마지막 문단</text:p></office:text>"""
    with ZipFile(BytesIO(blank_bytes("odt"))) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["content.xml"] = f"""<office:document-content xmlns:office="{ODF_OFFICE[1:-1]}"
        xmlns:text="{ODF_TEXT[1:-1]}" office:version="1.3">
        <office:body>{body}</office:body></office:document-content>"""
    return zip_bytes(entries)


class OdtBodyReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(store, "DATABASE", self.folder / "odt-reader.sqlite3"))
        self.converter = self.enterContext(patch("preview.run_office_converter",
                                                 side_effect=AssertionError("Unexpected Office conversion")))
        store.initialize()

    def register(self, filename, payload):
        path = self.folder / filename
        path.write_bytes(payload)
        doc = bridge.OPERATIONS["register"](str(path), filename)
        version = bridge.OPERATIONS["detail"](doc)["branch"]["head_id"]
        return path, doc, version

    def test_open_routes_doc_and_odt(self):
        samples = {"doc": synthetic_doc(["첫 문단", "둘째 문단", "마지막 문단"]),
                   "odt": synthetic_odt()}
        for extension, source in samples.items():
            with self.subTest(extension=extension):
                other = "odt" if extension == "doc" else "doc"
                self.assertTrue(matches_format(extension, source))
                self.assertFalse(matches_format(other, source))
                with patch("uploads.extract_for_version", wraps=extract_for_version) as extract, \
                        patch("preview.executable", side_effect=AssertionError("Unexpected converter lookup")):
                    _, doc, version = self.register(f"synthetic.{extension}", source)
                    extract.assert_called_once_with(extension, source)
                self.assertEqual(bridge.versions(doc, [version])[0]["extension"], extension)
                with patch.object(bridge, "inspect_preview", return_value=(0, "", None, [], None)), \
                        patch.object(bridge, "odf_lines", wraps=odf_lines) as odt_reader:
                    bridge.OPERATIONS["view"](doc, [version])
                    if extension == "odt":
                        odt_reader.assert_called_once_with(source, native_text=True)
                    else:
                        odt_reader.assert_not_called()

    def test_odt_reopens_ordered_body_and_preserves_original_without_conversion(self):
        source = synthetic_odt()
        with patch.object(bridge, "inspect_preview",
                          side_effect=AssertionError("Unexpected page preview")):
            path, doc, version = self.register("synthetic.odt", source)
            with patch.object(bridge, "odf_lines", wraps=odf_lines) as reader:
                for _ in range(2):
                    head = bridge.OPERATIONS["detail"](doc)["branch"]["head_id"]
                    self.assertEqual(head, version)
                    view = bridge.OPERATIONS["view"](doc, [head])
                    self.assertEqual((view["body_format"], view["doc_body"], view["pages"]),
                                     ("ODT", BODY, 0))
                    self.assertEqual(bridge.content(doc, head), source)
                    self.assertEqual(path.read_bytes(), source)
                self.assertEqual(reader.call_count, 2)
                reader.assert_called_with(source, native_text=True)
        self.converter.assert_not_called()

    def test_single_body_and_version_comparison_share_the_document_without_conversion(self):
        before = synthetic_odt()
        after = synthetic_odt("""<office:text><text:h>첫 문단</text:h>
            <text:p>바뀐 문단</text:p><text:p/><text:p>마지막 문단</text:p></office:text>""")
        _, doc, base = self.register("synthetic.odt", before)
        updated = self.folder / "updated.odt"
        updated.write_bytes(after)
        bridge.OPERATIONS["desktop_review"](enabled=False)
        target = bridge.OPERATIONS["submit"](doc, "main", base, str(updated), "Change a paragraph")["id"]
        view = bridge.OPERATIONS["view"]
        with patch.object(bridge, "inspect_preview", side_effect=AssertionError("Unexpected page preview")):
            for version, body in ((base, BODY), (target, "첫 문단\n바뀐 문단\n\n마지막 문단")):
                single = view(doc, [version])
                self.assertEqual(single["doc_body"], body)
                self.assertNotIn("odt_comparison", single)
            compared = view(doc, [base, target])
        self.assertNotIn("doc_body", compared)
        self.assertTrue(compared["text_only"])
        self.assertEqual(compared["diff_faults"], [])
        self.assertEqual(compared["diff"].splitlines(),
                         ["@@ -1,4 +1,4 @@", " 첫 문단", "-둘째  문단", "+바뀐 문단", " ", " 마지막 문단"])
        self.assertEqual([bridge.content(doc, version) for version in (base, target)], [before, after])
        self.converter.assert_not_called()

    def test_page_mode_still_uses_page_preview(self):
        _, doc, version = self.register("synthetic.odt", synthetic_odt())
        with patch.object(bridge, "inspect_preview", return_value=(0, "", None, [], None)) as preview:
            self.assertNotIn("doc_body", bridge.view(doc, [version], mode="pages"))
            compared = bridge.view(doc, [version, version], mode="pages")
            self.assertNotIn("doc_body", compared)
            self.assertNotIn("text_only", compared)
            self.assertTrue(compared["odt_comparison"])
            self.assertEqual(preview.call_count, 3)

    def test_unsupported_open(self):
        for filename, source in (
            ("invalid.odt", zip_bytes({"other.txt": "a generic ZIP"})),
            ("invalid.doc", b"arbitrary non-Word bytes"),
            ("renamed.doc", synthetic_odt()),
            ("renamed.odt", synthetic_doc(["Binary Word"])),
        ):
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, FORMAT_ERROR):
                self.register(filename, source)
        self.assertEqual(bridge.OPERATIONS["library"](), [])

        for name, source in (
            ("wrong-body.odt", synthetic_odt("<office:presentation/>")),
            ("broken-xml.odt", zip_bytes({"mimetype": ODF_MIMETYPES["odt"], "content.xml": "<broken"})),
            ("unknown-encoding.odt", zip_bytes({
                "mimetype": ODF_MIMETYPES["odt"],
                "content.xml": '<?xml version="1.0" encoding="unknown-odt-encoding"?><content/>',
            })),
        ):
            with self.subTest(filename=name):
                _, doc, version = self.register(name, source)
                result = bridge.OPERATIONS["view"](doc, [version])
                self.assertEqual(result["doc_body"], "")
                self.assertEqual(result["doc_body_note"], "이 ODT의 본문을 읽을 수 없습니다.")
        _, doc, version = self.register("valid.odt", synthetic_odt())
        self.assertEqual(bridge.OPERATIONS["view"](doc, [version])["doc_body"], BODY)
        self.converter.assert_not_called()
