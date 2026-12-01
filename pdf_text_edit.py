"""Edit existing PDFium text objects without reflowing the page."""

import ctypes
import io
from contextlib import closing
import math
import re

from PIL import Image, ImageChops, ImageDraw
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdfium2 import PdfDocument, PdfiumError, PdfTextObj, raw
from pypdfium2._helpers.bitmap import PdfPosConv

from preview import PDFIUM_LOCK

UNSUPPORTED = "이 PDF 본문 개체는 원래 모양을 보존해 수정할 수 없습니다."
PROTECTED = "암호, 서명, 양식 또는 편집 제한이 있는 PDF의 본문은 수정할 수 없습니다."


def checked_reader(data):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError(PROTECTED)
    root = reader.trailer["/Root"].get_object()
    if "/Perms" in root or "/AcroForm" in root:
        raise ValueError(PROTECTED)
    return reader


def positioned(page, textpage):
    return list(page.get_objects(max_depth=1, textpage=textpage))


def bounds_on_page(page, bounds):
    width, height = (max(1, math.ceil(n)) for n in page.get_size())
    conversion = PdfPosConv(page, (0, 0, width, height, 0))
    left, bottom, right, top = bounds
    points = [conversion.to_bitmap(x, y) for x, y in ((left, bottom), (right, top))]
    xs, ys = zip(*points)
    return [min(xs) / width, min(ys) / height, max(xs) / width, max(ys) / height]


def simple_text(obj):
    if not isinstance(obj, PdfTextObj) or raw.FPDFTextObj_GetTextRenderMode(obj) != 0:
        return None
    matrix = obj.get_matrix()
    # A top-level text run with an axis-aligned text matrix and visible fill.
    if matrix.b != 0 or matrix.c != 0 or matrix.a <= 0 or matrix.d <= 0:
        return None
    value = obj.extract()
    if not value.strip() or len(value) > 2000 or any(ord(char) < 32 or char == "\ufffd" for char in value):
        return None
    return value


def fill_color(obj):
    rgba = [ctypes.c_uint() for _ in range(4)]
    if raw.FPDFPageObj_GetFillColor(obj, *(ctypes.byref(channel) for channel in rgba)):
        return tuple(channel.value for channel in rgba)
    return None


def paragraph_rows(previous, current):
    # A PDF need not encode paragraphs. Use consecutive, consistently styled left-aligned lines.
    first, second = previous.get_matrix(), current.get_matrix()
    size = previous.get_font_size() * first.d
    if (first.a != second.a or first.d != second.d or abs(first.e - second.e) > 0.5 or
            not size <= first.f - second.f <= 1.65 * size or
            previous.get_font_size() != current.get_font_size() or
            previous.get_bounds()[1] < current.get_bounds()[3]):
        return False
    first_font = ctypes.cast(raw.FPDFTextObj_GetFont(previous), ctypes.c_void_p).value
    second_font = ctypes.cast(raw.FPDFTextObj_GetFont(current), ctypes.c_void_p).value
    if not first_font or first_font != second_font:
        return False

    first_fill = fill_color(previous)
    return first_fill is not None and first_fill == fill_color(current)


def paragraphs(objects, text):
    groups = []
    start = None
    for index in range(len(objects) + 1):
        if index > 0 and start is not None and (
                index not in text or not paragraph_rows(objects[index - 1], objects[index])):
            if 2 <= index - start <= 12:
                groups.append(range(start, index))
            start = None
        if start is None and index in text:
            start = index
    return groups


def pdf_text_targets(data, number):
    try:
        checked_reader(data)
        with PDFIUM_LOCK, PdfDocument(data) as pdf:
            if type(number) is not int or not 1 <= number <= len(pdf):
                raise ValueError("PDF 페이지 번호를 확인하세요.")
            with closing(pdf[number - 1]) as page, closing(page.get_textpage()) as textpage:
                objects = positioned(page, textpage)
                values = {i: value for i, obj in enumerate(objects) if (value := simple_text(obj)) is not None}
                targets = {i: {"index": i, "text": value, "box": bounds_on_page(page, objects[i].get_bounds())}
                           for i, value in values.items()}
                for index, target in targets.items():
                    color = fill_color(objects[index])
                    if color and color[3] > 0:
                        target["fill_color"] = "#{:02X}{:02X}{:02X}".format(*color[:3])
                for group in paragraphs(objects, values):
                    original = "\n".join(values[i] for i in group)
                    if len(original) > 2000:
                        continue
                    columns = list(zip(*(targets[i]["box"] for i in group)))
                    box = [min(columns[0]), min(columns[1]), max(columns[2]), max(columns[3])]
                    for i in group:
                        targets[i].update(paragraph_index=group.start, paragraph_text=original, paragraph_box=box)
                return list(targets.values())
    except (OSError, PyPdfError, PdfiumError, RuntimeError) as error:
        raise ValueError(UNSUPPORTED) from error


