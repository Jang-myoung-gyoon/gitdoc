"""Start the normal GitDoc browser app with disposable PDF, XLSX and HWP versions."""

import ctypes
import json
import os
import re
import sys
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from lxml import etree
from office_oxide import XlsxWriter
from PIL import Image, ImageChops, ImageStat
from pypdf import PdfReader
from pypdfium2 import PdfDocument, raw
from werkzeug.serving import WSGIRequestHandler, make_server

from app import app
from extract import matches_format
from preview import rhwp_command, run_converter, unembedded_fonts
from store import create_document, database, find_document, initialize
from uploads import load_local_file
from workflow import save_proposal
from browser_viewer import WORKSPACE_PREFIX
from test_pdf_visual_changes import make_pdf as make_reflow_pdf


PRINT_FRAME_INSET_PT = 12


def make_pdf(path, changed, *, for_print=False):
    # Embed the fixture font so page and comparison checks also run without Poppler.
    font_path = Path(__file__).resolve().parents[1] / "assets/fonts/nanummyeongjo/NanumMyeongjo-Regular.ttf"
    font_bytes = font_path.read_bytes()
    data = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
    with PdfDocument.new() as pdf:
        font = raw.FPDFText_LoadFont(pdf, data, len(data), raw.FPDF_FONT_TRUETYPE, 1)
        if not font:
            raise ValueError("Could not embed the browser fixture font")
        try:
            for index in range(8 if for_print else 11):
                width, height = (700, 480) if for_print and index == 5 else (480, 700)
                if for_print:
                    version = f"PDF {'B' if changed else 'A'} PAGE {index + 1}"
                    markers = ((version + " START", height - 90), (version + " END", 60))
                else:
                    marker = "changed" if changed and index == 4 else "fixture"
                    markers = ((f"Page {index + 1} {marker}", 610),)
                with closing(pdf.new_page(width, height)) as page:
                    if for_print:
                        inset = PRINT_FRAME_INSET_PT
                        frame = raw.FPDFPageObj_CreateNewRect(inset, inset, width - 2 * inset, height - 2 * inset)
                        if not frame:
                            raise ValueError("Could not create the print fixture's clipping frame")
                        raw.FPDFPage_InsertObject(page, frame)
                        if not (raw.FPDFPageObj_SetStrokeColor(frame, 150, 150, 150, 255)
                                and raw.FPDFPath_SetDrawMode(frame, raw.FPDF_FILLMODE_NONE, 1)):
                            raise ValueError("Could not draw the print fixture's clipping frame")
                    for text, y in markers:
                        encoded = text.encode("utf-16-le") + b"\0\0"
                        chars = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
                        line = raw.FPDFPageObj_CreateTextObj(pdf, font, 20)
                        if not line:
                            raise ValueError("Could not create a browser fixture marker")
                        raw.FPDFPage_InsertObject(page, line)
                        if not raw.FPDFText_SetText(line, chars):
                            raise ValueError("Could not encode a browser fixture marker")
                        raw.FPDFPageObj_Transform(line, 1, 0, 0, 1, 38, y)
                    page.gen_content()
            pdf.save(path, flags=raw.FPDF_NO_INCREMENTAL)
        finally:
            raw.FPDFFont_Close(font)


def make_sheet(path, changed):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Entries"
    book.create_sheet("Summary")
    for sheet in book:
        for row in range(1, 101):
            for col in range(1, 19):
                sheet.cell(row, col, f"{row}:{col}")
        if changed:
            sheet["D26"] = "updated"
    book.save(path)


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


class QuietRequests(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def generate_pair(folder, suffix, create, title):
    original, modified = (folder / f"{title} {name}.{suffix}" for name in ("원본", "수정본"))
    pages = create(original, False)
    revised_pages = create(modified, True)
    assert pages == revised_pages
    return original, modified, pages


def seed_pair(original, modified, title):
    with database(write=True) as db:
        doc = create_document(db, title, load_local_file(str(original)))
        base = find_document(db, doc)["current_id"]
    target = save_proposal(doc, "main", base, load_local_file(str(modified)), "Fixture difference")
    detail = f"{WORKSPACE_PREFIX}/documents/{doc}"
    return [f"{detail}?version={base}", f"{detail}/compare?base={base}&target={target}",
            f"{detail}?version={target}"]


def register_pair(folder, suffix, create, title):
    original, modified, pages = generate_pair(folder, suffix, create, title)
    return seed_pair(original, modified, title), pages, [original.name, modified.name]


def fixtures(folder):
    initialize()
    routes = {}
    title = ("아주 긴 한글 문서 제목에서 확정 버전과 파일 이름 표시를 확인 " * 2).strip()
    for suffix, create in (("pdf", make_pdf), ("xlsx", make_sheet), ("hwp", make_hwp)):
        versions, pages, filenames = register_pair(folder, suffix, create, title)
        routes[suffix] = versions[:2]
        if suffix == "hwp":
            hwp = {"pages": pages, "title": title, "filenames": filenames}
            print_hwp = versions
    pdf, _, _ = register_pair(folder, "pdf", lambda *args: make_pdf(*args, for_print=True), "PDF print")
    sheet, _, _ = register_pair(folder, "xlsx", make_print_sheet, "Sheet print")
    unsupported, _, _ = register_pair(folder, "pdf", make_pdf, "Unsupported print")
    with database(write=True) as db:
        version_id = int(unsupported[0].rsplit("=", 1)[1])
        db.execute("UPDATE versions SET extension = 'unsupported' WHERE id = ?", (version_id,))

    before, after = (folder / f"reflow-{side}.pdf" for side in ("before", "after"))
    black = "0 0 0"
    make_reflow_pdf(before, [("HEAD", 710, black), ("KEEP", 640, black), ("TAIL", 60, black)])
    make_reflow_pdf(after, [("HEAD", 710, black), ("ADD1", 675, black), ("KEEP", 640, black),
                            ("ADD2", 60, black)], following_pages=[[("TAIL", 710, black)]])
    routes["reflow"] = seed_pair(before, after, "Text reflow comparison")[1]
    return {"routes": routes, "hwp": hwp, "printing": {
        "pdf": pdf, "hwp": print_hwp, "xlsx": sheet, "unsupported": unsupported[0]}}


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
    output = folder / "printed.pdf"
    text = "\n".join(page.extract_text() for page in PdfReader(output).pages)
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


def main():
    folder = Path(sys.argv[1])
    config = fixtures(folder)
    with make_server("127.0.0.1", 0, app, threaded=True, request_handler=QuietRequests) as server:
        print(json.dumps({"origin": f"http://127.0.0.1:{server.server_port}", **config}), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[2] == "verify-print":
        verify_print_output(Path(sys.argv[1]), sys.argv[3], sys.argv[4])
    else:
        main()
