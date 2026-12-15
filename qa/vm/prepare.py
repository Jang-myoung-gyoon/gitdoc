"""Prepare synthetic DOCX inputs in a disposable GitDoc VM job."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
RECEIPT = "evidence/prepared-fixtures.json"
NATIVE = "desktop.docx.tracking-native-input"
CONVERTER = "desktop.docx.tracking-converter-fallback"
FALLBACK = "desktop.docx.tracking-fallback."
SHARED_CASES = (
    "web.docx.preview-open",
    "web.docx.preview-page-2",
    "web.docx.pdf-download",
    "web.docx.compare-page-3",
    "desktop.docx.shared-pdf-native-ui",
)
TABLE_EXPORT = "export.docx.table-writer-output"


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configure_workspace(database):
    os.environ["DOCVERS_DB"] = str(database)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    import store

    if store.DATABASE != database:
        raise ValueError("Product store must use the job database")


def requested_cases(request):
    entries = request.get("case_ids", request.get("cases", []))
    if not isinstance(entries, list):
        raise ValueError("The product QA request must list its case IDs")
    cases = set()
    for entry in entries:
        case = entry.get("id", entry.get("case_id")) if isinstance(entry, dict) else entry
        if not isinstance(case, str) or not case.strip():
            raise ValueError("Expected a case ID for each requested case")
        cases.add(case.partition(":")[0].partition(" · ")[0].strip())
    return cases


def stage_source(job, relative, data):
    source = job_path(job, relative)
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        source.write_bytes(data)
    if source.read_bytes() != data:
        raise ValueError(f"Synthetic fixture differs from the expected bytes: {relative}")
    return source


def register_original(job, relative, title, data):
    from desktop import bridge

    source = stage_source(job, relative, data)
    existing = [row["id"] for row in bridge.library(title) if row["title"] == title]
    if len(existing) > 1:
        raise ValueError(f"Duplicate synthetic documents: {title}")
    doc = existing[0] if existing else bridge.register(source, title)
    versions = bridge.detail(doc, "main")["versions"]
    base = next(row for row in versions if row["number"] == 1)
    if base["filename"] != source.name or bridge.content(doc, base["id"]) != data:
        raise ValueError(f"Synthetic original differs from the expected input: {relative}")
    return {
        "file": relative, "title": title, "document_id": doc, "branch": "main",
        "base_version_id": base["id"], "sha256": sha256(data).hexdigest(),
    }


def prepare_tracking(job):
    from xml.etree import ElementTree as ET

    from test_docx_rust_layout import (
        ABOVE, BELOW, TRACKING_TARGET, W, WORD_PART, fixed_package, members, tracking_fixture,
    )

    def stage(name, spacing, width=5300, *, ligature=False):
        data = tracking_fixture(spacing, width=width)
        target = TRACKING_TARGET
        if ligature:
            target = "office 한글"
            parts = members(data)
            root = ET.fromstring(parts[WORD_PART])
            run = root.find(W + "body")[1].find(W + "r")
            run.find(W + "t").text = target
            fonts = run.find(f"{W}rPr/{W}rFonts")
            for attribute in ("ascii", "hAnsi", "eastAsia"):
                fonts.set(W + attribute, "Times New Roman")
            parts[WORD_PART] = ET.tostring(root, encoding="utf-8")
            data = fixed_package(parts)

        return {
            **register_original(job, f"inputs/docx-tracking/{name}.docx", f"DOCX Tracking QA · {name}", data),
            "spacing_twip": spacing, "page_width_twip": width, "target_text": target,
        }

    native = []
    for spacing in (0, 20, 60):
        lines = (["MMMM AAAA 한글", "한글 Wrap"] if spacing == 60
                 else ["MMMM AAAA 한글 한글", "Wrap"])
        native.append({**stage(f"spacing-{spacing}", spacing), "expected_lines": lines})

    controls = {
        "negative": stage("negative", -20),
        "over-limit": stage("over-limit", 61),
        "hangul-boundary": stage("hangul-boundary", 60, 5500),
        "ligature": stage("ligature", 20, ligature=True),
    }
    return {
        NATIVE: {
            "fixtures": native, "protected_text": [ABOVE, BELOW],
            "edit": {
                "fixture": "spacing-60",
                "selection": [TRACKING_TARGET.index("Wrap"), len(TRACKING_TARGET)],
                "replacement": "Edit",
                "expected_text": TRACKING_TARGET.replace("Wrap", "Edit"),
            },
            "input_recipe": "qa/vm/README.md#native-input",
        },
        CONVERTER: {
            "fixtures": list(controls.values()),
            "input_recipe": "qa/vm/README.md#compatibility-preview",
        },
        **{
            FALLBACK + name: {
                **fixture,
                "action": {"script": "qa/vm/check_docx_fallback.py", "args": ["<job_dir>", name]},
                "evidence": f"evidence/docx-tracking/{name}/result.json",
            }
            for name, fixture in controls.items() if name != "negative"
        },
        FALLBACK + "negative": {
            **controls["negative"],
            "action": {"script": "qa/vm/check_docx_fallback.py", "args": ["<job_dir>", "negative", "--body-edit-only"]},
            "input_recipe": "qa/vm/README.md#negative-bridge-edit-retry",
            "evidence": "evidence/docx-tracking/negative/body-edit-result.json",
        },
    }


def seed_comparison_target(job, original, data):
    from desktop import bridge
    from gitdoc.bootstrap import save_proposal
    from uploads import load_local_file

    source = stage_source(job, "inputs/docx-preview/revised.docx", data)
    doc, base = original["document_id"], original["base_version_id"]
    branch = "qa-target"
    if not any(row["name"] == branch for row in bridge.detail(doc, "main")["branches"]):
        bridge.create_branch(doc, branch, base)
    detail = bridge.detail(doc, branch)
    revisions = [row for row in detail["versions"] if row["id"] != base]
    if not revisions and detail["branch"]["head_id"] == base:
        target = save_proposal(doc, branch, base, load_local_file(source), "Change Tail two to Tail new")
        bridge.review(doc, target, "approve", base)
    elif len(revisions) == 1:
        row = revisions[0]
        target = row["id"]
        if row["base_id"] != base or row["filename"] != source.name or bridge.content(doc, target) != data:
            raise ValueError("Unexpected existing revision on synthetic qa-target")
        if row["status"] == "pending" and detail["branch"]["head_id"] == base:
            bridge.review(doc, target, "approve", base)
    else:
        raise ValueError("Unexpected history on synthetic qa-target")
    if bridge.detail(doc, branch)["branch"]["head_id"] != target:
        raise ValueError("Expected the synthetic revision at qa-target HEAD")
    return {"file": source.relative_to(job).as_posix(), "branch": branch,
            "target_version_id": target, "sha256": sha256(data).hexdigest()}


def prepare_shared(job, requested):
    from desktop_link import desktop_url, document_path
    from test_docx_rust_layout import ABOVE, BELOW, TARGET, WORD_PART, fixed_package, keep_next_fixture, members

    shared = keep_next_fixture()
    initial = register_original(job, "inputs/docx-preview/shared.docx", "DOCX Preview QA · shared", shared)
    job_path(job, "evidence/docx-preview").mkdir(parents=True, exist_ok=True)
    doc, base = initial["document_id"], initial["base_version_id"]
    version_path = document_path(doc, branch="main", version=base)
    preview_path = f"/documents/{doc}/versions/{base}/preview"
    page_2 = ["Before heading", "Heading", TARGET]
    open_case, next_case, pdf_case, compare_case, native_case = SHARED_CASES
    entries = {
        open_case: {"browser_path": version_path, "expected_page": 1,
                    "expected_lines": [ABOVE, "Protected second line", "Protected end"],
                    "input_recipe": "qa/vm/README.md#browser-preview"},
        next_case: {"browser_path": version_path, "expected_page": 2, "expected_lines": page_2,
                    "expected_run": {"text": "Target 123", "color": "#8C2020"},
                    "input_recipe": "qa/vm/README.md#browser-preview"},
        pdf_case: {"browser_path": preview_path + "/export.pdf",
                   "downloaded_pdf": "evidence/docx-preview/browser.pdf",
                   "reference_pdf": "evidence/docx-preview/mcp.pdf",
                   "input_recipe": "qa/vm/README.md#browser-pdf-download"},
        native_case: {"desktop_url": desktop_url(version_path), "expected_page": 2,
                      "expected_lines": page_2, "saved_pdf": "evidence/docx-preview/native.pdf",
                      "input_recipe": "qa/vm/README.md#native-pdf-and-print-preview"},
    }
    if not requested or compare_case in requested:
        parts = members(shared)
        old = b"<w:t>Tail two</w:t>"
        if parts[WORD_PART].count(old) != 1:
            raise ValueError("Expected one Tail two run in shared.docx")
        parts[WORD_PART] = parts[WORD_PART].replace(old, b"<w:t>Tail new</w:t>")
        revised = seed_comparison_target(job, initial, fixed_package(parts))
        entries[compare_case] = {
            "target": revised,
            "browser_path": document_path(doc, branch=revised["branch"], base=base,
                                          target=revised["target_version_id"]),
            "expected_position": 3, "expected_pair": [3, 3],
            "expected_base_lines": [BELOW, "Tail one", "Tail two"],
            "expected_target_lines": [BELOW, "Tail one", "Tail new"],
            "input_recipe": "qa/vm/README.md#browser-comparison",
        }
    return {case: {**initial, "expected_pages": 3, **entry}
            for case, entry in entries.items() if not requested or case in requested}


def prepare_table(job):
    from lxml import etree

    from desktop.document_objects import word, word_table
    from test_docx_rust_layout import BELOW, TARGET, W, WORD_PART, fixed_package, fixture, members

    cells = [["Writer A1", "Writer B1"], ["Writer A2", "Writer B2"]]
    parts = members(fixture())
    root = etree.fromstring(parts[WORD_PART])
    body = root.find(W + "body")
    table = word_table(2, 2)
    for row, values in zip(table.findall(W + "tr"), cells):
        for cell, value in zip(row.findall(W + "tc"), values):
            word(word(cell.find(W + "p"), "r"), "t").text = value
    body.insert(body.index(body.findall(W + "p")[-1]), table)
    parts[WORD_PART] = etree.tostring(root, encoding="utf-8")
    initial = register_original(job, "inputs/docx-preview/table.docx", "DOCX Preview QA · table", fixed_package(parts))
    return {
        **initial, "before_table": TARGET, "cells": cells, "after_table": BELOW,
        "expected_pages": 1, "action": {"script": "qa/vm/check_docx_table.py", "args": ["<job_dir>"]},
        "input_recipe": "qa/vm/README.md#writer-table-export",
        "evidence": "evidence/docx-preview/table/result.json",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    request = json.loads(args.request.read_text(encoding="utf-8"))
    candidate = request["candidate"]
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")
    requested = requested_cases(request)

    database = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    relative_db = database.relative_to(job).as_posix()
    manifest = job_path(job, RECEIPT)
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if (previous["candidate"], previous["database"], previous["status"]) != (
            candidate, relative_db, "prepared"
        ):
            raise ValueError("The QA job already has a mismatched fixture manifest")
        if not database.is_file():
            raise ValueError("The prepared QA database is missing")
    else:
        previous = {"cases": {}}

    configure_workspace(database)
    from store import initialize

    initialize()
    cases = prepare_tracking(job)
    if not requested or requested.intersection(SHARED_CASES):
        cases.update(prepare_shared(job, requested))
    if not requested or TABLE_EXPORT in requested:
        cases[TABLE_EXPORT] = prepare_table(job)
    write_json(manifest, {**previous, "candidate": candidate, "database": relative_db, "status": "prepared",
                          "cases": {**previous["cases"], **cases}})


if __name__ == "__main__":
    main()
