"""Fixed evidence actions for the leased GitDoc guest. Print one JSON receipt per action."""

import argparse
from contextlib import closing, suppress
import ctypes
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import mkdtemp, TemporaryDirectory
from time import monotonic, sleep

from hangul_paragraph_break import (
    BODY, CONVERTER, FALLBACK, FRAMES, PRESENTATION_TRACE, SOFT, SOFT_BREAK, SPLIT, WRAP, require,
)
from prepare import ROOT, job_path, write_receipt

APP = Path("GitDoc VM QA.app/Contents")
DESKTOP = APP / "MacOS/gitdoc-desktop"
WORKER = APP / "MacOS/gitdoc-hangul-native"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fixture_bytes(fixture):
    from store import database, find_version

    with database(readonly=True) as db:
        row = find_version(db, fixture["document_id"], fixture["base_version_id"],
                           "extension, sha256, content")
    require(row is not None and row["extension"] == fixture["format"]
            and row["sha256"] == fixture["sha256"] == sha256(row["content"]).hexdigest(),
            "The prepared base version does not match the scratch database")
    return row["content"]


def paragraphs_with_breaks(xml):
    from desktop.hangul_format import HANGUL
    from editing import open_package, parse_part

    paragraphs = []
    count = 0
    with open_package(xml) as package:
        sections = {}
        for path in package.namelist():
            if match := re.fullmatch(r"Contents/section(\d+)\.xml", path):
                require(int(match[1]) not in sections, "Duplicate Hangul section")
                sections[int(match[1])] = parse_part(package, path)
        for section, root in sorted(sections.items()):
            count += sum(1 for _ in root.iter(HANGUL + "lineBreak"))
            for index, paragraph in enumerate(root.findall(HANGUL + "p")):
                text = ""
                offsets = []
                for node in paragraph.findall(f"{HANGUL}run/{HANGUL}t"):
                    text += node.text or ""
                    for line_break in node.findall(HANGUL + "lineBreak"):
                        offsets.append(len(text))
                        text += "\n" + (line_break.tail or "")
                paragraphs.append({"section": section, "paragraph": index, "text": text,
                                   "explicit_break_offsets": offsets})
    require(paragraphs and count == sum(len(p["explicit_break_offsets"]) for p in paragraphs),
            "Unexpected breaks outside synthetic body runs")
    return paragraphs, count


def inspect_saved(job, case, fixture, args):
    from desktop.paged_editor import hangul_xml
    from store import database, find_version

    source = {"document_id": fixture["document_id"], "base_version_id": fixture["base_version_id"]}
    if args.file is not None:
        path = job_path(job, args.file)
        require(path.suffix == f".{fixture['format']}" and args.version_id is None
                and args.sha256 and re.fullmatch(r"[0-9a-f]{64}", args.sha256),
                "Retained evidence requires the fixture format and an independently recorded SHA-256")
        data, expected = path.read_bytes(), args.sha256
        source = {"retained_file": path.relative_to(job).as_posix()}
    else:
        require(args.version_id is not None and args.sha256 is None, "Specify the saved version ID")
        fixture_bytes(fixture)
        with database(readonly=True) as db:
            row = find_version(db, fixture["document_id"], args.version_id,
                               "extension, base_id, sha256, version_label, content")
        require(row is not None and row["base_id"] == fixture["base_version_id"]
                and row["extension"] == fixture["format"], "Expected a saved revision of the prepared fixture")
        data, expected = row["content"], row["sha256"]
        source.update(version_id=args.version_id, version_label=row["version_label"])
    require(sha256(data).hexdigest() == expected, "Saved version SHA-256 mismatch")
    with TemporaryDirectory(prefix="hangul-saved-", dir=job_path(job, "evidence")) as folder:
        path = Path(folder) / f"saved.{fixture['format']}"
        path.write_bytes(data)
        paragraphs, count = paragraphs_with_breaks(hangul_xml(path))
    before = fixture["paragraphs"]
    if case == SOFT_BREAK:
        expected_paragraphs = [before[0], WRAP, SOFT.replace("다음", "\n다음"), before[-1]]
    else:
        expected_paragraphs = [*before[:2], FALLBACK.removesuffix("CD34"), "CD34", before[-1]]
    return dict(source, format=fixture["format"], sha256=expected, paragraph_count=len(paragraphs),
                line_break_count=count, paragraphs=paragraphs, expected_paragraphs=expected_paragraphs,
                passed=count == 1 and [p["text"] for p in paragraphs] == expected_paragraphs)


