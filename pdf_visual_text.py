"""Exclude verified unchanged PDF text that moved with nearby content."""

import json
from collections import defaultdict
from contextlib import closing
from ctypes import c_void_p, cast
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import chain, groupby
from math import ceil, floor

from PIL import Image, ImageChops
from pypdfium2 import PdfDocument, PdfiumError, raw

from page_text import bounds, embedded_text
from preview import PDFIUM_LOCK

# Work in the pixel coordinate system used by the comparison raster.
JITTER = 2
COLUMN_TOLERANCE = 6
PATCH_TOLERANCE = 12


def color_delta(before, after):
    red, green, blue = ImageChops.difference(before, after).split()
    return ImageChops.lighter(red, ImageChops.lighter(green, blue))


def text_lines(path, page, size):
    width, height = size
    lines = []
    for row in embedded_text(path, page, tight=True):
        text = "".join(char for char, _ in row).strip()
        left, top, right, bottom = bounds([glyph for glyph in row if glyph[0].strip()])
        box = floor(left * width), floor(top * height), ceil(right * width), ceil(bottom * height)
        lines.append((text, box))
    return lines


def follows_text_edit(before, after, match, edit, height):
    tag, left_start, _, right_start, _ = edit
    left_at, right_at = match[1], match[3]
    left, right = before[left_at][1], after[right_at][1]
    shift = right[1] - left[1]
    if not JITTER < abs(shift) <= height * 0.12:
        return False
    if (tag == "insert" and shift < 0) or (tag == "delete" and shift > 0):
        return False

    def preceding_gap(lines, start, stop, box):
        # For an insertion/deletion, the empty side uses its preceding unchanged line.
        start = max(0, start - 1) if start == stop else start
        for _, previous in reversed(lines[start:stop]):
            if abs(previous[0] - box[0]) <= COLUMN_TOLERANCE and previous[3] <= box[1]:
                return box[1] - previous[3]
        return None

    a = preceding_gap(before, left_start, left_at, left)
    b = preceding_gap(after, right_start, right_at, right)
    return a is not None and b is not None and abs(a - b) <= max(4, (left[3] - left[1]) / 2)


def translated_lines(before, after, height):
    matcher = SequenceMatcher(None, [text for text, _ in before], [text for text, _ in after], autojunk=False)
    previous_edit = None
    for match in matcher.get_opcodes():
        tag, i, j, k, end = match
        if tag != "equal":
            previous_edit = match
            continue
        aligned = [(a, b) for (_, a), (_, b) in zip(before[i:j], after[k:end])]
        # A bounded shift is reflow only when multiple lines move together after a same-column edit.
        reflow = []
        if previous_edit and follows_text_edit(before, after, match, previous_edit, height):
            shift = aligned[0][1][1] - aligned[0][0][1]
            for left, right in aligned:
                if abs(right[0] - left[0]) > JITTER or abs(right[1] - left[1] - shift) > JITTER:
                    break
                reflow.append((left, right))
            if len(reflow) >= 2:
                yield from reflow
        for left, right in aligned:
            if left != right and abs(left[0] - right[0]) <= JITTER and abs(left[1] - right[1]) <= JITTER:
                yield left, right
        previous_edit = None


def light_background(patch):
    colors = patch.getcolors(4096)
    if not colors:
        return None
    count, color = max(colors)
    if count < patch.width * patch.height * 0.60 or min(color) < 235:
        return None
    corners = [(x, y) for x in (0, patch.width - 1) for y in (0, patch.height - 1)]
    return color if all(patch.getpixel(point) == color for point in corners) else None


def matching_patch(before, after, left, right):
    x, y, x2, y2 = left
    a, b, a2, b2 = right
    if abs((x2 - x) - (a2 - a)) > JITTER or abs((y2 - y) - (b2 - b)) > JITTER:
        return None
    width = max(x2 - x, a2 - a) + 2
    height = max(y2 - y, b2 - b) + 2

    def crop_box(image, left, top):
        if left >= 0 and top >= 0 and left + width <= image.width and top + height <= image.height:
            return left, top, left + width, top + height
        return None

    first = crop_box(before, x - 1, y - 1)
    if first is None:
        return None
    first_patch = before.crop(first)
    background = light_background(first_patch)
    if background is None:
        return None
    flat = Image.new("RGB", first_patch.size, background)
    ink = sum(color_delta(first_patch, flat).histogram()[28:])
    if ink < 10:
        return None
    for dy in (0, -1, 1):
        for dx in (0, -1, 1):
            second = crop_box(after, a - 1 + dx, b - 1 + dy)
            if second is None:
                continue
            patch = after.crop(second)
            if light_background(patch) != background:
                continue
            difference = color_delta(first_patch, patch)
            if sum(difference.histogram()[PATCH_TOLERANCE:]) <= max(2, ink * 0.04):
                # Leave visibly different pixels in the comparison raster even within a matching text line.
                same = difference.point([255] * PATCH_TOLERANCE + [0] * (256 - PATCH_TOLERANCE))
                return first, second, flat, same
    return None


