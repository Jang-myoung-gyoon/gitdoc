import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree

import store
from qa.engine_contracts.document_repository import document_repository
from desktop import bridge
from editing import modify_document, open_package, parse_part
from formats import ODF_MIMETYPES
from odp_edit import NATIVE_ENV, page_signature
from odt_edit import q
from uploads import MAX_FILE

OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
PRESENTATION = "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"
CONTENT = f"""<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="{OFFICE}"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
 xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"
 xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
 xmlns:presentation="{PRESENTATION}" office:version="1.3">
<office:automatic-styles>
<style:style style:name="T1" style:family="text"><style:text-properties fo:font-weight="bold"/></style:style>
<style:style style:name="dp2" style:family="drawing-page"><style:drawing-page-properties presentation:visibility="hidden"/></style:style>
</office:automatic-styles>
<office:body><office:presentation>
<draw:page draw:name="Cover" draw:master-page-name="Default"><draw:frame svg:x="1cm" svg:y="1cm" svg:width="10cm" svg:height="2cm"><draw:text-box>
<text:p>Quarterly Alpha report</text:p>
<text:p>Keep <text:span text:style-name="T1">Al</text:span>pha split</text:p>
</draw:text-box></draw:frame>
<presentation:notes><draw:frame><draw:text-box><text:p>Notes untouched</text:p></draw:text-box></draw:frame></presentation:notes>
</draw:page>
<draw:page draw:name="Hidden" draw:style-name="dp2" presentation:visibility="hidden" draw:master-page-name="Default">
<draw:frame><draw:text-box><text:p>Hidden neighbor</text:p></draw:text-box></draw:frame></draw:page>
<draw:page draw:name="Closing" draw:master-page-name="Default">
<draw:frame><draw:text-box><text:p>Closing neighbor</text:p></draw:text-box></draw:frame></draw:page>
</office:presentation></office:body></office:document-content>"""
STYLES = f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles xmlns:office="{OFFICE}" office:version="1.3"/>'
MANIFEST = """<?xml version="1.0" encoding="UTF-8"?>
<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3">
<manifest:file-entry manifest:full-path="/" manifest:version="1.3"
 manifest:media-type="application/vnd.oasis.opendocument.presentation"/>
<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>
<manifest:file-entry manifest:full-path="styles.xml" manifest:media-type="text/xml"/>
<manifest:file-entry manifest:full-path="Thumbnails/thumbnail.png" manifest:media-type="image/png"/>
</manifest:manifest>"""


def synthetic_odp(extra=None):
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as package:
        package.writestr("mimetype", ODF_MIMETYPES["odp"], ZIP_STORED)
        package.writestr("content.xml", CONTENT)
        package.writestr("styles.xml", STYLES)
        package.writestr("Thumbnails/thumbnail.png", b"\x89PNG synthetic thumbnail")
        for name, payload in (extra or {}).items():
            package.writestr(name, payload)
        package.writestr("META-INF/manifest.xml", MANIFEST)
    return output.getvalue()


def presentation(data):
    with open_package(data) as package:
        return parse_part(package, "content.xml").find(f"{{{OFFICE}}}body/{{{OFFICE}}}presentation")


def refuse_converter(*args, **kwargs):
    raise AssertionError("external converter called")