def render(page):
    scale = min(2.0, 1400 / max(page.get_size()))
    with closing(page.render(scale=scale, draw_annots=True)) as bitmap:
        return bitmap.to_pil().convert("RGB").copy()


def check_pixels(before, after, regions, *, invisible="교체한 글자가 PDF에 표시되지 않습니다."):
    if before.size != after.size:
        raise ValueError(UNSUPPORTED)
    delta = ImageChops.difference(before, after)
    width, height = delta.size
    draw = ImageDraw.Draw(delta)
    limits = [(int(left * width) - 4, int(top * height) - 4,
               math.ceil(right * width) + 4, math.ceil(bottom * height) + 4)
              for left, top, right, bottom in regions]
    if any(not delta.crop(box).getbbox() for box in limits):
        raise ValueError(invisible)
    for box in limits:
        draw.rectangle(box, fill=(0, 0, 0))
    if delta.getbbox():
        raise ValueError("선택한 본문 밖의 모양이 달라져 수정안을 저장하지 않았습니다.")


def replace_pdf_text(data, number, index, original, replacement, *, paragraph=False):
    originals = original.split("\n") if isinstance(original, str) else []
    replacements = replacement.split("\n") if isinstance(replacement, str) else []
    if (type(number) is not int or type(index) is not int or index < 0 or
            not isinstance(replacement, str) or not isinstance(original, str) or
            replacement == original or max(len(original), len(replacement)) > 2000 or
            not (2 <= len(originals) <= 12 if paragraph else len(originals) == 1) or
            len(replacements) != len(originals) or
            any(not line.strip() or any(ord(char) < 32 for char in line) for line in replacements)):
        raise ValueError("PDF 문단은 원래 줄 수에 맞춰 입력하세요." if paragraph else
                         "바꿀 PDF 본문을 한 줄로 입력하세요.")
    try:
        reader = checked_reader(data)
        output = io.BytesIO()
        with PDFIUM_LOCK, PdfDocument(data) as pdf:
            if not 1 <= number <= len(pdf):
                raise ValueError("PDF 페이지 번호를 확인하세요.")
            with closing(pdf[number - 1]) as page:
                before_image = render(page)
                with closing(page.get_textpage()) as texts:
                    objects = positioned(page, texts)
                    indices = range(index, index + len(originals))
                    if indices.stop > len(objects) or any(
                            simple_text(objects[i]) != line for i, line in zip(indices, originals)):
                        raise ValueError("편집할 PDF 본문을 다시 선택하세요.")
                    if paragraph:
                        values = {i: value for i, obj in enumerate(objects)
                                  if (value := simple_text(obj)) is not None}
                        if indices not in paragraphs(objects, values):
                            raise ValueError("편집할 PDF 문단을 다시 선택하세요.")
                    expected = [item.extract() if isinstance(item, PdfTextObj) else None for item in objects]
                    regions = []
                    for i, old, new in zip(indices, originals, replacements):
                        if old == new:
                            continue
                        obj = objects[i]
                        expected[i] = new
                        old_box = obj.get_bounds()
                        regions.append(bounds_on_page(page, old_box))
                        utf16 = new.encode("utf-16-le") + b"\x00\x00"
                        encoded = (ctypes.c_ushort * (len(utf16) // 2)).from_buffer_copy(utf16)
                        if not raw.FPDFText_SetText(obj, encoded):
                            raise ValueError("원본 글꼴에서 바꿀 문구를 표현할 수 없습니다.")
                        left, bottom, right, top = obj.get_bounds()
                        if (left < old_box[0] - 1 or bottom < old_box[1] - 1.5 or
                                right > old_box[2] + 1 or top > old_box[3] + 1.5):
                            raise ValueError("바꿀 문구가 원래 본문 상자를 벗어납니다. 더 짧게 입력하세요.")
                page.gen_content()
                pdf.save(output, flags=raw.FPDF_NO_INCREMENTAL)
        updated = output.getvalue()
        with PDFIUM_LOCK, PdfDocument(updated) as pdf:
            if len(pdf) != len(reader.pages):
                raise ValueError(UNSUPPORTED)
            with closing(pdf[number - 1]) as page, closing(page.get_textpage()) as texts:
                actual = [item.extract() if isinstance(item, PdfTextObj) else None
                          for item in positioned(page, texts)]
                if expected != actual:
                    raise ValueError("원본 글꼴에서 바꿀 문구를 표시하거나 다시 읽을 수 없습니다.")
                check_pixels(before_image, render(page), regions)
        independent = PdfReader(io.BytesIO(updated))
        before = reader.pages[number - 1].extract_text()
        after = independent.pages[number - 1].extract_text()
        candidates = (match.start() for match in re.finditer(re.escape(original), before))
        if not any(before[:start] + replacement + before[start + len(original):] == after
                   for start in candidates):
            raise ValueError("교체한 본문을 다시 읽을 수 없어 수정안을 저장하지 않았습니다.")
        return updated
    except (OSError, PyPdfError, PdfiumError, RuntimeError, UnicodeError) as error:
        raise ValueError(UNSUPPORTED) from error


def text_state(obj):
    if isinstance(obj, PdfTextObj):
        return (obj.extract(), obj.get_matrix().get(), obj.get_font_size(),
                raw.FPDFTextObj_GetTextRenderMode(obj), fill_color(obj))
    return None


def recolor_pdf_text(data, number, index, original, color):
    if (type(number) is not int or type(index) is not int or index < 0 or
            not isinstance(original, str) or not original or len(original) > 2000):
        raise ValueError("편집할 PDF 본문을 다시 선택하세요.")
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise ValueError("글자색을 #RRGGBB 형식으로 입력하세요.")
    rgb = tuple(bytes.fromhex(color[1:]))
    try:
        reader = checked_reader(data)
        output = io.BytesIO()
        with PDFIUM_LOCK, PdfDocument(data) as pdf:
            if not 1 <= number <= len(pdf):
                raise ValueError("PDF 페이지 번호를 확인하세요.")
            with closing(pdf[number - 1]) as page:
                before_image = render(page)
                with closing(page.get_textpage()) as texts:
                    objects = positioned(page, texts)
                    if index >= len(objects) or simple_text(objects[index]) != original:
                        raise ValueError("편집할 PDF 본문을 다시 선택하세요.")
                    target = objects[index]
                    previous = fill_color(target)
                    if not previous or not previous[3]:
                        raise ValueError(UNSUPPORTED)
                    updated_color = (*rgb, previous[3])
                    if previous == updated_color:
                        raise ValueError("글자색이 바뀌지 않았습니다.")
                    expected = [text_state(item) for item in objects]
                    expected[index] = (*expected[index][:-1], updated_color)
                    region = bounds_on_page(page, target.get_bounds())
                    if not raw.FPDFPageObj_SetFillColor(target, *updated_color):
                        raise ValueError(UNSUPPORTED)
                page.gen_content()
                pdf.save(output, flags=raw.FPDF_NO_INCREMENTAL)

        updated = output.getvalue()
        with PDFIUM_LOCK, PdfDocument(updated) as pdf:
            if len(pdf) != len(reader.pages):
                raise ValueError(UNSUPPORTED)
            with closing(pdf[number - 1]) as page, closing(page.get_textpage()) as texts:
                if expected != [text_state(item) for item in positioned(page, texts)]:
                    raise ValueError("저장한 PDF 본문의 글자색과 위치를 확인할 수 없습니다.")
                check_pixels(before_image, render(page), [region],
                             invisible="바꾼 글자색이 PDF에 표시되지 않습니다.")
        independent = PdfReader(io.BytesIO(updated))
        if reader.pages[number - 1].extract_text() != independent.pages[number - 1].extract_text():
            raise ValueError("PDF 본문이 달라져 글자색을 저장하지 않았습니다.")
        return updated
    except (OSError, PyPdfError, PdfiumError, RuntimeError, UnicodeError) as error:
        raise ValueError(UNSUPPORTED) from error
