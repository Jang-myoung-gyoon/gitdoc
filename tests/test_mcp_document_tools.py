import asyncio
import base64
import io
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError
from PIL import Image
from pypdf import PdfReader, PdfWriter

import preview
import mcp_server as mcp
import page_alignment
from desktop import bridge
from gitdoc import bootstrap
from mcp_server import export_document, get_preview_info, list_visual_changes, register_document, server
from qa.engine_contracts.memory_revisions import MemoryRevisions


@contextmanager
def mcp_document_repository():
    repo = MemoryRevisions()

    def read_database(**options):
        return repo.transaction()

    def read_version(db, document, version, fields):
        return db.version(document, version, content="content" in fields)

    with (
        patch.object(bootstrap, "revision_transaction", repo.transaction),
        patch.multiple(mcp,
                       database=read_database,
                       find_branch=lambda db, document, name: db.branch(document, name),
                       read_history_page=lambda db, branch, limit, offset: db.history(branch, limit, offset),
                       load_version=lambda db, document, version: db.version(document, version)),
        patch.multiple(bridge,
                       database=read_database,
                       find_version=read_version,
                       read_original=repo.content),
        patch.multiple(page_alignment, database=read_database, find_version=read_version),
        patch.object(mcp, "save_document_edit", wraps=mcp.save_document_edit) as save,
    ):
        yield save


class DocumentToolTests(unittest.TestCase):
    def test_move_via_mcp_saves_a_pending_draft_and_preserves_the_original(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "pages.pdf"
            with PdfWriter() as writer:
                for width in (100, 120, 140):
                    writer.add_blank_page(width=width, height=180)
                writer.write(source)
            original = source.read_bytes()

            def call(name, **arguments):
                return asyncio.run(server.call_tool(name, arguments))[1]

            with mcp_document_repository() as save:
                base = call("register_document", file_path=str(source), title="Move PDF fixture")["version"]
                document_id, version_id = base["document_id"], base["id"]

                def submit(edit):
                    return call("edit_revision", document_id=document_id, base_version_id=version_id,
                                edit=edit, reason="Move PDF page")["version"]

                history = call("list_versions", document_id=document_id)
                for edit in (
                    {"operation": "move", "page": 1},
                    {"operation": "move", "page": 1, "destination": "2"},
                    {"operation": "move", "page": True, "destination": 2},
                    {"operation": "move", "page": 1, "destination": 1},
                    {"operation": "move", "page": 1, "destination": 4},
                    {"operation": "right", "page": 1, "destination": 2},
                    {"operation": "insert", "page": 1, "destination": None},
                    {"operation": "replace_text", "find": "text", "destination": 1},
                ):
                    with self.subTest(edit=edit), self.assertRaisesRegex(
                        ToolError, "destination|integer|이동 위치",
                    ):
                        submit(edit)
                self.assertEqual(call("list_versions", document_id=document_id), history)
                self.assertEqual(save.call_count, 2)
                save.reset_mock()

                draft = submit({"operation": "move", "page": 1, "destination": 3})
                save.assert_called_once()
                self.assertEqual(save.call_args.args[:5],
                                 (document_id, "main", version_id, {"operation": "move", "page": 1, "destination": 3},
                                  "Move PDF page"))
                self.assertEqual(draft["status"], "pending")
                self.assertEqual(draft["base_id"], version_id)
                self.assertEqual((draft["page_base_count"], draft["page_insert_before"],
                                  draft["page_insert_count"], draft["page_delete_at"]), (3, None, 0, None))

                before, after = folder / "original.pdf", folder / "moved.pdf"
                for version, path in ((version_id, before), (draft["id"], after)):
                    call("export_document", document_id=document_id, version_id=version, output_path=str(path))
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(before.read_bytes(), original)
                with after.open("rb") as saved:
                    self.assertEqual([page.mediabox.width for page in PdfReader(saved, strict=True).pages],
                                     [120, 140, 100])

    def test_recorded_insertion_returns_a_real_mcp_image_and_export_is_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "one.pdf"
            with PdfWriter() as writer:
                writer.add_blank_page(width=60, height=80)
                writer.write(source)
            with mcp_document_repository(), patch.object(preview, "CACHE", folder / "previews"):
                base = register_document(str(source), "PDF fixture")["version"]
                doc, before = base["document_id"], base["id"]
                edited = asyncio.run(server.call_tool("edit_revision", {
                    "document_id": doc, "base_version_id": before,
                    "edit": {"operation": "insert", "page": 1}, "reason": "Insert a page",
                }))[1]
                after = edited["version"]["id"]
                self.assertEqual(get_preview_info(doc, after, before)["pages"][0]["pages"], [None, 1])
                self.assertEqual(list_visual_changes(doc, before, after)["changes"][0]["alignment_source"], "recorded")

                blocks = asyncio.run(server.call_tool("render_document_page", {
                    "document_id": doc, "version_id": after, "base_version_id": before, "page": 1,
                    "max_side": 256,
                }))
                photo = next(block for block in blocks if block.type == "image")
                self.assertEqual(photo.mimeType, "image/png")
                with Image.open(io.BytesIO(base64.b64decode(photo.data))) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertGreater(image.width, 256)

                destination = folder / "export.pdf"
                export_document(doc, before, str(destination))
                self.assertEqual(destination.read_bytes(), source.read_bytes())
                with self.assertRaises(FileExistsError):
                    export_document(doc, after, str(destination))
                self.assertEqual(destination.read_bytes(), source.read_bytes())
