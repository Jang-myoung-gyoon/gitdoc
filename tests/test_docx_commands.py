import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from lxml import etree
from PIL import Image

from blank_documents import blank_bytes
from desktop.document_objects import DRAWING, word_shape, word_table
from desktop.docx_commands import PART, REL, RELS_PART, TYPES_PART, W, apply_docx_command, break_ordinal, insert_text_break
from desktop.paged_editor import PagedEditor, docx_navigation_blocks
from editing import (
    WORD, docx_tracked_changes, editable_office_blocks, office_replace, open_package, parse_part, rewrite_package,
)
from preview import BUNDLED_BIN, PreviewError, executable


def fixture(*, protected=False):
    document = f"""
    <w:document xmlns:w="{WORD}"><w:body>
      <w:p><w:r><w:t>Alpha 한글 Bravo</w:t></w:r></w:p>
      <w:p><w:r><w:t>Field anchor</w:t></w:r></w:p>
      <w:p><w:r><w:t>Image anchor</w:t></w:r></w:p>
      <w:p><w:r><w:t>Break here</w:t></w:r></w:p>
      <w:p><w:r><w:t>Note anchor</w:t></w:r></w:p>
      <w:p><w:r><w:rPr><w:i/></w:rPr><w:t>Unchanged neighbor</w:t></w:r></w:p>
      <w:sectPr><w:pgSz w:w="12240" w:h="15840"/></w:sectPr>
    </w:body></w:document>"""
    root = etree.fromstring(document)
    table = word_table(2, 2)
    for i, paragraph in enumerate(table.iter(W + "p"), 1):
        etree.SubElement(etree.SubElement(paragraph, W + "r"), W + "t").text = f"Cell {i}"
    root.find(W + "body").insert(4, table)
    parts = {PART: root}
    if protected:
        parts["word/settings.xml"] = etree.fromstring(f"""
            <w:settings xmlns:w="{WORD}"><w:documentProtection w:enforcement="true"/></w:settings>
        """)
    with open_package(blank_bytes("docx")) as archive:
        return rewrite_package(archive, parts, add_parts=protected)


def edit(data, command, identity=None, selection=None, **params):
    return apply_docx_command(data, {"command": command, **params}, identity, selection, None)


def break_fixture():
    with open_package(fixture()) as package:
        root = parse_part(package, PART)
        body = root.find(W + "body")
        first = body[0]
        first[0][0].text = "Alpha"
        props = etree.Element(W + "pPr")
        first.insert(0, props)
        etree.SubElement(props, W + "spacing", {W + "line": "240"})
        etree.SubElement(props, W + "jc", {W + "val": "left"})
        run = etree.SubElement(first, W + "r")
        etree.SubElement(etree.SubElement(run, W + "rPr"), W + "i")
        etree.SubElement(run, W + "t").text = "Bravo"
        body.insert(1, etree.Element(W + "p"))
        table = body.find(W + "tbl")
        for node, value in zip(table.iter(W + "t"), ("CellAlphaBravo", "Cell second", "Cell third", "Cell fourth")):
            node.text = value
        return rewrite_package(package, {PART: root})


