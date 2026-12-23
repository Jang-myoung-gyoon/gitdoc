"""Measure the historical and guarded Python suites on the same machine."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
BASELINE = "58b6a0387059214d3bd2e0ad3d741fa3d36f2706"
BASELINE_LAUNCHER = ROOT / "qa/perf/baseline_discovery.py"
SUMMARY = re.compile(r"^Ran (\d+) tests? in .*|^OK(?: \(.*\))?$|^FAILED \(.*\)$", re.MULTILINE)
CUSTOM_FIXTURES = (
    "DOCVERS_NATIVE_HANGUL_QA_APP", "DOCVERS_NATIVE_HANGUL_QA_FIXTURES", "DOCVERS_NATIVE_HANGUL_QA_RANGE_FIXTURES",
    "DOCVERS_NATIVE_HANGUL_QA_OUTPUT", "GITDOC_DOCX_RUST_EVIDENCE", "GITDOC_WORD_QA_ARTIFACTS",
    "GITDOC_CONTRACT_ENGINE", "GITDOC_CONTRACT_PYTHON", "GITDOC_CONTRACT_RECORD",
    "GITDOC_FORMAT_BASELINE", "GITDOC_REVISION_BASELINE",
)
PDF_HELPER_MANIFEST = Path("apps/desktop/native/Cargo.toml")
PDF_HELPER_OVERRIDES = ("CARGO_TARGET_DIR", "DOCVERS_PDF_EDITOR", "DOCVERS_DOCX_LAYOUT")


def extract_baseline(archive, destination):
    """Extract the archive with current file times and return the size of each regular file.

    ``git archive`` stamps every file with the commit time. macOS removes files with old
    access times from the per-user temporary directory, even while a measurement is running.
    """
    with tarfile.open(archive) as packed:
        files = {member.name: member.size for member in packed.getmembers() if member.isfile()}
        packed.extractall(destination, filter=lambda member, path: tarfile.data_filter(member, path).replace(mtime=None))
    return files


def changed_files(source, files):
    """Return archived paths that are missing or no longer have their archived size."""
    changed = []
    for name, size in files.items():
        path = source / name
        if not path.is_file() or path.stat().st_size != size:
            changed.append(name)
    return changed


def prepare_pdf_helper(source, log):
    manifest = source / PDF_HELPER_MANIFEST
    target = manifest.parent / "target"
    env = dict(os.environ, CARGO_TARGET_DIR=str(target))
    binary = target / "debug" / ("gitdoc-pdf.exe" if os.name == "nt" else "gitdoc-pdf")
    with log.open("w", encoding="utf-8") as stream:
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(manifest), "--bin", "gitdoc-pdf"],
                       cwd=source, env=env, stdout=stream, stderr=subprocess.STDOUT, check=True)
    with binary.open("rb") as stream:
        return {"sha256": hashlib.file_digest(stream, "sha256").hexdigest(), "log": log.name}


def trial(profile, source, workspace, selection, log, prepared_pdf=False):
    home = workspace / "home"
    home.mkdir(parents=True)
    data = workspace / "data"
    data.mkdir()
    temp = workspace / "tmp"
    temp.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData"),
               LOCALAPPDATA=str(home / "AppData"), XDG_DATA_HOME=str(data), XDG_CACHE_HOME=str(workspace / "cache"),
               XDG_CONFIG_HOME=str(workspace / "config"), XDG_STATE_HOME=str(workspace / "state"),
               TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp),
               PYTHONPYCACHEPREFIX=str(workspace / "bytecode"), PYTHONPATH="",
               DOCVERS_DB=str(data / "synthetic.sqlite3"), DOCVERS_QA_ARTIFACTS=str(workspace / "artifacts"))
    for variable in CUSTOM_FIXTURES:
        env.pop(variable, None)
    if prepared_pdf:
        for variable in PDF_HELPER_OVERRIDES:
            env.pop(variable, None)
    (workspace / "artifacts").mkdir()
    evidence = workspace / "audit.json"
    command = [sys.executable, "-B"]
    if profile == "before":
        command.append(str(BASELINE_LAUNCHER))
    else:
        command += ["-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence), "--"]
    command += ["discover", "-s", "tests", "-v", *selection]
    started = time.perf_counter()
    with log.open("w", encoding="utf-8") as stream:
        status = subprocess.run(command, cwd=source, env=env, stdout=stream,
                                stderr=subprocess.STDOUT, check=False).returncode
    elapsed = time.perf_counter() - started
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    audit = json.loads(evidence.read_text(encoding="utf-8")) if evidence.exists() else None
    summary = [line for line in lines if SUMMARY.fullmatch(line)]
    tests_ran = any(line.startswith("Ran ") and not line.startswith("Ran 0 ") for line in summary)
    guard_passed = bool(audit and audit["guard_active"] and audit["blocked_attempts"] == 0)
    passed = status == 0 and tests_ran and (profile == "before" or guard_passed)
    return {"seconds": elapsed, "exit": status, "passed": bool(passed), "audit": audit, "log": log.name,
            "summary": summary, "failures": [line for line in lines if line.startswith(("ERROR:", "FAIL:"))]}


def aggregate(samples):
    if not samples or not all(sample["passed"] for sample in samples):
        return {"p50": None, "p95": None}
    values = sorted(sample["seconds"] for sample in samples)
    return {f"p{percentile}": values[math.ceil(len(values) * percentile / 100) - 1]
            for percentile in (50, 95)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=9)
    parser.add_argument("--prepare-pdf-helper", action="store_true",
                        help="build each revision's locked PDF/DOCX helper before timing")
    parser.add_argument("selection", nargs=argparse.REMAINDER, help="optional unittest discovery filters after --")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    selection = args.selection[1:] if args.selection[:1] == ["--"] else args.selection
    profiles = {"before": [], "after": []}
    report = {
        "baseline": BASELINE,
        "baseline_launcher": {
            "path": BASELINE_LAUNCHER.relative_to(ROOT).as_posix(),
            "sha256": hashlib.sha256(BASELINE_LAUNCHER.read_bytes()).hexdigest(),
            "correction": "PageRasterTests.test_word_format_preserves_other_page_and_persists uses LibreOffice "
                          "for both the canvas and its reference. Archived sources are unchanged.",
        },
        "candidate_base":subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "selection": ["discover", "-s", "tests", "-v", *selection],
        "repeats": args.repeats,
        "cache": "Fresh Python bytecode, home, application cache and synthetic DB paths per trial. OS file cache retained.",
        "measurement": "Sequential alternating trial order. Process start through exit. Nearest-rank percentiles in seconds.",
        "suite_scope": {"before": "Historical discovery includes its SQLite and rhwp calls.",
                        "after": "Guarded product discovery. Isolated engine contracts run separately."},
        "pdf_helpers": {},
        "profiles": profiles,
    }
    logs = Path(tempfile.mkdtemp(prefix=f"{args.output.stem}-logs-", dir=args.output.parent))
    report["logs_directory"] = logs.name

    def write_report():
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    write_report()
    with tempfile.TemporaryDirectory(prefix="gitdoc-perf-") as directory:
        root = Path(directory).resolve()
        baseline = root / "baseline"
        baseline.mkdir()
        archive = root / "baseline.tar"
        subprocess.run(["git", "archive", "--output", str(archive), BASELINE], cwd=ROOT, check=True)
        archived = extract_baseline(archive, baseline)
        report["baseline_tree"] = {"files": len(archived), "checked_after": None, "changed": []}

        def baseline_intact(stage):
            changed = changed_files(baseline, archived)
            report["baseline_tree"].update(checked_after=stage, changed=changed)
            write_report()
            if changed:
                print(f"Baseline tree changed by the end of {stage}: {len(changed)} files, first {changed[0]}. "
                      "Timing stopped.", file=sys.stderr)
            return not changed

        sources = {"before": baseline, "after": ROOT}
        if args.prepare_pdf_helper:
            for profile, source in sources.items():
                log = logs / f"{profile}-pdf-helper.log"
                try:
                    report["pdf_helpers"][profile] = prepare_pdf_helper(source, log)
                except (OSError, subprocess.CalledProcessError) as error:
                    report["pdf_helpers"][profile] = {"log": log.name, "error": str(error)}
                    write_report()
                    print(f"{profile} PDF helper preparation failed. See {log}", file=sys.stderr)
                    return 1
                write_report()
        if not baseline_intact("preparation"):
            return 1
        for index in range(args.repeats):
            order = ("before", "after") if index % 2 == 0 else ("after", "before")
            for profile in order:
                run = f"{profile}-{index + 1}"
                sample = trial(profile, sources[profile], root / run, selection, logs / f"{run}.log",
                               prepared_pdf=args.prepare_pdf_helper)
                profiles[profile].append({"trial": index + 1, **sample})
                print(f"{profile} trial {index + 1}: {sample['seconds']:.3f}s, exit {sample['exit']}", flush=True)
                # The check runs outside the timed interval.
                if not baseline_intact(run):
                    if profile == "before":
                        profiles[profile][-1]["passed"] = False
                    report.pop("percentiles", None)
                    write_report()
                    return 1
                report["percentiles"] = {name: aggregate(samples) for name, samples in profiles.items()
                                         if len(samples) == args.repeats}
                write_report()
    return int(not all(sample["passed"] for samples in profiles.values() for sample in samples))


if __name__ == "__main__":
    sys.exit(main())
