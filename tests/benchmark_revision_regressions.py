"""Alternate the same revision workflows in two immutable source snapshots."""

import argparse
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from math import ceil
from pathlib import Path
from time import perf_counter


RULE_AND_TRANSACTION_TESTS = (
    "test_revision_use_cases",
    "test_revision_transactions",
    "test_revision_write_failures",
)

WORKFLOW_TESTS = (
    "test_revision_roundtrip",
    "test_browser_workspace.BrowserWorkspaceTests.test_web_paste_follows_the_shared_policy_and_requires_the_current_head",
    "test_browser_workspace.BrowserWorkspaceTests.test_web_approval_uses_the_same_head_when_desktop_review_is_off",
    "test_desktop_review.DesktopReviewTests.test_workspace_policy_keeps_existing_drafts_reviewable",
    "test_mcp_document_tools.DocumentToolTests.test_move_via_mcp_saves_a_pending_draft_and_preserves_the_original",
    "test_docx_editor_selection.DocxEditorSelectionTests.test_multiblock_font_and_size_bridge_save_and_reopen",
    "test_version_storage.VersionStorageTests.test_legacy_status_read_then_interrupted_migration_and_retry",
)


def run(tree, reader, tests, round_number, output):
    command = [sys.executable, "-B", "-s", "-m", "unittest", "-v", *tests]
    log = output / f"{round_number:02d}-{tree.name}.log"
    preparation = perf_counter()
    with tempfile.TemporaryDirectory(prefix="gitdoc-revisions-") as temporary, log.open("w") as stream:
        folder = Path(temporary).resolve()
        # Newer snapshots keep the physical SQLite workflows apart from product tests.
        modules = (tree / "tests", tree / "qa/engine_contracts/compatibility")
        env = dict(os.environ, TMPDIR=str(folder), DOCVERS_DB=str(folder / "isolated.sqlite"),
                   XDG_DATA_HOME=str(folder / "data"), XDG_CACHE_HOME=str(folder / "cache"),
                   PYTHONPATH=os.pathsep.join(map(str, modules)),GITDOC_VERSION_READER="python",
                   GITDOC_VERSION_READER_BIN=str(reader), GITDOC_SNAPSHOT_CODEC="python",
                   GITDOC_REVISION_BASELINE=str(tree), GITDOC_CONTRACT_ENGINE=str(tree))
        started = perf_counter()
        result = subprocess.run(command, cwd=tree, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=900)
        finished = perf_counter()
    results = log.read_text(encoding="utf-8")
    count = re.search(r"^Ran (\d+) tests? in ([\d.]+)s", results, re.M)
    skipped = re.search(r"^OK \(skipped=(\d+)\)", results, re.M)
    record = dict(round=round_number, tree=str(tree), argv=command, log=log.name,
                  preparation_seconds=started - preparation, execution_seconds=finished - started,
                  unittest_seconds=float(count[2]) if count else None, tests=int(count[1]) if count else None,
                  skipped=int(skipped[1]) if skipped else 0, exit_code=result.returncode)
    print(json.dumps(record), flush=True)
    if result.returncode or not count or skipped:
        raise SystemExit(f"Expected all selected tests to pass. See {log}")
    return record["execution_seconds"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("reader", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--group", choices=("all", "rules", "workflows"), default="all")
    args = parser.parse_args()
    before, after = args.before.resolve(), args.after.resolve()
    if before.name == after.name or args.repeats < 0 or not args.reader.is_file():
        parser.error("Use distinct snapshot directory names, a built Rust reader, and a nonnegative repeat count.")
    pdf_editor = os.environ.get("DOCVERS_PDF_EDITOR")
    if args.group != "rules" and (not pdf_editor or not Path(pdf_editor).is_absolute()
                                  or not Path(pdf_editor).is_file()):
        parser.error("Set DOCVERS_PDF_EDITOR to the absolute path of a built gitdoc-pdf.")
    args.output.mkdir(parents=True, exist_ok=False)
    tests = {
        "all": RULE_AND_TRANSACTION_TESTS + WORKFLOW_TESTS,
        "rules": RULE_AND_TRANSACTION_TESTS,
        "workflows": WORKFLOW_TESTS,
    }[args.group]
    print(json.dumps(dict(python=sys.version, sqlite=sqlite3.sqlite_version, reader=str(args.reader.resolve()),
                          pdf_editor=pdf_editor,
                          group=args.group, repeats=args.repeats, build_seconds_in_timing=0,
                          slot_wait_seconds=0)), flush=True)
    samples = {before: [], after: []}
    for number in range(args.repeats + 1):
        for tree in (before, after):
            elapsed = run(tree, args.reader.resolve(), tests, number, args.output)
            if number:
                samples[tree].append(elapsed)

    if not args.repeats:
        return

    summary = {}
    for tree, times in samples.items():
        summary[tree.name] = dict(p50=statistics.median(times), p95=sorted(times)[ceil(.95 * len(times)) - 1],
                                  maximum=max(times))
    before_p50, after_p50 = (summary[tree.name]["p50"] for tree in (before, after))
    print(json.dumps(dict(summary=summary, reduction_seconds=before_p50 - after_p50,
                          reduction_percent=(before_p50 - after_p50) / before_p50 * 100)), flush=True)


if __name__ == "__main__":
    main()
