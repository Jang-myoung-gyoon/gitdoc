"""Fixed evidence actions for the leased GitDoc guest. Print one JSON receipt per action."""

import argparse
from contextlib import closing
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from hangul_paragraph_break import (
    BODY, CONVERTER, FALLBACK, FRAMES, SOFT, SOFT_BREAK, SPLIT, WRAP, require,
)
from prepare import ROOT, job_path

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


def restart_previews(job, receipt, fixtures):
    desktop, worker, converter, runtime = guest_runtime(job, receipt)
    require((ROOT / "PACKAGED").is_file(), "The leased desktop lacks packaged headless bridge support")
    binaries = (desktop, worker, converter)
    hashes = {p.name: digest(p) for p in binaries}
    unavailable = job_path(job, "evidence/absent-hangul-worker")
    require(not unavailable.exists(), "The cold phase requires an absent worker path")
    original = [sha256(fixture_bytes(fixture)).hexdigest() for fixture in fixtures]

    def phase(name, executable):
        require({p.name: digest(p) for p in binaries} == hashes,
                "The leased desktop, worker or converter changed between phases")
        requests = [{"op": "view", "params": {"doc": f["document_id"], "ids": [f["base_version_id"]]}}
                    for f in fixtures]
        completed = subprocess.run(
            [str(desktop), "--headless-bridge"], cwd=job,
            env=dict(runtime, DOCVERS_NATIVE_HANGUL_WORKER=str(executable)),
            input="".join(json.dumps(request) + "\n" for request in requests), text=True,
            stdout=subprocess.PIPE, check=True, timeout=180,
        )
        replies = [json.loads(line) for line in completed.stdout.splitlines()]
        require(len(replies) == len(requests) and all("result" in reply for reply in replies),
                f"The candidate bridge did not complete the {name} preview requests: "
                f"{[reply.get('error') for reply in replies if 'result' not in reply]}")
        records = []
        views = [reply["result"] for reply in replies]
        for fixture, view in zip(fixtures, views, strict=True):
            require(view["pages"] == fixture["page_count"] and not any(view["faults"]),
                    f"The {name} preview failed for {fixture['format']}: {view['faults']}")
            path, = view["paths"]
            layout, = view["layouts"]
            require(Path(path).name.startswith(f"{fixture['format']}-{fixture['sha256']}"),
                    "The saved preview path does not match the full fixture SHA-256")
            records.append({"format": fixture["format"], "version_id": fixture["base_version_id"],
                            "source_sha256": fixture["sha256"], "preview_sha256": digest(job_path(job, path)),
                            "layout": layout})
        return records

    cold = phase("cold", unavailable)
    require(all(row["layout"].get("fallback_reason") == "engine_unavailable" for row in cold),
            "The cold saved previews did not take the worker-unavailable path")
    # A cached native preview PDF alone does not prove a live connection. Render the same
    # saved bytes using the product's saved-page entry point before reading the warm PDFs.
    from gitdoc.bootstrap import close_saved_hangul_layouts, render_saved_hangul_page

    connection = []
    try:
        for fixture in fixtures:
            page = render_saved_hangul_page({"extension": fixture["format"], "sha256": fixture["sha256"],
                                             "document_id": fixture["document_id"],
                                             "id": fixture["base_version_id"]}, 1)
            connection.append({"format": fixture["format"], "layout": page.describe(),
                               "native_png_sha256": sha256(page.page.png).hexdigest() if page.page else None})
    finally:
        close_saved_hangul_layouts()
    warm = phase("warm", worker)
    require(original == [sha256(fixture_bytes(fixture)).hexdigest() for fixture in fixtures]
            and {p.name: digest(p) for p in binaries} == hashes,
            "The restart changed the synthetic versions or staged binaries")
    return {"binary_sha256": hashes, "database": receipt["database"], "trace": runtime["GITDOC_RENDER_TRACE"],
            "cold": cold, "warm": warm, "warm_worker_connection": connection,
            "passed": all(row["layout"]["engine"] == "hangul-native" for row in warm)
                      and all(row["native_png_sha256"] for row in connection),
            "same_preview_sha256": {a["format"]: a["preview_sha256"] == b["preview_sha256"]
                                    for a, b in zip(cold, warm, strict=True)}}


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
        start, *_, end = timestamps
        related = [frame for frame in frames if frame.get("request") == sample["request"]]
        intervals = [{"start_epoch_ms": first, "end_epoch_ms": last,
                      "reported_events": [frame for frame in frames if first <= frame["end_wall_ms"] < last]}
                     for first, last in zip(timestamps, timestamps[1:])]
        confirmed = [frame for frame in related if frame["name"] == "hangul_enter_next_frame"]
        decoded = [frame for frame in related if frame["name"] == "shell_decode"]
        trials.append({"sample": sample, "intervals": intervals,
                       "confirmed_revision_matches": len(confirmed) == len(decoded) == 1
                           and confirmed[0]["version"] == decoded[0]["version"] == sample["revision"]
                           and start <= confirmed[0]["end_wall_ms"] <= end})
    return {"trace_sha256": trace_hash, "samples_sha256": samples_hash,
            "trials": trials, "inter_sample_framebuffer_revisions": "unavailable",
            "limitation": "The trace reports selected editor events, without a caret/body revision for each "
                          "presented framebuffer. VNC file timestamps delimit saved samples only."}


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
    actions.add_parser("converter-restart")
    actions.add_parser("protected-pages")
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
    _, _, _, runtime = guest_runtime(job, receipt)
    os.environ.update(runtime)
    # Keep the canvas probe's events separate from the VNC timeline.
    if args.action == "protected-pages":
        os.environ.pop("GITDOC_RENDER_TRACE", None)
    sys.path.insert(0, str(ROOT))
    case = {"converter-restart": CONVERTER, "protected-pages": FRAMES, "frame-trace": FRAMES}.get(
        args.action, getattr(args, "case", None))
    fixtures = receipt["cases"][case]["fixtures"]
    if args.action == "saved":
        fixture, = (item for item in fixtures if item["format"] == args.format)
        evidence = inspect_saved(job, case, fixture, args)
    elif args.action == "converter-restart":
        evidence = restart_previews(job, receipt, fixtures)
    elif args.action == "protected-pages":
        evidence = protected_pages(fixtures)
    else:
        require((args.trace is None) == (args.prior_manifest is None),
                "A copied trace requires its prior evidence manifest")
        evidence = frame_trace(job, args.samples, args.trace or runtime["GITDOC_RENDER_TRACE"],
                               manifest=args.prior_manifest, candidate=receipt["candidate"])
    print(json.dumps({"candidate": receipt["candidate"], "case_id": case, "action": args.action,
                      **evidence}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
