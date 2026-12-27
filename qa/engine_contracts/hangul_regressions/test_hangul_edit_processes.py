"""Start HWP/HWPX body editing with real worker processes before the first input."""

from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from blank_documents import blank_hangul
from desktop import paged_editor
from desktop.bridge import CanvasSession, content, detail, register
from desktop.hangul_native import NativeHangul, native_worker
from gitdoc.adapters.documents import hangul_worker
from preview import PreviewError
from qa.engine_contracts.document_repository import document_repository
from qa.engine_contracts.hangul_regressions.test_hangul_native_draft import make_fixtures
import store
from test_hangul_edit_entry import FORMATS, synthetic


class EditEntry(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.workers = []
        self.enterContext(patch.dict(os.environ, DOCVERS_REQUIRE_NATIVE_HANGUL="1"))
        self.enterContext(patch.object(paged_editor, "NativeHangul", self.start))
        self.enterContext(patch.object(store, "DATABASE", self.folder / "synthetic.sqlite3"))
        self.enterContext(document_repository())

    def start(self, executable):
        worker = NativeHangul(executable)
        self.workers.append(worker)
        return worker

    def add(self, path):
        doc = register(str(path), path.name)
        return doc, detail(doc, "main")["branch"]["head_id"]


@unittest.skipUnless(sys.platform == "darwin", "the native Hangul worker runs on macOS")
class UnavailableWorkers(EditEntry):
    def test_process_failures_keep_the_document_out_of_the_canvas(self):
        def script(name, body, mode=0o700):
            path = self.folder / name
            path.write_bytes(body)
            path.chmod(mode)
            return path

        cases = (
            ("missing", self.folder / "missing", "찾을 수 없습니다", 0),
            ("not executable", script("blocked", b"#!/bin/sh\n", 0o600), "실행 권한", 0),
            ("damaged", script("damaged", b"\xcf\xfa\xed\xfe" + bytes(64)), "실행할 수 없습니다", 0),
            ("exited", script("exited", b"#!/bin/sh\nexit 0\n"), "종료", 1),
            ("silent", script("silent", b"#!/bin/sh\nexec sleep 60\n"), "제한 시간", 1),
        )
        for extension in FORMATS:
            path = self.folder / f"synthetic.{extension}"
            path.write_bytes(synthetic(extension))
            before = path.read_bytes(), path.stat().st_mtime_ns
            with patch("uploads.extract_for_version", return_value=("", "")):
                doc, base = self.add(path)
            for label, executable, reason, started in cases:
                self.workers.clear()
                with self.subTest(format=extension, case=label), closing(CanvasSession()) as canvas, \
                        patch.object(hangul_worker, "REQUEST_TIMEOUT", .5), \
                        patch.dict(os.environ, DOCVERS_NATIVE_HANGUL_WORKER=str(executable)):
                    with self.assertRaisesRegex(PreviewError, reason):
                        canvas.open(doc, "main", base, 1)
                    self.assertIsNone(canvas.working)
                    self.assertEqual(len(self.workers), started)
                    self.assertFalse(any(worker.alive() for worker in self.workers))
                    self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
                    self.assertEqual(content(doc, base), before[0])


@unittest.skipUnless(native_worker() and os.environ.get("DOCVERS_RHWP"),
                     "requires the macOS native Hangul worker and rhwp v0.9.0")
class ResidentEntry(EditEntry):
    def test_first_frame_input_save_and_reopen_share_the_opened_session(self):
        store.set_desktop_review(False)
        fixtures, original, _ = make_fixtures(self.folder, os.environ["DOCVERS_RHWP"])
        for path in fixtures:
            with self.subTest(format=path.suffix), closing(CanvasSession()) as canvas:
                self.workers.clear()
                source = path.read_bytes()
                digest = sha256(source).hexdigest()
                doc, base = self.add(path)
                opened = canvas.open(doc, "main", base, 1)

                worker, = self.workers
                self.assertTrue(worker.alive())
                self.assertEqual((worker.calls["open"], worker.digest), (1, digest))
                self.assertEqual(opened["native_frame"]["revision"], digest)
                self.assertEqual(opened["native_frame"]["calls"]["open"], 1)
                self.assertGreater(Path(opened["native_frame"]["path"]).stat().st_size, 0)
                repeated = canvas.open(doc, "main", base, 1)
                self.assertEqual(repeated["native_frame"], opened["native_frame"])
                self.assertEqual(self.workers, [worker])

                texts = [item["text"] for item in opened["objects"]]
                target = next(item["id"] for item in opened["objects"] if item["text"] == original)
                edited = canvas.page(number=1, text_edit={
                    "target": {"id": target}, "text": original + " ENTRY",
                    "hangul_replacement": [len(original)] * 2,
                })
                self.assertEqual(edited["text_backend"], "native-rhwp")
                saved = canvas.save("Synthetic edit entry", 1)
                self.assertEqual(self.workers, [worker])
                self.assertEqual(worker.calls["open"], 1)

                reopened = canvas.open(doc, "main", saved["id"], 1)
                self.assertEqual([item["text"] for item in reopened["objects"]],
                                 [text + " ENTRY" if text == original else text for text in texts])
                self.assertEqual(len(self.workers), 2)
                self.assertEqual(self.workers[1].calls["open"], 1)
                self.assertFalse(worker.alive())
                self.assertEqual((path.read_bytes(), content(doc, base)), (source, source))

    def test_first_input_and_enter_in_a_blank_document_stay_in_the_worker(self):
        store.set_desktop_review(False)
        for extension in FORMATS:
            with self.subTest(format=extension), closing(CanvasSession()) as canvas:
                self.workers.clear()
                path = self.folder / f"blank.{extension}"
                source = blank_hangul(extension)
                path.write_bytes(source)
                doc, base = self.add(path)
                opened = canvas.open(doc, "main", base, 1)
                worker, = self.workers
                first, = opened["objects"]
                self.assertEqual(first["text"], "")
                self.assertTrue(first["native_body"])
                pending_text = "첫 입력 A12"
                with patch.object(paged_editor.PagedEditor, "split_paragraph",
                                  side_effect=AssertionError("Enter used the compatibility editor")):
                    split = canvas.page(
                        number=1, operation="hangul_text_break", target={"id": first["id"]},
                        value={"digest": opened["edit_digest"]}, selection=[len(pending_text)] * 2,
                        text_edit={"target": {"id": first["id"]}, "text": pending_text,
                                   "hangul_replacement": [0, 0]},
                    )
                self.assertEqual((split["text_backend"], split["break_backend"], split["break_render_backend"]),
                                 ("native-rhwp",) * 3)
                self.assertEqual(split["native_frame"]["revision"], split["edit_digest"])
                self.assertEqual(split["hangul_selection"], [0, 0])
                self.assertEqual([obj["text"] for obj in split["objects"]], [pending_text, ""])
                typed = canvas.page(number=1, text_edit={"target": split["selected"], "text": "다음 B34",
                                                         "hangul_replacement": [0, 0]})
                self.assertEqual(typed["text_backend"], "native-rhwp")
                saved = canvas.save("Synthetic blank document", 1)
                self.assertEqual(self.workers, [worker])
                self.assertEqual({op: worker.calls[op] for op in ("open", "text", "paragraphBreak")},
                                 {"open": 1, "text": 2, "paragraphBreak": 1})
                reopened = canvas.open(doc, "main", saved["id"], 1)
                self.assertEqual([obj["text"] for obj in reopened["objects"]], [pending_text, "다음 B34"])
                self.assertEqual(len(self.workers), 2)
                self.assertEqual(self.workers[1].calls["open"], 1)
                self.assertEqual((path.read_bytes(), content(doc, base)), (source, source))


if __name__ == "__main__":
    unittest.main()
