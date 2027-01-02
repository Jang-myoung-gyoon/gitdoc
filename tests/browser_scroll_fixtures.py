"""Serve synthetic reader and print fixtures through the local web app."""

import ctypes
import json
import os
import re
import sys
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree
from office_oxide import XlsxWriter
from PIL import Image, ImageChops, ImageStat
from pypdf import PdfReader
from pypdfium2 import PdfDocument, raw
from werkzeug.serving import WSGIRequestHandler, make_server

from app import app
from browser_viewer import WORKSPACE_PREFIX
from extract import matches_format
from gitdoc import bootstrap
from gitdoc.domain.layout import LayoutFallback, fallback
from gitdoc.entrypoints import formats
from preview import pdfium_png, rhwp_command, run_converter, unembedded_fonts
from uploads import load_local_file
from workflow import save_proposal


PRINT_FRAME_INSET_PT = 12


def write_fixture_pdf(path, pages, *, framed=False):
    # Embed the fixture font so page and comparison checks also run without Poppler.
    font_path = Path(__file__).resolve().parents[1] / "assets/fonts/nanummyeongjo/NanumMyeongjo-Regular.ttf"
    font_bytes = font_path.read_bytes()
    data = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
    with PdfDocument.new() as pdf:
        font = raw.FPDFText_LoadFont(pdf, data, len(data), raw.FPDF_FONT_TRUETYPE, 1)
        if not font:
            raise ValueError("Could not embed the browser fixture font")
        try:
            for width, height, markers in pages:
                with closing(pdf.new_page(width, height)) as page:
                    if framed:
                        inset = PRINT_FRAME_INSET_PT
                        frame = raw.FPDFPageObj_CreateNewRect(inset, inset, width - 2 * inset, height - 2 * inset)
                        if not frame:
                            raise ValueError("Could not create the print fixture's clipping frame")
                        raw.FPDFPage_InsertObject(page, frame)
                        if not (raw.FPDFPageObj_SetStrokeColor(frame, 150, 150, 150, 255)
                                and raw.FPDFPath_SetDrawMode(frame, raw.FPDF_FILLMODE_NONE, 1)):
                            raise ValueError("Could not draw the print fixture's clipping frame")
                    for text, x, y in markers:
                        encoded = text.encode("utf-16-le") + b"\0\0"
                        chars = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
                        line = raw.FPDFPageObj_CreateTextObj(pdf, font, 20)
                        if not line:
                            raise ValueError("Could not create a browser fixture marker")
                        raw.FPDFPage_InsertObject(page, line)
                        if not raw.FPDFText_SetText(line, chars):
                            raise ValueError("Could not encode a browser fixture marker")
                        raw.FPDFPageObj_Transform(line, 1, 0, 0, 1, x, y)
                    page.gen_content()
            pdf.save(path, flags=raw.FPDF_NO_INCREMENTAL)
        finally:
            raw.FPDFFont_Close(font)


def make_pdf(path, changed, *, for_print=False):
    if not for_print:
        return write_fixture_pdf(path, [
            (480, 700, [(f"Page {index + 1} {'changed' if changed and index == 4 else 'fixture'}", 38, 610)])
            for index in range(11)
        ])
    pages = []
    for number in range(1, 9):
        width, height = (700, 480) if number == 6 else (480, 700)
        marker = f"PDF {'B' if changed else 'A'} PAGE {number}"
        pages.append((width, height, [(marker + " START", 38, height - 90), (marker + " END", 38, 60)]))
    write_fixture_pdf(path, pages, framed=True)
    return len(pages)


def make_switch_pdf(path, changed):
    marker = "B" if changed else "A"
    sizes = [(480, 700), (700, 480)] if changed else [(410, 610)]
    write_fixture_pdf(path, [
        (width, height, [(f"SWITCH {marker} PAGE {number}", 38, height - 90)])
        for number, (width, height) in enumerate(sizes, 1)
    ], framed=True)


