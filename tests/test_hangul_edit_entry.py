"""macOS HWP/HWPX body editing starts, continues and saves only with the native worker.

A double replaces the worker here. Real processes are covered by
``qa/engine_contracts/hangul_regressions/test_hangul_edit_processes.py``.
"""

from contextlib import closing
from errno import ENOEXEC
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import paged_editor
from desktop.bridge import CanvasSession, content, detail, register
from desktop.paged_editor import NATIVE_HANGUL_REQUIRED, PagedEditor
from editing import open_package, rewrite_package
from gitdoc.adapters.documents import hangul_worker
from preview import PreviewError
from qa.engine_contracts.document_repository import document_repository
import store
from test_hangul_paragraph_break import package
from test_legacy_slides import compound_file

FORMATS = ("hwp", "hwpx")


def synthetic(extension, *, protected=False):
    if extension == "hwp":
        header = b"HWP Document File".ljust(36, b"\0") + (2 if protected else 0).to_bytes(4, "little")
        return compound_file({"FileHeader": header})
    data = package([("0", [("0", "보호 R78")]), ("0", [("0", "Body A12")])])
    if protected:
        with open_package(data) as archive:
            return rewrite_package(archive, {}, additions={"META-INF/signatures.xml": b"<synthetic/>"})
    return data


class Worker:
    def __init__(self, fleet, executable):
        self.fleet, self.executable = fleet, executable
        self.loads, self.digest = [], None
        self.running = True
        fleet.workers.append(self)

    def load(self, extension, data, digest):
        if self.fleet.error:
            raise self.fleet.error
        self.loads.append((extension, data))
        self.digest = digest

    def alive(self):
        return self.running

    def close(self):
        self.running = False


class Fleet:
    def __init__(self):
        self.workers, self.error = [], None

    def __call__(self, executable):
        return Worker(self, executable)


class HangulEditEntryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.executable = self.folder / "synthetic-worker"
        self.executable.write_bytes(b"synthetic")
        self.executable.chmod(0o700)
        self.fleet = Fleet()
        self.frames = []
        self.enterContext(patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="1",
                                     DOCVERS_NATIVE_HANGUL_WORKER=str(self.executable)))
        self.enterContext(patch.object(hangul_worker, "sys", SimpleNamespace(platform="darwin")))
        self.enterContext(patch.object(paged_editor, "NativeHangul", self.fleet))
        self.enterContext(patch.object(PagedEditor, "render", autospec=True, side_effect=self.render))
        self.enterContext(patch.object(paged_editor, "change_hwp", side_effect=self.converter))
        self.enterContext(patch.object(paged_editor, "rhwp", side_effect=self.converter))
        self.enterContext(patch("uploads.extract_for_version", return_value=("", "")))
        self.enterContext(patch.object(store, "DATABASE", self.folder / "synthetic.sqlite3"))
        self.enterContext(document_repository())

    def converter(self, *_args, **_kwargs):
        raise AssertionError("macOS editing reached the converter")

    def render(self, editor, _data, number, **_):
        self.assertTrue(editor.native.alive() and editor.native.loads)
        self.frames.append(editor.native)
        return {"page": number, "objects": []}

    def document(self, extension):
        path = self.folder / f"synthetic.{extension}"
        path.write_bytes(synthetic(extension))
        doc = register(str(path), f"Synthetic {extension}")
        return doc, detail(doc, "main")["branch"]["head_id"], path

    def test_open_loads_the_original_once_before_the_first_frame(self):
        for extension in FORMATS:
            with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                self.fleet.workers.clear()
                self.frames.clear()
                doc, base, path = self.document(extension)
                canvas.open(doc, "main", base, 1)
                worker, = self.fleet.workers
                self.assertEqual(worker.loads, [(extension, path.read_bytes())])
                self.assertEqual(self.frames, [worker])
                canvas.page(number=1)
                self.assertEqual(self.fleet.workers, [worker])
                self.assertEqual(len(worker.loads), 1)

    def test_unavailable_worker_stops_before_the_canvas_and_names_the_reason(self):
        missing = self.folder / "missing-worker"
        blocked = self.folder / "blocked-worker"
        blocked.write_bytes(b"synthetic")
        blocked.chmod(0o600)
        cases = [
            ("missing", missing, None, "찾을 수 없습니다"),
            ("damaged", self.executable, OSError(ENOEXEC, "Exec format error"), "손상"),
            ("exited", self.executable, BrokenPipeError(), "종료"),
            ("closed output", self.executable, OSError("native worker closed its output"), "종료"),
            ("silent", self.executable, TimeoutError(), "제한 시간"),
            ("rejected", self.executable, ValueError("synthetic"), "처리하지 못했습니다"),
        ]
        if os.name != "nt":
            cases.append(("not executable", blocked, None, "실행 권한"))
        for extension in FORMATS:
            doc, base, path = self.document(extension)
            original = path.read_bytes()
            for label, executable, error, reason in cases:
                with self.subTest(format=extension, case=label), closing(CanvasSession()) as canvas, \
                        patch.dict(os.environ, DOCVERS_NATIVE_HANGUL_WORKER=str(executable)):
                    self.fleet.workers.clear()
                    self.fleet.error = error
                    with self.assertRaises(PreviewError) as caught:
                        canvas.open(doc, "main", base, 1)
                    for expected in (path.name, reason, NATIVE_HANGUL_REQUIRED):
                        self.assertIn(expected, str(caught.exception))
                    self.assertIsNone(canvas.working)
                    self.assertFalse(any(worker.alive() for worker in self.fleet.workers))
                    self.assertEqual((path.read_bytes(), content(doc, base)), (original, original))
        self.assertEqual(self.frames, [])

    def test_duplicate_active_destination_keeps_the_owner_and_worker(self):
        for extension in FORMATS:
            with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                self.fleet.workers.clear()
                self.frames.clear()
                doc, base, path = self.document(extension)
                canvas.open(doc, "main", base, 1, generation=5)
                active_frame = canvas.page(number=2, generation=5, sequence=3)
                repeated = canvas.open(doc, "main", base, 1)
                worker, = self.fleet.workers
                self.assertEqual(worker.loads, [(extension, path.read_bytes())])
                self.assertEqual(self.frames, [worker, worker])
                self.assertEqual(repeated["page"], active_frame["page"])
                self.assertEqual((canvas.generation, canvas.edit_sequence), (5, 3))
                canvas.close(generation=5)
                self.assertFalse(worker.alive())

    def test_unsupported_source_never_starts_the_worker(self):
        for extension in FORMATS:
            for label, data in (("protected", synthetic(extension, protected=True)),
                                ("truncated", synthetic(extension)[:700])):
                with self.subTest(format=extension, case=label), \
                        self.assertRaisesRegex(PreviewError, "지원하지 않는 문서"):
                    PagedEditor(extension, data)
        self.assertEqual(self.fleet.workers, [])

    def test_lost_worker_reloads_natively_or_blocks_input_and_save(self):
        for extension in FORMATS:
            with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                self.fleet.workers.clear()
                self.fleet.error = None
                doc, base, path = self.document(extension)
                original = path.read_bytes()
                canvas.open(doc, "main", base, 1)
                self.fleet.workers[0].running = False
                canvas.page(number=1)
                self.assertEqual([worker.loads for worker in self.fleet.workers], [[(extension, original)]] * 2)

                self.fleet.workers[1].running = False
                self.fleet.error = BrokenPipeError()
                canvas.working.position = 1
                canvas.working.states.append(canvas.working.data)
                draft = {"target": {"id": 1}, "text": "synthetic"}
                for attempt in (lambda: canvas.page(number=1, text_edit=draft), lambda: canvas.save("synthetic", 1)):
                    with self.assertRaisesRegex(PreviewError, "종료"):
                        attempt()
                self.assertFalse(any(worker.alive() for worker in self.fleet.workers))
                self.assertEqual(detail(doc, "main")["branch"]["head_id"], base)
                self.assertEqual((path.read_bytes(), content(doc, base)), (original, original))

    def test_other_platforms_and_formats_keep_their_editing_path(self):
        self.assertFalse(hangul_worker.native_editing_required("docx"))
        with patch.object(hangul_worker, "sys", SimpleNamespace(platform="win32")):
            self.assertFalse(any(map(hangul_worker.native_editing_required, FORMATS)))
            with closing(PagedEditor("hwp", synthetic("hwp", protected=True))) as editor:
                self.assertFalse(editor.native_required or editor.hwp_shapes_allowed)
        self.assertEqual(self.fleet.workers, [])


if __name__ == "__main__":
    unittest.main()
