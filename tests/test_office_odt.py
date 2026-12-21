import base64
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from lxml import etree
from PIL import Image

import store
from blank_documents import blank_bytes, create_blank
from desktop import bridge
from desktop.bridge import OPERATIONS, edit
from editing import modify_document, odt_edit_targets, open_package, parse_part, rewrite_package
from extract import extract, extract_for_version, odt_body_paragraphs
from odt_edit import CONTENT, MANIFEST, NS, STYLES, element, q
from uploads import MAX_FILE, prepare_upload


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
    def test_single_version_body_read_uses_original_without_page_preview(self):
        paragraphs = ["첫 문단", "Second paragraph 02", "마지막 문단."]
        source = odt(blank_bytes("odt"), changes=[{"id": 1, "text": paragraphs[0]}])
        for block, value in enumerate(paragraphs[1:], 1):
            source = odt(source, commands=[command("insert_paragraph", block=block, text=value)])
        self.assertEqual(list(extract("odt", source)), paragraphs)

        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATABASE", Path(tmp) / "read.sqlite3"):
            store.initialize()
            original = Path(tmp) / "simple-body.odt"
            original.write_bytes(source)
            doc = bridge.register(str(original), "Synthetic Writer")
            head = bridge.detail(doc)["branch"]["head_id"]
            with patch.object(bridge, "inspect_preview", side_effect=AssertionError("unexpected page preview")):
                for _ in range(2):
                    view = bridge.view(doc, [head])
                    self.assertEqual(view["odt_body"], paragraphs)
                    self.assertEqual(view["pages"], 0)
                    self.assertEqual(bridge.content(doc, head), source)
            self.assertEqual(original.read_bytes(), source)

            with patch.object(bridge, "inspect_preview", side_effect=ValueError("page preview selected")):
                for ids, mode in (([head], "pages"), ([head, head], "pages")):
                    with self.assertRaisesRegex(ValueError, "page preview selected"):
                        bridge.view(doc, ids, mode)
                # Two selected ODT versions keep the body comparison rather than the single-version reader.
                compared = bridge.view(doc, [head, head], "auto")
                self.assertTrue(compared["odt_comparison"])
                self.assertNotIn("odt_body", compared)
                self.assertEqual(compared["diff_faults"], [])

    def test_body_reader_leaves_structured_writer_content_to_page_preview(self):
        source = odt(blank_bytes("odt"), commands=[
            command("insert_table", block=1, rows=1, columns=1, values=[["Cell"]]),
        ])
        self.assertIsNone(odt_body_paragraphs(source))

    def test_version_comparison_extracts_original_odt_packages_without_conversion(self):
        with open_package(blank_bytes("odt")) as package:
            root = parse_part(package, CONTENT)
            body = root.find("./office:body/office:text", NS)
            first = body[0]
            first.tag = q("text:h")
            first.text = "첫 문단"
            middle = element("text:p", body)
            element("text:span", middle).text = "변경 전"
            element("text:p", body).text = "끝 문단"
            before = rewrite_package(package, {CONTENT: root})
            middle[0].text = "변경 후"
            after = rewrite_package(package, {CONTENT: root})
            changes = element("text:tracked-changes")
            body.insert(0, changes)
            region = element("text:changed-region", changes, text_id="ct1")
            deletion = element("text:deletion", region)
            element("office:change-info", deletion)
            element("text:p", deletion).text = "과거에 삭제한 문단"
            middle.insert(0, element("text:change", text_change_id="ct1"))
            tracked_after = rewrite_package(package, {CONTENT: root})
            middle.remove(middle[0])
            body.remove(changes)
            annotation = element("office:annotation", middle)
            element("text:p", annotation).text = "메모 본문"
            note = element("text:note", middle, text_id="ft1", text_note_class="footnote")
            element("text:note-citation", note).text = "1"
            element("text:p", element("text:note-body", note)).text = "각주 본문"
            annotated_after = rewrite_package(package, {CONTENT: root})
            frame = element("draw:frame", middle, text_anchor_type="as-char")
            element("text:p", element("draw:text-box", frame)).text = "텍스트 상자 본문"
            shape = element("draw:rect", middle, text_anchor_type="as-char")
            element("text:p", shape).text = "도형 본문"
            with_drawings = rewrite_package(package, {CONTENT: root})
            middle.remove(frame)
            middle.remove(shape)
            middle.remove(annotation)
            middle.remove(note)
            element("text:line-break", middle).tail = "이어서"
            soft_break = rewrite_package(package, {CONTENT: root})
            middle.remove(middle[-1])
            separate_paragraph = element("text:p")
            separate_paragraph.text = "이어서"
            body.insert(2, separate_paragraph)
            paragraph_break = rewrite_package(package, {CONTENT: root})
            body.remove(separate_paragraph)
            body[-1].text = ""
            empty_last = rewrite_package(package, {CONTENT: root})
            body[-1].text = "끝 문단"
            middle.insert(0, element("text:s"))
            element("text:s", middle)
            with_spacing = rewrite_package(package, {CONTENT: root})
            middle[0].set(q("text:c"), "100000")
            oversized_spacing = rewrite_package(package, {CONTENT: root})
            middle[0].set(q("text:c"), "10000")
            long_runs = [element("text:s", middle, text_c="10000") for _ in range(20)]
            oversized_paragraph = rewrite_package(package, {CONTENT: root})
            for run in long_runs:
                middle.remove(run)
            middle[0].set(q("text:c"), "0000002")
            padded_spacing = rewrite_package(package, {CONTENT: root})
            middle[0].set(q("text:c"), "+0000002")
            signed_spacing = rewrite_package(package, {CONTENT: root})
            middle.clear()
            empty_middle = rewrite_package(package, {CONTENT: root})
            element("text:s", middle)
            whitespace_middle = rewrite_package(package, {CONTENT: root})
            first.text = body[-1].text = None
            spaces_only_before = rewrite_package(package, {CONTENT: root})
            middle[0].set(q("text:c"), "2")
            spaces_only_after = rewrite_package(package, {CONTENT: root})
            first.text = "첫 문단"
            body[-1].text = "끝 문단"
            malformed = rewrite_package(package, {CONTENT: b"<invalid"})
            # XML markup and comments count toward the package reader's limit.
            content_xml = package.read(CONTENT)
            large_xml = b"<!--" + b" " * (16 * 1024 * 1024) + b"-->"
            xml_declaration_end = content_xml.index(b"?>") + 2
            large_content = rewrite_package(package, {
                CONTENT: content_xml[:xml_declaration_end] + large_xml + content_xml[xml_declaration_end:],
            })
            duplicate_package = io.BytesIO(after)
            with ZipFile(io.BytesIO(before)) as first_package, ZipFile(duplicate_package, "a") as archive:
                with self.assertWarnsRegex(UserWarning, "Duplicate name"):
                    archive.writestr(CONTENT, first_package.read(CONTENT))
            duplicate_content = duplicate_package.getvalue()
            body.tag = q("office:presentation")
            missing_text_body = rewrite_package(package, {CONTENT: root})
            body.tag = q("office:text")
            duplicate_body_element = element("office:text", body.getparent())
            element("text:p", duplicate_body_element).text = "두 번째 본문"
            duplicate_body = rewrite_package(package, {CONTENT: root})
            body.getparent().remove(duplicate_body_element)
            presentation = element("office:presentation", body.getparent())
            mixed_body = rewrite_package(package, {CONTENT: root})
            body.getparent().remove(presentation)
            root.tag = q("office:document-styles")
            wrong_content_root = rewrite_package(package, {CONTENT: root})
            root.tag = q("office:document-content")
            for paragraph in list(body):
                body.remove(paragraph)
            for _ in range(250):
                element("text:p", body).text = "반복 문단"
            repeated_before = rewrite_package(package, {CONTENT: root})
            body[125].text = "한 문단만 변경"
            repeated_after = rewrite_package(package, {CONTENT: root})
        empty = blank_bytes("odt")
        stored_text, _ = extract_for_version("odt", with_drawings)
        self.assertIn("메모 본문\n각주 본문\n텍스트 상자 본문\n도형 본문", stored_text)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(store, "DATABASE", Path(tmp) / "compare.sqlite3"),
            patch.dict(os.environ, {"GITDOC_VERSION_READER": "python"}),
            patch("desktop.bridge.comparison_text", side_effect=AssertionError("Unexpected cached extraction")),
            patch("desktop.bridge.inspect_preview", side_effect=AssertionError("Unexpected preview")) as preview,
            patch("subprocess.Popen", side_effect=AssertionError("Unexpected subprocess")) as external,
        ):
            store.initialize()
            with store.database(write=True) as db:
                doc = store.create_document(db, "Synthetic ODT comparison", prepare_upload("synthetic.odt", before))
                branch = store.find_branch(db, doc, "main")
                base = branch["head_id"]
                target = store.append_version(db, branch, prepare_upload("synthetic.odt", after), "Change middle")
                tracked = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", tracked_after), "Include a tracked deletion")
                annotated = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", annotated_after), "Add an annotation and a footnote")
                drawing = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", with_drawings), "Add drawing text")
                spacing = store.append_version(db, store.find_branch(db, doc, "main"),
                                               prepare_upload("synthetic.odt", with_spacing), "Change middle spacing")
                oversized = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", oversized_spacing), "Exceed comparison limit")
                long_paragraph = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", oversized_paragraph), "Exceed limit with several space runs")
                padded = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", padded_spacing), "Pad the space count")
                signed = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", signed_spacing), "Sign the space count")
                broken = store.append_version(db, store.find_branch(db, doc, "main"),
                                              prepare_upload("synthetic.odt", malformed), "Unreadable XML")
                large = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", large_content), "Oversized content.xml")
                duplicate = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", duplicate_content), "Ambiguous content.xml")
                blank = store.append_version(db, store.find_branch(db, doc, "main"),
                                             prepare_upload("synthetic.odt", empty), "Empty body")
                wrong_body = store.append_version(db, store.find_branch(db, doc, "main"),
                                                  prepare_upload("synthetic.odt", missing_text_body), "Wrong body type")
                ambiguous_body = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", duplicate_body), "Duplicate text body")
                mixed = store.append_version(db, store.find_branch(db, doc, "main"),
                                             prepare_upload("synthetic.odt", mixed_body), "Mixed body types")
                wrong_root = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", wrong_content_root), "Wrong content root")
                empty_paragraph = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", empty_middle), "Clear middle paragraph")
                space_paragraph = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", whitespace_middle), "Add an explicit space")
                spaces_base = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", spaces_only_before), "Keep only an explicit space")
                spaces_target = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", spaces_only_after), "Add a second space")
                empty_last_paragraph = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", empty_last), "Clear last paragraph")
                soft = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", soft_break), "Insert a line break")
                separate = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", paragraph_break), "Split the paragraph")
                repeated_base = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", repeated_before), "Add repeated paragraphs")
                repeated_target = store.append_version(
                    db, store.find_branch(db, doc, "main"),
                    prepare_upload("synthetic.odt", repeated_after), "Change one repeated paragraph")
                # Old extraction metadata must not replace a fresh read of either original.
                db.execute("UPDATE versions SET extracted = 'stale text', extraction_note = ''")
                broken_label = store.find_version(db, doc, broken)["version_label"]
                large_label = store.find_version(db, doc, large)["version_label"]
                oversized_label = store.find_version(db, doc, oversized)["version_label"]
                long_paragraph_label = store.find_version(db, doc, long_paragraph)["version_label"]
                duplicate_label = store.find_version(db, doc, duplicate)["version_label"]
                empty_label = store.find_version(db, doc, blank)["version_label"]
                wrong_body_label = store.find_version(db, doc, wrong_body)["version_label"]
                ambiguous_body_label = store.find_version(db, doc, ambiguous_body)["version_label"]
                mixed_label = store.find_version(db, doc, mixed)["version_label"]
                wrong_root_label = store.find_version(db, doc, wrong_root)["version_label"]

            unreadable = f"{broken_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."
            too_large = f"{oversized_label} · 본문 비교 불가: 텍스트 비교 한도를 초과했습니다. 원본을 확인하세요."
            large_content_fault = f"{large_label} · 본문 비교 불가: 텍스트 비교 한도를 초과했습니다. 원본을 확인하세요."
            long_paragraph_fault = f"{long_paragraph_label} · 본문 비교 불가: 텍스트 비교 한도를 초과했습니다. 원본을 확인하세요."
            ambiguous = f"{duplicate_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."
            no_text = f"{empty_label} · 본문 비교 불가: 비교할 텍스트가 없습니다. 스캔본이나 이미지가 포함된 원본을 확인하세요."
            invalid_body = f"{wrong_body_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."
            duplicate_text_body = f"{ambiguous_body_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."
            mixed_body_fault = f"{mixed_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."
            invalid_root = f"{wrong_root_label} · 본문 비교 불가: 텍스트를 추출할 수 없습니다. 원본을 확인하세요."

            def read_originals(ids):
                with store.database(readonly=True) as db:
                    return [store.read_version_content(db, version) for version in ids]

            for ids, packages, expected, faults in (
                ([base, target], [before, after], ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 전", "+변경 후", " 끝 문단"], []),
                ([base, tracked], [before, tracked_after],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 전", "+변경 후", " 끝 문단"], []),
                ([target, tracked], [after, tracked_after], [], []),
                ([base, annotated], [before, annotated_after],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 전", "+변경 후", " 끝 문단"], []),
                ([target, annotated], [after, annotated_after], [], []),
                ([base, drawing], [before, with_drawings],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 전", "+변경 후", " 끝 문단"], []),
                ([annotated, drawing], [annotated_after, with_drawings], [], []),
                ([target, spacing], [after, with_spacing],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 후", "+ 변경 후 ", " 끝 문단"], []),
                ([spacing, padded], [with_spacing, padded_spacing],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "- 변경 후 ", "+  변경 후 ", " 끝 문단"], []),
                ([spacing, signed], [with_spacing, signed_spacing],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "- 변경 후 ", "+  변경 후 ", " 끝 문단"], []),
                ([padded, signed], [padded_spacing, signed_spacing], [], []),
                ([spacing, oversized], [with_spacing, oversized_spacing], [], [too_large]),
                ([long_paragraph, spacing], [oversized_paragraph, with_spacing], [], [long_paragraph_fault]),
                ([target, empty_paragraph], [after, empty_middle],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-변경 후", "+", " 끝 문단"], []),
                ([empty_paragraph, space_paragraph], [empty_middle, whitespace_middle],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", "-", "+ ", " 끝 문단"], []),
                ([spaces_base, spaces_target], [spaces_only_before, spaces_only_after],
                 ["@@ -1,3 +1,3 @@", " ", "- ", "+  ", " "], []),
                ([target, empty_last_paragraph], [after, empty_last],
                 ["@@ -1,3 +1,3 @@", " 첫 문단", " 변경 후", "-끝 문단", "+"], []),
                ([soft, separate], [soft_break, paragraph_break],
                 ["@@ -1,3 +1,4 @@", " 첫 문단", "-변경 후", "  이어서", "+변경 후", "+이어서", " 끝 문단"], []),
                ([repeated_base, repeated_target], [repeated_before, repeated_after],
                 ["@@ -124,5 +124,5 @@", " 반복 문단", " 반복 문단", "-반복 문단", "+한 문단만 변경",
                  " 반복 문단", " 반복 문단"], []),
                ([base, broken], [before, malformed], [], [unreadable]),
                ([base, large], [before, large_content], [], [large_content_fault]),
                ([broken, target], [malformed, after], [], [unreadable]),
                ([base, duplicate], [before, duplicate_content], [], [ambiguous]),
                ([base, blank], [before, empty], [], [no_text]),
                ([base, wrong_body], [before, missing_text_body], [], [invalid_body]),
                ([base, ambiguous_body], [before, duplicate_body], [], [duplicate_text_body]),
                ([base, mixed], [before, mixed_body], [], [mixed_body_fault]),
                ([base, wrong_root], [before, wrong_content_root], [], [invalid_root]),
                ([broken, blank], [malformed, empty], [], [unreadable, no_text]),
            ):
                with self.subTest(ids=ids):
                    self.assertEqual(read_originals(ids), packages)
                    result = OPERATIONS["view"](doc, ids, mode="auto")
                    self.assertTrue(result["odt_comparison"])
                    self.assertTrue(result["text_only"])
                    self.assertEqual(result["pages"], 0)
                    self.assertEqual(result["diff"].splitlines(), expected)
                    self.assertEqual(result["diff_faults"], faults)
                    self.assertEqual(read_originals(ids), packages)
            preview.assert_not_called()
            external.assert_not_called()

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
            with subprocess.Popen([sys.executable, "-B", "-m", "desktop.bridge"],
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
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATABASE", Path(tmp) / "odt.sqlite3"):
            store.initialize()
            fresh = create_blank("Atomic", "odt")
            doc, head = fresh["document_id"], fresh["version_id"]
            with self.assertRaises(ValueError):
                edit(doc, "main", head, {"operation": "edit_odt", "changes": [{"id": 1, "text": "No save"}],
                     "commands": [command("edit_drawing", object=42, action="delete")]}, "Invalid target")
            with store.database(readonly=True) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM versions").fetchone()[0], 1)
