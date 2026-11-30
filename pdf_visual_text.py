"""Exclude verified unchanged PDF text that moved with nearby content."""

from difflib import SequenceMatcher
from math import ceil, floor

from PIL import Image, ImageChops
from pypdfium2 import PdfiumError

from page_text import bounds, embedded_text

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
