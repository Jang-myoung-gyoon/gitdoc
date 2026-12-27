"""Sequence, cache and fallback contracts for DOCX speculative previews."""
import hashlib
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, call, patch

from pypdf import PdfWriter

from blank_documents import blank_bytes
from desktop.bridge import CanvasSession, detail, register
from desktop.paged_editor import PagedEditor, docx_navigation_blocks
import preview
import store
from qa.engine_contracts.document_repository import document_repository


def blank_pdf(destination):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with destination.open("wb") as stream:
        writer.write(stream)


def frame(editor, data, number, **_):
    editor.current_key = hashlib.sha256(data).hexdigest()
    return {"edit_digest": editor.current_key, "page": number, "objects": docx_navigation_blocks(data)}


class PreviewExperimentTests(unittest.TestCase):
    def test_merge_is_limited_to_newer_pending_snapshots_of_the_same_target(self):
        revision = "a" * 64

        def draft(sequence, target, number=1):
            return {"revision": revision, "sequence": sequence, "number": number,
                    "text_edit": {"target": {"id": target}, "text": str(sequence)}}

        first, second, different, final, other_page, cell_a, cell_b = (
            draft(1, 1), draft(2, 1), draft(3, 2), draft(4, 1), draft(5, 2, number=2),
            draft(6, 3), draft(7, 3),
        )
        cell_a["text_edit"]["target"]["cell"] = [0, 0]
        cell_b["text_edit"]["target"]["cell"] = [0, 1]
        queued = [second, different, final, other_page, cell_a, cell_b]
        for mode, expected in (("all", [first, *queued]), ("merge", [first, *queued[1:]])):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, patch.object(
                store, "DATABASE", Path(folder) / "synthetic.sqlite3"
            ), patch.object(PagedEditor, "render", frame), patch.dict(
                os.environ, {"GITDOC_DOCX_PREVIEWS": mode, "GITDOC_DOCX_REUSE_WRITER": "0"}
            ), closing(CanvasSession()) as canvas, patch.object(canvas, "warm_preview") as warm, document_repository():
                source = Path(folder) / "source.docx"
                source.write_bytes(blank_bytes("docx"))
                doc = register(str(source), "Synthetic draft queue")
                base = detail(doc, "main")["branch"]["head_id"]
                canvas.open(doc, "main", base, 1, generation=7)
                canvas.working.current_key = revision
                canvas.previews(7, [first])  # Already started before the queue filled.
                canvas.previews(7, [*queued, second])
                canvas.previews(6, [draft(6, 1)])
                self.assertEqual(warm.call_args_list, [call(item) for item in expected])
                self.assertEqual(canvas.working.data, source.read_bytes())
                self.assertEqual(canvas.working.position, 0)
                with self.assertRaises(ValueError):
                    canvas.page(number=1, generation=7, sequence=6)
                canvas.page(number=1, generation=7, sequence=8)
                with self.assertRaises(ValueError):
                    canvas.page(number=1, generation=7, sequence=7)
                with self.assertRaises(ValueError):
                    canvas.save("Stale save", 1, generation=6, sequence=9)

    def test_save_failure_preserves_applied_edit_and_rejects_older_commands(self):
        with closing(CanvasSession()) as canvas:
            canvas.generation = 3
            canvas.extension = "docx"
            canvas.destination = (1, "main", 1)
            canvas.filename = "synthetic.docx"
            canvas.working = Mock(position=1)
            canvas.working.final_data.return_value = blank_bytes("docx")
            canvas.working.page.return_value = {"page": 1}
            with patch("desktop.bridge.save_proposal", side_effect=OSError("synthetic write failure")):
                with self.assertRaisesRegex(OSError, "synthetic write failure"):
                    canvas.save("Save latest draft", 1, {"text": "last input"}, generation=3, sequence=5)
            with self.assertRaises(ValueError):
                canvas.page(number=1, text_edit={"text": "previous input"}, generation=3, sequence=4)
            canvas.working.page.assert_called_once_with(number=1, text_edit={"text": "last input"})

    def test_failed_reuse_discards_partial_pdf_and_retries_identical_bytes(self):
        data = blank_bytes("docx")

        def broken(source, output):
            self.assertEqual(source.read_bytes(), data)
            output.write_bytes(b"failed export")
            raise preview.PreviewError("synthetic failure")

        def legacy(source, output, extension, **_):
            self.assertEqual(extension, "docx")
            self.assertEqual(source.read_bytes(), data)
            self.assertFalse(output.exists())
            blank_pdf(output)

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            writer = preview.WriterPreviewSession(folder)
            process = writer.process = Mock()
            writer.session_directory = tempfile.TemporaryDirectory(dir=folder)
            profile = Path(writer.session_directory.name)
            with patch.object(preview, "CACHE", folder / "previews"), patch.object(
                writer, "export", side_effect=broken
            ) as export, patch.object(preview, "convert", side_effect=legacy) as convert:
                scoped = folder / "drafts"
                output = preview.preview_path("docx", "synthetic", lambda: data, writer=writer, cache=scoped)
                self.assertEqual(output.parent, scoped)
                self.assertEqual(preview.read_page_dimensions(output), ((200, 200),))
                self.assertIsNone(writer.process)
                self.assertFalse(profile.exists())
                process.stdin.close.assert_called_once_with()
                process.wait.assert_called_once_with(timeout=1)
                process.stdout.close.assert_called_once_with()
                preview.preview_path("docx", "second", lambda: data, writer=writer)
                self.assertEqual(export.call_count, 1)
                self.assertEqual(convert.call_count, 2)
