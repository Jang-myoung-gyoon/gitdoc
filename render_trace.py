"""Content-free timing events and a verifier for native display evidence.

Every event carries only a request ID, an event name, a duration in
milliseconds, a wall-clock end time and small scalar fields such as the file
extension, cache hit, raster backend or a short edit-version prefix. Paths,
text and document bytes are never recorded.

Events are kept in a bounded in-memory log. When ``GITDOC_RENDER_TRACE`` names
a file, each event is also appended there as one JSON line, so the desktop
shell (which writes to the same file) and the Python bridge share one
timeline keyed by ``request`` and ``version``.

The opt-in macOS Hangul QA renderer writes a separate drawable observation.
"""

import contextvars
import itertools
import json
import math
import os
import time
from collections import deque
from contextlib import contextmanager
from threading import Lock

ENVIRONMENT = "GITDOC_RENDER_TRACE"
EVENTS = deque(maxlen=4096)
LOCK = Lock()
SCALARS = (bool, int, float, str, type(None))
_REQUEST = contextvars.ContextVar("gitdoc_render_request", default=None)
_COUNTER = itertools.count(1)


def wall_ms():
    return time.time() * 1000


def version(digest):
    """Short edit-version label derived from the document digest."""
    return digest[:12] if isinstance(digest, str) else None


def current_request():
    return _REQUEST.get()


