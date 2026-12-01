"""Edit existing PDFium text objects without reflowing the page."""

import ctypes
import io
from contextlib import closing
from dataclasses import dataclass
import math
import re

from PIL import Image, ImageChops, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import (ArrayObject, ByteStringObject, DecodedStreamObject, StreamObject,
                           TextStringObject, read_object)
from pypdfium2 import PdfDocument, PdfiumError, PdfTextObj, raw
from pypdfium2._helpers.bitmap import PdfPosConv

from preview import PDFIUM_LOCK

UNSUPPORTED = "이 PDF 본문 개체는 원래 모양을 보존해 수정할 수 없습니다."
PROTECTED = "암호, 서명, 양식 또는 편집 제한이 있는 PDF의 본문은 수정할 수 없습니다."
RANGE_ERRORS = (OSError, PyPdfError, PdfiumError, RuntimeError, UnicodeError,
                KeyError, TypeError, AttributeError, IndexError, ArithmeticError)
LATIN_BASE_FONTS = {
    "/Courier", "/Courier-Bold", "/Courier-Oblique", "/Courier-BoldOblique",
    "/Helvetica", "/Helvetica-Bold", "/Helvetica-Oblique", "/Helvetica-BoldOblique",
    "/Times-Roman", "/Times-Bold", "/Times-Italic", "/Times-BoldItalic",
}
FILL_OPERATORS = {b"g": 1, b"rg": 3, b"k": 4}
PATH_OPERATORS = set(b"m l c v y h re S s f F f* B B* b b* n w J j M d G RG K".split())
DEFAULT_TEXT_STATE = {b"Tc": 0, b"Tw": 0, b"Tz": 100, b"Ts": 0, b"Tr": 0}
PDF_SEPARATORS = re.compile(rb"(?:[\x00\t\n\f\r ]|%[^\r\n]*)*")
PDF_OPERATOR = re.compile(rb"""[A-Za-z'"][^\x00\t\n\f\r ()<>\[\]{}/%]*""")


@dataclass(frozen=True)
class RangeRun:
    operation_index: int
    source: bytes
    matrix: tuple
    size: float
    fill: int | None


@dataclass(frozen=True)
class RangeTarget:
    run: RangeRun
    char_boxes: list
    glyphs: list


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


def latin_font(font):
    font = font.get_object()
    return (set(font) <= {"/Type", "/Subtype", "/BaseFont", "/Encoding", "/Name"} and
            font.get("/Type", "/Font") == "/Font" and
            font.get("/Subtype") == "/Type1" and font.get("/BaseFont") in LATIN_BASE_FONTS and
            font.get("/Encoding") in (None, "/StandardEncoding", "/WinAnsiEncoding", "/MacRomanEncoding"))


def one_byte_text(params, op):
    if len(params) != 1:
        return None
    item = params[0]
    if op == b"TJ":
        if not isinstance(item, ArrayObject) or len(item) != 1:
            return None
        item = item[0]
    if isinstance(item, (TextStringObject, ByteStringObject)):
        data = item.original_bytes
        if 0 < len(data) <= 2000 and re.fullmatch(rb"[ -~]+", data):
            return data
    return None


def pdfium_numbers(values):
    return tuple(ctypes.c_float(value).value for value in values)


