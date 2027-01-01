"""Adapt the packaged web and MCP checks to the installed QA controller."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import sys

from print_check import installed_print
from run import (
    BROWSER_EVIDENCE, HERE, MCP_CSV, PLATFORM, WEB, backup_database, browser_arguments,
    digest, package_paths, read_json, require, run_checks, write_json,
)


def desktop_fixture(context, identity, destination):
    work = Path(context["workspace"]).resolve(strict=True)
    handoff = Path(context["handoff"]).resolve(strict=True)
    database = Path(context["database"]).resolve(strict=True)
    require(work in database.parents and work in handoff.parents,
            "Desktop handoff and database must be inside the controller's synthetic workspace")
    require(database.is_file(), "The synthetic desktop database is missing")
    manifest = read_json(handoff)
    require(isinstance(manifest, dict), "Desktop handoff must be a JSON object")
    require(manifest.get("synthetic") is True, "Desktop handoff does not identify a synthetic fixture")
    for key in ("commit", "version", "package_sha256"):
        require(manifest.get(key) == identity[key], f"Desktop handoff {key} differs from candidate")
    require((handoff.parent / manifest["database"]).resolve() == database,
            "Desktop handoff database differs from the controller database")
    for key in ("document_id", "base_version_id", "target_version_id"):
        require(type(manifest[key]) is int and manifest[key] > 0, f"Invalid desktop handoff {key}")
    require(manifest["base_version_id"] != manifest["target_version_id"], "Desktop versions must differ")
    for key in ("base_sha256", "target_sha256"):
        require(isinstance(manifest[key], str) and re.fullmatch(r"[0-9a-f]{64}", manifest[key]),
                f"Invalid desktop handoff {key}")
    # Matches the desktop GUI fixture, which starts blank and replaces the middle word.
    left, selected, right = "left ", "new", " right"
    require(manifest["expected_text"] == left + selected + right and manifest["branch"] == "main",
            "Unexpected desktop GUI fixture text or branch")
    backup_database(database, destination)
    return dict(document_id=manifest["document_id"], original_version_id=manifest["base_version_id"],
                saved_version_id=manifest["target_version_id"], original_sha256=manifest["base_sha256"],
                saved_sha256=manifest["target_sha256"], branch=manifest["branch"], blank_original=True,
                title="gitdoc desktop qa", prefix=left, selection=selected, suffix=right)


def gate_case(case_id, ids, report, output, evidence_dir, build):
    cases = [case for case in report["cases"] if case["case_id"] in ids]
    require({case["case_id"] for case in cases} == set(ids) and len(cases) == len(ids),
            f"Incomplete {case_id} results")
    status = "fail" if any(case["status"] == "fail" for case in cases) else (
        "blocked" if any(case["status"] == "blocked" for case in cases) else "pass")
    paths = {"report.json"}
    details = []
    for case in cases:
        evidence = case["evidence"]
        details.append(f'{case["case_id"]}={case["status"]}'
                       + (f' ({evidence["error"]})' if "error" in evidence else ""))
        recorded = set(evidence.get("screenshots", []))
        for key in ("failure_screenshot", "trace", "viewer_log", "browser_log", "preview_log", "tool_list", "stderr"):
            if key in evidence:
                recorded.add(evidence[key])
        available = set()
        for name in recorded:
            file = evidence_dir / name
            if file.is_file() and (file.suffix == ".log" or file.stat().st_size > 0):
                available.add(name)
        missing = recorded - available
        if case["status"] == "pass" and case["case_id"] in BROWSER_EVIDENCE:
            missing |= (BROWSER_EVIDENCE[case["case_id"]] | {"browser-trace.zip"}) - available
        if missing:
            details.append(f'{case["case_id"]} missing evidence ({", ".join(sorted(missing))})')
            if status == "pass":
                status = "blocked"
        paths.update(available)
    files = [evidence_dir / name for name in sorted(paths)]
    setup_log = output / "browser-setup.log"
    if ids == WEB and setup_log.is_file():
        files.append(setup_log)
    return dict(case_id=case_id, **{key: build[key] for key in ("target", "commit", "version", "package_sha256")},
                status=status, failure_kind={"pass": None, "fail": "product", "blocked": "environment"}[status],
                observed="See web-driver/report.json for " + ", ".join(details),
                recorded_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                evidence=[{"path": file.relative_to(output).as_posix(), "sha256": digest(file)}
                          for file in files])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    browser_arguments(parser)
    args = parser.parse_args()
    context = read_json(args.context)
    build = context["build"]
    output = Path(context["output"]).resolve(strict=True)
    require(args.result.resolve().parent == output and not args.result.exists(),
            "Controller result must be a new file in the evidence directory")
    require(build["target"] == PLATFORM, "Controller target does not match this host")
    args.installed, args.package = (Path(context[key]) for key in ("install_root", "package"))
    args.commit, args.version, args.package_sha256 = (build[key] for key in ("commit", "version", "package_sha256"))
    args.output = output / "web-driver"
    args.rehearsal = False  # Even controller rehearsals require a real desktop handoff.
    args.node = args.node or context.get("node")
    args.browser_setup_error = context.get("browser_setup_error")
    if context.get("office_setup") == "success" and context.get("soffice"):
        args.soffice = Path(context["soffice"])
    python, engine = package_paths(args)
    require(python.resolve() == Path(context["python"]).resolve(strict=True)
            and engine.resolve() == Path(context["app"]).resolve(strict=True), "Controller runtime paths differ")
    if python.resolve() != Path(sys.executable).resolve():
        # The installed Python provides the matching MCP SDK for the stdio client.
        return subprocess.run([str(python), "-E", "-s", "-B", str(HERE / "run.py"), *sys.argv[1:]],
                              timeout=850, check=False).returncode
    report = run_checks(args, lambda identity, destination: desktop_fixture(context, identity, destination),
                        csv_fixture=True)
    write_json(args.result, [
        gate_case("web.docx.compare-saved", WEB, report, output, args.output, build),
        gate_case("mcp.stdio.edit-reopen", MCP_CSV, report, output, args.output, build),
        installed_print(args, python, engine, build, output),
    ])
    return 0