class NativeODPReplaceTests(unittest.TestCase):
    def assert_preserved(self, source, updated):
        with ZipFile(io.BytesIO(source)) as old, ZipFile(io.BytesIO(updated)) as new:
            self.assertEqual(new.testzip(), None)
            self.assertEqual([e.filename for e in new.infolist()], [e.filename for e in old.infolist()])
            self.assertEqual(new.infolist()[0].compress_type, ZIP_STORED)
            self.assertEqual(new.read("mimetype"), ODF_MIMETYPES["odp"])
            for entry in old.infolist():
                if entry.filename != "content.xml":
                    self.assertEqual(new.read(entry.filename), old.read(entry.filename), entry.filename)
        self.assertEqual(page_signature(presentation(updated)), page_signature(presentation(source)))

    def test_single_node_replace_runs_without_converter(self):
        source = synthetic_odp()
        checksum = hashlib.sha256(source).hexdigest()
        metrics = {}
        with patch("editing.convert_for_edit", side_effect=refuse_converter), \
                patch("desktop.exporting.convert_format", side_effect=refuse_converter):
            updated = modify_document("odp", source, {"find": "Quarterly", "replacement": "Annual 연간"},
                                      MAX_FILE, metrics=metrics)
        self.assertEqual(metrics, {"odp_backend": "native", "converter_called": False, "replacements": 1})
        self.assertEqual(hashlib.sha256(source).hexdigest(), checksum)
        self.assert_preserved(source, updated)
        texts = ["".join(node.itertext()) for node in presentation(updated).iter(q("text:p"))]
        self.assertEqual(texts, ["Annual 연간 Alpha report", "Keep Alpha split", "Notes untouched",
                                 "Hidden neighbor", "Closing neighbor"])
        pages = presentation(updated).findall(q("draw:page"))
        self.assertEqual([p.get(q("draw:name")) for p in pages], ["Cover", "Hidden", "Closing"])
        self.assertEqual(pages[1].get(f"{{{PRESENTATION}}}visibility"), "hidden")

    def test_unsupported_edits_use_existing_path(self):
        source = synthetic_odp()
        cases = {
            "crosses formatting": ({"find": "Alpha", "replacement": "Beta"}, {}),
            "collapsed spaces": ({"find": "Quarterly", "replacement": "A  B"}, {}),
            "block edit": ({"operation": "edit_blocks", "changes": [{"id": 1, "text": "x"}]}, {}),
            "disabled": ({"find": "Quarterly", "replacement": "Annual"}, {NATIVE_ENV: "0"}),
            "notes only": ({"find": "Notes", "replacement": "Memo"}, {}),
        }
        for name, (fields, environment) in cases.items():
            with self.subTest(name), patch.dict(os.environ, environment), \
                    patch("editing.convert_for_edit", side_effect=ValueError("existing path")) as fallback:
                metrics = {}
                with self.assertRaisesRegex(ValueError, "existing path"):
                    modify_document("odp", source, fields, MAX_FILE, metrics=metrics)
                fallback.assert_called_once()
                self.assertNotEqual(metrics.get("odp_backend"), "native")

    def test_macro_package_keeps_existing_refusal_without_converter(self):
        source = synthetic_odp({"Basic/Standard/Module1.xml": "<module/>"})
        with patch("desktop.exporting.convert_format", side_effect=refuse_converter):
            with self.assertRaisesRegex(ValueError, "매크로 또는 서명"):
                modify_document("odp", source, {"find": "Quarterly", "replacement": "Annual"}, MAX_FILE)

    def test_app_new_version_save_and_clean_reopen(self):
        source = synthetic_odp()
        checksum = hashlib.sha256(source).hexdigest()
        with tempfile.TemporaryDirectory() as tmp, \
                patch("editing.convert_for_edit", side_effect=refuse_converter), \
                patch("desktop.exporting.convert_format", side_effect=refuse_converter), \
                patch("gitdoc.entrypoints.formats.convert_format", side_effect=refuse_converter):
            folder = Path(tmp)
            original = folder / "synthetic.odp"
            original.write_bytes(source)
            with patch.object(store, "DATABASE", folder / "first.sqlite3"), document_repository():
                doc = bridge.register(str(original), "Synthetic Impress")
                head = bridge.detail(doc)["branch"]["head_id"]
                saved = bridge.edit(doc, "main", head, {"find": "Quarterly", "replacement": "Annual"}, "ODP edit")
                self.assertEqual(saved["status"], "approved")
                versions = {v["id"]: v for v in bridge.detail(doc)["versions"]}
                self.assertEqual(versions[head]["sha256"], checksum)
                self.assertEqual(versions[saved["id"]]["extension"], "odp")
                target = folder / "revision.odp"
                self.assertEqual(bridge.save_file(doc, saved["id"], str(target), "odp"), "odp")
            self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), checksum)
            payload = target.read_bytes()
            self.assert_preserved(source, payload)
            with patch.object(store, "DATABASE", folder / "reopen.sqlite3"), document_repository():
                reopened = bridge.register(str(target), "Reopened Impress")
                reopened_head = bridge.detail(reopened)["branch"]["head_id"]
                with store.database(readonly=True) as db:
                    content = bridge.item(db, reopened, reopened_head, "content")["content"]
            self.assertEqual(bytes(content), payload)
            first = next(presentation(payload).iter(q("text:p")))
            self.assertEqual(etree.tostring(first, method="text", encoding="unicode", with_tail=False), "Annual Alpha report")


if __name__ == "__main__":
    unittest.main()