def guest_runtime(job, receipt):
    desktop, worker = (job_path(job, name) for name in (DESKTOP, WORKER))
    require(sys.platform == "darwin" and ROOT == job_path(job, APP / "Resources/app")
            and all(path.is_file() and os.access(path, os.X_OK) for path in (desktop, worker)),
            "Expected the leased macOS QA desktop bundle and native worker")
    env = receipt["launch_environment"]
    converter = job_path(job, env["DOCVERS_RHWP"])
    trace = job_path(job, env["GITDOC_RENDER_TRACE"])
    require(converter.is_file() and os.access(converter, os.X_OK)
            and trace.is_relative_to(job_path(job, "evidence")), "Expected the staged converter and job trace")
    runtime = dict(os.environ, DOCVERS_DB=str(job_path(job, receipt["database"])),
                   DOCVERS_ROOT=str(ROOT), DOCVERS_PYTHON=sys.executable, DOCVERS_RHWP=str(converter),
                   GITDOC_RENDER_TRACE=str(trace), DOCVERS_NATIVE_HANGUL_WORKER=str(worker))
    return desktop, worker, converter, runtime


def staged_hashes(job, receipt, manifest, binaries):
    path = job_path(job, manifest)
    candidate, *entries = path.read_text(encoding="ascii").splitlines()
    require(candidate == receipt["candidate"], "The staged artifact manifest names a different candidate")
    expected = {}
    for entry in entries:
        checksum, name = entry.split(maxsplit=1)
        require(re.fullmatch(r"[0-9a-f]{64}", checksum) and name not in expected,
                "Invalid or duplicate staged artifact checksum")
        expected[name] = checksum
    actual = {binary.name: digest(binary) for binary in binaries}
    require(all(expected.get(name) == actual[name] for name in (DESKTOP.name, WORKER.name)),
            "The staged desktop or worker SHA-256 does not match the candidate artifact manifest")
    require("rhwp" not in expected or expected["rhwp"] == actual["rhwp"],
            "The staged converter SHA-256 does not match the candidate artifact manifest")
    return actual


def verify_desktop_runtime(desktop, runtime, converter, job):
    marker = ROOT / "PACKAGED"
    engine_files = ("desktop/bridge.py", "gitdoc_src.py", "src/gitdoc/entrypoints/desktop_bridge/server.py")
    require((not marker.exists() or marker.is_file()) and converter == job_path(job, APP / "MacOS/rhwp")
            and all((ROOT / entry).is_file() for entry in engine_files),
            "Unsupported staged desktop bundle layout")
    completed = subprocess.run([str(desktop), "--print-paths"], cwd=job, env=runtime,
                               capture_output=True, text=True, check=True, timeout=15)
    paths = json.loads(completed.stdout)
    require(paths == {"root": str(ROOT), "python": sys.executable, "shared_checkout": None},
            "The candidate desktop would use a different product runtime")
    return "packaged" if marker.is_file() else "staged-source"


def process_rows():
    result = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,ppid=,pgid="],
                            capture_output=True, text=True, check=True, timeout=5)
    return [tuple(map(int, line.split())) for line in result.stdout.splitlines() if line.strip()]


def worker_processes(rows, groups, worker):
    pidpath = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath
    path = ctypes.create_string_buffer(4096)
    return [pid for pid, parent, group in rows if parent in groups and group == parent
            and pidpath(pid, path, len(path)) > 0 and Path(os.fsdecode(path.value)).resolve() == worker]


def read_trace(data):
    # A live writer may not have finished its latest line.
    return [json.loads(line) for line in data.split(b"\n")[:-1] if line.strip()]