def verify_saved_breaks(path):
    with open_package(Path(path).read_bytes()) as package:
        root = parse_part(package, PART)
        body = root.find(W + "body")
        text = lambda p: "".join(t.text or "" for t in p.iter(W + "t"))
        assert [text(p) for p in body.findall(W + "p")][:5] == [
            "Alpha", "Bravo", "", "New paragraph", "Field anchor",
        ]
        assert all(p.find(f".//{W}br") is None for p in body[:4])
        assert body[0].find(f"{W}pPr/{W}jc").get(W + "val") == "left"
        assert body[1].find(f"{W}pPr/{W}jc").get(W + "val") == "right"
        assert body[0].find(f"{W}pPr/{W}spacing").get(W + "line") == "240"
        assert body[1].find(f"{W}pPr/{W}spacing").get(W + "line") == "480"
        assert body[1].find(f"{W}r/{W}rPr/{W}i") is not None
        soft_body = next(p for p in body.findall(W + "p") if text(p) == "Break here")
        assert len(list(soft_body.iter(W + "br"))) == 1
        first = body.find(f"{W}tbl/{W}tr/{W}tc")
        paragraphs = first.findall(W + "p")
        assert [text(p) for p in paragraphs] == ["Cell", "AlphaBravo"]
        assert not list(paragraphs[0].iter(W + "br"))
        assert len(list(paragraphs[1].iter(W + "br"))) == 1
        assert next(first.itersiblings(W + "tc")).findtext(f"{W}p/{W}r/{W}t") == "Cell second"
        note = next(p for p in body.findall(W + "p") if text(p) == "Note")
        committed = note.getnext()
        assert committed.tag == W + "p" and text(committed) == "한"
        note_tail = committed.getnext()
        assert note_tail.tag == W + "p" and text(note_tail) == " anchor"
        assert not any(list(p.iter(W + "br")) for p in [note, committed, note_tail])
        for node in [body[0], body[1], soft_body, *paragraphs, note, committed, note_tail]:
            print(etree.tostring(node, encoding="unicode", with_tail=False))