def make_sheet(path, changed):
    book = XlsxWriter()
    for name in ("Entries", "Summary"):
        sheet = book.add_sheet(name)
        for row in range(1, 101):
            for column in range(1, 19):
                value = "updated" if changed and (row, column) == (26, 4) else f"{row}:{column}"
                book.set_cell(sheet, row - 1, column - 1, value)
    path.write_bytes(book.to_bytes())


def make_print_sheet(path, changed):
    book = XlsxWriter()
    book.add_sheet("Sheet1")
    version = "B" if changed else "A"
    for row, column, value in ((0, 0, "PRINT START"), (20, 0, "PRINT NEXT"),
                               (39, 7, "END"), (0, 8, "EXCLUDED")):
        book.set_cell(0, row, column, f"{version} {value}")

    # Use the packaged writer and add the print settings its API does not expose.
    sheet_part = "xl/worksheets/sheet1.xml"
    book_part = "xl/workbook.xml"
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(BytesIO(book.to_bytes())) as source, ZipFile(path, "w") as destination:
        workbook = etree.fromstring(source.read(book_part))
        names = etree.SubElement(workbook, ns + "definedNames")
        area = etree.SubElement(names, ns + "definedName", name="_xlnm.Print_Area", localSheetId="0")
        area.text = "'Sheet1'!$A$1:$H$40"

        worksheet = etree.fromstring(source.read(sheet_part))
        properties = etree.Element(ns + "sheetPr")
        etree.SubElement(properties, ns + "pageSetUpPr", fitToPage="1")
        worksheet.insert(0, properties)
        columns = etree.Element(ns + "cols")
        etree.SubElement(columns, ns + "col", min="1", max="8", width="25", customWidth="1")
        data = worksheet.find(ns + "sheetData")
        data.addprevious(columns)
        by_number = {int(row.get("r")): row for row in data}
        data[:] = [by_number[number] if number in by_number else etree.Element(ns + "row", r=str(number))
                   for number in range(1, 41)]
        for row in data:
            row.attrib.update({"ht": "15", "customHeight": "1"})
        margins = dict.fromkeys(("left", "right", "top", "bottom"), str(15 / 25.4))
        etree.SubElement(worksheet, ns + "pageMargins", **margins, header="0", footer="0")
        etree.SubElement(worksheet, ns + "pageSetup", paperSize="9", orientation="landscape",
                         fitToWidth="1", fitToHeight="0")
        breaks = etree.SubElement(worksheet, ns + "rowBreaks", count="1", manualBreakCount="1")
        etree.SubElement(breaks, ns + "brk", id="20", min="0", max="16383", man="1")

        edited = {book_part: etree.tostring(workbook), sheet_part: etree.tostring(worksheet)}
        for entry in source.infolist():
            data_bytes = edited[entry.filename] if entry.filename in edited else source.read(entry)
            destination.writestr(entry, data_bytes)


def make_hwp(path, changed):
    spec = path.with_suffix(".json")
    hwpx = path.with_suffix(".hwpx")
    blocks = []
    for page in range(1, 9):
        marker = f"HWP {'B' if changed else 'A'} PAGE {page}"
        blocks.append({"type": "paragraph", "text": marker + " START"})
        blocks.extend({"type": "paragraph", "text": f"{number:03d} 한글 페이지의 스크롤을 검증합니다."}
                      for number in range(1, 19))
        blocks.append({"type": "paragraph", "text": marker + " END"})
    spec.write_text(json.dumps({"version": "1", "blocks": blocks}, ensure_ascii=False), encoding="utf-8")
    command = rhwp_command()
    env = dict(os.environ, RHWP_WEBFONT_OFFLINE="1")
    run_converter([command, "scaffold", str(spec), "-o", str(hwpx)], path.parent, env)
    paged = hwpx.with_stem(hwpx.stem + "-paged")
    paragraphs = iter(range(len(blocks)))

    def insert_break(match):
        index = next(paragraphs)
        return match[0].replace(b'pageBreak="0"', b'pageBreak="1"') if index in range(20, 160, 20) else match[0]

    with ZipFile(hwpx) as source, ZipFile(paged, "w") as destination:
        for entry in source.infolist():
            data = source.read(entry)
            if entry.filename == "Contents/section0.xml":
                data = re.sub(rb'<hp:p\b[^>]*>', insert_break, data)
            destination.writestr(entry, data)
    run_converter([command, "convert", str(paged), str(path), "--verify", "--verify-pages"], path.parent, env)
    info = json.loads(run_converter([command, "info", str(path), "--json"], path.parent, env))
    if not matches_format("hwp", path.read_bytes()) or info["format"] != "hwp5" or info["pageCount"] != 8:
        raise RuntimeError(f"Expected a native multi-page HWP 5 fixture: {path.name}")
    return info["pageCount"]