def record(name, ms, **fields):
    event = {"request": _REQUEST.get(), "name": name, "ms": round(ms, 3), "end_wall_ms": round(wall_ms(), 3)}
    event.update({key: value for key, value in fields.items()
                  if isinstance(value, SCALARS) and not (isinstance(value, str) and len(value) > 80)})
    with LOCK:
        EVENTS.append(event)
        path = os.environ.get(ENVIRONMENT)
        if path:
            try:
                with open(path, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError:
                pass
    return event


@contextmanager
def span(name, **fields):
    """Time a block; the yielded dict may be updated with more scalar fields."""
    details = dict(fields)
    started, ok = time.perf_counter(), False
    try:
        yield details
        ok = True
    finally:
        record(name, (time.perf_counter() - started) * 1000, ok=ok, **details)


@contextmanager
def request(operation, **fields):
    """Start a request so nested spans share its ID; ends with the request event."""
    identity = f"{os.getpid()}-{next(_COUNTER)}"
    token = _REQUEST.set(identity)
    try:
        with span(operation, **fields) as details:
            yield details
    finally:
        _REQUEST.reset(token)


def events(clear=False):
    with LOCK:
        entries = list(EVENTS)
        if clear:
            EVENTS.clear()
    return entries


def _positive_integer(value):
    return type(value) is int and value > 0


def _display_pair(event):
    body, cursor = event["body_revision"], event["cursor_revision"]
    if body is None and cursor is None:
        return None, None
    if not _positive_integer(body) or (cursor is not None and not _positive_integer(cursor)):
        raise ValueError("invalid display revision")
    return body, cursor


def _display_result(event):
    timestamp = event["presented_time"]
    if event["result"] == "presented":
        if (type(timestamp) in (int, float) and 0 < timestamp < math.inf
                and event.get("failure_reason") is None):
            return "presented"
    if event["result"] == "failed" and timestamp is None:
        if "failure_reason" not in event:
            return "display-failed"
        reason = event["failure_reason"]
        if reason in (
            "drawable-unavailable", "drawable-mismatch", "render-pass-unconfirmed", "drawable-not-presented",
            "invalid-presentation-time", "invalid-drawable-result", "presentation-time-unavailable",
        ):
            return reason
    raise ValueError("invalid platform display result")


_DISPLAY_FIELDS = {"name", "surface"}
_DISPLAY_FRAME_FIELDS = _DISPLAY_FIELDS | {"frame", "body_revision", "cursor_revision"}
_DISPLAY_SCHEMAS = {
    "hangul_display_attempt": _DISPLAY_FRAME_FIELDS,
    "hangul_display_result": _DISPLAY_FRAME_FIELDS | {"result", "presented_time"},
    "hangul_display_end": _DISPLAY_FIELDS | {"first_frame", "last_frame"},
}


def hangul_display_verdict(entries, expected):
    """Verify a closed Metal observation against independently expected pairs.

    ``expected`` maps surface numbers to {frame: (body_revision, cursor_revision)}.
    A frame may also specify a frozenset of allowed pairs, for example when a
    caret may blink or either of two complete states can appear during reflow.
    Cursor revision may be None for a frame with no cursor. The expected pairs
    are independent of the records being checked. Timing events carry no proof.
    """
    if not expected or any(not _positive_integer(surface) or not frames for surface, frames in expected.items()):
        raise ValueError("expected display evidence is empty or has an invalid surface")
    allowed = {}
    for surface, frames in expected.items():
        if any(not _positive_integer(frame) for frame in frames) or sorted(frames) != list(range(1, len(frames) + 1)):
            raise ValueError("expected frames must be contiguous from 1")
        for frame, pairs in frames.items():
            if not isinstance(pairs, frozenset):
                pairs = frozenset([tuple(pairs)])
            if not pairs or any(
                _display_pair({"body_revision": body, "cursor_revision": cursor})[0] is None
                for body, cursor in pairs
            ):
                raise ValueError("expected frame must have a tracked body revision")
            allowed[surface, frame] = pairs

    attempts, results, ends, last_attempt = {}, {}, {}, {}
    errors = []
    invalid_frames = set()

    def issue(reason, surface=None, frame=None):
        errors.append({"reason": reason, "surface": surface, "frame": frame})
        if frame is not None:
            invalid_frames.add((surface, frame))

    for event in entries:
        if not isinstance(event, dict):
            issue("invalid-event")
            continue
        name = event.get("name")
        if not isinstance(name, str):
            issue("invalid-event")
            continue
        if name not in _DISPLAY_SCHEMAS:
            continue
        surface = event.get("surface")
        fields = set(event)
        if name == "hangul_display_result":
            fields.discard("failure_reason")
        if fields != _DISPLAY_SCHEMAS[name] or not _positive_integer(surface):
            issue("invalid-event")
            continue
        if surface in ends:
            frame = event.get("frame")
            issue("event-after-end", surface, frame if _positive_integer(frame) else None)
            continue
        if name == "hangul_display_end":
            first, last = event["first_frame"], event["last_frame"]
            if not _positive_integer(first) or first != 1 or not _positive_integer(last):
                issue("invalid-bounds", surface)
            else:
                ends[surface] = last
            continue
        frame = event["frame"]
        if not _positive_integer(frame):
            issue("invalid-event", surface)
            continue
        key = surface, frame
        try:
            pair = _display_pair(event)
            if pair[0] is None:
                issue("untracked-frame", surface, frame)
            if name == "hangul_display_attempt":
                if frame <= last_attempt.get(surface, 0) and key not in attempts:
                    issue("attempt-out-of-order", surface, frame)
                last_attempt[surface] = max(frame, last_attempt.get(surface, 0))
                attempts.setdefault(key, []).append(pair)
            else:
                if key not in attempts:
                    issue("result-before-attempt", surface, frame)
                results.setdefault(key, []).append((pair, _display_result(event), event["presented_time"]))
        except ValueError:
            issue("invalid-event", surface, frame)

    keys = allowed.keys()
    for surface, frame in sorted((attempts.keys() | results.keys()) - keys):
        issue("unexpected-frame", surface, frame)
    for surface, last in sorted(ends.items()):
        if surface not in expected:
            issue("unexpected-surface", surface)
        elif last != len(expected[surface]):
            issue("bounds-mismatch", surface)
    for surface in sorted(expected.keys() - ends.keys()):
        issue("missing-end", surface)

    presented = 0
    last_presented_time = {}
    for surface, frame in sorted(keys):
        key = surface, frame
        want = allowed[key]
        submitted = attempts.get(key, [])
        observed = results.get(key, [])
        if not submitted:
            issue("missing-attempt", surface, frame)
        elif len(submitted) != 1:
            issue("duplicate-attempt", surface, frame)
        if any(pair not in want for pair in submitted):
            issue("unexpected-attempt-revisions", surface, frame)
        if not observed:
            reason = "missing-final-result" if frame == ends.get(surface) else "missing-result"
            issue(reason, surface, frame)
        elif len(observed) != 1:
            issue("duplicate-result", surface, frame)
        for pair, outcome, _ in observed:
            if pair not in want:
                issue("unexpected-presented-revisions", surface, frame)
            if submitted and pair != submitted[0]:
                issue("result-revisions-mismatch", surface, frame)
            if outcome != "presented":
                issue(outcome, surface, frame)
        if key not in invalid_frames:
            timestamp = observed[0][2]
            # Callback delivery can be reordered. The platform's actual display
            # times must still establish frame order on each surface.
            if timestamp <= last_presented_time.get(surface, 0):
                issue("presentation-time-out-of-order", surface, frame)
            else:
                last_presented_time[surface] = timestamp
                presented += 1

    return {"status": "pass" if not errors else "fail", "presented": presented, "errors": errors}