def desktop_preview(job, desktop, worker, runtime, folder, fixture, phase, preview, progress):
    from desktop_link import desktop_url, document_path
    from preview import page_dimensions

    extension = fixture["format"]
    version, document = fixture["base_version_id"], fixture["document_id"]
    url = desktop_url(document_path(document, version=version, branch=fixture["branch"], page=1))
    trace = folder / f"{phase}-{extension}.jsonl"
    groups = set()
    progress["stage"] = "desktop-startup"
    with (folder / f"{phase}-{extension}.log").open("wb") as log:
        with subprocess.Popen([str(desktop), url], cwd=job, stdin=subprocess.DEVNULL, stdout=log,
                              stderr=subprocess.STDOUT, env=dict(runtime, GITDOC_RENDER_TRACE=str(trace)),
                              start_new_session=True) as app:
            stopped = False
            try:
                deadline = monotonic() + 60
                connection = None
                while monotonic() < deadline:
                    require(app.poll() is None, f"Desktop exited before the {phase} {extension} preview ({app.returncode})")
                    rows = process_rows()
                    groups.update(pid for pid, parent, group in rows if parent == app.pid and pid == group)
                    if groups:
                        progress["stage"] = "native-worker-connection" if phase == "warm" else "cold-preview"
                    matching = worker_processes(rows, groups, worker)
                    require(phase == "warm" or not matching, "The native worker connected during the cold preview")
                    if preview.is_file():
                        if matching:
                            # A newly published native PDF required successful open and savedPdf
                            # responses from this candidate's worker. A cache hit cannot prove it.
                            connection, = matching
                            break
                        if phase == "cold" and trace.is_file() and any(
                            event.get("name") == "pdf_ready" and event.get("ok")
                            and event.get("extension") == extension and event.get("version") == fixture["sha256"][:12]
                            for event in read_trace(trace.read_bytes())
                        ):
                            break
                    sleep(0.2)
                else:
                    raise ValueError(f"Timed out at {progress['stage']} for the {phase} {extension} launch")
                progress["stage"] = "preview-validation"
                require(len(page_dimensions(preview)) == fixture["page_count"],
                        f"Unexpected page count for the {phase} {extension} preview")
                record = {"format": extension, "document_id": document, "version_id": version,
                          "source_sha256": fixture["sha256"], "preview_sha256": digest(preview),
                          "desktop_pid": app.pid, "native_worker_pid": connection,
                          "backend": "hangul-native" if connection is not None else "converter",
                          "preview_cache_path": preview.relative_to(job).as_posix(),
                          "trace": trace.relative_to(job).as_posix(), "preview_url": url}
                write_receipt(folder / f"{phase}-{extension}.json", record)
                print(f"{phase} {extension}: capture the visible saved preview in the guest, then quit "
                      f"GitDoc PID {app.pid} normally (Command-Q).", file=sys.stderr, flush=True)
                progress["stage"] = "guest-preview-capture-and-quit"
                require(app.wait(timeout=45) == 0, f"The {phase} {extension} desktop did not exit cleanly")
                require(not any(group in groups for _, _, group in process_rows()),
                        f"The {phase} {extension} desktop left a bridge or worker running")
                stopped = True
            finally:
                if not stopped:
                    stop_preview(app, groups)
    return record


def stop_preview(app, groups):
    try:
        rows = process_rows()
        groups.update(pid for pid, parent, group in rows if parent == app.pid and pid == group)
    finally:
        if app.poll() is None:
            app.kill()
            app.wait(timeout=5)
        for group in groups:
            with suppress(ProcessLookupError):
                os.killpg(group, signal.SIGKILL)
    for _ in range(15):
        if not any(group in groups for _, _, group in process_rows()):
            return
        sleep(0.2)
    raise ValueError("The restart action could not verify that its bridge and worker stopped")


