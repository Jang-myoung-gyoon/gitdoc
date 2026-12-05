"""Trace the DOCX confirmed-frame path through the product entry points.

Run from the repository root on a pinned build:

    python qa/perf/docx_confirmed_frame.py --samples 20 --output /tmp/gitdoc-docx-frame.json

The script drives the same ``deck_open`` / ``deck_page`` / ``deck_save`` bridge
operations the desktop shell calls, on two synthetic DOCX files, in an isolated
synthetic database and preview cache. No user document, data directory or
running Office session is touched.

Matrix: document (small, multi) x cache (initial, reused) x raster backend
(operating = PDFium, fallback = pdftoppm after a forced PDFium failure).

Measured per sample, from ``render_trace`` events that share one request ID:

* open      ``deck_open`` -> first frame PNG ready and decoded to RGBA
* confirmed text edit ``deck_page`` -> exact-layout frame PNG ready and decoded
* save      ``deck_save`` -> stored version
* reopen    ``deck_open`` of the saved version -> frame decoded

Conversion is one LibreOffice process run, so process start, document load,
layout and PDF export are one span; a separate ``--terminate_after_init`` probe
measures process start with a fresh profile so the remainder can be shown as a
derived range. The draft frame and the GPU upload/present happen only in the
desktop shell; they are reported as not observed here and are captured in the
app with ``GITDOC_RENDER_TRACE`` (events ``draft_input``, ``draft_next_frame``,
``shell_texture_queued`` and ``shell_next_frame``).
"""

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGET_P50_MS = 300
TARGET_P95_MS = 500
DOCUMENTS = {"small": 1, "multi": 12}
PARAGRAPHS_PER_PAGE = 6


