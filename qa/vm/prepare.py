"""Prepare the browser print case in a disposable GitDoc VM job.

Run with the guest Python as prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON.
The viewer must use the same DOCVERS_DB (default: artifacts/workspace.sqlite).
"""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[2]
CASE = "web.viewer.print"


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def prepare_print(job, db_path):
    # The browser QA fixture helpers import the store, which reads DOCVERS_DB at import time.
    os.environ["DOCVERS_DB"] = str(db_path)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    from browser_scroll_fixtures import generate_pair, make_hwp, make_pdf, make_print_sheet, seed_pair
    from store import database, initialize

    inputs = job_path(job, "inputs/web-viewer-print")
    inputs.mkdir(parents=True, exist_ok=True)
    specs = (
        ("pdf", "Print QA PDF", lambda *args: make_pdf(*args, for_print=True)),
        ("hwp", "Print QA HWP", make_hwp),
        ("xlsx", "Print QA workbook", make_print_sheet),
        ("pdf", "Print QA unsupported", lambda *args: make_pdf(*args, for_print=True)),
    )
    documents = {}
    with TemporaryDirectory(dir=inputs) as staging:
        # Finish all external conversions before changing the guest's workspace.
        generated = [generate_pair(Path(staging), suffix, make, title) for suffix, title, make in specs]
        initialize()
        for (_, title, _), (a, b, _) in zip(specs, generated, strict=True):
            paths = a, b
            for source in paths:
                source.replace(inputs / source.name)
            base, compare, target = seed_pair(*(inputs / source.name for source in paths), title)
            documents[title] = {"a": base, "compare": compare, "b": target,
                                "files": [str((inputs / source.name).relative_to(job)) for source in paths]}

    unsupported = documents.pop("Print QA unsupported")["a"]
    version = int(unsupported.rsplit("=", 1)[1])
    with database(write=True) as db:
        db.execute("UPDATE versions SET extension = 'unsupported' WHERE id = ?", (version,))

    pdf = documents["Print QA PDF"]
    hwp = documents["Print QA HWP"]
    sheet = documents["Print QA workbook"]
    page, version = pdf["b"].split("?version=")
    failure_request = f"{page}/versions/{version}/preview/6.png?print=1"
    return {
        "pdf-output": {**pdf, "pages": 8, "default_size_pt": [480, 700], "page_6_size_pt": [700, 480],
                       "markers": "PDF {A|B} PAGE {1..8} {START|END}"},
        "hwp-output": {**hwp, "pages": 8, "markers": "HWP {A|B} PAGE {1..8} {START|END}"},
        "xlsx-output": {**sheet, "pages": 2, "range": "A1:H40", "paper": "A4 landscape", "margin_mm": 15,
                        "fit_to_width": 1, "break_after_row": 20,
                        "included_by_page": [["B PRINT START"], ["B PRINT NEXT", "B END"]],
                        "excluded": "B EXCLUDED"},
        "compare-version": {"pdf": pdf["compare"], "hwp": hwp["compare"]},
        "controls-and-cancel": {"route": pdf["b"], "viewport_widths": [1280, 375], "start_page": 4},
        "errors": {"unsupported": unsupported, "render_failure": pdf["b"], "request": failure_request,
                   "http_status": 422, "safari_console_action": "inputs/print-page-six-failure.js",
                   "safari_restore_action": "restoreGitDocPrintPageSix()"},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    candidate = json.loads(args.request.read_text(encoding="utf-8"))["candidate"]
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")

    db_path = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    manifest = job_path(job, "evidence/prepared-fixtures.json")
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if (previous["candidate"], previous["database"], previous["status"]) == (
            candidate, db_path.relative_to(job).as_posix(), "prepared"
        ) and db_path.is_file():
            return
        raise ValueError("The QA job already has a mismatched fixture manifest")

    evidence = prepare_print(job, db_path)
    script = job_path(job, evidence["errors"]["safari_console_action"])
    request = evidence["errors"]["request"]
    script.write_text(Path(__file__).with_name("print-page-six-failure.js").read_text(encoding="utf-8")
                      .replace("PRINT_PAGE_REQUEST", json.dumps(request)), encoding="utf-8")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary = job_path(job, "evidence/prepared-fixtures.json.tmp")
    temporary.write_text(json.dumps({"candidate": candidate, "status": "prepared",
                                     "database": db_path.relative_to(job).as_posix(),
                                     "cases": {CASE: evidence}}, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest)


if __name__ == "__main__":
    main()