def range_runs(pdf_page):
    # Only interpret page streams whose graphics and text state we can account for.
    resources = pdf_page["/Resources"]
    contents = pdf_page.get("/Contents")
    if (pdf_page.rotation or any(key in pdf_page for key in ("/Group", "/UserUnit")) or
            "/ColorSpace" in resources or contents is None or
            not isinstance(contents.get_object(), StreamObject) or
            "/F" in contents.get_object()):
        return {}
    fonts = resources["/Font"] if "/Font" in resources else {}
    states = resources.get("/ExtGState")
    runs = {}
    stack = []
    fill = None
    font, size = None, 0
    in_text = False
    matrix, shows, candidate = None, 0, None
    try:
        operations = pdf_page.get_contents().operations
    except AssertionError:
        return {}
    for position, (params, op) in enumerate(operations):
        if op == b"BT" and not in_text:
            in_text, matrix, shows, candidate = True, (1., 0., 0., 1., 0., 0.), 0, None
        elif op == b"ET" and in_text:
            if candidate and shows == 1:
                key = candidate.matrix[-2:]
                # Coincident source operators cannot be distinguished by extraction or pixels.
                runs[key] = candidate if key not in runs else None
            in_text = False
        elif op in FILL_OPERATORS:
            if len(params) != FILL_OPERATORS[op] or not all(
                    isinstance(v, (int, float)) and 0 <= v <= 1 for v in params):
                return {}
            fill = position
        elif op == b"q" and not in_text:
            stack.append((fill, font, size))
        elif op == b"Q" and not in_text and stack:
            fill, font, size = stack.pop()
        elif op == b"gs" and not in_text and len(params) == 1 and states is not None:
            state = states.get_object()[params[0]]
            if (set(state) - {"/Type", "/BM", "/CA", "/ca"} or
                    state.get("/BM", "/Normal") != "/Normal" or
                    state.get("/CA", 1) != 1 or state.get("/ca", 1) != 1):
                return {}
        elif op in DEFAULT_TEXT_STATE:
            if params != [DEFAULT_TEXT_STATE[op]]:
                return {}
        elif op == b"Tf" and len(params) == 2:
            font, size = params
        elif op == b"Tm" and in_text and len(params) == 6:
            matrix = pdfium_numbers(params)
        elif op == b"Td" and in_text and len(params) == 2 and matrix and not shows:
            a, b, c, d, x, y = matrix
            tx, ty = params
            matrix = pdfium_numbers((a, b, c, d, x + a * tx + c * ty, y + b * tx + d * ty))
        elif op in (b"T*", b"Td", b"TD") and in_text:
            matrix = None
        elif op == b"TL":
            continue
        elif op in (b"Tj", b"TJ") and in_text:
            shows += 1
            source = one_byte_text(params, op)
            if (shows == 1 and source and matrix and matrix[1] == matrix[2] == 0 and
                    matrix[0] > 0 and matrix[3] > 0 and size > 0 and
                    font in fonts and latin_font(fonts[font])):
                candidate = RangeRun(position, source, matrix, pdfium_numbers((size,))[0], fill)
        elif not in_text and (op in PATH_OPERATORS or
                              (op == b"cm" and params == [1, 0, 0, 1, 0, 0])):
            continue
        else:
            return {}
    return runs if not in_text and not stack else {}


def object_characters(textpage):
    by_object = {}
    for index in range(textpage.count_chars()):
        obj = raw.FPDFText_GetTextObject(textpage, index)
        if obj:
            by_object.setdefault(ctypes.cast(obj, ctypes.c_void_p).value, []).append(index)
    return by_object


def glyphs_for_object(textpage, characters, obj, expected):
    indices = characters.get(ctypes.cast(obj.raw, ctypes.c_void_p).value, [])
    if len(indices) != len(expected):
        raise ValueError(UNSUPPORTED)
    glyphs = []
    for index, char in zip(indices, expected):
        x, y = ctypes.c_double(), ctypes.c_double()
        if (raw.FPDFText_GetUnicode(textpage, index) != ord(char) or
                raw.FPDFText_IsGenerated(textpage, index) != 0 or
                raw.FPDFText_HasUnicodeMapError(textpage, index) != 0 or
                not raw.FPDFText_GetCharOrigin(textpage, index, ctypes.byref(x), ctypes.byref(y))):
            raise ValueError(UNSUPPORTED)
        glyphs.append((x.value, y.value, *textpage.get_charbox(index)))
    return indices, glyphs


def normalized_bounds(page_box, box):
    px, py, right, top = page_box
    width, height = right - px, top - py
    l, b, r, t = box
    return [(l - px) / width, (top - t) / height, (r - px) / width, (top - b) / height]


def range_targets(reader, number, page, textpage, objects, values):
    if "/DSS" in reader.trailer["/Root"] or page.get_rotation():
        return {}
    pdf_page = reader.pages[number - 1]
    if pdf_page.indirect_reference is None or any(
            index != number - 1 and other.indirect_reference == pdf_page.indirect_reference
            for index, other in enumerate(reader.pages)):
        return {}
    runs = range_runs(pdf_page)
    if not runs:
        return {}
    positions = {}
    for index, obj in enumerate(objects):
        if isinstance(obj, PdfTextObj):
            positions.setdefault(obj.get_matrix().get()[-2:], []).append(index)
    characters = object_characters(textpage)
    page_box = page.get_bbox()
    matches = {}
    for key, run in runs.items():
        if run is None or len(positions.get(key, ())) != 1:
            continue
        index, = positions[key]
        obj = objects[index]
        value = values.get(index)
        color = fill_color(obj)
        if (value != run.source.decode("ascii") or obj.get_matrix().get() != run.matrix or
                obj.get_font_size() != run.size or not color or color[3] != 255):
            continue
        try:
            indices, glyphs = glyphs_for_object(textpage, characters, obj, value)
            loose = [textpage.get_charbox(i, loose=True) for i in indices]
        except (ValueError, PdfiumError):
            continue
        xs = [glyph[0] for glyph in glyphs] + [loose[-1][2]]
        char_boxes = [normalized_bounds(page_box, (left, box[1], right, box[3]))
                      for left, right, box in zip(xs, xs[1:], loose)]
        glyph_boxes = [normalized_bounds(page_box, glyph[2:]) for char, glyph in zip(value, glyphs) if char != " "]
        if all(0 <= l < r <= 1 and 0 <= t < b <= 1 for l, t, r, b in char_boxes + glyph_boxes):
            matches[index] = RangeTarget(run, char_boxes, glyphs)
    return matches


