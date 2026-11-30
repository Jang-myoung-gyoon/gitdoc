import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from mcp.server.fastmcp.exceptions import ToolError

import store
from blank_documents import blank_bytes
from editing import WORD, XML_SPACE, docx_tracked_changes, modify_document, rewrite_package
from mcp_server import server
from uploads import MAX_FILE


MAIN_PART = "word/document.xml"
NS = {"w": WORD}


def tracked_document(*, protected=False):
    root = etree.fromstring(f"""
        <w:document xmlns:w="{WORD}"><w:body>
          <w:p><w:r><w:t xml:space="preserve">Price: </w:t></w:r>
            <w:del w:id="5" w:author="Kim" w:date="2026-11-29T00:00:00Z">
              <w:r><w:rPr><w:i/></w:rPr><w:delText xml:space="preserve"> old </w:delText></w:r>
              <w:r><w:delText>price</w:delText></w:r>
            </w:del>
            <w:ins w:id="6" w:author="Lee"><w:r><w:rPr><w:b/></w:rPr>
              <w:t>new price</w:t></w:r></w:ins>
            <w:moveFrom w:id="7" w:author="Lee"><w:r><w:delText>move</w:delText></w:r></w:moveFrom>
            <w:ins w:id="8" w:author="Lee"><w:r><w:tab/></w:r></w:ins>
          </w:p>
          <w:tbl><w:tblGrid><w:gridCol w:w="3000"/></w:tblGrid><w:tr><w:tc><w:p>
            <w:ins w:id="9" w:author="Kim"><w:r><w:t>table text</w:t></w:r></w:ins>
          </w:p></w:tc></w:tr></w:tbl>
        </w:body></w:document>
    """)
    with ZipFile(io.BytesIO(blank_bytes("docx"))) as archive:
        data = rewrite_package(archive, {MAIN_PART: root})
    if not protected:
        return data
    output = io.BytesIO(data)
    with ZipFile(output, "a") as archive:
        archive.writestr("word/settings.xml", f"""
            <w:settings xmlns:w="{WORD}">
              <w:documentProtection w:enforcement="1" w:edit="readOnly"/>
            </w:settings>
        """)
    return output.getvalue()


class DocxTrackedChangeTests(unittest.TestCase):
    def test_four_decisions_preserve_other_changes_and_untouched_parts(self):
        data = tracked_document()
        self.assertEqual([(change["id"], change["paragraph"], change["kind"], change["text"])
                          for change in docx_tracked_changes(data)],
                         [(1, 1, "deletion", " old price"), (2, 1, "insertion", "new price"),
                          (3, 2, "insertion", "table text")])
        for change_id, action, direct in (
            (1, "accept", ["Price: "]), (1, "reject", ["Price: ", " old ", "price"]),
            (2, "accept", ["Price: ", "new price"]), (2, "reject", ["Price: "]),
        ):
            with self.subTest(change_id=change_id, action=action):
                fields = {"operation": "resolve_docx_tracked_change", "change_id": change_id, "action": action}
                result = modify_document("docx", data, fields, MAX_FILE)
                with ZipFile(io.BytesIO(result)) as updated, ZipFile(io.BytesIO(data)) as original:
                    self.assertEqual(updated.namelist(), original.namelist())
                    for name in updated.namelist():
                        if name != MAIN_PART:
                            self.assertEqual(updated.read(name), original.read(name), name)
                    root = etree.fromstring(updated.read(MAIN_PART))
                anchor = "w:body/w:p"
                self.assertEqual(root.xpath(f"{anchor}/w:r/w:t/text()", namespaces=NS), direct)
                self.assertEqual(root.xpath(f"{anchor}/w:moveFrom/@w:id", namespaces=NS), ["7"])
                self.assertEqual(root.xpath(f"{anchor}/w:ins[w:r/w:tab]/@w:id", namespaces=NS), ["8"])
                if (change_id, action) == (1, "reject"):
                    restored, = root.xpath(f"{anchor}/w:r[w:rPr/w:i]/w:t", namespaces=NS)
                    self.assertEqual(restored.get(XML_SPACE), "preserve")
                if (change_id, action) == (2, "accept"):
                    self.assertEqual(root.xpath(f"{anchor}/w:r[w:rPr/w:b]/w:t/text()", namespaces=NS), ["new price"])
                remaining = ["new price" if change_id == 1 else " old price", "table text"]
                self.assertEqual([change["text"] for change in docx_tracked_changes(result)], remaining)

    def test_restricted_and_unsupported_inputs_are_refused(self):
        edit = {"operation": "resolve_docx_tracked_change", "change_id": 1, "action": "accept"}
        protected = tracked_document(protected=True)
        with self.assertRaisesRegex(ValueError, "제한"):
            docx_tracked_changes(protected)
        with self.assertRaisesRegex(ValueError, "제한"):
            modify_document("docx", protected, edit, MAX_FILE)
        with self.assertRaisesRegex(ValueError, "DOCX"):
            modify_document("docm", tracked_document(), edit, MAX_FILE)
        with self.assertRaisesRegex(ValueError, "변경 번호"):
            modify_document("docx", tracked_document(), {**edit, "change_id": 4}, MAX_FILE)

    def test_mcp_lists_edits_reopens_and_checks_the_branch_head(self):
        def call(name, **arguments):
            return asyncio.run(server.call_tool(name, arguments))[1]

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "review.docx"
            source.write_bytes(tracked_document())
            with patch.object(store, "DATABASE", folder / "test.sqlite3"):
                store.initialize()
                original = call("register_document", file_path=str(source), title="DOCX review")["version"]
                document, base = original["document_id"], original["id"]
                capabilities = call("get_document_capabilities")["formats"]
                operation = "resolve_docx_tracked_change"
                self.assertIn(operation, capabilities["docx"]["direct_edits"])
                self.assertNotIn(operation, capabilities["docm"]["direct_edits"])
                first = call("list_docx_tracked_changes", document_id=document, version_id=base, limit=1)
                self.assertEqual((first["total"], first["next_offset"]), (3, 1))
                deletion, = first["changes"]
                self.assertEqual((deletion["author"], deletion["date"]), ("Kim", "2026-11-29T00:00:00Z"))
                edit = {"operation": operation, "change_id": deletion["id"], "action": "reject"}
                arguments = {"document_id": document, "base_version_id": base, "edit": edit, "reason": "Keep old wording"}
                draft = call("edit_revision", **arguments)["version"]
                updated = draft["id"]
                self.assertEqual((draft["base_id"], draft["status"], draft["extension"]), (base, "pending", "docx"))
                self.assertEqual(call("list_branches", document_id=document)["branches"][0]["head_id"], base)
                changes = call("list_docx_tracked_changes", document_id=document, version_id=updated)
                self.assertEqual([change["text"] for change in changes["changes"]], ["new price", "table text"])
                self.assertIn(" old price", call("read_version", document_id=document, version_id=updated)["text"])
                exported = folder / "saved.docx"
                call("export_document", document_id=document, version_id=updated, output_path=str(exported))
                self.assertEqual(docx_tracked_changes(exported.read_bytes()), changes["changes"])
                call("review_draft", document_id=document, version_id=updated, action="approve", base_version_id=base)
                with self.assertRaises(ToolError):
                    call("edit_revision", **arguments)
                self.assertEqual(call("list_branches", document_id=document)["branches"][0]["head_id"], updated)