def restart_previews(job, receipt, fixtures, manifest):
    desktop, worker, converter, runtime = guest_runtime(job, receipt)
    binaries = (desktop, worker, converter)
    hashes = staged_hashes(job, receipt, manifest, binaries)
    require(os.getuid() != 0 and os.stat("/dev/console").st_uid == os.getuid(),
            "Run the restart action in the leased guest desktop login session")
    runtime.pop("DOCVERS_SHARED_CHECKOUT", None)
    runtime["PYTHONDONTWRITEBYTECODE"] = "1"
    layout = verify_desktop_runtime(desktop, runtime, converter, job)
    require(sorted(f["format"] for f in fixtures) == ["hwp", "hwpx"]
            and all(f["variant"] == "converter" for f in fixtures), "Expected both converter fixtures")
    for fixture in fixtures:
        fixture_bytes(fixture)

    from gitdoc.adapters.documents.hangul_layout import NativeLayoutEngine
    from preview import native_hangul_pdf_path, preview_cache_path

    output = Path(mkdtemp(prefix="converter-restart-", dir=job_path(job, "evidence")))
    unavailable = output / "absent-hangul-worker"
    policy = NativeLayoutEngine(worker).policy()
    previews = {"cold": [], "warm": []}
    summary = {"candidate": receipt["candidate"], "case_id": CONVERTER, "action": "converter-restart",
               "database": receipt["database"], "binary_sha256": hashes,
               "stage_manifest": job_path(job, manifest).relative_to(job).as_posix(),
               "bundle_layout": layout, **previews}
    print(f"Restart evidence directory {output}", file=sys.stderr, flush=True)
    progress = {}
    try:
        for phase, executable in (("cold", unavailable), ("warm", worker)):
            for fixture in fixtures:
                extension, source = fixture["format"], fixture["sha256"]
                progress.update(phase=phase, format=extension, stage="staged-artifact-validation")
                require(staged_hashes(job, receipt, manifest, binaries) == hashes,
                        "The staged candidate binaries changed between launches")
                progress["stage"] = "preview-cache-preparation"
                path = (preview_cache_path(extension, source) if phase == "cold"
                        else native_hangul_pdf_path(extension, source, policy))
                require(path == job_path(job, path), "Unexpected alias in the job-local preview cache")
                # Existing synthetic cache entries may belong to earlier UI evidence. Preserve
                # their bytes and require a fresh native publication by the restarted process.
                prior = output / f"{extension}-prior-native-preview.pdf"
                if phase == "warm" and path.exists():
                    path.replace(prior)
                try:
                    record = desktop_preview(job, desktop, worker,
                        dict(runtime, DOCVERS_NATIVE_HANGUL_WORKER=str(executable)),
                        output, fixture, phase, path, progress)
                    previews[phase].append(record)
                finally:
                    if prior.exists():
                        if path.exists():
                            retained = output / f"{extension}-restart-preview.pdf"
                            path.replace(retained)
                            if previews[phase] and previews[phase][-1]["format"] == extension:
                                previews[phase][-1]["retained_preview"] = retained.relative_to(job).as_posix()
                        prior.replace(path)
        progress = {"stage": "post-restart-integrity"}
        for fixture in fixtures:
            fixture_bytes(fixture)
        require(staged_hashes(job, receipt, manifest, binaries) == hashes,
                "The staged candidate binaries changed during the last launch")
        summary["same_preview_sha256"] = {a["format"]: a["preview_sha256"] == b["preview_sha256"]
                                          for a, b in zip(previews["cold"], previews["warm"], strict=True)}
        summary["passed"] = True
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        summary.update(passed=False, failure=str(error), **progress)
        raise
    finally:
        write_receipt(output / "summary.json", summary)
    return summary


def protected_frame(editor, number, revision):
    reply = editor.passive_hangul_page(number, revision)
    frame = reply.get("native_frame") or {}
    metrics = {"tree_builds": None, "raster_pixels": None, "rgba_sha256": None, "glyph_geometry_sha256": None}
    if frame.get("page") != number or frame.get("revision") != revision:
        return {"revision": revision, **metrics, "unavailable": list(metrics),
                "reason": "The canvas did not return a native frame at the requested page and revision."}
    # The canvas reuses the frame path on the next request. Read the raster immediately.
    glyphs = [{key: obj[key] for key in ("text", "glyph_boxes", "baselines") if key in obj}
              for obj in reply["objects"]]
    metrics.update(tree_builds=frame.get("tree_builds"), raster_pixels=frame.get("timings", {}).get("rasterPixels"),
                   rgba_sha256=digest(Path(frame["path"])),
                   glyph_geometry_sha256=sha256(json.dumps(glyphs, sort_keys=True).encode()).hexdigest())
    return {"revision": revision, **metrics, "unavailable": [key for key, val in metrics.items() if val is None]}