def stream_slices(data, operations, wanted):
    # pypdf decodes operands but does not expose their source positions. Walk
    # those same tokens to keep all bytes outside the edited operator intact.
    stream = io.BytesIO(data)
    slices = {}
    for index, (params, op) in enumerate(operations):
        start = next_token = PDF_SEPARATORS.match(data, stream.tell()).end()
        for expected in params:
            stream.seek(next_token)
            operand = read_object(stream, None)
            if operand != expected or stream.tell() <= next_token:
                raise ValueError(UNSUPPORTED)
            next_token = PDF_SEPARATORS.match(data, stream.tell()).end()
        operator = PDF_OPERATOR.match(data, next_token)
        if operator is None or operator[0] != op:
            raise ValueError(UNSUPPORTED)
        stream.seek(operator.end())
        if index in wanted:
            slices[index] = (start, operator.end())
        if slices.keys() == wanted:
            return slices
    raise ValueError(UNSUPPORTED)


def write_range_pdf(data, number, pdf_page, run, pieces, rgb, *, hide=False):
    contents = pdf_page.get_contents()
    source = contents.get_data()
    fill_index = run.fill
    wanted = {run.operation_index}
    if fill_index is not None:
        wanted.add(fill_index)
    slices = stream_slices(source, contents.operations, wanted)
    left, right = slices[run.operation_index]
    previous = b"0 g"
    if fill_index is not None:
        start, end = slices[fill_index]
        previous = source[start:end]
    new_fill = (" ".join(f"{channel / 255:.9f}" for channel in rgb) + " rg").encode("ascii")
    commands = []
    for piece, selected in pieces:
        if selected:
            commands.append(b"3 Tr" if hide else new_fill)
        commands.append(b"<" + piece.hex().encode("ascii") + b"> Tj")
        if selected:
            commands.append(b"0 Tr" if hide else previous)
    replacement = b"\n".join(commands)
    updated = DecodedStreamObject()
    updated.set_data(source[:left] + b"\n" + replacement + b"\n" + source[right:])
    writer = PdfWriter(clone_from=io.BytesIO(data))
    page = writer.pages[number - 1]
    # A stream can be shared across pages. Attach a fresh stream to this page.
    del page["/Contents"]
    page.replace_contents(updated)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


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
        reader = checked_reader(data)
        with PDFIUM_LOCK, PdfDocument(data) as pdf:
            if type(number) is not int or not 1 <= number <= len(pdf):
                raise ValueError("PDF 페이지 번호를 확인하세요.")
            with closing(pdf[number - 1]) as page, closing(page.get_textpage()) as textpage:
                objects = positioned(page, textpage)
                values = {i: value for i, obj in enumerate(objects) if (value := simple_text(obj)) is not None}
                targets = {i: {"index": i, "text": value, "box": bounds_on_page(page, objects[i].get_bounds())}
                           for i, value in values.items()}
                try:
                    ranges = range_targets(reader, number, page, textpage, objects, values)
                except (ValueError, *RANGE_ERRORS):
                    ranges = {}
                for index, target in ranges.items():
                    targets[index]["char_boxes"] = target.char_boxes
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


def check_range_pixels(before, after, hidden, regions):
    if before.size != after.size or before.size != hidden.size:
        raise ValueError(UNSUPPORTED)
    changed = ImageChops.difference(before, after)
    shown = ImageChops.difference(before, hidden)
    width, height = before.size
    draw_changed, draw_shown = ImageDraw.Draw(changed), ImageDraw.Draw(shown)
    if not changed.getbbox():
        raise ValueError("바꾼 글자색이 PDF에 표시되지 않습니다.")
    limits = []
    for left, top, right, bottom in regions:
        # Round outwards and allow one pixel for PDFium antialiasing.
        limits.append((math.floor(left * width) - 1, math.floor(top * height) - 1,
                       math.ceil(right * width) + 1, math.ceil(bottom * height) + 1))
    if any(not shown.crop(box).getbbox() for box in limits):
        raise ValueError(UNSUPPORTED)
    for x0, y0, x1, y1 in limits:
        for draw in (draw_changed, draw_shown):
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
    if changed.getbbox() or shown.getbbox():
        raise ValueError("선택한 본문 밖의 모양이 달라져 수정안을 저장하지 않았습니다.")


