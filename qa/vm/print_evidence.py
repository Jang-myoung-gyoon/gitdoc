"""Guest-only input plan and inspection of Safari's saved synthetic PDFs.

Usage: python -B qa/vm/print_evidence.py JOB_DIR PRODUCT_QA_REQUEST_JSON CASE_ID
Use the paths in the preparation receipt to save or move the actual Safari output.
The inspector reads those files once and records measurements on those exact bytes.
"""

import argparse
from contextlib import closing
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
import json
from pathlib import Path
import sys


HANDOFF = "print_pdf_evidence_handoff"
PREFIX = "web.viewer.print."
PDF_LIMIT = 20_000_000  # Existing VM evidence collector's per-file limit.
LETTER = (612, 792)
A4 = (595.28, 841.89)
LANDSCAPE_A4 = A4[::-1]
FOCUS_SCRIPT = "inputs/print-cancel-focus.js"


def output(name, kind, *, variant="b", pages=tuple(range(1, 9)), paper=None):
    return {"file": f"evidence/print-{name}.pdf", "kind": kind, "variant": variant,
            "method": "original-size" if name.endswith("-original") else "system-print",
            "source_pages": list(pages), "paper_pt": list(paper) if paper else None}


OUTPUTS = {
    PREFIX + "pdf-output": [
        output("pdf-b-original", "pdf"),
        output("pdf-b-letter", "pdf", paper=LETTER),
        output("pdf-b-a4-landscape", "pdf", paper=LANDSCAPE_A4),
    ],
    PREFIX + "hwp-output": [output("hwp-b-original", "hwp", paper=A4), output("hwp-b-letter", "hwp", paper=LETTER)],
    PREFIX + "hwp-page-count": [
        output("hwp-table-original", "hwp-table", pages=(1, 2), paper=A4),
        output("hwp-table-letter", "hwp-table", pages=(1, 2), paper=LETTER),
    ],
    PREFIX + "xlsx-output": [
        output("xlsx-b-original", "xlsx", pages=(1, 2), paper=LANDSCAPE_A4),
        output("xlsx-b-letter", "xlsx", pages=(1, 2), paper=LETTER),
        output("xlsx-b-a4-landscape", "xlsx", pages=(1, 2), paper=LANDSCAPE_A4),
        output("xlsx-b-a4-landscape-page2", "xlsx", pages=(2,), paper=LANDSCAPE_A4),
    ],
    PREFIX + "compare-version": [
        output(f"compare-{kind}-{variant}-{mode}", kind, variant=variant, paper=paper)
        for kind, original in (("pdf", None), ("hwp", A4))
        for variant in ("a", "b")
        for mode, paper in (("original", original), ("letter", LETTER))
    ],
}


