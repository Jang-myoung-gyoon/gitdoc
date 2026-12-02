"""Store a searchable text layer over selected scanned PDF pages without changing their images."""

import ctypes
import io
from contextlib import closing
from hashlib import sha256

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, DictionaryObject, NameObject
from pypdfium2 import PdfDocument, PdfiumError, raw

from page_text import bounds, recognize_image
from pdf_objects import LAYER, font_data, numbers, placement, resources, selected_page, serialized_matrix, stream
from pdf_text_edit import checked_reader, render
from preview import PDFIUM_LOCK, PreviewError

SIDE = 1000
INVALID = "PDF의 검색용 텍스트를 저장할 수 없습니다. 원본은 보존됩니다."
HAS_TEXT = "이 PDF 페이지에 이미 검색할 수 있는 텍스트가 있습니다."
NO_TEXT = "페이지에서 텍스트를 인식하지 못했습니다. OCR 도구와 페이지를 확인하세요."


def recognized_lines(read_image):
    lines = []
    for glyphs in recognize_image(read_image):
        value = "".join(glyph[0] for glyph in glyphs).strip()
        if not value:
            continue
        box = [min(1, max(0, coordinate)) for coordinate in bounds(glyphs)]
        if (any(not character.isprintable() for character in value) or
                box[0] >= box[2] or box[1] >= box[3]):
            raise ValueError(INVALID)
        lines.append((value, box))
    if not lines:
        raise ValueError(NO_TEXT)
    return lines


def text_layer(lines, writer):
    binary, kind = font_data("".join(value for value, _ in lines))
    font_bytes = (ctypes.c_ubyte * len(binary)).from_buffer_copy(binary)
    output = io.BytesIO()
    with PDFIUM_LOCK, PdfDocument.new() as pdf:
        font = raw.FPDFText_LoadFont(pdf, font_bytes, len(font_bytes), kind, 1)
        if not font:
            raise ValueError(INVALID)
        try:
            with closing(pdf.new_page(SIDE, SIDE)) as page:
                for value, box in lines:
                    text = raw.FPDFPageObj_CreateTextObj(pdf, font, 12)
                    if not text:
                        raise ValueError(INVALID)
                    raw.FPDFPage_InsertObject(page, text)
                    encoded = value.encode("utf-16-le") + b"\0\0"
                    chars = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
                    if not (raw.FPDFText_SetText(text, chars) and
                            raw.FPDFTextObj_SetTextRenderMode(text, raw.FPDF_TEXTRENDERMODE_INVISIBLE)):
                        raise ValueError(INVALID)
                    coords = [ctypes.c_float() for _ in range(4)]
                    if not raw.FPDFPageObj_GetBounds(text, *(ctypes.byref(coord) for coord in coords)):
                        raise ValueError(INVALID)
                    left, bottom, right, top = (coord.value for coord in coords)
                    if right <= left or top <= bottom:
                        raise ValueError(INVALID)
                    x0, y0, x1, y1 = box
                    scale_x = SIDE * (x1 - x0) / (right - left)
                    scale_y = SIDE * (y1 - y0) / (top - bottom)
                    raw.FPDFPageObj_Transform(text, scale_x, 0, 0, scale_y,
                                             SIDE * x0 - scale_x * left, SIDE * (1 - y1) - scale_y * bottom)
                page.gen_content()
            pdf.save(output, flags=raw.FPDF_NO_INCREMENTAL)
        finally:
            raw.FPDFFont_Close(font)
    page = PdfReader(output).pages[0]
    return stream(page.get_contents().get_data(), Type=NameObject("/XObject"), Subtype=NameObject("/Form"),
                  BBox=numbers([0, 0, SIDE, SIDE]), Resources=resources(page).clone(writer))


def add_layer(writer, page, layer, matrix):
    page_resources = resources(page)
    forms = DictionaryObject()
    forms.update(page_resources.get("/XObject", DictionaryObject()).get_object())
    name = NameObject("/GitDocOCR")
    index = 0
    while name in forms:
        index += 1
        name = NameObject(f"/GitDocOCR{index}")
    forms[name] = writer._add_object(layer)
    page_resources[NameObject("/XObject")] = forms
    page[NameObject("/Resources")] = page_resources

    contents = page.get("/Contents")
    contents = contents.get_object() if contents is not None else None
    refs = list(contents) if isinstance(contents, ArrayObject) else (
        [page.raw_get("/Contents")] if contents is not None else [])
    # Preserve the optional q-prefix and trailing marker used by GitDoc's editable page objects.
    position = 1 if refs and LAYER in refs[-1].get_object() else 0
    a, b, c, d, x, y = matrix
    command = serialized_matrix((a / SIDE, b / SIDE, c / SIDE, d / SIDE, x, y))
    refs.insert(position, writer._add_object(stream(f"q {command} cm {name} Do Q\n".encode("ascii"))))
    page[NameObject("/Contents")] = ArrayObject(refs)


def searchable_pdf(data, number):
    return searchable_pdf_pages(data, [number])


def scan_page(data, number):
    with PDFIUM_LOCK, PdfDocument(data) as document, closing(document[number - 1]) as canvas:
        with closing(canvas.get_textpage()) as text:
            if text.get_text_bounded().strip():
                raise ValueError(HAS_TEXT)
        return placement(canvas, (0, 0, 1, 1)), render(canvas)


def image_fingerprint(image):
    return image.size, image.mode, sha256(image.tobytes()).digest()


def verify_search_layer(document, reader, number, lines, fingerprint):
    extracted = " ".join(reader.pages[number - 1].extract_text().split())
    with closing(document[number - 1]) as canvas:
        with closing(canvas.get_textpage()) as text:
            searchable = " ".join(text.get_text_bounded().split())
        actual = image_fingerprint(render(canvas))
    expected = [" ".join(value.split()) for value, _ in lines]
    if actual != fingerprint or any(line not in extracted or line not in searchable for line in expected):
        raise ValueError(INVALID)


def searchable_pdf_pages(data, pages):
    try:
        reader = checked_reader(data)
        if not isinstance(pages, list) or not pages:
            raise ValueError("OCR할 PDF 페이지 번호를 확인하세요.")
        for number in pages:
            if selected_page(reader, number).extract_text().strip():
                raise ValueError(HAS_TEXT)

        writer = PdfWriter(clone_from=reader)
        verification = {}
        for number in sorted(set(pages)):
            matrix, before = scan_page(data, number)

            def read_png():
                image = io.BytesIO()
                before.save(image, format="PNG")
                return image.getvalue()

            lines = recognized_lines(read_png)
            add_layer(writer, writer.pages[number - 1], text_layer(lines, writer), matrix)
            verification[number] = (lines, image_fingerprint(before))

        output = io.BytesIO()
        writer.write(output)
        updated = output.getvalue()
        saved = PdfReader(output)
        with PDFIUM_LOCK, PdfDocument(updated) as document:
            for number, (lines, fingerprint) in verification.items():
                verify_search_layer(document, saved, number, lines, fingerprint)
        return updated
    except (OSError, PyPdfError, PdfiumError, PreviewError, RuntimeError, KeyError, IndexError, TypeError) as error:
        raise ValueError(INVALID) from error