def protected_pages(fixtures):
    from desktop.paged_editor import PagedEditor

    results = []
    for fixture in fixtures:
        if fixture["variant"] != "six-pages":
            continue
        data = fixture_bytes(fixture)
        for offset in (SPLIT, len(BODY)):
            with closing(PagedEditor(fixture["format"], data)) as editor:
                opened = editor.page(4)
                require(opened["count"] == 6, "Expected the prepared six-page fixture")
                target, = (item for item in opened["objects"] if item.get("text") == BODY)
                prefix = (1, 2, 3)
                before = [protected_frame(editor, n, opened["edit_digest"]) for n in prefix]
                split = editor.page(4, operation="hangul_text_break", target={"id": target["id"]},
                                    value={"digest": opened["edit_digest"]}, selection=[offset, offset])
                after = [protected_frame(editor, n, split["edit_digest"]) for n in prefix]
            pages = [{"page": n, "before": a, "after": b,
                      "passed": not a["unavailable"] and not b["unavailable"]
                                and b["tree_builds"] == b["raster_pixels"] == 0
                                and a["rgba_sha256"] == b["rgba_sha256"]
                                and a["glyph_geometry_sha256"] == b["glyph_geometry_sha256"]}
                     for n, a, b in zip(prefix, before, after, strict=True)]
            reused = (split.get("hangul_reuse_prefix") or {}).get("pages")
            results.append({"format": fixture["format"], "source_sha256": fixture["sha256"], "offset": offset,
                            "edit_backend": split["break_backend"], "reused_prefix_pages": reused, "pages": pages,
                            "passed": reused == 3 and opened["edit_digest"] != split["edit_digest"]
                                      and all(page["passed"] for page in pages)})
    return {"entry_point": "PagedEditor.page and passive_hangul_page", "trials": results,
            "passed": len(results) == 4 and all(trial["passed"] for trial in results)}


