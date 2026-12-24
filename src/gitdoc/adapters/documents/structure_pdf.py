"""PDFium evidence from stored text and graphics. No OCR or external renderer runs here."""

import base64
import io
import json
import math
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from pypdfium2 import PdfDocument, PdfiumError, raw

from gitdoc.domain.document_blocks import Block, encoded
from .structure_source import Collector, ExtractionLimit, MAX_SOURCE

MAX_PAGES = 300
MAX_CHARACTERS = 220000
MAX_GRAPHICS = 512
MAX_RENDER_PIXELS = 24_000_000
PDF_TIMEOUT = 20
APP_ROOT = Path(__file__).resolve().parents[4]


def union(boxes):
    if not boxes:
        return None
    return [round(min(box[0] for box in boxes), 3), round(min(box[1] for box in boxes), 3),
            round(max(box[2] for box in boxes), 3), round(max(box[3] for box in boxes), 3)]


def digital_lines(text, count):
    chunks, boxes = [], []
    for index in range(count):
        code = raw.FPDFText_GetUnicode(text, index)
        if code in (10, 13):
            if chunks:
                yield "".join(chunks).strip(), union(boxes)
                chunks, boxes = [], []
            continue
        if raw.FPDFText_HasUnicodeMapError(text, index) == 1 or not 0 < code <= 0x10ffff:
            code = 0xfffd
        chunks.append(chr(code))
        if not raw.FPDFText_IsGenerated(text, index):
            try:
                box = text.get_charbox(index)
            except PdfiumError:
                continue
            if all(math.isfinite(value) for value in box):
                boxes.append(box)
    if chunks:
        yield "".join(chunks).strip(), union(boxes)


def page_graphics(page):
    images, paths = [], []
    for index, obj in enumerate(page.get_objects(max_depth=1)):
        if index >= MAX_GRAPHICS:
            raise ExtractionLimit("PDF page exceeds the page object limit.")
        kind = raw.FPDFPageObj_GetType(obj)
        if kind not in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING,
                        raw.FPDF_PAGEOBJ_FORM):
            continue
        box = obj.get_bounds()
        if not all(math.isfinite(value) for value in box):
            continue
        if kind == raw.FPDF_PAGEOBJ_IMAGE:
            images.append((index, union([box])))
        else:
            paths.append(box)
    return images, union(paths)


def render_graphics(page, out, source, images, paths, dimensions, labels):
    # A full-page composite preserves rotation, clipping, transparency and image masks.
    width, height = dimensions
    scale = 1000 / max(width, height)
    with closing(page.render(scale=scale, rev_byteorder=True, may_draw_forms=False, draw_annots=False)) as bitmap:
        buffer = io.BytesIO()
        bitmap.to_pil().convert("RGB").save(buffer, format="PNG")
    out.image(buffer.getvalue(), {**source, "region": "page", "size_pt": list(dimensions),
                                  "image_regions": [{"object_index": index, "bbox_pt": box}
                                                    for index, box in images],
                                  "vector_region_bbox_pt": paths},
              evidence="pdf_page_render", labels=labels)


def within(box, region):
    return region[0] <= box[0] <= box[2] <= region[2] and region[1] <= box[1] <= box[3] <= region[3]


def _read_pdf(data, out):
    with PdfDocument(data) as document:
        if len(document) > MAX_PAGES:
            raise ExtractionLimit("PDF exceeds the page limit.")
        characters = pixels = 0
        for index in range(len(document)):
            source = {"page": index + 1, "coordinate_system": "pdf_user_space_points"}
            with closing(document[index]) as page, closing(page.get_textpage()) as text:
                count = text.count_chars()
                characters += count
                if characters > MAX_CHARACTERS:
                    raise ExtractionLimit("PDF exceeds the digital text character limit.")
                seen_text = False
                lines = []
                for value, box in digital_lines(text, count):
                    # Normalize paired UTF-16 surrogates, if returned by the native text API.
                    value = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
                    location = {**source, "bbox_pt": box}
                    if "\ufffd" in value:
                        out.unreadable(location, "text", "pdf_unicode_mapping_incomplete")
                    if value and value.strip("\ufffd").strip():
                        out.emit("paragraph", location, text=value, evidence="pdf_text_layer")
                        seen_text = True
                        if box and "\ufffd" not in value:
                            lines.append((box, value))
                images, paths = page_graphics(page)
                if not seen_text:
                    out.unreadable(source, "text", "ocr_not_performed" if images or paths else
                                   "no_extractable_text_layer", evidence="pdf_text_layer")
                if images or paths:
                    dimensions = page.get_size()
                    if not all(math.isfinite(n) and 1 <= n <= 14400 for n in dimensions):
                        out.unreadable(source, "image", "pdf_page_dimensions_out_of_range")
                        continue
                    factor = 1000 / max(dimensions)
                    pixels += math.ceil(dimensions[0] * factor) * math.ceil(dimensions[1] * factor)
                    if pixels > MAX_RENDER_PIXELS:
                        out.unreadable(source, "image", "pdf_render_pixel_budget")
                        continue
                    try:
                        # Text from the digital layer can be linked to detected graphic regions.
                        regions = [box for _, box in images] + ([paths] if paths else [])
                        labels = [value for box, value in lines if any(within(box, area) for area in regions)]
                        render_graphics(page, out, source, images, paths, dimensions, labels)
                    except PdfiumError:
                        out.unreadable(source, "image", "pdf_page_render_failed")


def _worker():
    # Bound the native decoder before it accesses source bytes. The parent enforces a
    # wall-clock deadline on every platform, including Windows.
    if sys.platform != "win32":
        import resource

        def restrict(kind, maximum):
            soft, hard = resource.getrlimit(kind)
            resource.setrlimit(kind, (min(soft, maximum) if soft >= 0 else maximum, hard))

        restrict(resource.RLIMIT_CPU, PDF_TIMEOUT - 2)
        if sys.platform.startswith("linux"):
            restrict(resource.RLIMIT_AS, 768 * 1024 * 1024)

    sys.stdout.buffer.write(decode(sys.stdin.buffer.read(MAX_SOURCE + 1)))


def decode(data):
    """Return the decoder's wire response. The isolated child runs this after applying its limits."""
    out = Collector({})
    try:
        if len(data) > MAX_SOURCE:
            raise ExtractionLimit("PDF exceeds the source byte limit.")
        _read_pdf(data, out)
    except ExtractionLimit as error:
        return encoded({"limit": str(error)})
    result = out.result
    return encoded({
        "blocks": [vars(block) for block in result.blocks],
        "assets": {key: [mime, base64.b64encode(asset).decode("ascii")]
                   for key, (mime, asset) in result.assets.items()},
    })


def run_decoder(data):
    """Run the native PDF decoder in a bounded child process and return its wire response."""
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import gitdoc_src; "
              "from gitdoc.adapters.documents.structure_pdf import _worker; _worker()")
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(APP_ROOT)], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=PDF_TIMEOUT,
                                check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ExtractionLimit("PDF decoding exceeded the time limit.") from error
    except subprocess.CalledProcessError as error:
        raise ValueError("PDF decoder could not read the source.") from error
    return result.stdout


def read_pdf(data, out):
    response = json.loads(run_decoder(data))
    if "limit" in response:
        raise ExtractionLimit(response["limit"])
    out.result.blocks.extend(Block(**block) for block in response["blocks"])
    out.result.assets.update({key: (mime, base64.b64decode(asset, validate=True))
                              for key, (mime, asset) in response["assets"].items()})