def generate_pair(folder, suffix, create, title):
    original, modified = (folder / f"{title} {name}.{suffix}" for name in ("원본", "수정본"))
    pages = create(original, False)
    revised_pages = create(modified, True)
    assert pages == revised_pages
    return original, modified, pages


def seed_pair(original, modified, title):
    return seed_uploads(load_local_file(str(original)), load_local_file(str(modified)), title)


def seed_uploads(before, after, title, *, reason="Fixture difference"):
    doc, base = bootstrap.register_document(title, before)
    target = save_proposal(doc, "main", base, after, reason)
    detail = f"{WORKSPACE_PREFIX}/documents/{doc}"
    return [f"{detail}?version={base}", f"{detail}/compare?base={base}&target={target}",
            f"{detail}?version={target}"]


def register_pair(folder, suffix, create, title):
    original, modified, pages = generate_pair(folder, suffix, create, title)
    return seed_pair(original, modified, title), pages, [original.name, modified.name]


def hangul_upload(path, changed, previews, *, for_print=False):
    text = "수정한 문장" if changed else "합성 페이지의 스크롤을 검증합니다."
    content = (path.stem + "\n" + text).encode("utf-8")
    digest = sha256(content).hexdigest()
    pdf = path.with_suffix(".pdf")
    if for_print:
        side = "B" if changed else "A"
        write_fixture_pdf(pdf, [
            (595.28, 841.89, [(f"HWP {side} PAGE {page} START", 38, 751),
                             ("한글 페이지의 스크롤을 검증합니다.", 38, 701),
                             (f"HWP {side} PAGE {page} END", 38, 60)])
            for page in range(1, 9)
        ])
    else:
        make_pdf(pdf, changed)
    previews[digest] = pdf
    return path.name, "hwp", len(content), digest, "", text, content


