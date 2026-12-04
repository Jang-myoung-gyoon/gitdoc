"""Measure DOCX/PPTX edit render paths on synthetic documents.

Run from the repository root:

    python qa/perf/office_render_paths.py --output /tmp/gitdoc-render-paths.json

Every conversion uses a fresh isolated LibreOffice profile in a private
temporary directory, the same as the desktop editor. No user document, data
directory or running Office session is touched. The script compares:

* ``full``      whole-document PDF export (the current ``preview_path`` miss)
* ``range``     whole-document import with ``PageRange`` for one page/slide
* ``isolated``  PPTX only: a one-slide copy that keeps master/layout/theme

Session reuse (one long-lived Office process) is not implemented here, so its
result is reported as ``not-measured`` instead of being estimated.
"""

import argparse
import io
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = Path(tempfile.mkdtemp(prefix="gitdoc-render-paths-"))
os.environ["DOCVERS_DB"] = str(WORK / "synthetic.sqlite3")
sys.path.insert(0, str(ROOT))

try:
    import resource
except ImportError:  # Windows
    resource = None

from xml.sax.saxutils import escape  # noqa: E402
from zipfile import ZIP_DEFLATED, ZipFile  # noqa: E402

from PIL import Image, ImageChops  # noqa: E402
from pptx import Presentation  # noqa: E402

import preview  # noqa: E402
from desktop.presentation import isolated_slide, save  # noqa: E402

preview.CACHE = WORK / "cache"
preview.CACHE.mkdir()


def deck(count, marker):
    presentation = Presentation()
    for number in range(1, count + 1):
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = f"합성 슬라이드 {number} Synthetic slide"
        slide.placeholders[1].text_frame.text = f"본문 {number} body text {marker if number == 2 else ''}"
    return save(presentation)


WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"


def document(count, marker):
    body = []
    for number in range(1, count + 1):
        text = escape(f"합성 쪽 {number} Synthetic page 본문 body text {marker if number == 2 else ''}")
        body.append(f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>')
        if number < count:
            body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{WORD}"><w:body>{"".join(body)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>',
    }
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, xml in parts.items():
            archive.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + xml)
    return output.getvalue()


def children_usage():
    if resource is None:
        return 0.0, 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime, usage.ru_maxrss


def run(extension, data, page_range=None, page=1):
    folder = Path(tempfile.mkdtemp(dir=WORK))
    source = folder / f"document.{extension}"
    source.write_bytes(data)
    cpu_before, _ = children_usage()
    started = time.perf_counter()
    preview.convert(source, folder / "document.pdf", extension, page_range=page_range,
                    hidden_slides=extension == "pptx" and page_range is not None)
    converted = time.perf_counter()
    pdf = folder / "document.pdf"
    pages = len(preview.read_page_dimensions(pdf))
    png = preview.pdfium_png(pdf, page)
    rastered = time.perf_counter()
    cpu_after, max_rss = children_usage()
    image = Image.open(io.BytesIO(png)).convert("RGB")
    return image, {"convert_s": converted - started, "raster_s": rastered - converted,
                   "total_s": rastered - started, "child_cpu_s": cpu_after - cpu_before,
                   "children_max_rss": max_rss, "pdf_pages": pages}


def difference(first, second):
    if first.size != second.size:
        return {"same_size": False}
    delta = ImageChops.difference(first, second)
    return {"same_size": True, "bbox": delta.getbbox(), "max": max(high for _, high in delta.getextrema())}


def summary(samples, key):
    values = sorted(sample[key] for sample in samples)
    if not values:
        return None
    p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
    return {"p50": statistics.median(values), "p95": p95, "max": values[-1], "n": len(values)}


def measure(extension, count, repetitions):
    builder = deck if extension == "pptx" else document
    modes = {"full": [], "range": []}
    if extension == "pptx":
        modes["isolated"] = []
    comparisons = []
    for repetition in range(repetitions):
        data = builder(count, f"편집 edit {repetition}")
        full, sample = run(extension, data, page=2)
        modes["full"].append(sample)
        ranged, sample = run(extension, data, page_range="2")
        modes["range"].append(sample)
        compare = {"range_vs_full": difference(ranged, full)}
        if extension == "pptx":
            single, reason = isolated_slide(data, 1)
            if single is None:
                compare["isolated"] = f"fallback:{reason}"
            else:
                isolated, sample = run(extension, single)
                modes["isolated"].append(sample)
                compare["isolated_vs_full"] = difference(isolated, full)
        comparisons.append(compare)
    return {
        "extension": extension, "pages": count, "repetitions": repetitions,
        "modes": {mode: {key: summary(samples, key) for key in ("convert_s", "raster_s", "total_s", "child_cpu_s")}
                  | {"pdf_pages": sorted({s["pdf_pages"] for s in samples}),
                     "children_max_rss": max((s["children_max_rss"] for s in samples), default=0)}
                  for mode, samples in modes.items()},
        "comparisons": comparisons,
        "session_reuse": "not-measured",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", default="3,30")
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    try:
        report(options)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


def report(options):
    preview.conversion_log(clear=True)
    results = {"soffice": preview.executable("soffice", "DOCVERS_SOFFICE", preview.BUNDLED_BIN / "soffice"),
               "platform": sys.platform, "runs": []}
    for extension in ("pptx", "docx"):
        for count in map(int, options.sizes.split(",")):
            results["runs"].append(measure(extension, count, options.repetitions))
    results["conversions"] = len(preview.conversion_log(clear=True))
    text = json.dumps(results, ensure_ascii=False, indent=2, default=str)
    if options.output:
        options.output.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