def percentile(values, fraction):
    """Nearest-rank percentile; ``None`` for no samples."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def summarize(values):
    values = [value for value in values if value is not None]
    if not values:
        return {"n": 0, "p50": None, "p95": None, "max": None}
    return {"n": len(values), "p50": round(statistics.median(values), 1),
            "p95": round(percentile(values, .95), 1), "max": round(max(values), 1)}


def verdict(confirmed, display_observed=False):
    """Judge input -> confirmed frame against p50 <= 300 ms and p95 <= 500 ms.

    Without an observed screen display the measured frame-ready time is only a
    lower bound: it can prove a miss but not a pass.
    """
    if not confirmed["n"]:
        return {"status": "not-measured"}
    misses = {}
    if confirmed["p50"] > TARGET_P50_MS:
        misses["p50_ms"] = confirmed["p50"]
    if confirmed["p95"] > TARGET_P95_MS:
        misses["p95_ms"] = confirmed["p95"]
    if misses:
        return {"status": "fail", "misses": misses,
                "basis": "display" if display_observed else "frame-ready lower bound"}
    return {"status": "pass" if display_observed else "undetermined-display-not-observed",
            "p50_ms": confirmed["p50"], "p95_ms": confirmed["p95"]}


def fixture(pages):
    """Deterministic DOCX with ``pages`` pages of short Korean/Latin paragraphs."""
    from lxml import etree

    from blank_documents import blank_bytes
    from editing import WORD, XML_SPACE, open_package, parse_part, rewrite_package

    w = f"{{{WORD}}}"
    with open_package(blank_bytes("docx")) as archive:
        root = parse_part(archive, "word/document.xml")
        body = root.find(w + "body")
        section = body.find(w + "sectPr")
        for node in tuple(body):
            if node is not section:
                body.remove(node)
        for page in range(1, pages + 1):
            for line in range(1, PARAGRAPHS_PER_PAGE + 1):
                paragraph = etree.Element(w + "p")
                text = etree.SubElement(etree.SubElement(paragraph, w + "r"), w + "t")
                text.set(XML_SPACE, "preserve")
                text.text = f"합성 {page}쪽 {line}문단 Synthetic page {page} paragraph {line}"
                section.addprevious(paragraph)
            if page < pages:
                paragraph = etree.Element(w + "p")
                etree.SubElement(etree.SubElement(paragraph, w + "r"), w + "br").set(w + "type", "page")
                section.addprevious(paragraph)
        return rewrite_package(archive, {"word/document.xml": root})


def command_output(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=60, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def package_version(name):
    from importlib import metadata
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


class Run:
    """One isolated database and preview cache with traced product calls."""

    def __init__(self, work):
        import preview
        import store

        self.work = work
        store.DATABASE = work / "synthetic.sqlite3"
        preview.CACHE = work / "previews"
        preview.CACHE.mkdir(parents=True)
        store.initialize()
        store.set_desktop_review(False)
        for cached in (preview.cached_png, preview.page_dimensions, preview.page_sizes,
                       preview.requires_poppler, preview.unembedded_fonts):
            cached.cache_clear()

    def register(self, name, data):
        from desktop.bridge import detail, register

        source = self.work / f"{name}.docx"
        source.write_bytes(data)
        doc = register(str(source), f"Synthetic {name} DOCX")
        return doc, detail(doc, "main")["branch"]["head_id"]


def decode(result):
    from PIL import Image

    started = time.perf_counter()
    with Image.open(result["image"]) as image:
        image.convert("RGBA").load()
    return (time.perf_counter() - started) * 1000


def traced(call):
    """Run one bridge call and return its result, wall time and trace events."""
    import render_trace

    render_trace.events(clear=True)
    started = time.perf_counter()
    result = call()
    elapsed = (time.perf_counter() - started) * 1000
    return result, elapsed, render_trace.events(clear=True)


def spans(events, name):
    return [event for event in events if event["name"] == name]


def total(events, name):
    return sum(event["ms"] for event in spans(events, name))


def sample(session, doc, base, page, index):
    """Open, edit one paragraph, save and reopen; return per-phase measurements."""
    measured = {}
    opened, elapsed, events = traced(lambda: session.open(doc, "main", base, page))
    measured["open"] = {"bridge_ms": elapsed, "decode_ms": decode(opened), "events": events}
    target = next(item for item in opened["objects"] if item.get("text"))
    edit = {"target": {"id": target["id"]}, "text": f"{target['text']} 편집 edit {index}"}
    changed, elapsed, events = traced(lambda: session.page(number=opened["page"], text_edit=edit))
    measured["confirmed"] = {"bridge_ms": elapsed, "decode_ms": decode(changed), "events": events,
                             "count": changed["count"]}
    saved, elapsed, events = traced(lambda: session.save(f"Synthetic perf edit {index}", changed["page"]))
    measured["save"] = {"bridge_ms": elapsed, "events": events}
    reopened, elapsed, events = traced(lambda: session.open(doc, "main", saved["id"], page))
    measured["reopen"] = {"bridge_ms": elapsed, "decode_ms": decode(reopened), "events": events}
    session.close()
    return measured, saved["id"]


def series(work, name, pages, samples, *, reused):
    """Run ``samples`` open/edit/save/reopen cycles.

    ``initial``: every sample starts from an empty preview cache.
    ``reused``: the identical cycle was rendered once in the same cache first,
    so every PDF and raster in the measured cycle can be a cache hit.
    """
    from desktop.bridge import CanvasSession

    data = fixture(pages)
    page = 2 if pages > 1 else 1
    results = []
    if reused:
        run = Run(work / "reused")
        primer, primed = run.register(name + "-primer", data)
        measured, current = run.register(name, data)
        for index in range(samples):
            primed = sample(CanvasSession(), primer, primed, page, index)[1]
            result, current = sample(CanvasSession(), measured, current, page, index)
            results.append(result)
    else:
        for index in range(samples):
            run = Run(work / f"initial-{index}")
            doc, base = run.register(name, data)
            results.append(sample(CanvasSession(), doc, base, page, 0)[0])
    return hashlib.sha256(data).hexdigest(), results


def phase_report(results, phase):
    rows = [result[phase] for result in results]
    report = {"wall_ms": summarize([row["bridge_ms"] + row.get("decode_ms", 0) for row in rows]),
              "bridge_ms": summarize([row["bridge_ms"] for row in rows])}
    if "decode_ms" in rows[0]:
        report["decode_proxy_ms"] = summarize([row["decode_ms"] for row in rows])
    events = [row["events"] for row in rows]
    for name in ("edit_apply", "convert", "pdf_ready", "raster", "raster_ready", "frame_ready"):
        if any(spans(items, name) for items in events):
            report[f"{name}_ms"] = summarize([total(items, name) for items in events])
    conversions = [len(spans(items, "convert")) for items in events]
    report["calls"] = len(rows)
    report["conversions"] = {"total": sum(conversions), "per_call_max": max(conversions, default=0),
                             "per_call_p50": statistics.median(conversions) if conversions else 0}
    report["pdf_cache_hits"] = sum(event.get("cache_hit") is True for items in events
                                   for event in spans(items, "pdf_ready"))
    backends = {}
    for items in events:
        for event in spans(items, "raster"):
            key = event["backend"] + (f"({event['fallback']})" if event.get("fallback") else "")
            backends[key] = backends.get(key, 0) + 1
    report["raster_backends"] = backends
    if "frame_ready_ms" in report:
        # Layout analysis and object-position probes inside the editor render:
        # frame_ready minus the PDF and raster spans it contains.
        report["analysis_derived_ms"] = summarize([
            total(items, "frame_ready") - total(items, "pdf_ready") - total(items, "raster_ready")
            for items in events])
    return report


def startup_probe(samples):
    """LibreOffice process start with a fresh profile and no document."""
    import preview

    command = preview.executable("soffice", "DOCVERS_SOFFICE", preview.BUNDLED_BIN / "soffice")
    values = []
    for _ in range(samples):
        with tempfile.TemporaryDirectory(prefix="gitdoc-soffice-start-") as directory:
            folder = Path(directory)
            profile = preview.office_profile(folder)
            started = time.perf_counter()
            try:
                preview.run_office_converter(command, ["--headless", "--terminate_after_init"], profile, folder,
                                             preview.font_environment(preview.CACHE))
            except preview.PreviewError as error:
                return dict(summarize(values), error=str(error))
            values.append((time.perf_counter() - started) * 1000)
    return summarize(values)


def environment():
    import preview
    from font_policy import policy_key

    soffice = preview.executable("soffice", "DOCVERS_SOFFICE", preview.BUNDLED_BIN / "soffice")
    try:
        pdftoppm = preview.executable("pdftoppm", "DOCVERS_PDFTOPPM", preview.BUNDLED_BIN / "pdftoppm")
    except preview.PreviewError:
        pdftoppm = None
    return {
        "commit": command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"]),
        "dirty": bool(command_output(["git", "-C", str(ROOT), "status", "--porcelain"])),
        "platform": platform.platform(), "machine": platform.machine(), "python": sys.version.split()[0],
        "soffice": command_output([soffice, "--version"]),
        "pdftoppm": command_output([pdftoppm, "-v"]) if pdftoppm else None,
        "pypdfium2": package_version("pypdfium2"), "font_policy": policy_key(),
    }


def combination(work, name, pages, samples, cache, backend):
    from unittest.mock import patch

    from pypdfium2 import PdfiumError

    import preview

    folder = work / f"{name}-{cache}-{backend}"
    if backend == "fallback":
        # The real fallback branch: PDFium fails and pdftoppm rasterizes the same PDF.
        forced = patch.object(preview, "pdfium_png", side_effect=PdfiumError("forced fallback"))
    else:
        forced = patch.object(preview, "pdfium_png", preview.pdfium_png)
    with forced:
        digest, results = series(folder, name, pages, samples, reused=cache == "reused")
    phases = {phase: phase_report(results, phase) for phase in ("open", "confirmed", "save", "reopen")}
    confirmed = phases["confirmed"]
    confirmed["draft_frame"] = "not-observed: drawn by the desktop shell (trace draft_input/draft_next_frame)"
    confirmed["display"] = ("not-observed: GPU upload and present happen in the desktop shell "
                            "(trace shell_texture_queued/shell_next_frame)")
    return {"document": name, "pages": pages, "document_sha256": digest, "cache": cache,
            "backend": backend, "samples": samples, "phases": phases,
            "pdf_generated_vs_frame": {"pdf_ready_ms": confirmed.get("pdf_ready_ms"),
                                       "frame_ready_decoded_ms": confirmed["wall_ms"]},
            "verdict": verdict(confirmed["wall_ms"])}


def report(options, work):
    import preview

    # Keep font configuration written by the probes inside the isolated work tree.
    preview.CACHE = work / "startup-cache"
    preview.CACHE.mkdir(parents=True)
    started = time.perf_counter()
    try:
        preview.executable("pdftoppm", "DOCVERS_PDFTOPPM", preview.BUNDLED_BIN / "pdftoppm")
        fallback = True
    except preview.PreviewError:
        fallback = False
    results = {"environment": environment(),
               "targets": {"confirmed_p50_ms": TARGET_P50_MS, "confirmed_p95_ms": TARGET_P95_MS},
               "office_startup_ms": startup_probe(options.startup_samples), "combinations": []}
    for name, pages in DOCUMENTS.items():
        if name == "multi":
            pages = options.multi_pages
        for cache in ("initial", "reused"):
            for backend in ("operating", "fallback"):
                if backend == "fallback" and not fallback:
                    results["combinations"].append({"document": name, "cache": cache, "backend": backend,
                                                    "verdict": {"status": "not-measured: pdftoppm unavailable"}})
                    continue
                results["combinations"].append(
                    combination(work, name, pages, options.samples, cache, backend))
    startup = results["office_startup_ms"]["p50"]
    for item in results["combinations"]:
        convert = item.get("phases", {}).get("confirmed", {}).get("convert_ms")
        if convert and convert["n"] and startup is not None:
            # Process start cannot be split out of a single converter run; this
            # subtracts the separate start probe and is an estimate, not a span.
            item["phases"]["confirmed"]["load_layout_export_estimated_ms"] = {
                "p50": round(convert["p50"] - startup, 1),
                "covers": "document_load+layout+pdf_export (convert p50 minus startup probe p50)"}
    results["elapsed_s"] = round(time.perf_counter() - started, 1)
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--startup-samples", type=int, default=10)
    parser.add_argument("--multi-pages", type=int, default=DOCUMENTS["multi"])
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="gitdoc-docx-frame-"))
    os.environ["DOCVERS_DB"] = str(work / "synthetic.sqlite3")
    os.environ.pop("GITDOC_RENDER_TRACE", None)
    sys.path.insert(0, str(ROOT))
    try:
        text = json.dumps(report(options, work), ensure_ascii=False, indent=2)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if options.output:
        options.output.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
