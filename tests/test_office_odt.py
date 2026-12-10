import base64
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from lxml import etree
from PIL import Image

import store
from qa.engine_contracts.document_repository import desktop_bridge_command, document_repository
from blank_documents import blank_bytes, create_blank
from desktop.bridge import edit
from editing import modify_document, odt_edit_targets, open_package, parse_part, rewrite_package
from extract import extract_for_version
from odt_edit import CONTENT, MANIFEST, NS, STYLES, element, q
from uploads import MAX_FILE


def odt(data, *, changes=None, commands=None):
    fields = {"operation": "edit_odt"}
    if changes:
        fields["changes"] = changes
    if commands:
        fields["commands"] = commands
    return modify_document("odt", data, fields, MAX_FILE)


def command(operation, **arguments):
    return dict(operation=operation, **arguments)


def png():
    output = io.BytesIO()
    Image.new("RGB", (12, 10), "green").save(output, "PNG")
    return base64.b64encode(output.getvalue()).decode()


class NativeODTTests(unittest.TestCase):
    def test_native_desktop_revision_preserves_original_and_neighbors(self):
        source = odt(blank_bytes("odt"), changes=[{"id": 1, "text": "Before Alpha After"}], commands=[
            command("insert_paragraph", block=1, text="Neighbor below"),
            command("header_footer", kind="header", text="Synthetic heading", page_number=True),
        ])
        checksum = hashlib.sha256(source).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = folder / "synthetic.odt"
            original.write_bytes(source)
            database = folder / "odt.sqlite3"
            with subprocess.Popen(desktop_bridge_command(),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env={**os.environ, "DOCVERS_DB": str(database)}) as bridge:
                self.check_desktop_round_trip(bridge, original, checksum)
                bridge.stdin.close()
                self.assertEqual(bridge.wait(timeout=10), 0)

    def check_desktop_round_trip(self, bridge, original, checksum):
        def request(op, **params):
            bridge.stdin.write(json.dumps({"op": op, "params": params}) + "\n")
            bridge.stdin.flush()
            return json.loads(bridge.stdout.readline())

        def call(op, **params):
            reply = request(op, **params)
            self.assertIn("result", reply)
            return reply["result"]

        doc = call("register", file=str(original), title="Synthetic Writer")
        head = call("detail", doc=doc)["branch"]["head_id"]
        self.assertEqual([b["text"] for b in call("edit_contents", doc=doc, version=head)], [
            "Before Alpha After", "Neighbor below", "Synthetic heading"])
        fields = {"operation": "edit_odt", "changes": [
            {"id": 1, "text": "Before 한글 Alpha After", "selection": [7, 9],
             "style": {"bold": True, "font": "Liberation Sans", "size": 16, "highlight": "#fff0aa"},
             "paragraph": {"heading": 1, "align": "center", "margin_left": "3mm", "keep_with_next": True}},
        ], "commands": [
            command("insert_table", block=1, rows=2, columns=2, header=True, values=[
                ["Head A", "Head B"], ["Value A", "Value B"]]),
            command("insert_shape", block=1, kind="rectangle", width="20mm", height="10mm",
                    text="Shape label", fill="993333", stroke="000000"),
            command("insert_image", block=1, width="12mm", height="10mm", data=png(), alt="Synthetic raster"),
            command("insert_reference", block=1, kind="bookmark", name="heading"),
            command("insert_reference", block=1, kind="footnote", text="Synthetic footnote"),
            command("insert_reference", block=1, kind="comment", text="Synthetic comment", author="QA"),
        ]}
        current = call("edit", doc=doc, branch="main", base=head, fields=fields, reason="ODT edits")
        self.assertEqual(current["status"], "approved")
        self.assertIn("error", request("edit", doc=doc, branch="main", base=head,
                                       fields=fields, reason="Stale edit"))
        versions = {v["id"]: v for v in call("detail", doc=doc)["versions"]}
        revision = versions[current["id"]]
        self.assertEqual((revision["filename"], revision["extension"], revision["base_id"]),
                         ("synthetic.odt", "odt", head))
        self.assertEqual(versions[head]["sha256"], checksum)
        original_export = original.with_name("original-export.odt")
        self.assertEqual(call("save", doc=doc, version=head, path=str(original_export), format="odt"), "odt")
        source = original.read_bytes()
        self.assertEqual(original_export.read_bytes(), source)
        self.assertEqual(hashlib.sha256(source).hexdigest(), checksum)
        target = original.with_name("revision.odt")
        self.assertEqual(call("save", doc=doc, version=current["id"], path=str(target), format="odt"), "odt")
        payload = target.read_bytes()
        extracted, warning = extract_for_version("odt", payload)
        self.assertEqual(warning, "")
        self.assertIn("Before 한글 Alpha After", extracted)
        self.assertIn("Synthetic footnote", extracted)
        with open_package(source) as old, open_package(payload) as new:
            self.assertEqual(new.infolist()[0].filename, "mimetype")
            self.assertEqual(new.getinfo("mimetype").compress_type, ZIP_STORED)
            self.assertEqual(new.read(STYLES), old.read(STYLES))
            before, after = parse_part(old, CONTENT), parse_part(new, CONTENT)
            def body(root):
                return root.find("./office:body/office:text", NS)
            self.assertEqual(etree.tostring(body(before)[-1]), etree.tostring(body(after)[-1]))
            heading = body(after)[0]
            self.assertEqual(heading.tag, q("text:h"))
            span, = heading.findall(q("text:span"))
            self.assertEqual(span.text, "한글")
            style = next(node for node in after.iter(q("style:style"))
                         if node.get(q("style:name")) == span.get(q("text:style-name")))
            self.assertEqual(style.find(q("style:text-properties")).get(q("fo:font-weight")), "bold")
            self.assertIsNotNone(heading.find("./draw:rect/text:p", NS))
            self.assertIsNotNone(heading.find("./text:note/text:note-body/text:p", NS))
            image = heading.find("./draw:frame/draw:image", NS).get(q("xlink:href"))
            self.assertEqual(new.read(image), base64.b64decode(png()))
            self.assertIn(image, [entry.get(q("manifest:full-path")) for entry in parse_part(new, MANIFEST)])
            self.assertEqual(len(body(after)[1].findall(".//table:table-cell", NS)), 4)
        imported = call("register", file=str(target), title="Reopened Writer")
        imported_head = call("detail", doc=imported)["branch"]["head_id"]
        reopened = call("odt_targets", doc=imported, version=imported_head)
        self.assertEqual(reopened, call("odt_targets", doc=doc, version=current["id"]))
        self.assertEqual(reopened["blocks"][:2], call("edit_contents", doc=imported, version=imported_head)[:2])
        self.assertEqual([o["kind"] for o in reopened["objects"]], ["rect", "frame", "annotation", "table"])
        self.assertIn("Neighbor below", [block["text"] for block in reopened["blocks"]])

    def test_structural_edits_and_range_replace_preserve_styles_and_other_objects(self):
        first = odt(blank_bytes("odt"), changes=[{"id": 1, "text": "AA Alpha AA Alpha AA", "selection": [3, 8],
                                                 "style": {"italic": True}}], commands=[
            command("insert_shape", block=1, kind="ellipse", width="2cm", height="1cm", fill="335577"),
            command("insert_shape", block=1, kind="ellipse", width="2cm", height="1cm", fill="335577"),
            command("insert_table", block=1, rows=2, columns=2, values=[["x", "y"], ["z", "w"]]),
        ])
        second = modify_document("odt", first, {"find": " Alpha ", "replacement": "\t변경  \n", "occurrence": 2}, MAX_FILE)
        self.assertEqual(odt_edit_targets(second)["blocks"][0]["text"], "AA Alpha AA\t변경  \nAA")
        third = odt(second, commands=[
            command("edit_drawing", object=2, action="format", width="3cm", height="2cm", stroke="113388"),
            command("edit_table", object=3, action="insert_row", index=2),
            command("edit_table", object=3, action="insert_column", index=2),
            command("edit_table", object=3, action="format_cell", index=1, column=3, background="aabbcc"),
            command("edit_table", object=3, action="repeat_header"),
            command("edit_table", object=3, action="keep_row", index=2, keep=True),
            command("edit_table", object=3, action="paste_cells", index=2, column=1, values=[["new", ""]]),
        ])
        with open_package(second) as old, open_package(third) as new:
            before = list(parse_part(old, CONTENT).iter(q("draw:ellipse")))
            doc = parse_part(new, CONTENT)
            left, right = doc.iter(q("draw:ellipse"))
            self.assertEqual(etree.tostring(left), etree.tostring(before[0]))
            self.assertEqual(right.get(q("svg:width")), "3cm")
            self.assertEqual([len(row) for row in doc.iter(q("table:table-row"))], [3, 3, 3])
            self.assertEqual(["".join(cell.itertext()) for cell in doc.iter(q("table:table-cell"))],
                             ["x", "", "y", "new", "", "", "z", "", "w"])
        fourth = odt(third, commands=[
            command("edit_drawing", object=1, action="delete"), command("edit_table", object=3, action="delete"),
        ])
        self.assertEqual(odt_edit_targets(fourth)["objects"][0]["name"], odt_edit_targets(third)["objects"][1]["name"])

    def test_multilevel_list_and_plain_text_table_round_trip(self):
        data = odt(blank_bytes("odt"), changes=[{"id": 1, "text": "List parent"}], commands=[
            command("insert_paragraph", block=1, text="Nested item"),
            command("insert_paragraph", block=1, text="Same level"),
            command("insert_paragraph", block=1, text="Column A\tColumn B\nB\t2\nA\t1"),
            command("insert_paragraph", block=1, text="Neighbor"),
        ])
        data = odt(data, commands=[
            command("make_list", blocks=[1, 2, 3], levels=[1, 2, 1], kind="number", start=4),
            command("text_to_table", block=4, header=True),
        ])
        with open_package(data) as package:
            root = parse_part(package, CONTENT)
            numbered = root.find("./office:body/office:text/text:list", NS)
            self.assertEqual(numbered[0].get(q("text:start-value")), "4")
            self.assertIsNotNone(numbered[0].find("./text:list/text:list-item/text:p/text:s", NS))
        data = odt(data, commands=[
            command("edit_table", object=1, action="sort_rows", column=1),
            command("table_to_text", object=1),
        ])
        self.assertEqual([item["text"] for item in odt_edit_targets(data)["blocks"]], [
            "List parent", "Nested item", "Same level", "Column A\tColumn B", "A\t1", "B\t2", "Neighbor",
        ])

    def test_permissions_and_bad_targets_do_not_create_revisions(self):
        original = blank_bytes("odt")
        with open_package(original) as package:
            root = parse_part(package, CONTENT)
            body = root.find("./office:body/office:text", NS)
            protected = element("text:section", body, text_name="protected", text_protected="1")
            element("text:p", protected).text = "protected block"
            protected_file = rewrite_package(package, {CONTENT: root})
            element("text:tracked-changes", body, text_track_changes="true")
            tracked_file = rewrite_package(package, {CONTENT: root})
            signed_file = rewrite_package(package, {}, additions={"META-INF/documentsignatures.xml": b"fixture"})
        self.assertEqual(len(odt_edit_targets(protected_file)["blocks"]), 1)
        for data in (tracked_file, signed_file):
            with self.assertRaises(ValueError):
                odt(data, changes=[{"id": 1, "text": "Refused"}])
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATABASE", Path(tmp) / "odt.sqlite3"), document_repository():
            fresh = create_blank("Atomic", "odt")
            doc, head = fresh["document_id"], fresh["version_id"]
            with self.assertRaises(ValueError):
                edit(doc, "main", head, {"operation": "edit_odt", "changes": [{"id": 1, "text": "No save"}],
                     "commands": [command("edit_drawing", object=42, action="delete")]}, "Invalid target")
            with store.database(readonly=True) as db:
                self.assertEqual(len(db.versions), 1)
