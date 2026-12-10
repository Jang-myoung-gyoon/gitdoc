"""Read-only exports of PDF content in its native resolution or as text summaries."""

import io
import math
import re
from contextlib import closing
from html import escape
from string import punctuation

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, DictionaryObject
from pypdfium2 import PdfDocument

from extract import pdf_page_texts
from preview import PDFIUM_LOCK

TEXT_MARKS = {"/Highlight", "/Underline", "/Squiggly", "/StrikeOut"}
SUMMARY_MARKS = TEXT_MARKS | {
    "/Text", "/FreeText", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine",
    "/Stamp", "/Caret", "/Ink",
}


def export_reader(data):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError("암호가 걸린 PDF에서 내용을 내보낼 수 없습니다.")
    return reader


def image_page(data, number):
    reader = export_reader(data)
    if type(number) is not int or not 1 <= number <= len(reader.pages):
        raise ValueError("PDF 페이지 번호를 확인하세요.")
    return reader.pages[number - 1]


def image_targets(data, number):
    return [" / ".join(key) if isinstance(key, tuple) else key
            for key in image_page(data, number).images.keys()]


def embedded_image_png(data, number, index):
    images = image_page(data, number).images
    if type(index) is not int or not 0 <= index < len(images):
        raise ValueError("내보낼 PDF 이미지를 선택하세요.")
    try:
        image = images[index].image
        if image is None:
            raise ValueError("이미지를 읽을 수 없습니다.")
        if image.mode == "CMYK":
            image = image.convert("RGB")
        with io.BytesIO() as output:
            image.save(output, format="PNG")
            return output.getvalue()
    except (NotImplementedError, OSError, ValueError, PyPdfError, Image.DecompressionBombError) as error:
        raise ValueError("이 PDF의 내장 이미지를 PNG로 저장할 수 없습니다.") from error


def plain_text(data):
    pages = [text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
             for text in pdf_page_texts(export_reader(data))]
    if not any(text.strip() for text in pages):
        raise ValueError("내보낼 텍스트가 없습니다. 스캔 페이지는 먼저 OCR을 실행하세요.")
    return ("\n\n".join(pages) + "\n").encode("utf-8")


def marked_text(annotation, text_page):
    points = annotation["/QuadPoints"] if "/QuadPoints" in annotation else None
    if not isinstance(points, ArrayObject) or len(points) % 8:
        return ""
    try:
        points = [float(point) for point in points]
    except (ValueError, TypeError):
        return ""
    phrases = []
    for offset in range(0, len(points), 8):
        xs, ys = points[offset:offset + 8:2], points[offset + 1:offset + 8:2]
        if not all(math.isfinite(point) for point in (*xs, *ys)):
            continue
        left, bottom, right, top = min(xs), min(ys), max(xs), max(ys)
        # A bounding rectangle can include neighboring text when the quad is angled.
        if left == right or bottom == top or any(
            min(abs(x - left), abs(x - right)) > 0.1 or min(abs(y - bottom), abs(y - top)) > 0.1
            for x, y in zip(xs, ys)
        ):
            continue
        quote = text_page.get_text_bounded(left, bottom, right, top).strip()
        if quote:
            phrases.append(quote)
    return " ".join(phrases)


def annotation_summary(data, format="txt"):
    reader = export_reader(data)
    sections = []
    with PDFIUM_LOCK, PdfDocument(data) as pdf:
        for index, page in enumerate(reader.pages):
            entries = page["/Annots"] if "/Annots" in page else None
            if not isinstance(entries, ArrayObject):
                continue
            annotations = [annot for entry in entries if isinstance(annot := entry.get_object(), DictionaryObject)
                           and annot.get("/Subtype") in SUMMARY_MARKS]
            if not annotations:
                continue
            quotes = {}
            if any(annot["/Subtype"] in TEXT_MARKS for annot in annotations):
                with closing(pdf[index]) as canvas, closing(canvas.get_textpage()) as text_page:
                    quotes = {number: marked_text(annot, text_page)
                              for number, annot in enumerate(annotations) if annot["/Subtype"] in TEXT_MARKS}
            items = []
            for number, annot in enumerate(annotations):
                subtype = annot["/Subtype"].lstrip("/")
                author = annotation_string(annot, "/T")
                details = [value for value in (quotes.get(number), annotation_string(annot, "/Contents")) if value]
                items.append((f"[{subtype}] {author}".rstrip(), details))
            sections.append((f"페이지 {index + 1}", items))
    if not sections:
        raise ValueError("요약으로 저장할 PDF 주석이 없습니다.")
    if format == "txt":
        output = []
        for heading, items in sections:
            lines = [heading]
            for title, details in items:
                lines.extend([title, *details])
            output.append("\n".join(lines))
    elif format == "md":
        output = []
        for heading, items in sections:
            output.append(f"## {heading}")
            for title, details in items:
                output.append("  \n".join(f"> {markdown_literal(line)}"
                                        for value in (title, *details) for line in value.splitlines()))
    elif format == "html":
        output = ['<!doctype html>\n<html lang="ko">\n<head><meta charset="utf-8">\n<title>PDF 주석 요약</title>\n'
                  '<style>li { white-space: pre-wrap; }</style></head>\n<body><h1>PDF 주석 요약</h1>']
        for heading, items in sections:
            entries = "\n".join("<li>" + escape("\n".join([title, *details])) + "</li>" for title, details in items)
            output.append(f"<section><h2>{heading}</h2><ul>\n{entries}\n</ul></section>")
        output.append("</body>\n</html>")
    else:
        raise ValueError("지원하는 주석 요약 형식을 선택하세요.")
    return ("\n\n".join(output) + "\n").encode("utf-8")


def markdown_literal(value):
    return re.sub(f"[{re.escape(punctuation)}]", lambda match: "\\" + match[0], value.strip())


def annotation_string(annotation, key):
    value = annotation[key] if key in annotation else None
    return value.strip() if isinstance(value, str) else ""
