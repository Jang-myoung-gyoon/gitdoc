"""Measure the same synthetic kept-pair edit on the baseline and the candidate."""

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

from docx_confirmed_frame import ROOT, Run, command_output, decode, summarize

PHASES = ("open", "edit", "save", "reopen")


def measure(action, *, frame):
    import render_trace
    from preview import PreviewError

    render_trace.events(clear=True)
    started = time.perf_counter()
    result = None
    try:
        result = action()
        if frame:
            decode(result)
    except (OSError, ValueError, PreviewError) as error:
        row = {"error": str(error)}
        result = None
    else:
        row = {"ms": (time.perf_counter() - started) * 1000}
        if frame:
            row["backend"] = result.get("docx_layout_backend")
    row["events"] = render_trace.events(clear=True)
    return result, row


def sample(run, data, target, caret):
    from desktop.bridge import CanvasSession

    doc, base = run.register("keep-next", data)
    session = CanvasSession()
    phases = {}
    try:
        opened, phases["open"] = measure(lambda: session.open(doc, "main", base, 2), frame=True)
        if opened is None:
            return phases
        item = next((item for item in opened["objects"] if item["text"] == target), None)
        if item is None:
            phases["edit"] = {"error": "The target paragraph was absent from page 2.", "events": []}
            return phases
        edited, phases["edit"] = measure(
            lambda: session.page(number=2, operation="docx_text_break", target={"id": item["id"]},
                                 selection=[caret] * 2, value={"digest": opened["edit_digest"], "soft": True}),
            frame=True,
        )
        if edited is None:
            return phases
        saved, phases["save"] = measure(lambda: session.save("Synthetic kept pair", edited["page"]), frame=False)
        if saved is not None:
            _, phases["reopen"] = measure(lambda: session.open(doc, "main", saved["id"], edited["page"]),
                                         frame=True)
        return phases
    finally:
        session.close()


def report_phase(rows, phase):
    measured = [sample[phase] for sample in rows if phase in sample]
    events = [event for row in measured for event in row["events"]]
    office = [event for event in events if event.get("converter") == "soffice"]
    return {
        "ms": summarize([row.get("ms") for row in measured]),
        "errors": [row["error"] for row in measured if "error" in row],
        "rust_layout_calls": sum(event["name"] == "docx_rust_layout" for event in events),
        "rust_paint_calls": sum(event["name"] == "docx_rust_paint" for event in events),
        "libreofficekit_start_attempts": sum(event["name"] == "office_session_start" for event in events),
        "libreofficekit_export_calls": sum(event["reused"] for event in office),
        "soffice_attempts": sum(not event["reused"] for event in office),
        "soffice_successes": sum(not event["reused"] and event["ok"] for event in office),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    with tempfile.TemporaryDirectory(prefix="gitdoc-keep-next-qa-") as work:
        folder = Path(work)
        os.environ["DOCVERS_DB"] = str(folder / "unused.sqlite3")
        from font_policy import policy_key
        from test_docx_rust_layout import KEEP_CARET, KEEP_TARGET, keep_next_fixture

        data = keep_next_fixture()
        rows = [sample(Run(folder / str(index)), data, KEEP_TARGET, KEEP_CARET)
                for index in range(args.samples)]
        report = {
            "commit": command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"]),
            "platform": platform.platform(),
            "font_policy": policy_key(),
            "source_sha256": hashlib.sha256(data).hexdigest(),
            "scope": "Desktop bridge, including decoded frame. Display presentation is measured in the app.",
            "phases": {phase: report_phase(rows, phase) for phase in PHASES},
            "samples": rows,
        }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
