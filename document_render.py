"""Render and inspect the local viewer's aligned pages without a browser."""

from functools import lru_cache, partial
from io import BytesIO
from itertools import combinations, zip_longest

from PIL import Image, ImageDraw
from pypdfium2 import PdfiumError

import gitdoc_src  # noqa: F401
from gitdoc.domain.formats import REFLOW_COMPARE_EXTENSIONS
from gitdoc.domain.layout import LayoutFallback
from page_alignment import comparison_pages, footer_regions
from pdf_visual_text import color_delta, document_text_changes, ignore_text_reflow, nontext_image
from preview import page_dimensions, pdfium_png, preview_png, requires_poppler


def preview_layout(document_id, ids):
    from gitdoc.entrypoints.desktop_bridge.server import page_path, versions

    records = versions(document_id, ids)
    paths = tuple(page_path(record) for record in records)
    dimensions = [page_dimensions(path) for path in paths]
    pairs, sources = comparison_pages(document_id, ids, paths, list(map(len, dimensions)))
    footers = footer_regions(paths, pairs)
    return records, paths, dimensions, pairs, sources, footers


def describe_page(position, pair, source):
    return {
        "position": position, "pages": pair, "alignment_source": source,
        "kind": ("inserted" if pair[0] is None else "deleted" if pair[1] is None else "paired")
        if len(pair) == 2 else "page",
    }


def box_union(a, b):
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def box_area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def merge_regions(regions, size):
    width, height = size
    if len(regions) > 64:
        bins = {}
        for box in regions:
            key = (box[0] + box[2]) * 4 // width, (box[1] + box[3]) * 4 // height
            bins[key] = box_union(bins.get(key, box), box)
        regions = [bins[key] for key in sorted(bins, key=lambda key: (key[1], key[0]))]

    def added(i, j):
        a, b = regions[i], regions[j]
        intersection = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
        return box_area(box_union(a, b)) - box_area(a) - box_area(b) + box_area(intersection)

    while len(regions) > 7:
        i, j = min(combinations(range(len(regions)), 2), key=lambda pair: added(*pair))
        regions[i] = box_union(regions[i], regions[j])
        regions.pop(j)
    coverage = Image.new("L", size)
    draw = ImageDraw.Draw(coverage)
    for x0, y0, x1, y1 in regions:
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
    if coverage.histogram()[255] * 5 >= width * height * 4:
        return [(0, 0, 1, 1)]
    return [(x0 / width, y0 / height, x1 / width, y1 / height)
            for x0, y0, x1, y1 in sorted(regions, key=lambda r: (r[1], r[0], r[3], r[2]))]


