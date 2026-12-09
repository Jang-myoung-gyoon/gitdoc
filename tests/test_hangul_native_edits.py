"""Routing of HWPX body text and character format edits through the resident rhwp worker.

The worker is replaced with a synthetic double, so these tests cover the editor contract only:
minimal edit ranges, checkpoint isolation, same-revision caret requests and legacy fallback.
"""

import hashlib
import io
import tempfile
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from desktop.hangul_format import HH
from desktop.hangul_native import NativeHangul, ResidentEdit, native_preserves_breaks
from desktop.hangul_paragraphs import has_plain_soft_breaks, soft_break_checkpoint
from desktop.paged_editor import NATIVE_FORMATS, NATIVE_HANGUL_REQUIRED, PagedEditor, hwp_id
from preview import PreviewError


def package(section, header="<head/>", other="<settings/>"):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/header.xml", header)
        archive.writestr("Contents/section0.xml", section)
        archive.writestr("settings.xml", other)
    return buffer.getvalue()


class ResidentProtocolTests(unittest.TestCase):
    def test_patch_copies_only_the_revision_bound_rectangle(self):
        base = (2, 1, 100, 3, 2, bytes(range(24)))
        frame = {"revision": 3, "width": 3, "height": 2}
        patch = {"baseRevision": 2, "x": 1, "y": 0, "width": 1, "height": 2}
        pixels = bytes([255] * 8)
        self.assertEqual(NativeHangul.apply_patch(frame, patch, pixels, base, 1, 100),
                         base[5][:4] + pixels[:4] + base[5][8:16] + pixels[4:] + base[5][20:])
        for page, zoom in ((2, 100), (1, 125)):
            with self.subTest(page=page, zoom=zoom), self.assertRaises(ValueError):
                NativeHangul.apply_patch(frame, patch, pixels, base, page, zoom)

    def test_deferred_wire_edit_has_no_bytes_and_checkpoint_is_revision_bound(self):
        worker = NativeHangul.__new__(NativeHangul)
        worker.revision = 1
        worker.calls = {}
        worker.request = Mock(side_effect=[
            ({"timings": {"exports": 0, "editMs": 1}}, b"", b""),
            ValueError("synthetic export failure"),
            ({"exports": 1}, b"synthetic package", b""),
        ])
        edit = ResidentEdit("color", hwp_id(0, 2), "Synthetic", 1, 3, "D01559")
        self.assertEqual(edit.apply(worker, defer_export=True), b"")
        worker.request.assert_called_once_with("format", expected=2, next=2, section=0, paragraph=2,
                                               text="Synthetic", first=1, last=3, deferExport=True,
                                               property="color", value="D01559")
        with self.assertRaisesRegex(ValueError, "stale"):
            worker.checkpoint(1)
        self.assertEqual(worker.request.call_count, 1)
        with self.assertRaisesRegex(ValueError, "synthetic export failure"):
            worker.checkpoint(2)
        self.assertEqual(worker.revision, 2)
        self.assertEqual(worker.checkpoint(2), b"synthetic package")
        self.assertEqual(worker.calls, {"format": 1, "checkpoint": 1})


class FakeWorker:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error
        self.calls = []
        self.digest = None
        self.closed = False

    def text(self, identity, original, first, last, insert):
        self.calls.append(("text", identity, original, first, last, insert))
        if self.error:
            raise self.error
        return self.result

    def format(self, identity, text, prop, value, selection):
        self.calls.append(("format", identity, text, prop, value, selection))
        if self.error:
            raise self.error
        return self.result

    def close(self):
        self.closed = True


