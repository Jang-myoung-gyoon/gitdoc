"""Draft frame protocol of the resident HWP/HWPX worker with a synthetic worker transport.

The worker process is replaced at ``NativeHangul.request``, so these checks cover what GitDoc
sends for a draft frame and which responses may reach the canvas. Real layout, composition and
save/reopen through rhwp and the macOS worker are checked in
``qa/engine_contracts/hangul_regressions/test_hangul_native_draft.py``.
"""

from copy import deepcopy
import unittest
from unittest.mock import Mock

from desktop.hangul_native import NativeHangul, draft_page_frame, hwp_id

WIDTH, HEIGHT = 4, 2
PIXELS = bytes(range(WIDTH * HEIGHT * 4))


def worker_frame(*, revision=3, generation=5, page=0, count=2, focus_page=None, **changes):
    focus_page = page if focus_page is None else focus_page
    frame = {
        "revision": revision, "generation": generation, "width": WIDTH, "height": HEIGHT,
        "geometry": {"schemaVersion": 1, "page": page, "pageCount": count,
                     "placement": {"pageIndex": page, "section": 0},
                     "tree": {"bbox": {"w": 400, "h": 200}}},
        "focus": {"page": focus_page, "x": 40, "y": 20, "height": 10},
        "caret": {"rects": [[40, 20, 40, 30]]}, "composition": None,
        "damage": {"pages": [page]}, "treeBuilds": 1, "timings": {"layoutMs": 1},
        "glyphs": [{"paragraph": 2, "text": "가X다", "first": 0, "last": 3,
                    "rows": [[0, 20, [0, 40], 10]], "boxes": [[0, [0, 0, 40, 20]]]}],
    }
    frame.update(changes)
    return frame


def resident_worker(*responses):
    worker = NativeHangul.__new__(NativeHangul)
    worker.calls = {}
    worker.request = Mock(side_effect=list(responses))
    return worker


class NativeDraftFrames(unittest.TestCase):
    def draft(self, worker, number=1, *, follow_caret=False):
        return worker.render_draft(number, 5, hwp_id(0, 2), "가나다", 1, 2, "X", [2, 2], [2, 2],
                                   None, follow_caret)

    def test_draft_request_is_bound_to_the_paragraph_generation_and_page(self):
        frame = worker_frame(page=1)
        worker = resident_worker((frame, b"", PIXELS))
        result, pixels = self.draft(worker, 2)
        self.assertIs(result, frame)
        self.assertEqual(pixels, PIXELS)
        worker.request.assert_called_once_with(
            "renderDraft", page=1, generation=5, section=0, paragraph=2, text="가나다", first=1, last=2,
            insert="X", selection=[2, 2], focus=[2, 2], composition=None, followCaret=False,
        )
        self.assertEqual(worker.calls, {"renderDraft": 1})
        self.assertIn("roundTripMs", result["timings"])

    def test_mismatched_or_rejected_drafts_never_reach_the_canvas(self):
        for label, response in (
            ("older generation", (worker_frame(generation=4), b"", PIXELS)),
            ("serialized package", (worker_frame(), b"PK", PIXELS)),
            ("pixels for rejected draft", (worker_frame(rejected=True), b"", PIXELS)),
            ("truncated pixels", (worker_frame(), b"", PIXELS[:-4])),
            ("other page", (worker_frame(page=1), b"", PIXELS)),
            ("unknown geometry schema", (worker_frame(geometry=dict(worker_frame()["geometry"], schemaVersion=2)),
                                         b"", PIXELS)),
        ):
            with self.subTest(case=label), self.assertRaises(ValueError):
                self.draft(resident_worker(response))
        rejected = resident_worker((worker_frame(rejected=True), b"", b""))
        self.assertIsNone(self.draft(rejected))
        self.assertEqual(rejected.calls, {"renderDraft": 1})

    def test_follow_caret_validates_the_page_that_holds_the_caret(self):
        frame = worker_frame(page=1, focus_page=1)
        self.assertIs(self.draft(resident_worker((frame, b"", PIXELS)), 1, follow_caret=True)[0], frame)
        with self.assertRaisesRegex(ValueError, "frame mismatch"):
            self.draft(resident_worker((deepcopy(frame), b"", PIXELS)), 1, follow_caret=False)

    def test_draft_page_projects_overlays_rows_and_damage_in_page_units(self):
        frame = worker_frame(page=1)
        page = draft_page_frame(frame, "/synthetic/frame.rgba", "edited", 5)
        self.assertEqual((page["edit_digest"], page["draft_generation"], page["page"], page["count"]),
                         ("edited", 5, 2, 2))
        self.assertEqual((page["width"], page["height"]), (300.0, 150.0))
        self.assertEqual(page["damage"], {"pages": [2]})
        self.assertEqual(page["body"], [{
            "id": hwp_id(0, 2), "text": "가X다", "fragment": [0, 3],
            "hangul_rows": [[0, 0.1, [0.0, 0.1], 0.05]],
            "glyph_boxes": [[0, [0.0, 0.0, 0.1, 0.1]]],
        }])
        native = page["native_frame"]
        self.assertEqual((native["path"], native["revision"], native["page"], native["worker_revision"]),
                         ("/synthetic/frame.rgba", "edited", 2, 3))
        self.assertEqual(native["caret"], {"rects": [[0.1, 0.1, 0.1, 0.15]]})
        self.assertIsNone(native["composition"])
        self.assertEqual(native["focus"], {"page": 2, "rect": [0.1, 0.1, 0.1, 0.15]})

        elsewhere = draft_page_frame(worker_frame(page=1, focus_page=0, damage={"fromPage": 1}),
                                     "/synthetic/frame.rgba", "edited", 6)
        self.assertEqual(elsewhere["native_frame"]["focus"], {"page": 1, "rect": None})
        self.assertEqual(elsewhere["damage"], {"from_page": 2})


if __name__ == "__main__":
    unittest.main()
