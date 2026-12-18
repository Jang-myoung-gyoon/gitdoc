import unittest

from qa.vm.hangul_display_check import check
from render_trace import hangul_display_verdict


EXPECTED = {1: {1: (10, 20), 2: (11, 21), 3: (11, 21)}}
ATTEMPT = "hangul_display_attempt"
RESULT = "hangul_display_result"
END = "hangul_display_end"


def frame_events(surface, frame, body, cursor):
    shared = dict(surface=surface, frame=frame, body_revision=body, cursor_revision=cursor)
    return [dict(name=ATTEMPT, **shared),
            dict(name=RESULT, result="presented", presented_time=frame + 0.25, **shared)]


def complete():
    return [
        *frame_events(1, 1, 10, 20),
        *frame_events(1, 2, 11, 21),
        *frame_events(1, 3, 11, 21),
        dict(name=END, surface=1, first_frame=1, last_frame=3),
    ]


class HangulDisplayTraceTest(unittest.TestCase):
    def test_complete_with_independent_revision_numbers_and_out_of_order_callbacks(self):
        first, before, second, after, last, final, end = complete()
        trace = [first, second, after, last, before, final, end]
        self.assertEqual(hangul_display_verdict(trace, EXPECTED), {
            "status": "pass", "presented": 3, "errors": [],
        })

    def assert_issue(self, events, reason, frame, presented=2, expected=EXPECTED):
        verdict = hangul_display_verdict(events, expected)
        self.assertEqual((verdict["status"], verdict["presented"]), ("fail", presented))
        self.assertIn({"reason": reason, "surface": 1, "frame": frame}, verdict["errors"])

    def test_missing_middle_and_final_results(self):
        trace = complete()
        self.assert_issue(trace[:3] + trace[4:], "missing-result", 2)
        self.assert_issue(trace[:5] + trace[6:], "missing-final-result", 3)

    def test_mixed_revisions_in_attempt_and_result(self):
        trace = complete()
        trace[2:4] = frame_events(1, 2, 11, 20)
        self.assert_issue(trace, "unexpected-presented-revisions", 2)

    def test_failure_and_duplicate_result_do_not_count(self):
        trace = complete()
        self.assert_issue(trace[:4] + [trace[3]] + trace[4:], "duplicate-result", 2)
        self.assert_issue(trace + [trace[3]], "event-after-end", 2)
        trace[3].update(result="failed", presented_time=None)
        self.assert_issue(trace, "display-failed", 2)

    def test_positive_platform_time_is_required(self):
        for time in (0, -1, float("inf"), float("nan"), None, True):
            with self.subTest(time=time):
                trace = complete()
                trace[3]["presented_time"] = time
                self.assert_issue(trace, "invalid-event", 2)

    def test_failure_reason_distinguishes_acquisition_and_callback(self):
        for reason in (
            "drawable-unavailable", "drawable-mismatch", "render-pass-unconfirmed", "drawable-not-presented",
            "invalid-presentation-time", "invalid-drawable-result", "presentation-time-unavailable",
        ):
            with self.subTest(reason=reason):
                trace = complete()
                trace[3]["failure_reason"] = reason
                self.assert_issue(trace, "invalid-event", 2)
                trace[3].update(result="failed", presented_time=None)
                self.assert_issue(trace, reason, 2)
        trace = complete()
        trace[3].update(result="failed", presented_time=None, failure_reason="unexpected")
        self.assert_issue(trace, "invalid-event", 2)
        trace[3].update(result="presented", presented_time=2.25, failure_reason=None)
        self.assertEqual(hangul_display_verdict(trace, EXPECTED)["status"], "pass")

    def test_platform_times_must_order_frames_on_the_same_surface(self):
        for timestamp in (1.25, 1.0):
            with self.subTest(timestamp=timestamp):
                trace = complete()
                trace[3]["presented_time"] = timestamp
                self.assert_issue(trace, "presentation-time-out-of-order", 2)

    def test_surface_b_result_cannot_cover_surface_a(self):
        trace = complete()
        surface_b = [*frame_events(2, 1, 11, 21), *frame_events(2, 2, 11, 21),
                     dict(name=END, surface=2, first_frame=1, last_frame=2)]
        self.assert_issue(trace[:3] + surface_b + trace[4:], "missing-result", 2,
                          presented=4, expected={**EXPECTED, 2: {1: (11, 21), 2: (11, 21)}})

    def test_missing_attempt_or_end_cannot_pass(self):
        trace = complete()
        self.assert_issue(trace[:2] + trace[3:], "missing-attempt", 2)
        self.assert_issue(trace[:-1], "missing-end", None, presented=3)

    def test_variants_accept_blink_but_reject_untracked_or_changed_metadata(self):
        expected = {1: {**EXPECTED[1], 2: frozenset({(11, 21), (11, None)})}}
        trace = complete()
        trace[2:4] = frame_events(1, 2, 11, None)
        self.assertEqual(hangul_display_verdict(trace, expected)["status"], "pass")
        trace[3]["cursor_revision"] = 21
        self.assert_issue(trace, "result-revisions-mismatch", 2, expected=expected)
        trace[2:4] = frame_events(1, 2, None, None)
        self.assert_issue(trace, "untracked-frame", 2, expected=expected)

    def test_enter_case_requires_a_visible_after_pair_on_the_same_surface(self):
        before = {"stage": "before-enter", "first_frame": 1, "last_frame": 1,
                  "allowed": [[10, 20]], "required": [[10, 20]]}
        after = {"stage": "after-enter", "first_frame": 2, "last_frame": 3,
                 "allowed": [[11, 21], [11, None]], "required": [[11, 21]]}
        plan = {"1": [before, after]}
        self.assertEqual(check(complete(), plan)["status"], "pass")
        trace = complete()
        trace[2:6] = [*frame_events(1, 2, 11, None), *frame_events(1, 3, 11, None)]
        verdict = check(trace, plan)
        self.assertEqual(verdict["status"], "fail")
        self.assertEqual(verdict["errors"][0]["reason"], "required-pair-not-presented")
        with self.assertRaises(ValueError):
            check(complete(), {"1": [before], "2": [dict(after, first_frame=1)]})


if __name__ == "__main__":
    unittest.main()