class QuietRequests(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def browser_fixture(folder, *, include_print):
    routes = {}
    previews = {}
    hwp = {}
    for suffix, create in (("pdf", make_pdf), ("xlsx", make_sheet), ("hwp", None)):
        long_name = "아주 긴 한글 파일 이름과 버전 변경 내용을 확인하는 테스트 문서 " * 2
        original, modified = (folder / f"{long_name}{name}.{suffix}" for name in ("원본", "수정본"))
        title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
        if create is None:
            before, after = (hangul_upload(path, changed, previews)
                             for path, changed in ((original, False), (modified, True)))
            hwp = {"pages": 11, "title": title, "filenames": [original.name, modified.name]}
        else:
            create(original, False)
            create(modified, True)
            before, after = load_local_file(str(original)), load_local_file(str(modified))
        routes[suffix] = seed_uploads(before, after, title)[:2]
    routes["reflow"] = seed_reflow(folder)
    printing = browser_print_fixtures(folder, previews) if include_print else {}
    return previews, {"routes": routes, "hwp": hwp, "printing": printing}


def seed_reflow(folder):
    from test_pdf_visual_changes import make_pdf as make_reflow_pdf

    before, after = (folder / f"reflow-{side}.pdf" for side in ("before", "after"))
    black = "0 0 0"
    make_reflow_pdf(before, [("HEAD", 710, black), ("KEEP", 640, black), ("TAIL", 60, black)])
    make_reflow_pdf(after, [("HEAD", 710, black), ("ADD1", 675, black), ("KEEP", 640, black),
                            ("ADD2", 60, black)], following_pages=[[("TAIL", 710, black)]])
    return seed_uploads(load_local_file(str(before)), load_local_file(str(after)),
                        "Text reflow comparison", reason="Inserted text")[1]


def browser_print_fixtures(folder, previews):
    def printable_pdf(path, changed):
        return make_pdf(path, changed, for_print=True)

    pdf, _, _ = register_pair(folder, "pdf", printable_pdf, "PDF print")
    switch, _, _ = register_pair(folder, "pdf", make_switch_pdf, "PDF switch")
    hwp = seed_uploads(
        *(hangul_upload(folder / f"Hangul print {side}.hwp", changed, previews, for_print=True)
          for side, changed in (("A", False), ("B", True))),
        title="HWP print",
    )
    sheets = []
    for side, changed in (("A", False), ("B", True)):
        sheet = folder / f"Sheet print {side}.xlsx"
        make_print_sheet(sheet, changed)
        upload = load_local_file(str(sheet))
        path = sheet.with_suffix(".pdf")
        # Keep the browser product test independent of Calc. The VM runs the same
        # print settings through the real converter and checks the exported pages.
        write_fixture_pdf(path, [
            (841.89, 595.28, [(f"{side} PRINT START", 43, 550)]),
            (841.89, 595.28, [(f"{side} PRINT NEXT", 43, 550), (f"{side} END", 450, 120)]),
        ])
        previews[upload[3]] = path
        sheets.append(upload)
    xlsx = seed_uploads(*sheets, title="Sheet print")
    path = folder / "Unsupported print.pdf"
    make_pdf(path, False)
    filename, _, *content = load_local_file(str(path))
    doc, version = bootstrap.register_document("Unsupported print", (filename, "unsupported", *content))
    return {"pdf": pdf, "switch": switch, "hwp": hwp, "xlsx": xlsx,
            "unsupported": f"{WORKSPACE_PREFIX}/documents/{doc}?version={version}"}


@contextmanager
def reader_fixture(folder, *, include_print=False):
    from qa.engine_contracts.document_repository import document_repository

    with ExitStack() as stack:
        stack.enter_context(document_repository())
        stack.enter_context(patch("preview.CACHE", folder / "previews"))
        previews, config = browser_fixture(folder, include_print=include_print)
        render = formats.preview_path

        def render_fixture(extension, digest, load):
            if extension == "hwp":
                assert sha256(load()).hexdigest() == digest
                return previews[digest]
            return render(extension, digest, load)

        layout = fallback(LayoutFallback.ENGINE_UNAVAILABLE)
        stack.enter_context(patch.object(formats, "preview_path", render_fixture))
        stack.enter_context(patch.object(bootstrap, "saved_hangul_preview_pdf", return_value=(None, layout)))
        stack.enter_context(patch("app.render_saved_hangul_page", return_value=layout))
        stack.enter_context(patch("app.preview_png", lambda path, number, **_: pdfium_png(path, number)))
        if include_print:
            def render_print_sheet(extension, digest, load):
                assert extension == "xlsx" and sha256(load()).hexdigest() == digest
                return previews[digest]

            stack.enter_context(patch("app.workbook_print_path", render_print_sheet))
            # The synthetic Hangul bytes cannot be converted, so print their prepared PDF.
            stack.enter_context(patch("app.hangul_print_path", lambda extension, digest, load, path: path))
        yield (config if include_print else (config["routes"], config["hwp"]))


def native_fixtures(folder):
    from store import initialize

    initialize()
    routes = {}
    title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
    for suffix, create in (("pdf", make_pdf), ("xlsx", make_sheet), ("hwp", make_hwp)):
        versions, pages, filenames = register_pair(folder, suffix, create, title)
        routes[suffix] = versions[:2]
        if suffix == "hwp":
            hwp = {"pages": pages, "title": title, "filenames": filenames}
            print_hwp = versions
    routes["reflow"] = seed_reflow(folder)
    return {"routes": routes, "hwp": hwp, "printing": native_print_fixtures(folder, print_hwp=print_hwp)}


def installed_print_fixtures(folder):
    from store import initialize

    initialize()
    # The long title and filenames also exercise the narrow comparison toolbar.
    title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
    versions, pages, filenames = register_pair(folder, "hwp", make_hwp, title)
    return {"hwp": {"pages": pages, "title": title, "filenames": filenames},
            "printing": native_print_fixtures(folder, print_hwp=versions)}


def native_print_fixtures(folder, *, print_hwp):
    from store import database

    pdf, _, _ = register_pair(folder, "pdf", lambda *args: make_pdf(*args, for_print=True), "PDF print")
    sheet, _, _ = register_pair(folder, "xlsx", make_print_sheet, "Sheet print")
    unsupported, _, _ = register_pair(folder, "pdf", make_pdf, "Unsupported print")
    with database(write=True) as db:
        version_id = int(unsupported[0].rsplit("=", 1)[1])
        db.execute("UPDATE versions SET extension = 'unsupported' WHERE id = ?", (version_id,))

    switch, _, _ = register_pair(folder, "pdf", make_switch_pdf, "PDF switch")
    return {"pdf": pdf, "switch": switch, "hwp": print_hwp, "xlsx": sheet, "unsupported": unsupported[0]}


def verify_print_dialog(path, source, *, framed=False):
    """Check a saved print dialog response against its original-size pages and return the paper sizes."""
    if not path.stat().st_size:
        raise ValueError("The print dialog response is empty")
    originals, pages = PdfReader(source).pages, PdfReader(path).pages
    if len(pages) != len(originals):
        raise ValueError(f"The print dialog PDF has {len(pages)} pages, expected {len(originals)}")
    papers = []
    with PdfDocument(source) as original_pdf, PdfDocument(path) as dialog_pdf:
        for index, (original, page) in enumerate(zip(originals, pages, strict=True)):
            number = index + 1
            if "".join(page.extract_text().split()) != "".join(original.extract_text().split()):
                raise ValueError(f"Print dialog page {number} has different text")
            width, height = original_pdf.get_page_size(index)
            max_width, max_height = (684, 504) if width > height else (504, 684)
            with closing(dialog_pdf[index]) as sheet, closing(sheet.get_textpage()) as text:
                width, height = sheet.get_size()
                if not (0 < width <= max_width + 0.01 and 0 < height <= max_height + 0.01):
                    raise ValueError(f"Print dialog page {number} paper is {width:.2f} × {height:.2f} pt, "
                                     f"expected at most {max_width} × {max_height} pt")
                bounds = [text.get_charbox(i) for i in range(text.count_chars())
                          if not text.get_text_range(i, 1).isspace()]
                if framed:
                    bounds.extend(obj.get_bounds() for obj in sheet.get_objects(max_depth=1))
                left, bottom, right, top = sheet.get_bbox()
                # Glyph boxes can differ from the ink by a fraction of a point.
                if not bounds or any(x0 < left - 1 or y0 < bottom - 1 or x1 > right + 1 or y1 > top + 1
                                     for x0, y0, x1, y1 in bounds):
                    raise ValueError(f"Print dialog page {number} content is outside the paper")
            papers.append([round(width, 2), round(height, 2)])
    return papers


def verify_print_output(folder, kind, version):
    expected = json.loads((folder / "expected.json").read_text())
    original = folder / "original-size.pdf"
    pages = PdfReader(original).pages
    assert len(pages) == len(expected)
    with PdfDocument(original) as saved:
        for index, dimensions in enumerate(expected):
            with closing(saved[index]) as page:
                assert all(abs(a - b) < 0.01 for a, b in zip(page.get_size(), dimensions)), page.get_size()
    if kind in {"pdf", "hwp"}:
        for index, page in enumerate(pages, 1):
            text = "".join(page.extract_text().split())
            marker = f"{kind.upper()}{version}PAGE{index}"
            assert marker + "START" in text and marker + "END" in text, text
        if kind == "pdf":
            source = folder / f"PDF print {'원본' if version == 'A' else '수정본'}.pdf"
            assert original.read_bytes() == source.read_bytes()
        else:
            assert "한글페이지의스크롤을검증합니다." in "".join(pages[-1].extract_text().split())
            assert not unembedded_fonts(original), unembedded_fonts(original)
    if kind == "switch":
        assert len(pages) == 2
        for index, page in enumerate(pages, 1):
            assert f"SWITCH B PAGE {index}" in page.extract_text()
            assert "SWITCH A" not in page.extract_text()
        assert original.read_bytes() == (folder / "PDF switch 수정본.pdf").read_bytes()
    if kind == "xlsx":
        assert len(pages) == 2
        margin_positions = []

        def locate_marker(text, _cm, tm, _font, _size):
            if text.strip() in {"B PRINT START", "B PRINT NEXT"}:
                margin_positions.append((tm[4], tm[5]))

        first, second = (page.extract_text(visitor_text=locate_marker) for page in pages)
        assert "B PRINT START" in first and "B PRINT NEXT" not in first, first
        assert "B PRINT NEXT" in second and "B END" in second, second
        assert "EXCLUDED" not in first + second
        assert all(abs(width - 841.89) < 1 and abs(height - 595.28) < 1 for width, height in expected)
        assert len(margin_positions) == 2
        assert all(40 < x < 47 and 42 < 595.28 - y < 60 for x, y in margin_positions), margin_positions
    dialog = folder / "print-dialog.pdf"
    papers = verify_print_dialog(dialog, original, framed=kind in {"pdf", "switch"})
    print(json.dumps({"print_dialog": {
        "format": "pdf" if kind == "switch" else kind, "fixture": kind, "version": version,
        "sha256": sha256(dialog.read_bytes()).hexdigest(), "pages": len(papers), "paper_pt": papers,
        "text": "matches original-size PDF", "content": "inside paper",
    }}), flush=True)
    output = folder / "printed.pdf"
    text ="\n".join(page.extract_text() for page in PdfReader(output).pages)
    assert all(label not in text for label in ("더보기", "문서 보기", "인쇄할 버전 선택", "비교 버전")), text
    with PdfDocument(output) as printed:
        assert len(printed) == len(expected), (len(printed), expected)
        for index, (width, height) in enumerate(expected):
            page = printed[index]
            assert all(abs(a - b) < 1.1 for a, b in zip(page.get_size(), (width, height))), page.get_size()
            size = (round(width), round(height))
            actual = page.render(scale=1).to_pil().convert("RGB").resize(size, Image.Resampling.LANCZOS)
            with Image.open(folder / f"expected-{index + 1}.png") as original:
                reference = original.convert("RGB").resize(size, Image.Resampling.LANCZOS)
            difference = ImageStat.Stat(ImageChops.difference(actual, reference)).mean
            assert max(difference) < 1.8, (index + 1, difference)


def serve(config):
    with make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietRequests) as server:
        print(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", **config}), flush=True)
        server.serve_forever()


def main():
    folder = Path(sys.argv[1])
    mode = sys.argv[2] if len(sys.argv) > 2 else "product"
    if mode == "verify-print":
        verify_print_output(folder, sys.argv[3], sys.argv[4])
    elif mode == "native":
        serve(native_fixtures(folder))
    elif mode == "product":
        with reader_fixture(folder, include_print=True) as config:
            serve(config)
    else:
        raise ValueError(f"Unknown browser fixture mode: {mode}")


if __name__ == "__main__":
    main()