def ignore_text_reflow(before, after, paths, pair):
    try:
        lines = [text_lines(path, number, before.size) for path, number in zip(paths, pair)]
    except (PdfiumError, OSError, ValueError):
        return before, after
    if not all(0 < len(side) <= 2048 for side in lines):
        return before, after
    adjusted = None
    for left, right in translated_lines(*lines, before.height):
        result = matching_patch(before, after, left, right)
        if result:
            if adjusted is None:
                adjusted = before.copy(), after.copy()
            first, second, background, mask = result
            adjusted[0].paste(background, first, mask)
            adjusted[1].paste(background, second, mask)
    return adjusted if adjusted is not None else (before, after)


@dataclass(frozen=True, slots=True)
class TextLocation:
    page: int
    line: int
    box: tuple[float, float, float, float]
    start: int
    end: int
    line_utf16: bytes


@dataclass(frozen=True, slots=True)
class Glyph:
    char: str
    style: tuple | None
    location: TextLocation | None = None
    boundary: tuple[TextLocation, bool] | None = None


def subsequence_spans(shorter, longer):
    """Find insertions in a large gap if every original character still occurs in order."""
    result = []
    start = match = at = 0
    for index, char in enumerate(shorter):
        while at < len(longer) and longer[at] != char:
            at += 1
        if at == len(longer):
            return None
        gap = match + index - start
        if at != gap:
            if start != index:
                result.append(("equal", start, index, match, gap))
            result.append(("insert", index, index, gap, at))
            start, match = index, at
        at += 1
    if start < len(shorter):
        result.append(("equal", start, len(shorter), match, at))
    if at < len(longer):
        result.append(("insert", len(shorter), len(shorter), at, len(longer)))
    return result


def text_change_spans(before, after):
    """Yield paired ranges of changed glyphs in document order."""
    end_before, end_after = len(before), len(after)
    prefix = 0
    while prefix < min(end_before, end_after) and before[prefix] == after[prefix]:
        prefix += 1
    while min(end_before, end_after) > prefix and before[end_before - 1] == after[end_after - 1]:
        end_before -= 1
        end_after -= 1
    left = before[prefix:end_before]
    right = after[prefix:end_after]
    large = max(len(left), len(right)) > 4096
    opcodes = SequenceMatcher(None, left, right, autojunk=large).get_opcodes()
    # Common letters are too frequent to anchor the bounded matcher. Even in a long
    # repeated body, verified insertion-only or deletion-only gaps need no replacement.
    if large and len(left) < len(right):
        opcodes = subsequence_spans(left, right) or opcodes
    elif large and len(right) < len(left):
        if inserted := subsequence_spans(right, left):
            opcodes = [("delete" if tag == "insert" else tag, c, d, a, b)
                       for tag, a, b, c, d in inserted]
    if prefix:
        yield "equal", 0, prefix, 0, prefix
    for tag, a, b, c, d in opcodes:
        yield tag, a + prefix, b + prefix, c + prefix, d + prefix
    if end_before < len(before):
        yield "equal", end_before, len(before), end_after, len(after)


def changed_glyphs(before, after):
    for tag, a, b, c, d in text_change_spans(
            [glyph.char for glyph in before], [glyph.char for glyph in after]):
        if tag != "equal":
            yield before[a:b], after[c:d]
            continue
        start = None
        for offset in range(b - a + 1):
            changed = offset < b - a and before[a + offset].style != after[c + offset].style
            if changed and start is None:
                start = offset
            elif not changed and start is not None:
                yield before[a + start:a + offset], after[c + start:c + offset]
                start = None


def preview_glyphs(path):
    with PDFIUM_LOCK, PdfDocument(path) as document:
        count = len(document)
        if document.get_formtype() != raw.FORMTYPE_NONE:
            raise ValueError("Interactive forms require the full raster comparison.")
    glyphs = []
    visible_only = path.parent.name != "docx-rust"
    for page in range(1, count + 1):
        rows = embedded_text(path, page, styled=True, visibility=True)
        for line, row in enumerate(rows, 1):
            # A six-letter PDF subset prefix can change when a glyph is inserted.
            # PDFium reports both subset and non-subset font names depending on the producer.
            content = "".join(item[0] for item in row)
            utf16 = content.encode("utf-16-le")
            offset = 0
            for char, box, (font, size, color), _, visible in row:
                end = offset + (2 if ord(char) > 0xFFFF else 1)
                if (visible or not visible_only) and not char.isspace():
                    if len(font) > 7 and font[6] == "+" and font[:6].isascii() and font[:6].isupper():
                        font = font[7:]
                    glyphs.append(Glyph(char, (font, size, color), TextLocation(page, line, box, offset, end, utf16)))
                offset = end
    return glyphs