def frame_trace(job, samples_path, trace_path, *, manifest=None, candidate=None):
    evidence = job_path(job, "evidence")
    samples_file, trace_file = (job_path(job, path) for path in (samples_path, trace_path))
    require(all(path.is_relative_to(evidence) for path in (samples_file, trace_file)),
            "Frame evidence must be inside the QA job's evidence directory")
    raw_samples = samples_file.read_bytes()
    raw_trace = trace_file.read_bytes()
    samples_hash, trace_hash = (sha256(data).hexdigest() for data in (raw_samples, raw_trace))
    if manifest is not None:
        path = job_path(job, manifest)
        require(path.is_relative_to(evidence), "The prior manifest must be inside the job evidence directory")
        previous = json.loads(path.read_text(encoding="utf-8"))
        checksums = {item["path"]: item["sha256"] for item in previous["files"]}
        require(previous["candidate"] == candidate
                and checksums.get(f"worker/{samples_file.name}") == samples_hash
                and checksums.get(f"guest/{trace_file.name}") == trace_hash,
                "The archived samples and trace must match the same candidate's evidence manifest")
    samples = json.loads(raw_samples)
    frames = [event for line in raw_trace.splitlines() if line.strip()
              if (event := json.loads(line)).get("name") in {
                  "shell_decode", "shell_texture_queued", "shell_next_frame", "draft_next_frame",
                  "native_draft_next_frame", "hangul_enter_next_frame",
              }]
    trials = []
    for sample in samples:
        timestamps = sample["mtime_epoch_ms"]
        require(len(timestamps) >= 2 and timestamps == sorted(timestamps), "Expected ordered capture timestamps")
        related = [frame for frame in frames if frame.get("request") == sample["request"]]
        confirmed = [frame for frame in related if frame["name"] == "hangul_enter_next_frame"]
        decoded = [frame for frame in related if frame["name"] == "shell_decode"]
        trials.append({"sample": sample, "related_guest_events": related,
                       "confirmed_revision_matches": len(confirmed) == len(decoded) == 1
                           and confirmed[0]["version"] == decoded[0]["version"] == sample["revision"]})
    return {"passed": False, "trace_sha256": trace_hash, "samples_sha256": samples_hash,
            "trials": trials, "inter_sample_framebuffer_revisions": "unavailable",
            "presentation_trace": PRESENTATION_TRACE,
            "clock_limit": "Guest event times and VNC sample file times were not synchronized. "
                           "The revision comparison is keyed by request ID."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    saved = actions.add_parser("saved")
    saved.add_argument("case", choices=(SOFT_BREAK, CONVERTER))
    saved.add_argument("format", choices=("hwp", "hwpx"))
    saved.add_argument("version_id", type=int, nargs="?")
    saved.add_argument("--file", type=Path)
    saved.add_argument("--sha256")
    restart = actions.add_parser("converter-restart")
    restart.add_argument("--candidate-manifest", type=Path, default=Path("evidence/candidate.txt"))
    actions.add_parser("protected-pages")
    prerequisite = actions.add_parser("frame-prerequisite", help="Report missing presentation telemetry before Return")
    prerequisite.add_argument("--candidate-manifest", type=Path, default=Path("evidence/candidate.txt"))
    trace = actions.add_parser("frame-trace")
    trace.add_argument("samples", type=Path)
    trace.add_argument("trace", type=Path, nargs="?")
    trace.add_argument("--prior-manifest", type=Path)
    args = parser.parse_args()

    job = args.job.resolve(strict=True)
    receipt = json.loads(job_path(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    require(receipt["status"] == "prepared" and re.fullmatch(r"[0-9a-f]{40}", receipt["candidate"]),
            "Expected the prepared candidate's scratch receipt")
    database = job_path(job, receipt["database"])
    require(database.is_file(), "The prepared scratch database is missing")
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(database) + suffix)
    desktop, worker, converter, runtime = guest_runtime(job, receipt)
    case = {
        "converter-restart": CONVERTER, "protected-pages": FRAMES,
        "frame-prerequisite": FRAMES, "frame-trace": FRAMES,
    }.get(args.action, getattr(args, "case", None))
    entry = receipt["cases"][case]
    if args.action == "frame-prerequisite":
        manifest = job_path(job, args.candidate_manifest)
        hashes = staged_hashes(job, receipt, manifest, (desktop, worker, converter))
        evidence = {
            "passed": False,
            "status": PRESENTATION_TRACE["status"],
            "executed_return": False,
            "execution_location": "leased macOS QA guest",
            "stage_manifest": manifest.relative_to(job).as_posix(),
            "binary_sha256": hashes,
            "presentation_trace": PRESENTATION_TRACE,
        }
        print_evidence(receipt, case, args.action, evidence)
        return

    os.environ.update(runtime)
    # Keep the canvas probe's events separate from the VNC timeline.
    if args.action == "protected-pages":
        os.environ.pop("GITDOC_RENDER_TRACE", None)
    sys.path.insert(0, str(ROOT))
    fixtures = entry["fixtures"]
    if args.action == "saved":
        fixture, = (item for item in fixtures if item["format"] == args.format)
        evidence = inspect_saved(job, case, fixture, args)
    elif args.action == "converter-restart":
        evidence = restart_previews(job, receipt, fixtures, args.candidate_manifest)
    elif args.action == "protected-pages":
        evidence = protected_pages(fixtures)
    else:
        require((args.trace is None) == (args.prior_manifest is None),
                "A copied trace requires its prior evidence manifest")
        evidence = frame_trace(job, args.samples, args.trace or runtime["GITDOC_RENDER_TRACE"],
                               manifest=args.prior_manifest, candidate=receipt["candidate"])
    print_evidence(receipt, case, args.action, evidence)


def print_evidence(receipt, case, action, evidence):
    print(json.dumps({"candidate": receipt["candidate"], "case_id": case, "action": action,
                      **evidence}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