class DocxCommandTests(unittest.TestCase):
    def test_text_break_replaces_selection_preserves_runs_and_section(self):
        original = break_fixture()
        ordinal = break_ordinal(original, 1)
        soft = insert_text_break(original, ordinal, [3, 7], soft=True)
        self.assertEqual(docx_navigation_blocks(soft)[0]["text"], "Alp\navo")
        hard = insert_text_break(soft, ordinal, [4, 4], soft=False)
        with open_package(hard) as package:
            body = parse_part(package, PART).find(W + "body")
            self.assertEqual(body[0].findtext(f"{W}r/{W}t"), "Alp")
            self.assertEqual(len(list(body[0].iter(W + "br"))), 1)
            self.assertEqual(body[1].findtext(f"{W}r/{W}t"), "avo")
            self.assertIsNotNone(body[1].find(f"{W}r/{W}rPr/{W}i"))
            self.assertEqual(body[2].tag, W + "p")
            self.assertEqual(body[3].findtext(f"{W}r/{W}t"), "Field anchor")
            self.assertEqual(body[-1].tag, W + "sectPr")
        with self.assertRaisesRegex(ValueError, "범위"):
            insert_text_break(original, ordinal, [1, 900], soft=False)
        with self.assertRaisesRegex(ValueError, "제한"):
            break_ordinal(fixture(protected=True), 1)

    def test_common_character_actions_use_the_selected_range(self):
        data = fixture()
        editor = PagedEditor("docx", data)
        try:
            target = {"id": 1}
            data = editor.apply(data, "bold", None, target, None, [6, 8])
            draft = {"target": target, "text": "Alpha 한X글 Bravo"}
            after_draft = editor.apply(data, "bold", draft, target, None, [6, 9])
            data = editor.apply(data, "color", None, target, "B73636", [6, 8])
            data = editor.apply(data, "bold", None, target, None, [6, 8])
        finally:
            editor.close()
        with open_package(data) as package:
            paragraph = parse_part(package, PART).find(f"{W}body/{W}p")
            runs = paragraph.findall(W + "r")
            self.assertEqual([run.findtext(W + "t") for run in runs], ["Alpha ", "한글", " Bravo"])
            self.assertEqual(runs[1].find(f"{W}rPr/{W}b").get(W + "val"), "0")
            self.assertEqual(runs[1].find(f"{W}rPr/{W}color").get(W + "val"), "B73636")
            self.assertIsNone(runs[0].find(W + "rPr"))
            self.assertIsNone(runs[2].find(W + "rPr"))
        with open_package(after_draft) as package:
            paragraph = parse_part(package, PART).find(f"{W}body/{W}p")
            runs = paragraph.findall(W + "r")
            self.assertEqual([run.findtext(W + "t") for run in runs], ["Alpha ", "한X글", " Bravo"])
            self.assertEqual(runs[1].find(f"{W}rPr/{W}b").get(W + "val"), "0")

    def test_properties_target_exact_runs_and_preserve_neighbor(self):
        original = fixture()
        changed = edit(original, "highlight", 1, [6, 8])
        changed = edit(changed, "superscript", 1, [6, 8])
        changed = edit(changed, "heading1", 1)
        changed = edit(changed, "one_and_half", 1)
        changed = edit(changed, "keep_next", 1)
        with open_package(changed) as new, open_package(original) as old:
            before, after = (parse_part(package, PART).find(W + "body") for package in (old, new))
            for left, right in zip(before[1:], after[1:]):
                self.assertEqual(etree.tostring(left), etree.tostring(right))
            p = after[0]
            self.assertEqual([node.text for node in p.iter(W + "t")], ["Alpha ", "한글", " Bravo"])
            self.assertEqual(p.find(f"{W}pPr/{W}pStyle").get(W + "val"), "Heading1")
            self.assertEqual(p.find(f"{W}pPr/{W}spacing").get(W + "line"), "360")
            self.assertEqual(p.find(f"{W}pPr/{W}keepNext").get(W + "val"), "1")
            selected = p.findall(W + "r")[1]
            self.assertEqual(selected.find(f"{W}rPr/{W}highlight").get(W + "val"), "yellow")
            self.assertEqual(selected.find(f"{W}rPr/{W}vertAlign").get(W + "val"), "superscript")
            for name in old.namelist():
                if name != PART:
                    self.assertEqual(new.read(name), old.read(name), name)

    def test_section_selection_and_protected_or_ambiguous_targets(self):
        original = fixture()
        with open_package(original) as package:
            root = parse_part(package, PART)
            first = root.find(f"{W}body/{W}p")
            props = etree.Element(W + "pPr")
            first.insert(0, props)
            section = etree.SubElement(props, W + "sectPr")
            etree.SubElement(section, W + "pgSz", {W + "w": "11906", W + "h": "16838"})
            multi = rewrite_package(package, {PART: root})
        with self.assertRaisesRegex(ValueError, "구역"):
            edit(multi, "landscape")
        changed = edit(multi, "landscape", 1)
        with open_package(changed) as package:
            body = parse_part(package, PART).find(W + "body")
            self.assertEqual(body.find(f"{W}p/{W}pPr/{W}sectPr/{W}pgSz").get(W + "w"), "16838")
            self.assertEqual(body.find(f"{W}sectPr/{W}pgSz").get(W + "w"), "12240")
        with self.assertRaisesRegex(ValueError, "제한"):
            edit(fixture(protected=True), "repeat_header", address=[0])
        with self.assertRaisesRegex(ValueError, "범위"):
            edit(original, "strike", 1, [0, 100])
        field = edit(original, "merge_field", 2, [5, 5], value="Contact")
        with self.assertRaisesRegex(ValueError, "일반 텍스트"):
            edit(field, "highlight", 2, [0, 3])
        self.assertEqual([b["text"] for b in editable_office_blocks("docx", field)][1:3], ["Field", " anchor"])
        with self.assertRaisesRegex(ValueError, "찾을 문구"):
            office_replace("docx", field, "«Contact»", "Not a field result")
        replaced = office_replace("docx", field, "Field", "Recipient")
        with open_package(replaced) as package:
            root = parse_part(package, PART)
            self.assertEqual(next(root.iter(W + "fldSimple")).findtext(f"{W}r/{W}t"), "«Contact»")
            self.assertEqual(root.find(f"{W}body/{W}p[2]/{W}r/{W}t").text, "Recipient")

    def test_commands_respect_tracking_in_document_settings(self):
        with open_package(fixture()) as package:
            settings = etree.Element(W + "settings")
            etree.SubElement(settings, W + "trackRevisions")
            tracked = rewrite_package(package, {"word/settings.xml": settings}, add_parts=True)
        with self.assertRaisesRegex(ValueError, "변경 추적"):
            edit(tracked, "landscape")

    def test_bookmark_link_and_shape_colors(self):
        original = fixture()
        changed = edit(original, "bookmark", 1, [6, 8], value="Destination")
        changed = edit(changed, "bookmark_link", 2, [0, 5], value="destination")
        with open_package(changed) as package:
            root = parse_part(package, PART)
            first = next(root.iter(W + "bookmarkStart"))
            self.assertEqual(first.get(W + "name"), "Destination")
            self.assertEqual(first.getnext().findtext(W + "t"), "한글")
            self.assertEqual(first.get(W + "id"), next(root.iter(W + "bookmarkEnd")).get(W + "id"))
            link = next(root.iter(W + "hyperlink"))
            self.assertEqual(link.get(W + "anchor"), "Destination")
            self.assertEqual(link.findtext(f"{W}r/{W}t"), "Field")
            root.find(W + "body").insert(1, word_shape("rectangle", 9, legacy=False))
            changed = rewrite_package(package, {PART: root})
        changed = edit(changed, "shape_fill", address=[0, 1], value="2B65A6")
        changed = edit(changed, "shape_outline", address=[0, 1], value="B73636")
        with open_package(changed) as package:
            root = parse_part(package, PART)
            self.assertEqual([node.get("val") for node in root.iter(f"{{{DRAWING}}}srgbClr")], ["2B65A6", "B73636"])

    def test_numbered_list_continue_restart_and_remove(self):
        changed = edit(fixture(), "numbered_list", 1)
        changed = edit(changed, "numbered_list", 2)
        changed = edit(changed, "restart_numbered_list", 3)
        changed = edit(changed, "bullet_list", 4)
        changed = edit(changed, "remove_list", 2)
        with open_package(changed) as package:
            root = parse_part(package, PART)
            ids = [item.get(W + "val") for item in root.iter(W + "numId")]
            self.assertEqual(ids, ["1", "0", "2", "3"])
            numbering = parse_part(package, "word/numbering.xml")
            self.assertEqual(len(numbering.findall(W + "abstractNum")), 2)
            self.assertEqual(len(numbering.findall(W + "num")), 3)
            self.assertEqual([node.get(W + "val") for node in numbering.iter(W + "numFmt")], ["decimal", "bullet"])
        changed = edit(changed, "page_count", 3, [0, 0])
        with open_package(changed) as package:
            self.assertEqual(next(parse_part(package, PART).iter(W + "fldSimple")).get(W + "instr"), " NUMPAGES ")

    def test_native_comment_range_and_part(self):
        changed = edit(fixture(), "comment", 1, [6, 8], value="합성 메모")
        changed = edit(changed, "comment", 2, [0, 5], value="Another note")
        with open_package(changed) as package:
            root = parse_part(package, PART)
            ranges = list(root.iter(W + "commentRangeStart"))
            self.assertEqual([node.get(W + "id") for node in ranges], ["0", "1"])
            self.assertEqual([node.getnext().findtext(W + "t") for node in ranges], ["한글", "Field"])
            refs = list(root.iter(W + "commentReference"))
            self.assertEqual([node.get(W + "id") for node in refs], ["0", "1"])
            comments = parse_part(package, "word/comments.xml")
            self.assertEqual([node.text for node in comments.iter(W + "t")], ["합성 메모", "Another note"])
            self.assertEqual(len([node for node in parse_part(package, RELS_PART)
                                  if node.get("Type").endswith("/comments")]), 1)

    def test_notes_and_table_description(self):
        changed = edit(fixture(), "footnote", 1, [6, 6], value="본문 각주")
        changed = edit(changed, "endnote", 3, [0, 0], value="End note")
        changed = edit(changed, "table_description", address=[0], value="표 설명")
        with open_package(changed) as package:
            root = parse_part(package, PART)
            for kind, expected in (("footnote", " 본문 각주"), ("endnote", " End note")):
                ref = next(root.iter(W + kind + "Reference"))
                part = parse_part(package, f"word/{kind}s.xml")
                self.assertEqual([node.get(W + "type") for node in part[:2]],
                                 ["separator", "continuationSeparator"])
                note = part[-1]
                self.assertEqual(note.get(W + "id"), ref.get(W + "id"))
                self.assertEqual(next(note.iter(W + "t")).text, expected)
            self.assertEqual(next(root.iter(W + "tblDescription")).get(W + "val"), "표 설명")

    def test_bridge_round_trip_with_renderer(self):
        # The opt-in adapter renders only this synthetic fixture in the enclosing
        # test sandbox when macOS cannot create a nested sandbox.
        direct = os.environ.get("GITDOC_DOCX_TEST_DIRECT_RENDER") == "1"
        try:
            executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        except PreviewError:
            self.skipTest("LibreOffice is unavailable")
        sandbox = Path("/usr/bin/sandbox-exec")
        if sys.platform == "darwin" and sandbox.is_file() and not direct:
            result = subprocess.run([str(sandbox), "-p", "(version 1) (allow default) (deny network*)",
                                     "/usr/bin/true"], capture_output=True, timeout=10)
            if result.returncode:
                self.skipTest("macOS disallows the converter's nested sandbox")
        command = [sys.executable, "-m", "desktop.bridge"]
        if direct:
            command = [sys.executable, "-c", """
import subprocess
import preview
def render(args, cwd, env=None, *, timeout=45, macos_socket=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, timeout=timeout).stdout
preview.run_converter = render
from desktop.bridge import main
main()
"""]
        with tempfile.TemporaryDirectory(prefix="gitdoc-docx-qa-") as directory:
            folder = Path(directory)
            original = fixture()
            original_path = folder / "synthetic.docx"
            original_path.write_bytes(original)
            checksum = hashlib.sha256(original).hexdigest()
            image = folder / "figure.png"
            Image.new("RGB", (60, 30), "#165ca4").save(image)

            env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "DOCVERS_SOFFICE",
                                                    "DOCVERS_FONT_DIRS", "SYSTEMROOT") if key in os.environ}
            env["HOME"] = str(folder)
            env["DOCVERS_DB"] = str(folder / "synthetic.sqlite3")
            self.assertEqual(env.get("HOME"), directory, "Bridge startup needs HOME for unmapped UIDs")
            with subprocess.Popen(
                command,
                env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            ) as bridge:
                def request(op, **params):
                    bridge.stdin.write(json.dumps({"op": op, "params": params}) + "\n")
                    bridge.stdin.flush()
                    return json.loads(bridge.stdout.readline())

                def invoke(op, **params):
                    reply = request(op, **params)
                    self.assertNotIn("error", reply, reply)
                    return reply["result"]

                try:
                    invoke("desktop_review", enabled=False)
                    doc = invoke("register", file=str(original_path), title="Synthetic DOCX commands")
                    base = invoke("detail", doc=doc, branch="main")["branch"]["head_id"]
                    page = invoke("deck_open", doc=doc, branch="main", base=base, number=1)
                    stale = request("deck_page", number=1, operation="docx_command",
                                    value={"command": "landscape", "digest": "stale"})
                    self.assertIn("다시 실행", stale["error"])
                    page = invoke("deck_page", number=1, operation="track_changes", value=True)
                    blocked = request("deck_page", number=1, operation="docx_command",
                                      value={"command": "landscape", "digest": page["edit_digest"]})
                    self.assertIn("변경 추적", blocked["error"])
                    target = next(block for block in page["objects"] if block["text"] == "Image anchor")
                    page = invoke("deck_page", number=1, text_edit={"target": target, "text": "Image anchor revised"})
                    self.assertTrue(page["track_changes"])
                    page = invoke("deck_page", number=1, operation="undo")
                    self.assertFalse(page["dirty"])
                    page = invoke("deck_page", number=1, operation="track_changes", value=False)

                    def change(command, anchor=None, selection=None, **params):
                        nonlocal page
                        target = next((block for block in page["objects"] if block["text"] == anchor), None)
                        if anchor is not None:
                            self.assertIsNotNone(target, anchor)
                        page = invoke("deck_page", number=1, operation="docx_command", target=target,
                                      selection=selection, value={"command": command,
                                                                  "digest": page["edit_digest"], **params})
                        self.assertTrue(Path(page["image"]).read_bytes().startswith(b"\x89PNG"))

                    change("landscape")
                    self.assertGreater(page["width"], page["height"])
                    change("numbered_list", "Alpha 한글 Bravo")
                    target = next(block for block in page["objects"] if block["text"] == "Alpha 한글 Bravo")
                    page = invoke("deck_page", number=1, operation="bold", target=target, selection=[6, 8])
                    change("highlight", "Alpha 한글 Bravo", [6, 8])
                    change("comment", "Alpha 한글 Bravo", [6, 8], value="Synthetic note")
                    change("merge_field", "Field anchor", [5, 5], value="Recipient")
                    change("image", "Image anchor", [5, 5], value=str(image))
                    change("footnote", "Note anchor", [4, 4], value="Synthetic footnote")
                    change("repeat_header", address=[0])
                    change("append_row", address=[0])
                    change("prevent_row_split", address=[0])
                    change("table_description", address=[0], value="Synthetic table")
                    change("page_break", "Break here", [5, 5])
                    self.assertGreaterEqual(page["count"], 2)
                    page = invoke("deck_page", number=1, operation="undo")
                    self.assertTrue(page["redo"])
                    page = invoke("deck_page", number=1, operation="redo")
                    self.assertGreaterEqual(page["count"], 2)
                    saved = invoke("deck_save", reason="Synthetic command round trip", number=1)
                    version = saved["id"]
                    updated_path, base_path = folder / "edited.docx", folder / "base.docx"
                    invoke("save", doc=doc, version=version, path=str(updated_path), format="docx")
                    invoke("save", doc=doc, version=base, path=str(base_path), format="docx")
                    reopened = invoke("deck_open", doc=doc, branch="main", base=version, number=2)
                    self.assertTrue(Path(reopened["image"]).read_bytes().startswith(b"\x89PNG"))
                    self.assertTrue(any(block["text"] == "Unchanged neighbor" for block in reopened["objects"]))
                    self.assertFalse(docx_tracked_changes(updated_path.read_bytes()))
                    invoke("deck_close")
                finally:
                    bridge.stdin.close()
                    try:
                        bridge.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        bridge.kill()
                        bridge.wait()

            for path in (original_path, base_path):
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), checksum)
            with open_package(updated_path.read_bytes()) as new, open_package(original) as old:
                self.assertIsNone(new.testzip())
                for name in old.namelist():
                    if name not in (PART, RELS_PART, TYPES_PART):
                        self.assertEqual(new.read(name), old.read(name), name)
                before, after = (parse_part(package, PART).find(W + "body") for package in (old, new))
                self.assertEqual(etree.tostring(before[-2]), etree.tostring(after[-2]))
                runs = after[0].findall(W + "r")
                self.assertEqual([run.findtext(W + "t") for run in runs[:3]], ["Alpha ", "한글", None])
                self.assertEqual(runs[1].find(f"{W}rPr/{W}b").get(W + "val"), "1")
                self.assertEqual(runs[1].find(f"{W}rPr/{W}highlight").get(W + "val"), "yellow")
                inline = next(after.iter(f"{{{DRAWING}}}blip"))
                relationship = next(node for node in parse_part(new, RELS_PART) if node.get("Id") == inline.get(REL + "embed"))
                self.assertEqual(new.read("word/" + relationship.get("Target")), image.read_bytes())
                table = after.find(W + "tbl")
                self.assertEqual(len(table.findall(W + "tr")), 3)
                self.assertEqual(sum(1 for _ in table.iter(W + "tblHeader")), 1)
                self.assertEqual(sum(1 for _ in table.iter(W + "cantSplit")), 3)
                self.assertEqual(next(after.iter(W + "fldSimple")).get(W + "instr"), ' MERGEFIELD "Recipient" ')
                self.assertEqual(next(after.iter(W + "br")).get(W + "type"), "page")
            if reader := shutil.which("textutil"):
                result = subprocess.run([reader, "-convert", "txt", "-stdout", str(updated_path)],
                                        capture_output=True, text=True, check=True, timeout=20)
                self.assertIn("Unchanged neighbor", result.stdout)


if __name__ == "__main__":
    unittest.main()