def docx_paragraph_glyphs(path, rendered):
    """Attach each native Word paragraph to its selectable glyphs."""
    paragraphs = json.loads(path.with_suffix(".text.json").read_text(encoding="utf-8"))
    source = []
    for paragraph, runs in paragraphs:
        tokens = []
        for text, font, size, color, underline, *character_spacing in runs:
            spacing = character_spacing[0] if character_spacing else 0
            style = (font, size, color, underline, spacing, paragraph)
            tokens.extend((char, style) for char in text)
        # A terminator on every paragraph keeps an inserted or deleted paragraph
        # self-contained, including at either end of the document.
        tokens.append(("\u2029", None))
        source.append(tokens)
    if [char for char, _ in chain.from_iterable(source) if not char.isspace()] != [
            glyph.char for glyph in rendered]:
        raise ValueError("Cannot map the native Word body to preview text.")
    at = 0
    result = []
    for tokens in source:
        glyphs = []
        for char, style in tokens:
            if not char.isspace():
                glyphs.append(replace(rendered[at], style=style))
                at += 1
            else:
                boundary = (rendered[max(0, at - 1)].location, at > 0) if rendered else None
                glyphs.append(Glyph(char, style, boundary=boundary))
        result.append(glyphs)
    return result


def changed_docx_glyphs(before, after):
    # Anchor whole paragraphs by text before matching characters. A shared initial
    # letter in an insertion must not consume the start of the next paragraph.
    left = ["".join(glyph.char for glyph in paragraph) for paragraph in before]
    right = ["".join(glyph.char for glyph in paragraph) for paragraph in after]
    for _, a, b, c, d in text_change_spans(left, right):
        yield from changed_glyphs(list(chain.from_iterable(before[a:b])),
                                  list(chain.from_iterable(after[c:d])))


def line_marks(glyphs):
    visible = [glyph for glyph in glyphs if glyph.location is not None]
    if glyphs and not visible and glyphs[0].boundary:
        anchor, after = glyphs[0].boundary
        left, top, right, bottom = anchor.box
        edge = right if after else left
        yield anchor.page, {"box": [max(0, edge - .0015), top, min(1, edge + .0015), bottom]}
    for (page, line), group in groupby(visible, key=lambda glyph: (glyph.location.page, glyph.location.line)):
        row = list(group)
        box = bounds([(glyph.char, glyph.location.box) for glyph in row])
        start = row[0].location.start
        end = row[-1].location.end
        yield page, {"box": box, "line": line, "start": start, "end": end,
                     "text": row[0].location.line_utf16[2 * start:2 * end].decode("utf-16-le")}


@lru_cache(maxsize=8)
def document_text_changes(paths):
    try:
        left, right = map(preview_glyphs, paths)
        native = [path.parent.name == "docx-rust" for path in paths]
        if all(native):
            left, right = (docx_paragraph_glyphs(path, rendered)
                           for path, rendered in zip(paths, (left, right)))
        elif any(native):
            # Effective Word styles from the compositor and the converter's PDF fonts
            # use different representations. Use the visual fallback for a mixed pair.
            return None
    except (PdfiumError, OSError, ValueError):
        return None
    if not left and not right:
        return None
    # Store only changed fragments once the two streams have been aligned.
    # The keys let a page request look up its changes without scanning the document again.
    result = defaultdict(list)
    compare = changed_docx_glyphs if all(native) else changed_glyphs
    for index, change in enumerate(compare(left, right)):
        for side, glyphs in enumerate(change):
            for page, mark in line_marks(glyphs):
                result[side, page].append((index, mark))
    return result


def nontext_image(path, number):
    """Render graphics and annotations with extractable text objects inactive."""
    with PDFIUM_LOCK, PdfDocument(path) as document:
        with closing(document[number - 1]) as page:
            with closing(page.get_textpage()) as text:
                objects = {}
                unreadable = set()
                for index in range(text.count_chars()):
                    obj = raw.FPDFText_GetTextObject(text, index)
                    if not obj:
                        continue
                    key = cast(obj, c_void_p).value
                    code = raw.FPDFText_GetUnicode(text, index)
                    if raw.FPDFText_HasUnicodeMapError(text, index) == 1 or code in (0, 0xFFFD):
                        unreadable.add(key)
                    elif code > 32 and not chr(code).isspace():
                        objects[key] = obj
                for key, obj in objects.items():
                    if key not in unreadable and not raw.FPDFPageObj_SetIsActive(obj, False):
                        raise PdfiumError("Could not isolate the preview text layer.")
            with closing(page.render(scale=1650 / max(page.get_size()), rev_byteorder=True,
                                     may_draw_forms=False, draw_annots=True)) as bitmap:
                return bitmap.to_pil().convert("RGB")