def verify_range_objects(page, index, pieces, previous, rgb, neighbors, glyphs):
    with closing(page.get_textpage()) as texts:
        objects = positioned(page, texts)
        after = index + len(pieces)
        if (len(objects) != len(neighbors) + len(pieces) or
                [text_state(obj) for obj in objects[:index] + objects[after:]] != neighbors):
            raise ValueError(UNSUPPORTED)
        characters = object_characters(texts)
        actual = []
        for obj, (piece, selected) in zip(objects[index:after], pieces):
            if (not isinstance(obj, PdfTextObj) or raw.FPDFTextObj_GetTextRenderMode(obj) != 0 or
                    fill_color(obj) != ((*rgb, 255) if selected else previous)):
                raise ValueError(UNSUPPORTED)
            _, positions = glyphs_for_object(texts, characters, obj, piece.decode("ascii"))
            actual.extend(positions)
        if len(glyphs) != len(actual) or any(
                abs(old - new) > 0.002 for lhs, rhs in zip(glyphs, actual) for old, new in zip(lhs, rhs)):
            raise ValueError(UNSUPPORTED)


def recolor_pdf_text_range(data, number, index, original, color, start, end):
    if (type(number) is not int or type(index) is not int or index < 0 or
            not isinstance(original, str) or not 0 < len(original) <= 2000 or
            not re.fullmatch(r"[ -~]+", original) or type(start) is not int or type(end) is not int or
            not 0 <= start < end <= len(original) or not original[start:end].strip()):
        raise ValueError("편집할 PDF 본문 범위를 다시 선택하세요.")
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise ValueError("글자색을 #RRGGBB 형식으로 입력하세요.")
    rgb = tuple(bytes.fromhex(color[1:]))
    try:
        reader = checked_reader(data)
        if not 1 <= number <= len(reader.pages):
            raise ValueError("PDF 페이지 번호를 확인하세요.")
        with PDFIUM_LOCK, PdfDocument(data) as pdf, closing(pdf[number - 1]) as page:
            with closing(page.get_textpage()) as texts:
                objects = positioned(page, texts)
                if index >= len(objects) or simple_text(objects[index]) != original:
                    raise ValueError("편집할 PDF 본문 범위를 다시 선택하세요.")
                match = range_targets(reader, number, page, texts, objects, {index: original}).get(index)
                if match is None:
                    raise ValueError(UNSUPPORTED)
                previous = fill_color(objects[index])
                if previous[:3] == rgb:
                    raise ValueError("글자색이 바뀌지 않았습니다.")
                neighbors = [text_state(obj) for obj in objects[:index] + objects[index + 1:]]
                page_box = page.get_bbox()
                regions = [normalized_bounds(page_box, glyph[2:])
                           for char, glyph in zip(original[start:end], match.glyphs[start:end]) if char != " "]
            before = render(page)

        source = match.run.source
        pieces = [(piece, selected) for piece, selected in
                  ((source[:start], False), (source[start:end], True), (source[end:], False)) if piece]
        pdf_page = reader.pages[number - 1]
        updated = write_range_pdf(data, number, pdf_page, match.run, pieces, rgb)
        hidden_data = write_range_pdf(data, number, pdf_page, match.run, pieces, rgb, hide=True)
        independent = PdfReader(io.BytesIO(updated))
        if (len(independent.pages) != len(reader.pages) or
                independent.pages[number - 1].extract_text() != pdf_page.extract_text()):
            raise ValueError("PDF 본문이 달라져 글자색을 저장하지 않았습니다.")
        with PDFIUM_LOCK, PdfDocument(updated) as pdf, closing(pdf[number - 1]) as page:
            verify_range_objects(page, index, pieces, previous, rgb, neighbors, match.glyphs)
            after = render(page)
        with PDFIUM_LOCK, PdfDocument(hidden_data) as pdf, closing(pdf[number - 1]) as page:
            check_range_pixels(before, after, render(page), regions)
        return updated
    except RANGE_ERRORS as error:
        raise ValueError(UNSUPPORTED) from error
