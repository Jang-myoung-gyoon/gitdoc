"""Content-free timing events for the document edit -> frame path.

Every event carries only a request ID, an event name, a duration in
milliseconds, a wall-clock end time and small scalar fields such as the file
extension, cache hit, raster backend or a short edit-version prefix. Paths,
text and document bytes are never recorded.

Events are kept in a bounded in-memory log. When ``GITDOC_RENDER_TRACE`` names
a file, each event is also appended there as one JSON line, so the desktop
shell (which writes to the same file) and the Python bridge share one
timeline keyed by ``request`` and ``version``.
"""

import contextvars
import itertools
import json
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
