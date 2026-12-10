import hashlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree

import store
from qa.engine_contracts.document_repository import document_repository
from blank_documents import blank_bytes
from desktop import bridge
from desktop.document_objects import word_tables
from desktop.paged_editor import PagedEditor
from desktop.shape_editor import shape_catalog
from editing import OPC_REL, OPC_TYPE, WORD, WORD_PART, WORD_REL, editable_office_blocks, open_package, parse_part
from uploads import prepare_upload

W = f"{{{WORD}}}"
MAIN_RELS = "word/_rels/document.xml.rels"
VBA_RELS = "word/_rels/vbaProject.bin.rels"
SETTINGS = "word/config/editing.xml"


def xml(tag, children=""):
    return f'<w:{tag} xmlns:w="{WORD}">{children}</w:{tag}>'.encode()


def fixture(*, extra_paragraphs="", settings=None, package_signature=False):
    """Build a macro-enabled OPC package with inert VBA and VBA signature placeholders."""
    with open_package(blank_bytes("docm")) as source:
        parts = {entry: source.read(entry) for entry in source.namelist()}
        types = parse_part(source, "[Content_Types].xml")
        relations = parse_part(source, MAIN_RELS)
        root_rels = parse_part(source, "_rels/.rels")
    parts[WORD_PART] = xml("document", f"""
        <w:body>
          <w:p><w:r><w:rPr><w:i/></w:rPr><w:t>Before target after</w:t></w:r></w:p>
          {extra_paragraphs}
          <w:p><w:r><w:t>Neighbor intact</w:t></w:r></w:p>
          <w:sectPr>
            <w:headerReference xmlns:r="{WORD_REL[:-1]}" w:type="default" r:id="rIdHeader"/>
          </w:sectPr>
        </w:body>
    """)
    parts["word/header1.xml"] = xml("hdr", "<w:p><w:r><w:t>Header intact</w:t></w:r></w:p>")

    def override(name, content_type):
        etree.SubElement(types, OPC_TYPE + "Override", PartName="/" + name, ContentType=content_type)

    def relate(root, identifier, kind, target):
        etree.SubElement(root, OPC_REL + "Relationship", Id=identifier, Type=kind, Target=target)

    microsoft = "http://schemas.microsoft.com/office/2006/relationships/"
    parts["word/vbaProject.bin"] = b"synthetic opaque VBA project\x00"
    parts["word/vbaProjectSignature.bin"] = b"synthetic opaque VBA project signature\x00"
    override("word/vbaProject.bin", "application/vnd.ms-office.vbaProject")
    override("word/vbaProjectSignature.bin", "application/vnd.ms-office.vbaProjectSignature")
    override("word/header1.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml")
    relate(relations, "rIdVba", microsoft + "vbaProject", "vbaProject.bin")
    relate(relations, "rIdHeader", WORD_REL + "header", "header1.xml")
    vba_rels = etree.Element(OPC_REL + "Relationships")
    relate(vba_rels, "rIdSignature", microsoft + "vbaProjectSignature", "vbaProjectSignature.bin")
    parts[VBA_RELS] = etree.tostring(vba_rels)
    if settings is not None:
        parts[SETTINGS] = xml("settings", settings)
        override(SETTINGS, "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml")
        relate(relations, "rIdSettings", WORD_REL + "settings", "config/editing.xml")
    if package_signature:
        relate(root_rels, "rIdDigitalSignature",
               "http://schemas.openxmlformats.org/package/2006/relationships/digital-signature/origin",
               "signature/origin.sigs")
        parts["signature/origin.sigs"] = b""
    parts.update({
        "[Content_Types].xml": etree.tostring(types),
        MAIN_RELS: etree.tostring(relations),
        "_rels/.rels": etree.tostring(root_rels),
    })
    return pack(parts)


def pack(parts):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return output.getvalue()


def members(data):
    with ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


class DocmEditingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        database = patch.object(store, "DATABASE", self.folder / "docm.sqlite3")
        database.start()
        self.addCleanup(database.stop)
        self.enterContext(document_repository())
        store.set_desktop_review(True)

    def register(self, data):
        with store.database(write=True) as db:
            doc = store.create_document(db, "Synthetic DOCM", prepare_upload("sample.docm", data))
            return doc, store.find_document(db, doc)["current_id"]

    def assert_only_body_changed(self, before, after):
        original = members(before)
        updated = members(after)
        self.assertEqual(original.keys(), updated.keys())
        self.assertEqual([name for name in original if original[name] != updated[name]], [WORD_PART])

    def test_canvas_commands_save_and_reopen_an_export_with_untouched_vba_and_neighbors(self):
        original = fixture()
        expected_original_hash = hashlib.sha256(original).hexdigest()
        document, base = self.register(original)
        session = bridge.CanvasSession()
        self.addCleanup(session.close)

        def synthetic_render(editor, data, number, **_):
            # A deterministic stand-in for the external renderer. The canvas command and
            # save paths and OOXML catalogs below still use the production implementation.
            self.assertEqual(editor.source_extension, "docm")
            editor.current_key = hashlib.sha256(data).hexdigest()
            editor.page_count = 1
            editor.tables = word_tables(data)
            editor.page_shapes = shape_catalog(data, hangul=False)
            editor.page_objects = [block for block in editable_office_blocks("docm", data) if block["text"]]
            editor.locations = [editor.page_objects]
            return {"page": number, "tables": editor.tables, "shapes": editor.page_shapes,
                    "objects": editor.page_objects, "edit_digest": editor.current_key}

        with patch.object(PagedEditor, "render", synthetic_render):
            opened = session.open(document, "main", base, 1)
            target = {"id": opened["objects"][0]["id"]}
            match = session.page(number=1, operation="find", value={"find": "target"})
            self.assertEqual(match["text_selection"], [7, 13])
            session.page(number=1, text_edit={"target": target, "text": "Before edited after"})
            for operation, value in (("bold", None), ("strike", None), ("superscript", None),
                                     ("highlight", "FFFF00"), ("font", "Courier New"), ("size", 14),
                                     ("color", "CE2B38")):
                session.page(number=1, operation=operation, target=target, selection=[7, 13], value=value)
            session.page(number=1, operation="align", target=target, value="center")
            session.page(number=1, operation="word_paragraph", target=target,
                         value={"first_line": 360, "space_before": 120})
            session.page(number=1, operation="word_paragraph", target=target,
                         value={"first_line": -180, "line_spacing": 360, "keep_next": True,
                                "page_break_before": True, "widow_control": False})
            canvas = session.page(number=1, operation="table", value=[2, 3], target=target)
            target = {"id": canvas["objects"][0]["id"]}
            table = session.page(number=1, operation="table", value=[1, 2], target=target)
            self.assertEqual(len(table["tables"]), 2)
            chosen_table = table["tables"][1]
            canvas = session.page(number=1, operation="delete_table",
                                  value={"address": chosen_table["address"], "digest": table["edit_digest"]})
            for kind in ("rectangle", "triangle", "arrow", "ellipse"):
                target = {"id": canvas["objects"][0]["id"]}
                canvas = session.page(number=1, operation="shape", value=kind, target=target)
            triangle = next(shape for shape in canvas["shapes"] if shape["kind"] == "triangle")
            resized = session.page(number=1, operation="shape_size",
                                   value={"address": triangle["address"], "digest": canvas["edit_digest"],
                                          "size": [45, 22]})
            moved = session.page(number=1, operation="shape_up",
                                 value={"address": triangle["address"], "digest": resized["edit_digest"]})
            ellipse = next(shape for shape in moved["shapes"] if shape["kind"] == "ellipse")
            removed = session.page(number=1, operation="delete_shape",
                                   value={"address": ellipse["address"], "digest": moved["edit_digest"]})
            self.assertEqual({item["kind"] for item in removed["shapes"]}, {"rectangle", "triangle", "arrow"})
            self.assertEqual(len(session.page(number=1, operation="undo")["shapes"]), 4)
            self.assertEqual(session.page(number=1, operation="redo")["shapes"], removed["shapes"])
            result = session.save("DOCM canvas edit", 1)

            version = result["id"]
            self.assertEqual(result["status"], "pending")
            self.assertEqual(hashlib.sha256(bridge.content(document, base)).hexdigest(), expected_original_hash)
            exported = self.folder / "export.docm"
            bridge.save_file(document, version, exported, "docm")
            saved = exported.read_bytes()
            self.assertEqual(saved, bridge.content(document, version))
            self.assert_only_body_changed(original, saved)
            old_root = etree.fromstring(members(original)[WORD_PART])
            new_root = etree.fromstring(members(saved)[WORD_PART])
            self.assertEqual(etree.tostring(old_root.find(W + "body").findall(W + "p")[-1]),
                             etree.tostring(new_root.find(W + "body").findall(W + "p")[-1]))
            ppr = new_root.find(f".//{W}pPr")
            self.assertEqual([child.tag for child in ppr],
                             [W + tag for tag in ("keepNext", "pageBreakBefore", "widowControl", "spacing", "ind", "jc")])
            self.assertEqual(ppr.find(W + "spacing").attrib,
                             {W + "before": "120", W + "line": "360", W + "lineRule": "auto"})
            self.assertEqual(ppr.find(W + "ind").attrib, {W + "hanging": "180"})
            self.assertEqual(ppr.find(W + "widowControl").get(W + "val"), "0")
            runs = [run for run in new_root.iter(W + "r") if run.find(W + "t") is not None]
            self.assertEqual([run.findtext(W + "t") for run in runs[:3]], ["Before ", "edited", " after"])
            self.assertEqual([child.tag for child in runs[0].find(W + "rPr")], [W + "i"])
            self.assertEqual([child.tag for child in runs[2].find(W + "rPr")], [W + "i"])
            props = {child.tag: child.get(W + "val") for child in runs[1].find(W + "rPr")}
            self.assertEqual([props[W + item] for item in ("b", "strike", "vertAlign", "highlight", "sz", "color")],
                             ["1", "1", "superscript", "yellow", "28", "CE2B38"])
            bridge.review(document, version, "approve", base)
            with self.assertRaisesRegex(ValueError, "새 확정본"):
                bridge.edit(document, "main", base, {"find": "target", "replacement": "old edit"}, "")
            reopened = session.open(document, "main", version, 1)
            self.assertEqual([item["text"] for item in reopened["objects"]],
                             ["Before edited after", "Neighbor intact", "Header intact"])
            self.assertEqual([(table["rows"], table["columns"]) for table in reopened["tables"]], [(2, 3)])
            self.assertEqual(next(shape["size"] for shape in reopened["shapes"] if shape["kind"] == "triangle"),
                             [45, 22])
            if Path("/usr/bin/textutil").exists():
                extracted = subprocess.run(
                    ["/usr/bin/textutil", "-convert", "txt", "-stdout", str(exported)],
                    timeout=10, check=True, capture_output=True,
                ).stdout.decode()
                self.assertIn("Before edited after", extracted)
                self.assertIn("Neighbor intact", extracted)

    def test_invalid_or_protected_packages_fail_before_render_and_preserve_original(self):
        for label, data, message in (
            ("signature outside the conventional path", fixture(package_signature=True), "디지털 서명"),
            ("alternate settings with document protection", fixture(
                settings='<w:documentProtection w:edit="readOnly" w:enforcement="on"/>'), "편집이 제한"),
            ("write protection", fixture(settings="<w:writeProtection/>"), "쓰기 보호"),
            ("active tracking", fixture(settings="<w:trackRevisions/>"), "변경 추적"),
            ("renamed DOCX", blank_bytes("docx"), "패키지 구조"),
            ("invalid ZIP", b"broken", "패키지 구조"),
            ("missing VBA target", pack({name: part for name, part in members(fixture()).items()
                                         if name != "word/vbaProject.bin"}), "패키지 구조"),
        ):
            with self.subTest(label=label), patch.object(PagedEditor, "render") as render:
                with self.assertRaisesRegex(ValueError, message):
                    PagedEditor("docm", data)
                render.assert_not_called()
        locked = fixture(settings='<w:documentProtection w:enforcement="true"/>')
        document, base = self.register(locked)
        with self.assertRaisesRegex(ValueError, "편집이 제한"):
            bridge.edit(document, "main", base, {"find": "target", "replacement": "edited"}, "")
        self.assertEqual(bridge.content(document, base), locked)
        self.assertEqual([item["id"] for item in bridge.detail(document)["versions"]], [base])

    def test_review_and_direct_replace_keep_unsupported_markup(self):
        original = fixture(extra_paragraphs="""
            <w:p><w:ins w:id="7" w:author="QA"><w:r><w:t>Tracked insertion</w:t></w:r></w:ins></w:p>
            <w:p><w:sdt><w:sdtPr><w:lock w:val="sdtContentLocked"/></w:sdtPr>
              <w:sdtContent><w:r><w:t>Locked target</w:t></w:r></w:sdtContent></w:sdt></w:p>
            <w:p><w:r><w:fldChar w:fldCharType="begin"/><w:instrText>TOC</w:instrText>
              <w:fldChar w:fldCharType="separate"/></w:r></w:p>
            <w:p><w:r><w:t>Field target</w:t></w:r></w:p>
            <w:p><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>
        """)
        document, base = self.register(original)
        change, = bridge.docx_revision_targets(document, base)
        self.assertEqual(change["text"], "Tracked insertion")
        proposal = bridge.edit(document, "main", base, {"find": "target", "replacement": "edited"}, "")
        edited = bridge.content(document, proposal["id"])
        self.assert_only_body_changed(original, edited)
        self.assertIn(b"Locked target", members(edited)[WORD_PART])
        self.assertIn(b"Tracked insertion", members(edited)[WORD_PART])
        self.assertIn(b"Field target", members(edited)[WORD_PART])
        tracking = fixture(settings="<w:trackRevisions/>",
                           extra_paragraphs='<w:p><w:ins w:id="7"><w:r><w:t>Tracked insertion</w:t></w:r></w:ins></w:p>')
        tracked_doc, tracked_base = self.register(tracking)
        self.assertEqual(bridge.docx_revision_targets(tracked_doc, tracked_base)[0]["text"], change["text"])
        resolved = bridge.edit(document, "main", base, {
            "operation": "resolve_docx_tracked_change", "change_id": change["id"], "action": "reject",
        }, "")
        after_review = bridge.content(document, resolved["id"])
        self.assert_only_body_changed(original, after_review)
        self.assertEqual(bridge.docx_revision_targets(document, resolved["id"]), [])
        self.assertIn(b"Locked target", members(after_review)[WORD_PART])
        self.assertNotIn(b"Tracked insertion", members(after_review)[WORD_PART])
        resolved = bridge.edit(tracked_doc, "main", tracked_base, {
            "operation": "resolve_docx_tracked_change", "change_id": 1, "action": "accept",
        }, "")
        accepted = bridge.content(tracked_doc, resolved["id"])
        self.assert_only_body_changed(tracking, accepted)
        self.assertEqual(bridge.docx_revision_targets(tracked_doc, resolved["id"]), [])
        self.assertIn(b"Tracked insertion", members(accepted)[WORD_PART])

    def test_replacement_stops_at_hyperlinks_and_keeps_unlinked_parts(self):
        original = members(fixture(extra_paragraphs=f"""
            <w:p><w:r><w:t>boundary </w:t></w:r>
              <w:hyperlink w:anchor="internal"><w:r><w:t>target</w:t></w:r></w:hyperlink>
            </w:p>
            <w:p><w:r><w:t>Boundary target</w:t></w:r></w:p>
        """))
        original["word/header2.xml"] = xml("hdr", "<w:p><w:r><w:t>orphan target</w:t></w:r></w:p>")
        original = pack(original)
        document, base = self.register(original)
        fields = {"find": "boundary target", "replacement": "unexpected"}
        with self.assertRaisesRegex(ValueError, "찾을 문구"):
            bridge.edit(document, "main", base, fields, "")
        save = bridge.edit(document, "main", base, {"find": "target", "replacement": "edited"}, "")
        updated = bridge.content(document, save["id"])
        self.assert_only_body_changed(original, updated)
        body = etree.fromstring(members(updated)[WORD_PART])
        link = body.find(f".//{W}hyperlink")
        self.assertEqual(link.get(W + "anchor"), "internal")
        self.assertEqual(link.findtext(f"{W}r/{W}t"), "edited")
