"""Poppler page raster cases shared by the real pdftoppm child and a product double.

GitDoc rasterizes a PDF with unembedded fonts through ``pdftoppm``. Product checks replace
that child with ``pdftoppm_double``, which draws the requested page with PDFium in process.
The contract covers page selection, crop, rotation, output size, ink position and errors.
Glyph shapes, substituted font metrics and antialiasing differ between the two rasterizers
and are not claimed as equivalent.
"""

import hashlib
import io
import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, RectangleObject
from pypdfium2 import PdfiumError

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import preview
from gitdoc.adapters.documents.external_tools import PreviewError

CONTRACT = Path(__file__).with_name("pdf-raster-v1.json")
SYNTHETIC_PDFTOPPM = "synthetic-pdftoppm"
FAILURE = "문서 미리보기를 생성할 수 없습니다. 원본 파일을 확인하세요."


def synthetic_pdf(*contents, size=(330, 220), crop=None, rotate=0):
    """Every page names Helvetica without embedding it, so GitDoc selects Poppler."""
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for content in contents:
        page = writer.add_blank_page(*size)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject("/Contents")] = writer._add_object(stream)
        if crop:
            page[NameObject("/CropBox")] = RectangleObject(crop)
        if rotate:
            page.rotate(rotate)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


FIRST = b"0.1 0.2 0.5 rg 33 44 66 55 re f"
SECOND = b"0.1 0.2 0.5 rg 198 121 66 55 re f"
INPUTS = {
    "text": lambda: synthetic_pdf(b"BT /F1 22 Tf 33 132 Td (Raster 7) Tj ET"),
    "two_pages": lambda: synthetic_pdf(FIRST, SECOND),
    "rotated_crop": lambda: synthetic_pdf(b"0.1 0.2 0.5 rg 31 41 22 33 re f", size=(200, 250),
                                          crop=(20, 30, 130, 195), rotate=90),
    "malformed": lambda: b"not a PDF document\n",
}


def load_contract():
    spec = json.loads(CONTRACT.read_text(encoding="utf-8"))
    if spec["contract"] != "pdf-raster" or spec["version"] != 1:
        raise ValueError("Unsupported PDF raster contract")
    return spec


def input_digests():
    return {name: hashlib.sha256(build()).hexdigest() for name, build in INPUTS.items()}


def pdfium_page(path, number):
    """Product double: the requested page, with the child's non-zero exit mapping."""
    try:
        return preview.pdfium_png(path, number)
    except (PdfiumError, IndexError, OSError, ValueError) as error:
        raise PreviewError(FAILURE) from error


@contextmanager
def pdftoppm_double(render=pdfium_page):
    """Route pdftoppm discovery and page rasters to the double. Yield the requested pages."""
    calls = []
    real_executable, real_run = preview.executable, preview.run_converter

    def executable(name, env_name, alternative):
        return SYNTHETIC_PDFTOPPM if name == "pdftoppm" else real_executable(name, env_name, alternative)

    def run_converter(args, cwd, env=None, **options):
        if args[0] != SYNTHETIC_PDFTOPPM:
            return real_run(args, cwd, env, **options)
        path, number = Path(args[-1]), int(args[2])
        expected = ["-f", str(number), "-l", str(number), "-cropbox", "-png", "-scale-to", "1650",
                    "-singlefile", str(path)]
        if list(args[1:]) != expected:
            raise AssertionError(f"The pdftoppm double does not model {args[1:]}")
        calls.append(number)
        return render(path, number)

    # Cached pages must not cross between the double and another rasterizer.
    preview.cached_png.cache_clear()
    try:
        with patch.object(preview, "executable", executable), patch.object(preview, "run_converter", run_converter):
            yield calls
    finally:
        preview.cached_png.cache_clear()


def observe(case):
    """Rasterize one case through GitDoc with whichever pdftoppm is active."""
    with tempfile.TemporaryDirectory(prefix="gitdoc-raster-contract-") as directory:
        folder = Path(directory)
        path = folder / "source.pdf"
        path.write_bytes(INPUTS[case["input"]]())
        with patch.object(preview, "CACHE", folder):
            try:
                data, pdfium = preview.preview_raster(path, case["page"], prefer_pdfium=True)
            except PreviewError:
                return {"id": case["id"], "outcome": "preview_error"}
    with Image.open(io.BytesIO(data)) as image:
        page = image.convert("RGB")
    ink = ImageChops.difference(page, Image.new("RGB", page.size, "white")).convert("L")
    box = ink.point([0] * 65 + [255] * 191).getbbox()
    return {"id": case["id"], "outcome": "ok", "backend": "pdfium" if pdfium else "pdftoppm",
            "size": list(page.size), "ink": box and list(box)}


def matches(case, observed):
    expected = case["expect"]
    if observed["outcome"] != expected["outcome"] or expected["outcome"] != "ok":
        return observed["outcome"] == expected["outcome"]
    if observed["backend"] != "pdftoppm" or observed["size"] != expected["size"] or not observed["ink"]:
        return False
    left, top, right, bottom = observed["ink"]
    if "ink" in expected:
        return all(abs(a - b) <= expected["tolerance"] for a, b in zip(observed["ink"], expected["ink"]))
    outer = expected["ink_within"]
    return (outer[0] <= left and outer[1] <= top and right <= outer[2] and bottom <= outer[3]
            and right - left >= expected["min_width"])


def mismatches(cases):
    return [case["id"] for case in cases if not matches(case, observe(case))]


def shifted_contract():
    """A contract that expects the second page's rectangle at the first page's position."""
    cases = load_contract()["cases"]
    first, second = (next(case for case in cases if case["id"] == name) for name in ("first_page", "second_page"))
    second["expect"]["ink"] = first["expect"]["ink"]
    return cases
