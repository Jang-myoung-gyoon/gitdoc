"""Preservation of the deferred-serialization and clean-architecture Hangul behaviors after their merge.

The continuation moved HWP/HWPX serialization to save time (resident journal, revision-bound
checkpoint, raster patches, resident save frames) in ``desktop/hangul_native.py`` and
``desktop/bridge.py``. The architecture work moved those modules to ``gitdoc.adapters`` and
``gitdoc.entrypoints`` and added native range resizing. These in-process checks use test
doubles only: no worker process, converter, database or network is started.
"""

import hashlib
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop.paged_editor import PagedEditor, hwp_id


def unexpected_converter(*_args, **_kwargs):
    raise AssertionError("a native HWP resize invoked the legacy converter")


class CompatibilityWrappers(unittest.TestCase):
    def test_published_modules_alias_the_active_implementations(self):
        import desktop.bridge
        import desktop.hangul_native
        from gitdoc.adapters.documents import hangul_worker
        from gitdoc.entrypoints.desktop_bridge import server

        self.assertIs(desktop.hangul_native, hangul_worker)
        self.assertIs(desktop.bridge, server)
        # Continuation: resident journal, revision-bound export and raster patches.
        for name in ("ResidentEdit", "ResidentRevision", "native_preserves_breaks"):
            self.assertTrue(hasattr(desktop.hangul_native, name), name)
        for name in ("checkpoint", "apply_patch", "render", "edit"):
            self.assertTrue(callable(getattr(desktop.hangul_native.NativeHangul, name)), name)
        # Architecture: native range resizing, saved PDF and protected-file limits.
        for name in ("sizes", "saved_pdf"):
            self.assertTrue(callable(getattr(desktop.hangul_native.NativeHangul, name)), name)
        self.assertTrue(desktop.hangul_native.HWP_READ_ONLY)
        self.assertTrue(callable(desktop.bridge.CanvasSession.save))


class NativeResizeContract(unittest.TestCase):
    def test_sizes_is_one_serialized_edit_at_the_next_revision(self):
        from desktop.hangul_native import NativeHangul

        worker = NativeHangul.__new__(NativeHangul)
        worker.revision = 1
        worker.calls = {}
        worker.request = Mock(return_value=({"timings": {"exports": 1}}, b"synthetic hwp", b""))
        runs = [(2, 4, 30), (5, 6, 7)]
        self.assertEqual(worker.sizes(hwp_id(0, 2), "가나다라마바", runs), b"synthetic hwp")
        worker.request.assert_called_once_with(
            "sizes", expected=2, next=2, section=0, paragraph=2, text="가나다라마바",
            first=2, last=4, deferExport=False, sizes=runs,
        )
        self.assertEqual((worker.revision, worker.calls), (2, {"sizes": 1}))


def hwp_editor(source, worker, text="가나다라"):
    instance = PagedEditor.__new__(PagedEditor)
    instance.extension = "hwp"
    instance.native = worker
    instance.native_executable = "/synthetic/worker"
    instance.native_required = True
    instance.native_fallback = None
    instance.native_expected = {}
    instance.native_caret = None
    instance.native_text_applied = False
    instance.hwp_shapes_allowed = True
    instance.current_key = hashlib.sha256(source).hexdigest()
    instance.current_page = 1
    worker.digest = instance.current_key
    identity = hwp_id(0, 0)
    instance.texts = {(0, 0): text, (0, 1): "보호 영역"}
    instance.page_objects = [
        {"id": identity, "text": text, "hangul_format": True, "native_body": True,
         "glyph_boxes": [[0, [0, 0, 1, 1]]]},
    ]
    instance.directory = tempfile.TemporaryDirectory(prefix="gitdoc-merge-preservation-")
    return instance, identity


class HwpResizeRouting(unittest.TestCase):
    def test_wrapped_range_resize_stays_on_the_native_worker(self):
        source, edited = b"synthetic source", b"synthetic resized"
        worker = Mock(spec=["sizes", "close", "digest"])
        worker.sizes.return_value = edited
        instance, identity = hwp_editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        with patch("desktop.paged_editor.verify_hwp_streams") as verify, \
                patch("desktop.paged_editor.convert_format", side_effect=unexpected_converter), \
                patch("desktop.paged_editor.hangul_xml", side_effect=unexpected_converter), \
                patch("desktop.paged_editor.change_hwp", side_effect=unexpected_converter):
            for size in (7, 30):
                with self.subTest(size=size):
                    worker.digest = instance.current_key
                    result = instance.replace_hangul_text(source, identity, "가나다라", "가나다라", [[1, 3, size]])
                    self.assertEqual(result, edited)
                    worker.sizes.assert_called_with(identity, "가나다라", ((1, 3, size),))
                    self.assertEqual(verify.call_args.kwargs, {"doc_info": True})
        key = hashlib.sha256(edited).hexdigest()
        self.assertEqual(instance.native_expected, {key: {(0, 0): "가나다라", (0, 1): "보호 영역"}})
        self.assertEqual(worker.digest, key)

    def test_resize_is_not_absorbed_into_the_deferred_resident_journal(self):
        worker = Mock(spec=["close", "digest"])
        instance, identity = hwp_editor(b"synthetic source", worker)
        self.addCleanup(instance.directory.cleanup)
        draft = {"target": {"id": identity}, "text": "가나다라", "sizes": [[1, 3, 30]]}
        self.assertIsNone(instance.hangul_edit_command(1, None, draft, None, None, None))


class ResidentSaveFrame(unittest.TestCase):
    def save(self, extension, frame_key, current_key):
        from gitdoc.entrypoints.desktop_bridge import server

        working = Mock(position=1, current_key=current_key)
        working.final_data.return_value = b"materialized package"
        session = server.CanvasSession()
        session.working, session.extension, session.filename = working, extension, f"synthetic.{extension}"
        session.destination = "doc", "main", "base"
        session.remember_frame({"native_frame": {"path": "frame.rgba", "revision": 4}, "page": 1,
                                "edit_digest": frame_key})
        upload = ("synthetic", extension, b"materialized package", "saved-sha")
        with patch.object(server, "prepare_upload", return_value=upload), \
                patch.object(server, "save_proposal", return_value="v2") as proposal, \
                patch.object(server, "saved_version", side_effect=lambda doc, version: {"id": version}):
            result = session.save("Synthetic resident save", 1, include_preview=True)
        proposal.assert_called_once()
        return session, working, result

    def test_resident_revision_frame_is_committed_under_the_saved_digest(self):
        for extension in ("hwp", "hwpx"):
            with self.subTest(extension=extension):
                session, working, result = self.save(extension, "resident-revision", "resident-revision")
                self.assertEqual(result["committed_frame"]["edit_digest"], "saved-sha")
                self.assertEqual(result["committed_frame"]["native_frame"],
                                 {"path": "frame.rgba", "revision": "saved-sha"})
                self.assertIs(session.saved_preview, working)
                self.assertIsNone(session.working)
                working.final_data.assert_called_once_with()

    def test_stale_frame_is_not_reused_for_the_saved_version(self):
        session, working, result = self.save("hwpx", "older-revision", "resident-revision")
        self.assertNotIn("committed_frame", result)
        self.assertIsNone(session.working)
        working.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
