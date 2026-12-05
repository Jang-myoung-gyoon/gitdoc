"""Compare four DOCX preview paths on the same synthetic input and database."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from docx_confirmed_frame import (
    DOCUMENTS, ROOT, Run, TARGET_P50_MS, TARGET_P95_MS, decode, environment, fixture,
    phase_report, spans, startup_probe, summarize, traced, verdict,
)

MODES = (
    ("baseline", False, "all"), ("reuse", True, "all"),
    ("merge", False, "merge"), ("both", True, "merge"),
)
PHASES = ("open", "previews", "confirmed", "save", "reopen")


def draft(frame, sequence, suffix):
    target = next(item for item in frame["objects"] if item.get("text"))
    return {"number": frame["page"], "revision": frame["edit_digest"], "sequence": sequence,
            "text_edit": {"target": {"id": target["id"]}, "text": f"{target['text']} {suffix}"}}


def contains(frame, edit):
    return any(item.get("text") == edit["text"] for item in frame["objects"])


def measure(samples, phase, call, *, decode_image=False, queued_at=None):
    result, elapsed, events = traced(call)
    samples[phase] = {"bridge_ms": elapsed, "events": events}
    if queued_at is not None:
        samples[phase]["from_input_ms"] = (time.perf_counter() - queued_at) * 1000
    if decode_image:
        samples[phase]["decode_ms"] = decode(result)
    return result


def burst(session, doc, base, page):
    from desktop.bridge import content

    rows = {}
    opened = measure(rows, "open", lambda: session.open(doc, "main", base, page, generation=1), decode_image=True)
    writer = session.working.writer
    process = writer.process if writer is not None else None
    profile_directory = Path(writer.session_directory.name) if process is not None else None
    snapshots = [draft(opened, index, f"edit {index}") for index in range(1, 4)]
    final = snapshots[-1]["text_edit"]
    # The first preview has entered execution while two newer snapshots are
    # queued. Confirm is already queued behind them and carries the last edit.
    queued_at = time.perf_counter()
    measure(rows, "previews", lambda: (session.previews(1, snapshots[:1]), session.previews(1, snapshots[1:])))
    frame = measure(rows, "confirmed", lambda: session.page(number=page, text_edit=final, generation=1, sequence=4),
                    decode_image=True, queued_at=queued_at)
    assert contains(frame, final)
    assert frame["dirty"]
    if process is not None:
        assert writer.process is process and process.poll() is None
    rows["confirmed"]["png_sha256"] = hashlib.sha256(Path(frame["image"]).read_bytes()).hexdigest()
    saved = measure(rows, "save", lambda: session.save("Synthetic burst", page, include_preview=True,
                                                      generation=1, sequence=5))
    assert saved["committed_frame"]["edit_digest"] == frame["edit_digest"]
    assert hashlib.sha256(content(doc, saved["id"])).hexdigest() == frame["edit_digest"]
    if process is not None:
        assert process.poll() is not None and not profile_directory.exists()
    reopened = measure(rows, "reopen", lambda: session.open(doc, "main", saved["id"], page, generation=2),
                       decode_image=True)
    assert contains(reopened, final) and reopened["edit_digest"] == frame["edit_digest"]
    assert hashlib.sha256(Path(reopened["image"]).read_bytes()).hexdigest() == rows["confirmed"]["png_sha256"]
    return rows


def regression(run, data, reuse):
    from desktop.bridge import CanvasSession

    doc_a, base_a = run.register("regression-a", data)
    doc_b, base_b = run.register("regression-b", fixture(2))
    session = CanvasSession()
    try:
        first = session.open(doc_a, "main", base_a, 1, generation=10)
        first_image = Path(first["image"])
        first_directory = Path(session.working.directory.name)
        first_writer = session.working.writer
        first_process = first_writer.process if first_writer is not None else None
        old = draft(first, 1, "previous session")
        second = session.open(doc_b, "main", base_b, 2, generation=11)
        assert not first_image.exists() and not first_directory.exists()
        if first_process is not None:
            assert first_process.poll() is not None
        snapshots = [draft(second, index, f"other document {index}") for index in range(1, 4)]
        session.previews(11, snapshots)
        # A direct save carries the final draft even if no confirmation ran.
        last = snapshots[-1]["text_edit"]
        saved_b = session.save("Synthetic direct save", 2, last, include_preview=True, generation=11, sequence=4)
        saved_frame = saved_b["committed_frame"]["edit_digest"]
        fresh = session.open(doc_a, "main", base_a, 1, generation=12)
        assert fresh["edit_digest"] == first["edit_digest"]
        expected = draft(fresh, 1, "after restart")["text_edit"]
        # Kill only this editor's test worker, after a successful initialization.
        writer = session.working.writer
        killed = writer is not None and writer.process is not None
        if killed:
            session_directory = Path(writer.session_directory.name)
            writer.process.kill()
            writer.process.wait()
        confirmed, _, events = traced(lambda: session.page(number=1, text_edit=expected, generation=12, sequence=1))
        assert contains(confirmed, expected)
        if not killed and writer is not None and writer.process is not None:
            # Opening against a warm cache delays process initialization until now.
            session_directory = Path(writer.session_directory.name)
            writer.process.kill()
            writer.process.wait()
            killed = True
            expected = draft(confirmed, 2, "after worker exit")["text_edit"]
            confirmed, _, events = traced(lambda: session.page(number=1, text_edit=expected, generation=12, sequence=2))
            assert contains(confirmed, expected)
        fallback = None
        if killed:
            assert spans(events, "office_session_fallback")
            assert any(event["ok"] and not event["reused"] for event in spans(events, "convert"))
            assert writer.process is None and not session_directory.exists()
            fallback = True
        session.previews(10, [old])
        session.close(generation=10)
        try:
            session.page(number=1, text_edit=old["text_edit"], generation=10)
        except ValueError:
            pass
        else:
            raise AssertionError("obsolete session changed the reopened editor")
        assert session.page(number=1, generation=12)["edit_digest"] == confirmed["edit_digest"]
        saved_a = session.save("Synthetic restart", 1, generation=12)
        other = session.open(doc_b, "main", saved_b["id"], 2, generation=13)
        assert contains(other, last) and other["edit_digest"] == saved_frame
        final = session.open(doc_a, "main", saved_a["id"], 1, generation=14)
        assert contains(final, expected)
        return {"confirm_and_save": True, "old_frame_disposed": True, "late_generation": True,
                "interleaved_documents": True,
                "reuse_fallback": fallback, "reuse_requested": reuse}
    finally:
        session.close()


def report(root, names, count, backends):
    from desktop.bridge import CanvasSession
    from pypdfium2 import PdfiumError
    import preview

    preview.CACHE = root / "startup"
    inputs = {name: fixture(DOCUMENTS[name]) for name in names}
    results = {"environment": environment(), "samples": count,
               "targets_ms": {"p50": TARGET_P50_MS, "p95": TARGET_P95_MS},
               "startup_ms": startup_probe(min(count, 3)), "modes": {}}
    for backend in backends:
        raster = {"side_effect": PdfiumError("forced fallback")} if backend == "fallback" else {"wraps": preview.pdfium_png}
        with patch.object(preview, "pdfium_png", **raster):
            for name, data in inputs.items():
                modes = results["modes"][f"{name}/{backend}"] = {}
                for mode, reuse, merge in MODES:
                    rows = []
                    with patch.dict(os.environ, {"GITDOC_DOCX_REUSE_WRITER": str(int(reuse)),
                                                 "GITDOC_DOCX_PREVIEWS": merge}):
                        for index in range(count):
                            run = Run(root / f"{backend}-{name}-{mode}-{index}")
                            doc, base = run.register("burst", data)
                            session = CanvasSession()
                            try:
                                rows.append(burst(session, doc, base, 2 if name == "multi" else 1))
                            finally:
                                session.close()
                        checks = regression(Run(root / f"{backend}-{name}-{mode}-regression"), data, reuse)
                    events = [event for row in rows for phase in PHASES for event in row[phase]["events"]]
                    phases = {phase: phase_report(rows, phase) for phase in PHASES}
                    confirmed = summarize([row["confirmed"]["from_input_ms"] + row["confirmed"]["decode_ms"]
                                           for row in rows])
                    phases["confirmed"]["input_to_confirmed_ms"] = confirmed
                    totals = {key: len(spans(events, key)) for key in
                              ("convert", "deck_preview", "preview_superseded", "office_session_fallback")}
                    totals["office_session_conversions"] = sum(
                        event["ok"] and event["reused"] for event in spans(events, "convert"))
                    totals["legacy_conversions"] = sum(not event["reused"] for event in spans(events, "convert"))
                    phases["previews"]["calls"] = len(spans(events, "deck_previews"))
                    totals["bridge_calls"] = sum(len(spans(events, event)) for event in
                                                 ("deck_open", "deck_previews", "deck_page", "deck_save"))
                    totals["executed_canvas_calls"] = count * 4 + totals["deck_preview"]
                    delta = {key: value - modes.get("baseline", {}).get("totals", totals)[key]
                             for key, value in totals.items()}
                    modes[mode] = {"fixture_sha256": hashlib.sha256(data).hexdigest(), "phases": phases,
                                   "regressions": checks, "totals": totals, "delta": delta,
                                   "confirmed_png_sha256": sorted({row["confirmed"]["png_sha256"] for row in rows}),
                                   "office_session_start_ms": summarize([event["ms"] for event in
                                                                        spans(events, "office_session_start")]),
                                   "verdict": verdict(confirmed),
                                   "target_gap_ms": {key: round(confirmed[key] - target, 1)
                                                     for key, target in results["targets_ms"].items()}}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--documents", nargs="+", choices=DOCUMENTS, default=list(DOCUMENTS))
    parser.add_argument("--backends", nargs="+", choices=("operating", "fallback"), default=["operating"])
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    if options.samples < 1:
        parser.error("--samples must be positive")
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="gitdoc-docx-reuse-") as folder:
        root = Path(folder)
        os.environ["DOCVERS_DB"] = str(root / "synthetic.sqlite3")
        os.environ.pop("GITDOC_RENDER_TRACE", None)
        options.output.write_text(json.dumps(report(root, options.documents, options.samples, options.backends),
                                             ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