def changed_regions(before, after, text_context=None):
    if before.size != after.size:
        return [(0, 0, 1, 1)]
    mask = color_delta(before, after).point([0] * 28 + [255] * 228, "L")
    bounds = mask.getbbox()
    if bounds is None:
        return []
    if text_context is not None:
        first, second = ignore_text_reflow(before, after, *text_context)
        if first is not before:
            mask = color_delta(first, second).point([0] * 28 + [255] * 228, "L")
            bounds = mask.getbbox()
            if bounds is None:
                return []
    # Match the browser's threshold of three changed pixels per 12 px tile.
    tile = 12
    width, height = mask.size
    dirty = set()
    for y in range(bounds[1] // tile, (bounds[3] - 1) // tile + 1):
        for x in range(bounds[0] // tile, (bounds[2] - 1) // tile + 1):
            box = (x * tile, y * tile, min((x + 1) * tile, width), min((y + 1) * tile, height))
            if mask.crop(box).histogram()[255] >= 3:
                dirty.add((x, y))
    regions = []
    for start in sorted(dirty, key=lambda cell: (cell[1], cell[0])):
        if start not in dirty:
            continue
        dirty.remove(start)
        x, y = start
        left = right = x
        top = bottom = y
        queue = [(x, y)]
        for x, y in queue:
            left, top, right, bottom = box_union((left, top, right, bottom), (x, y, x, y))
            for row in range(y - 1, y + 2):
                for column in range(x - 1, x + 2):
                    cell = (column, row)
                    if cell in dirty:
                        queue.append(cell)
                        dirty.remove(cell)
        regions.append((left * tile, top * tile, min(width, (right + 1) * tile), min(height, (bottom + 1) * tile)))
    return merge_regions(regions, mask.size) if regions else []


def page_images(paths, pair, prefer_pdfium, *, native_raster=False):
    render = pdfium_png if native_raster else partial(preview_png, prefer_pdfium=prefer_pdfium)
    return [Image.open(BytesIO(render(path, page))).convert("RGB")
            if page is not None else None for path, page in zip(paths, pair)]


@lru_cache(maxsize=128)
def visual_difference(paths, pair, footer, prefer_pdfium, *, pdf_text=False, native_raster=False):
    if paths[0] == paths[1] and pair[0] == pair[1]:
        return [], False
    if None in pair:
        return [(0, 0, 1, 1)], False
    images = page_images(paths, pair, prefer_pdfium, native_raster=native_raster)
    return compare_images(images, footer, (paths, pair) if pdf_text else None)


@lru_cache(maxsize=128)
def comparison_marks(paths, pair, footer=None):
    """Return row-local marks with independent boxes in the two versions."""
    if paths[0] == paths[1] and pair[0] == pair[1]:
        return {"regions": [], "marks": [], "footer_only": False}
    changes = document_text_changes(paths)
    if changes is None:
        return None
    edits = {}
    for side, page in enumerate(pair):
        for edit, mark in changes.get((side, page), ()):
            edits.setdefault(edit, [[], []])[side].append(mark)
    marks = [entry for edit in sorted(edits) for entry in zip_longest(*edits[edit])]
    if all(path.parent.name == "docx-rust" for path in paths):
        # Eligible native Word previews contain only the painted text body.
        images = [None, None]
        rectangles = []
    else:
        try:
            images = [nontext_image(path, page) if page else None for path, page in zip(paths, pair)]
            rectangles = nontext_regions(images)
        except (PdfiumError, OSError, ValueError, OverflowError, ZeroDivisionError):
            return None
    marks.extend(tuple({"box": box} if image is not None else None for image in images)
                 for box in rectangles)
    regions = [(right or left)["box"] for left, right in marks]
    footer_only = bool(footer and regions and all(
        left >= footer[0] and top >= footer[1] and right <= footer[2] and bottom <= footer[3]
        for left, top, right, bottom in regions))
    return {"regions": regions, "marks": marks, "footer_only": footer_only}


def document_marks(records, paths, pair, footer=None, source=None):
    """Marks from the desktop and web document-text rule, or None when that rule does not apply.

    Like the desktop viewer, page edits recorded by GitDoc keep the whole-page comparison.
    """
    if source == "recorded" or len(records) != 2 or len(pair) != 2 or not all(
            record["extension"] in REFLOW_COMPARE_EXTENSIONS for record in records):
        return None
    return comparison_marks(tuple(paths), tuple(pair), tuple(footer) if footer else None)


def position_changes(records, paths, pair, footer, prefer_pdfium, source=None):
    """Regions, footer flag and per-version marks for one aligned comparison position."""
    if (result := document_marks(records, paths, pair, footer, source)) is not None:
        return result["regions"], result["footer_only"], result["marks"]
    pdf_text = all(record["extension"] == "pdf" for record in records)
    regions, footer_only = visual_difference(tuple(paths), tuple(pair), footer, prefer_pdfium, pdf_text=pdf_text)
    return regions, footer_only, None


def nontext_regions(images):
    if None in images:
        image = next(image for image in images if image is not None)
        return changed_regions(image, Image.new("RGB", image.size, "white"))
    left, right = images
    # A change in page size alone does not create a mark on a text-only page.
    if left.size != right.size and all(image.getextrema() == ((255, 255),) * 3 for image in images):
        return []
    return changed_regions(left, right)


def compare_images(images, footer, text_context=None):
    if None in images:
        return [(0, 0, 1, 1)], False
    regions = changed_regions(*images, text_context)
    only_footer = bool(footer and regions and all(
        x0 >= footer[0] and y0 >= footer[1] and x1 <= footer[2] and y1 <= footer[3]
        for x0, y0, x1, y1 in regions))
    return regions, only_footer


def use_pdfium(paths):
    return not any(requires_poppler(path) for path in paths)


def render_page(document_id, ids, position, max_side, highlight=True, change=None):
    from gitdoc.bootstrap import comparison_layout, render_saved_hangul_page

    records, paths, dimensions, pairs, sources, footers = preview_layout(document_id, ids)
    if not 1 <= position <= len(pairs):
        raise ValueError(f"페이지 위치는 1~{len(pairs)} 범위에서 선택하세요.")
    pair = tuple(pairs[position - 1])
    prefer_pdfium = use_pdfium(paths)
    # A single saved Hangul page comes from the shared layout core when it matches the page list.
    layout = (render_saved_hangul_page(records[0], pair[0], dimensions[0]) if len(records) == 1
              else comparison_layout(records))
    if layout is not None and layout.page is not None:
        images = [Image.open(BytesIO(layout.page.png)).convert("RGB")]
    else:
        images = page_images(paths, pair, prefer_pdfium)
    # Use the same document-content marks as the desktop and web viewers; pixels only place them.
    marks = None
    if (result := document_marks(records, paths, pair, footers[position - 1], sources[position - 1])) is not None:
        regions, footer_only, marks = result["regions"], result["footer_only"], result["marks"]
    elif len(pair) == 2:
        text_context = (paths, pair) if all(record["extension"] == "pdf" for record in records) else None
        regions, footer_only = compare_images(images, footers[position - 1], text_context)
    else:
        regions, footer_only = [], False
    if change is not None and (footer_only or not 1 <= change <= len(regions)):
        raise ValueError("이 위치에 해당 번호의 본문 변경 영역이 없습니다.")
    for index, page in enumerate(images):
        if page is None:
            continue
        page.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(page, "RGBA")
        boxes = regions if marks is None else [mark[index] and mark[index]["box"] for mark in marks]
        for number, box in enumerate(boxes, 1):
            if not box:
                continue
            left, top, right, bottom = box
            x, y = int(left * page.width), int(top * page.height)
            box = (x, y, max(x, round(right * page.width) - 1), max(y, round(bottom * page.height) - 1))
            if highlight:
                color = (219, 45, 76, 64) if index == 0 else (38, 156, 96, 69)
                draw.rectangle(box, fill=color)
            if number == change:
                draw.rectangle(box, outline=(22, 88, 179, 255), width=3)
    if len(images) == 1:
        image = images[0]
    else:
        width = max(page.width for page in images if page is not None)
        height = max(page.height for page in images if page is not None)
        heading = 34
        font_size = min(20, max(12, width // 50))
        image = Image.new("RGB", (2 * width + 12, height + heading), "#edf1f6")
        draw = ImageDraw.Draw(image)
        for index, page in enumerate(images):
            x = index * (width + 12)
            label = records[index]["version_label"]
            draw.text((x + 8, 7), f"{label}  |  Page {pair[index]}" if page else f"{label}  |  No page",
                      fill="#22354b", font_size=font_size)
            if page is not None:
                image.paste(page, (x, heading))
            else:
                draw.text((x + 8, heading + 10), "No corresponding page in this version.",
                          fill="#465970", font_size=font_size)
    png = BytesIO()
    image.save(png, format="PNG")
    info = describe_page(position, pair, sources[position - 1])
    info.update(version_ids=ids, regions=regions, footer_only=footer_only, image_size=image.size)
    if layout is not None and layout.fallback is not LayoutFallback.NOT_HANGUL:
        info["layout"] = layout.describe()
    return info, png.getvalue()