def editor(source, worker, text="가나다라"):
    instance = PagedEditor.__new__(PagedEditor)
    instance.extension = "hwpx"
    instance.native = worker
    instance.native_executable = "/synthetic/worker"
    instance.native_required = False
    instance.native_fallback = None
    instance.native_expected = {}
    instance.native_caret = None
    instance.native_text_applied = False
    instance.current_key = hashlib.sha256(source).hexdigest()
    instance.current_page = 1
    worker.digest = instance.current_key
    identity = hwp_id(0, 0)
    instance.texts = {(0, 0): text, (0, 1): "보호 영역"}
    instance.page_objects = [
        {"id": identity, "text": text, "hangul_format": True, "glyph_boxes": [[0, [0, 0, 1, 1]]]},
        {"id": hwp_id(0, 1), "text": "보호 영역", "hangul_format": True, "glyph_boxes": [[0, [0, 0, 1, 1]]]},
    ]
    instance.directory = tempfile.TemporaryDirectory(prefix="gitdoc-native-test-")
    return instance, identity


class NativeTextRouting(unittest.TestCase):
    def test_replacement_sends_minimal_range_and_same_revision_caret(self):
        source = package("<p>가나다라</p>")
        edited = package("<p>가XY라</p>")
        worker = FakeWorker(edited)
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        self.assertEqual(instance.native_text(source, identity, "가나다라", "가XY라"), edited)
        self.assertEqual(worker.calls, [("text", identity, "가나다라", 1, 3, "XY")])
        key = hashlib.sha256(edited).hexdigest()
        self.assertEqual(worker.digest, key)
        self.assertEqual(instance.native_expected, {key: {(0, 0): "가XY라", (0, 1): "보호 영역"}})
        self.assertEqual(instance.native_caret, {"section": 0, "paragraph": 0, "first": 3, "last": 3})
        self.assertTrue(instance.native_text_applied)

    def test_insert_and_delete_ranges(self):
        source = package("<p/>")
        for original, edited, expected in (
                ("가나", "가나다", (2, 2, "다")),  # typing at the end
                ("가나다", "가다", (1, 2, "")),  # backspace
                ("가가", "가가가", (2, 2, "가"))):  # repeated glyphs stay a single insertion
            worker = FakeWorker(package("<p>x</p>"))
            instance, identity = editor(source, worker, original)
            self.addCleanup(instance.directory.cleanup)
            instance.native_text(source, identity, original, edited)
            self.assertEqual(worker.calls[0][3:], expected)

    def test_explicit_replacement_keeps_the_selected_repeated_glyph_boundary(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p>x</p>"))
        instance, identity = editor(source, worker, "가가")
        self.addCleanup(instance.directory.cleanup)
        instance.native_text(source, identity, "가가", "가가가", [1, 1])
        self.assertEqual(worker.calls[0][3:], (1, 1, "가"))

    def test_unsupported_text_stays_on_legacy_path(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p>x</p>"))
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        self.assertIsNone(instance.native_text(source, identity, "가나다라", "가나\n다라"))
        self.assertIsNone(instance.native_text(source, identity, "다른 문단", "다른 문단!"))
        self.assertIsNone(instance.native_text(package("<p>old</p>"), identity, "가나다라", "가나다라!"))
        self.assertEqual(worker.calls, [])

    def test_unrelated_part_change_falls_back_and_closes_worker(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p>x</p>", other="<settings changed='1'/>"))
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        self.assertIsNone(instance.native_text(source, identity, "가나다라", "가나다라!"))
        self.assertTrue(worker.closed)
        self.assertIsNone(instance.native)
        self.assertTrue(instance.native_fallback.startswith("text:"))

    def test_required_renderer_failure_stops_body_confirmation(self):
        source = package("<p/>")
        worker = FakeWorker(error=BrokenPipeError())
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        instance.native_required = True
        instance.hwp_shapes_allowed = True
        for _ in range(2):
            with self.assertRaisesRegex(PreviewError, NATIVE_HANGUL_REQUIRED):
                instance.replace_hangul_text(source, identity, "가나다라", "가나다라!")
        self.assertEqual(len(worker.calls), 1)
        self.assertTrue(worker.closed)
        self.assertFalse(instance.native_text_applied)

    def test_text_edit_may_not_touch_header(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p>x</p>", header="<head changed='1'/>"))
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        self.assertIsNone(instance.native_text(source, identity, "가나다라", "가나다라!"))
        self.assertIsNone(instance.native)

    def test_native_text_checkpoint_keeps_the_original_header_when_effect_order_changes(self):
        def header(effects):
            return (f'<hh:head xmlns:hh="{HH[1:-1]}"><hh:refList>'
                    f'<hh:charProperties><hh:charPr id="0">{effects}</hh:charPr></hh:charProperties>'
                    '</hh:refList></hh:head>')

        original = header('<hh:underline type="BOTTOM"/><hh:bold/><hh:italic/>')
        reordered = header('<hh:italic/><hh:bold/><hh:underline type="BOTTOM"/>')
        source = package("<p>가나다라</p>", header=original)
        for candidate, accepted in (
            (reordered, True),
            (reordered.replace('type="BOTTOM"', 'type="NONE"'), False),
        ):
            with self.subTest(accepted=accepted):
                worker = FakeWorker(package("<p>가X나다라</p>", header=candidate))
                instance, identity = editor(source, worker)
                self.addCleanup(instance.directory.cleanup)
                saved = instance.native_text(source, identity, "가나다라", "가X나다라")
                if accepted:
                    with ZipFile(io.BytesIO(saved)) as archive:
                        self.assertEqual(archive.read("Contents/header.xml"), original.encode())
                    self.assertEqual(worker.digest, hashlib.sha256(saved).hexdigest())
                else:
                    self.assertIsNone(saved)
                    self.assertTrue(worker.closed)


class ExistingSoftBreaks(unittest.TestCase):
    @staticmethod
    def source(text, *, adjacent="", neighbor="", header="<head/>", style=0):
        return package(
            '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
            'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
            f'<hp:p><hp:run charPrIDRef="{style}"><hp:t>{text}</hp:t>{adjacent}</hp:run></hp:p>'
            f'{neighbor}</hs:sec>', header=header,
        )

    def test_plain_text_can_be_edited_on_either_side_of_the_break(self):
        for offset, text in ((1, "X"), (3, "X"), (4, "한"), (5, "한"), (4, "")):
            self.assertTrue(native_preserves_breaks("가B1\n다E2", offset, offset, text))
        self.assertTrue(native_preserves_breaks("가B1\n다E2", 1, 3, "X"))
        self.assertTrue(native_preserves_breaks("가B1\n다E2", 2, 2, "B"))
        self.assertFalse(native_preserves_breaks("가B1\n다E2", 2, 2, "B", inferred=True))
        for first, last, text in ((1, 1, "\n"), (1, 1, "\t"), (1, 1, "\ufffc"),
                                  (2, 2, "\nX"), (2, 5, "X")):
            self.assertFalse(native_preserves_breaks("가B1\n다E2", first, last, text))

    def test_source_proof_excludes_controls_the_engine_may_normalize(self):
        original = "가B1\n다E2"
        self.assertTrue(has_plain_soft_breaks(self.source("가B1<hp:lineBreak/>다E2"), 0, 0, original))
        for markup in ("<hp:columnBreak/>", "<hp:softHyphen/>", "<hp:tab/>", "\n"):
            with self.subTest(control=markup), self.assertRaises(ValueError):
                has_plain_soft_breaks(self.source(f"가B1{markup}다E2"), 0, 0, original)
        for markup in ("<hp:tbl/>", "<hp:pic/>", "<hp:ctrl><hp:bookmark/></hp:ctrl>",
                       "<hp:ctrl><hp:fieldBegin/></hp:ctrl>"):
            with self.subTest(control=markup):
                source = self.source("가B1<hp:lineBreak/>다E2", adjacent=markup)
                with self.assertRaises(ValueError):
                    has_plain_soft_breaks(source, 0, 0, original)
                worker = FakeWorker(source)
                instance, identity = editor(source, worker, original)
                self.addCleanup(instance.directory.cleanup)
                self.assertIsNone(instance.native_text(source, identity, original, "가XB1\n다E2"))
                self.assertEqual(worker.calls, [])

    def test_hwpx_checkpoint_keeps_original_header_and_sibling_controls(self):
        neighbor = '<hp:p><hp:run charPrIDRef="0"><hp:tbl/><hp:pic/><hp:ctrl/></hp:run></hp:p>'
        original = self.source("가B1<hp:lineBreak/>다E2", neighbor=neighbor)
        exported = self.source("가XB1<hp:lineBreak/>다E2", header="<normalized/>")
        worker = FakeWorker(exported)
        instance, identity = editor(original, worker, "가B1\n다E2")
        self.addCleanup(instance.directory.cleanup)
        result = instance.native_text(original, identity, "가B1\n다E2", "가XB1\n다E2")
        self.assertEqual(worker.calls, [("text", identity, "가B1\n다E2", 1, 1, "X")])
        with ZipFile(io.BytesIO(result)) as archive:
            self.assertEqual(archive.read("Contents/header.xml"), b"<head/>")
            section = archive.read("Contents/section0.xml")
            self.assertIn(neighbor.encode(), section)
            self.assertIn("가XB1<hp:lineBreak/>다E2".encode(), section)

        lost_break = self.source("가XB1다E2")
        lost_style = self.source("가XB1<hp:lineBreak/>다E2", style=1)
        with self.assertRaises(ValueError):
            soft_break_checkpoint(original, lost_break, 0, 0, 1, 1, "X")
        with self.assertRaises(ValueError):
            soft_break_checkpoint(original, lost_style, 0, 0, 1, 1, "X")


class NativeFormatRouting(unittest.TestCase):
    def test_size_and_color_use_resident_worker(self):
        self.assertEqual(NATIVE_FORMATS, ("font", "size", "color"))
        source = package("<p/>")
        for operation, value in (("size", 27), ("color", "c53140"), ("font", "Arial")):
            edited = package("<p/>", header=f"<head op='{operation}'/>")
            worker = FakeWorker(edited)
            instance, identity = editor(source, worker)
            self.addCleanup(instance.directory.cleanup)
            self.assertEqual(instance.native_format(1, source, {"id": identity}, operation, value, [1, 3]), edited)
            self.assertEqual(worker.calls, [("format", identity, "가나다라", operation, value, [1, 3])])
            key = hashlib.sha256(edited).hexdigest()
            self.assertEqual(instance.native_expected[key], instance.texts)
            self.assertEqual(instance.native_caret["first"], 1)
            self.assertEqual(instance.native_caret["last"], 3)

    def test_invalid_or_collapsed_color_is_not_sent(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p/>"))
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        target = {"id": identity}
        self.assertIsNone(instance.native_format(1, source, target, "color", "C53140", [2, 2]))
        self.assertIsNone(instance.native_format(1, source, target, "color", "red", [0, 2]))
        self.assertIsNone(instance.native_format(1, source, target, "size", 200, [0, 2]))
        self.assertIsNone(instance.native_format(2, source, target, "size", 12, [0, 2]))
        self.assertIsNone(instance.native_format(1, package("<old/>"), target, "size", 12, [0, 2]))
        self.assertEqual(worker.calls, [])

    def test_collapsed_size_applies_to_whole_paragraph(self):
        source = package("<p/>")
        worker = FakeWorker(package("<p/>", header="<head size='1'/>"))
        instance, identity = editor(source, worker)
        self.addCleanup(instance.directory.cleanup)
        instance.native_format(1, source, {"id": identity}, "size", 12, [2, 2])
        self.assertEqual(worker.calls[0][-1], [0, 4])


if __name__ == "__main__":
    unittest.main()