def prepare_handoff(job, cases, selected, job_path):
    actions = {}
    for case_id in sorted(selected & OUTPUTS.keys()):
        actions[case_id] = {
            "outputs": OUTPUTS[case_id],
            "runner": {"script": "qa/vm/print_evidence.py", "case_id": case_id},
            "steps": [
                "Use the prepared case routes and reuse its completed observations. Save only the PDFs listed here.",
                "For each system-print output, use Safari's system dialog and record the selected paper, orientation, "
                "scale and page range. Save into the guest job's evidence directory with the specified filename.",
                "For each original-size output, use the viewer's download button (in the matching version group for "
                "comparison). In Finder, move that completed download to its exact evidence path immediately, before "
                "any other download. Keep the displayed download filename in the case evidence. Use an empty target.",
                "Run the listed guest inspector with JOB_DIR, PRODUCT_QA_REQUEST_JSON and CASE_ID after saving. "
                "Use its PDFium PNGs to review every page against the completed Preview observations. "
                "Collect the listed PDFs with the fixed evidence collector and match the SHA-256 in the receipt's "
                "print_pdf_inspections entry. The receipt can carry measurements through existing JSON collection. "
                "The saved bytes require fixed collection and publication of the listed .pdf basenames. If that "
                "capability or the guest PDFium/pypdf runtime is unavailable, report it and retain completed evidence.",
            ],
        }

    control = PREFIX + "controls-and-cancel"
    if control in selected:
        route = cases.get(PREFIX.rstrip("."), {}).get("pdf-output", {}).get("compare")
        if route:
            script = job_path(job, FOCUS_SCRIPT)
            template = Path(__file__).with_name(script.name).read_text(encoding="utf-8")
            contents = template.replace("GITDOC_COMPARE_ROUTE", json.dumps(route))
            if not script.is_file() or script.read_text(encoding="utf-8") != contents:
                script.parent.mkdir(parents=True, exist_ok=True)
                script.write_text(contents, encoding="utf-8")
            actions[control] = {
                "route": route, "viewport_width": 1280, "start_page": 4,
                "safari_console_action": FOCUS_SCRIPT,
                "expected_active_element": '.print-toolbar[aria-controls="print-dialog"]',
                "steps": [
                    "Use the 1280 CSS px comparison at page 4. Install the observer in undocked Safari Web Inspector, "
                    "then return to the page. Click the toolbar Print button and the base version's Print button.",
                    "Click Cancel in the native print dialog with the mouse. Capture the dialog and return "
                    "timestamps. Leave the reader untouched until the observer has sampled it.",
                    "In the Inspector, read JSON.stringify(readGitDocPrintCancelFocus()) and save the log with "
                    "the case evidence. Use the samples at native return, before any Inspector input. A missing "
                    "return sample is an observation failure. Stop with stopGitDocPrintCancelFocus().",
                ],
            }
    return actions


def markers(kind, variant, number):
    if kind in {"pdf", "hwp"}:
        prefix = f"{kind.upper()} {variant.upper()} PAGE {number}"
        required = [f"{prefix} START", f"{prefix} END"]
        if kind == "hwp":
            required += ["001 한글 페이지의 스크롤을 검증합니다.", "018 한글 페이지의 스크롤을 검증합니다."]
        return required, [f"{kind.upper()} {'A' if variant == 'b' else 'B'} PAGE"]
    if kind == "hwp-table":
        return [f"인쇄 검수 {number}쪽 시작", f"표 {number}쪽 값 {number * 123}",
                f"인쇄 검수 {number}쪽 끝", str(number * 123)], [str((3 - number) * 123)]
    if number == 1:
        return ["B PRINT START"], ["B PRINT NEXT", "B END", "B EXCLUDED"]
    return ["B PRINT NEXT", "B END"], ["B PRINT START", "B EXCLUDED"]


def outline(reader, items):
    result = []
    for item in items:
        if isinstance(item, list):
            result.append(outline(reader, item))
        else:
            index = reader.get_destination_page_number(item)
            result.append({"title": item.title, "page": index + 1 if index is not None and index >= 0 else None})
    return result


def font_details(font):
    descendants = font.get("/DescendantFonts")
    detail = descendants[0].get_object() if descendants else font
    descriptor = detail.get("/FontDescriptor")
    streams = (descriptor.get_object().get(key) for key in ("/FontFile", "/FontFile2", "/FontFile3")) if descriptor else ()
    cmap = font.get("/ToUnicode")
    return {"name": str(font.get("/BaseFont", font.get("/Name", ""))),
            "embedded": (font.get("/Subtype") == "/Type3" and bool(font.get("/CharProcs")))
            or any(stream and stream.get_object().get_data() for stream in streams),
            "to_unicode": bool(cmap and cmap.get_object().get_data())}


def marker_box(text, marker):
    with closing(text.search(marker, match_case=True)) as matches:
        match = matches.get_next()
    if match is None:
        return None
    index, count = match
    boxes = [text.get_charbox(i) for i in range(index, index + count)]
    return [round(min(box[0] for box in boxes), 2), round(min(box[1] for box in boxes), 2),
            round(max(box[2] for box in boxes), 2), round(max(box[3] for box in boxes), 2)]


