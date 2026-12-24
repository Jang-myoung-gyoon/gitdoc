"""Check a closed native Hangul display trace against an independent QA oracle."""

import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from render_trace import _DISPLAY_SCHEMAS, hangul_display_verdict


CASE = "editor.hangul.macos-display-completion"
FRAME_CARD = "d8c4adb1-ef65-5bcf-84d9-734aebef5939"


def check(entries, phase_plan):
    expected, required = {}, []
    enter_surfaces = set()
    for surface_id, phases in phase_plan.items():
        surface = int(surface_id)
        if surface <= 0 or str(surface) != surface_id or not phases:
            raise ValueError("invalid surface")
        frames = expected[surface] = {}
        before_enter = None
        for phase in phases:
            first, last = phase["first_frame"], phase["last_frame"]
            if type(first) is not int or type(last) is not int or first != len(frames) + 1 or last < first:
                raise ValueError("phase bounds must be contiguous from frame 1")
            allowed = frozenset(tuple(pair) for pair in phase["allowed"])
            must_display = frozenset(tuple(pair) for pair in phase.get("required", []))
            if not allowed or not must_display <= allowed:
                raise ValueError("required revisions must be in the phase's allowed pairs")
            stage = phase.get("stage")
            if stage is not None:
                if not must_display or any(cursor is None for _, cursor in must_display):
                    raise ValueError("Enter phases require visible cursors")
                bodies = {body for body, _ in must_display}
                if stage == "before-enter" and before_enter is None:
                    before_enter = bodies
                elif (stage == "after-enter" and before_enter is not None
                      and surface not in enter_surfaces and bodies.isdisjoint(before_enter)):
                    enter_surfaces.add(surface)
                else:
                    raise ValueError("Enter phases must be ordered with different body revisions")
            for frame in range(first, last + 1):
                frames[frame] = allowed
            required.append((surface, first, last, must_display))
    if not enter_surfaces:
        raise ValueError("a surface must contain both Enter phases")
    # A dedicated evidence file accepts only the three public record shapes.
    # Unexpected data fails the case without echoing any input strings.
    if any(
        not isinstance(event, dict)
        or not isinstance(event.get("name"), str)
        or event["name"] not in _DISPLAY_SCHEMAS
        for event in entries
    ):
        raise ValueError("unexpected record in dedicated QA capture")

    verdict = hangul_display_verdict(entries, expected)
    if verdict["status"] == "pass":
        displayed = {
            (event["surface"], event["frame"]): (event["body_revision"], event["cursor_revision"])
            for event in entries if event["name"] == "hangul_display_result"
        }
        for surface, first, last, pairs in required:
            seen = {displayed[surface, frame] for frame in range(first, last + 1)}
            if pairs - seen:
                verdict["errors"].append({
                    "reason": "required-pair-not-presented", "surface": surface,
                    "first_frame": first, "last_frame": last,
                })
        if verdict["errors"]:
            verdict["status"] = "fail"
    return verdict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("phase_plan", type=Path)
    args = parser.parse_args()
    try:
        entries = [json.loads(line) for line in args.trace.read_text(encoding="utf-8").splitlines()]
        plan = json.loads(args.phase_plan.read_text(encoding="utf-8"))
        result = check(entries, plan["surfaces"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        result = {"status": "fail", "presented": 0, "errors": [{"reason": "invalid-capture-or-phase-plan"}]}
    print(json.dumps({"case": CASE, "frame_card": FRAME_CARD, **result}))
    return int(result["status"] != "pass")


if __name__ == "__main__":
    sys.exit(main())