def frame_insets(image, scale):
    gray = image.convert("L")
    w, h = gray.size

    def stroke_centers(line):
        pixels = line.tobytes()
        ink = [index for index, value in enumerate(pixels) if value < 210]
        if not ink:
            return None
        start, last = ink[0], ink[-1]
        first_gap = next((i for i in range(start, last) if pixels[i] >= 210), None)
        last_gap = next((i for i in range(last, start, -1) if pixels[i] >= 210), None)
        if first_gap is None or last_gap is None:
            return None
        return (start + first_gap) / 2, len(pixels) - (last_gap + last + 2) / 2

    horizontal = stroke_centers(gray.crop((0, h // 2, w, h // 2 + 1)))
    vertical = stroke_centers(gray.crop((w // 2, 0, w // 2 + 1, h)))
    if horizontal and vertical:
        left, right = horizontal
        top, bottom = vertical
        return [round(value / scale, 2) for value in (left, top, right, bottom)]
    return None


def inspect_page(page, parsed, output, number, path, digest, index, inset):
    width, height = page.get_size()
    errors = []
    expected = output["paper_pt"]
    original = output["method"] == "original-size"
    kind, variant = output["kind"], output["variant"]
    if original and kind == "pdf":
        expected = (700, 480) if number == 6 else (480, 700)
    if expected and (abs(width - expected[0]) > 1 or abs(height - expected[1]) > 1):
        errors.append(f"Expected page size {expected} pt, got {(width, height)} pt")

    required, excluded = markers(kind, variant, number)
    excluded += ["더보기", "문서 보기", "인쇄할 버전 선택", "비교 버전"]
    fonts, korean_fonts = {}, set()

    def used_font(text, _cm, _tm, font, _size):
        if not text.strip() or font is None:
            return
        key = id(font)
        if key not in fonts:
            fonts[key] = font_details(font)
        if any("가" <= char <= "힣" for char in text):
            korean_fonts.add(key)

    extracted = parsed.extract_text(visitor_text=used_font)
    marker_counts = {}
    with closing(page.get_textpage()) as text:
        for backend, content in (("PDFium", text.get_text_bounded()), ("pypdf", extracted)):
            normalized = "".join(content.split())
            counts = {marker: normalized.count("".join(marker.split())) for marker in required + excluded}
            marker_counts[backend] = counts
            for marker in required:
                if counts[marker] != 1:
                    errors.append(f"{backend} expected one occurrence of {marker}")
            for marker in excluded:
                if counts[marker]:
                    errors.append(f"{backend} found excluded text {marker}")
        glyph_box = marker_box(text, required[0]) if kind == "xlsx" else None
    if kind in {"hwp", "hwp-table"} and (not fonts or not korean_fonts
            or not all(font["embedded"] for font in fonts.values())
            or not all(fonts[key]["to_unicode"] for key in korean_fonts)):
        errors.append("Expected embedded fonts and a ToUnicode map for the Korean text")
    if kind == "xlsx" and (glyph_box is None or (original and not (
            40 < glyph_box[0] < 47 and 42 < height - glyph_box[3] < 60))):
        errors.append("The sheet marker is missing or outside the expected 15 mm margin plus cell inset")

    scale = 2
    image_path = path.with_name(f"{path.stem}-{digest[:12]}-p{index:02}.png")
    if image_path.is_symlink():
        raise ValueError(f"Unexpected symlink for PDFium evidence: {image_path.name}")
    with closing(page.render(scale=scale)) as bitmap:
        image = bitmap.to_pil()
        image.save(image_path)
        insets = frame_insets(image, scale) if original and kind == "pdf" else None
    if original and kind == "pdf" and (insets is None or any(abs(value - inset) > 1 for value in insets)):
        errors.append(f"Expected four frame edges at {inset} pt, measured {insets}")
    return {"source_page": number, "size_pt": [width, height], "rotation": parsed.rotation,
            "media_box_pt": list(map(float, parsed.mediabox)), "crop_box_pt": list(map(float, parsed.cropbox)),
            "marker_counts": marker_counts, "marker_bbox_pt": glyph_box,
            "frame_stroke_insets_left_top_right_bottom_pt": insets,
            "fonts": [dict(value, used_for_korean=key in korean_fonts) for key, value in fonts.items()],
            "pdfium_png": image_path.name, "pdfium_png_sha256": sha256(image_path.read_bytes()).hexdigest(),
            "errors": errors}


def inspect_output(job, receipt, output, job_path):
    from pypdf import PdfReader
    from pypdfium2 import PdfDocument

    target = job / output["file"]
    if target.is_symlink() or not target.is_file():
        raise ValueError(f"Missing saved Safari output at {output['file']}")
    path = job_path(job, output["file"])
    with path.open("rb") as stream:
        data = stream.read(PDF_LIMIT + 1)
    if not data.startswith(b"%PDF-") or len(data) > PDF_LIMIT:
        raise ValueError(f"Expected a saved PDF within the collector byte limit: {output['file']}")
    digest = sha256(data).hexdigest()
    parsed = PdfReader(BytesIO(data))
    pages, errors = [], []
    pdf_fixture = receipt["cases"].get("web.viewer.print", {}).get("pdf-output", {})
    geometry = pdf_fixture.get("paper_expectations", {}).get("original_size_pdf", {})
    if output["kind"] == "pdf" and output["method"] == "original-size":
        index = 0 if output["variant"] == "a" else 1
        source = job_path(job, pdf_fixture["files"][index])
        if sha256(source.read_bytes()).hexdigest() != digest:
            errors.append("Original-size PDF differs from the matching fixture bytes, including its bookmarks")
    with PdfDocument(data) as pdf:
        source_pages = output["source_pages"]
        if len(pdf) != len(source_pages) or len(pdf) != len(parsed.pages):
            errors.append(f"Expected {len(source_pages)} pages, got {len(pdf)} (PDFium) and {len(parsed.pages)} (pypdf)")
        for index, (source, parsed_page) in enumerate(zip(source_pages, parsed.pages[:len(pdf)]), 1):
            with closing(pdf[index - 1]) as page:
                pages.append(inspect_page(page, parsed_page, output, source, path, digest, index,
                                          geometry.get("frame_inset_pt", 12)))
    return {"file": output["file"], "bytes": len(data), "sha256": digest,
            "bookmarks": outline(parsed, parsed.outline), "pages": pages, "errors": errors}


def main():
    from prepare import job_path, read_request, select_cases, requested_cases, write_receipt

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    parser.add_argument("case_id", choices=OUTPUTS)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    request, candidate = read_request(job_path(job, args.request))
    receipt_path = job_path(job, "evidence/prepared-fixtures.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if ((receipt.get("candidate"), receipt.get("status")) != (candidate, "prepared")
            or args.case_id not in select_cases(requested_cases(request))[-1]
            or args.case_id not in receipt.get(HANDOFF, {})):
        raise ValueError("The case has no prepared PDF evidence action for this candidate")

    from pypdf.errors import PdfReadError
    from pypdfium2 import PDFIUM_INFO, PdfiumError

    files = {}
    for output in OUTPUTS[args.case_id]:
        try:
            files[output["file"]] = inspect_output(job, receipt, output, job_path)
        except (OSError, ValueError, PdfReadError, PdfiumError) as error:
            files[output["file"]] = {"inspection_error": str(error)}
    complete = all(result.get("sha256") for result in files.values())
    issues = any(result.get("errors") or any(page["errors"] for page in result.get("pages", []))
                 for result in files.values())
    status = "inspected" if complete and not issues else "review_required"
    result = {"candidate": candidate, "case_id": args.case_id, "status": status,
              "pdfium": str(PDFIUM_INFO), "pypdfium2": version("pypdfium2"), "pypdf": version("pypdf"), "files": files}
    receipt.setdefault("print_pdf_inspections", {})[args.case_id] = result
    write_receipt(receipt_path, receipt)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(status != "inspected")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ModuleNotFoundError as error:
        sys.exit(f"Guest PDF inspection runtime unavailable: {error.name}")
