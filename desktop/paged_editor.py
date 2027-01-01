"""Connect rendered Word and Hangul text to editable source paragraphs."""

import hashlib
import io
import json
import os
import re
import sys
import subprocess
import tempfile
import time
import unicodedata
from collections import OrderedDict, defaultdict
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

import olefile
from lxml import etree
from pypdfium2 import PdfiumError

from desktop import docx_frames, docx_layout, docx_table_cells, legacy_word_pictures, legacy_word_tables, object_move, table_clipboard
from desktop.cell_text import UNSAFE_CELL, validate_edits
from desktop.document_objects import (
    HANGUL, HANGUL_SHAPES, SHAPE_SIZE, close_hangul_polygon, delete_word_table, insert_word_object,
    insertion_value, word_tables,
)
from desktop.docx_commands import (
    BREAK_TARGET, SHAPE as DOCX_SHAPE_COMMANDS, TABLE as DOCX_TABLE_COMMANDS, apply_docx_command,
    break_ordinal, break_target, insert_text_break, require_docx_formatting,
)
from desktop.edit_history import TextCheckpoint, append_edit, valid_mark_runs, valid_size_runs
from desktop.editor_fonts import use_rendered_fonts
from desktop.exporting import convert_format
from desktop.find_replace import find_next, replace_all
from desktop.paged_preview import page_raster_key
from desktop.legacy_word import (
    OPERATION as LEGACY_WORD_OPERATION, apply_edits, open_doc, preserve_review, set_tracking, tracking_enabled,
    verified_roundtrip,
)
from desktop.hangul_cell_appearance import (
    PAINT_MISMATCH, paint_references, paint_request, plan_cell_paint, verify_cell_paint,
)
from desktop.hangul_cells import (
    CELL_LAYOUT_COMMANDS, GRID_MISMATCH, GRID_OPERATIONS, LAYOUT_MISMATCH, MAX_SUBDIVISION, SPAN_MISMATCH,
    STALE_CELL, SUBDIVISION_MISMATCH, TABLE_PAGINATION_ERROR, TABLE_PAGE_MODES,
    UNSAFE_GRID, UNSAFE_LAYOUT, UNSAFE_SIZE, UNSAFE_SPAN, UNSAFE_SUBDIVISION,
    cell_catalog, cell_properties_command, cell_value, format_cells, replace_cell, replace_inline_cell, set_repeated_header,
    set_table_page_mode,
    subdivision_axes, subdivision_children,
    verify_cell, verify_cell_layout, verify_grid, verify_span, verify_subdivision,
)
from desktop.hangul_cells import grid_cells, xml_signature
from desktop.hangul_format import (
    CHARACTER, HEADER as HANGUL_HEADER, HH, OPERATIONS as HANGUL_FORMATS, PARAGRAPH,
    PARTIAL_CHARACTER, TOGGLES as HANGUL_MARKS, declared_character_readers,
    format_paragraph, formatting_catalog, language_font_catalog, text_with_breaks, verify_partial_character_format,
)
from desktop import legacy_word_text
from desktop.hangul_paragraphs import (
    BREAK_TARGET as HANGUL_BREAK_TARGET, blank_paragraphs, has_plain_soft_breaks,
    soft_break_checkpoint, split_hwpx, split_plan, verify_split,
)
from desktop.hangul_native import (
    HWP_READ_ONLY, NativeHangul, ResidentEdit, ResidentRevision, draft_page_frame, hwp_id,
    native_body_replacement, native_body_text, native_editing_required, native_failure,
    native_fonts, native_frame_rects, native_glyph_lines,
    native_text_replacement, native_visual_rows, native_worker, source_problem, worker_problem,
)
from font_policy import editor_font_families, editor_hangul_font_families
from desktop.shape_editor import (
    HWP_UNITS_PER_MM, apply_shape, edit_legacy_shape_color, prepare_legacy_shapes, shape_catalog,
    verify_inline_hwp, verify_word_shapes,
)
from editing import (
    DOCM_STRUCTURE, WORD, WORD_HIGHLIGHTS, docm_editable_paragraph, docm_field_paragraphs, docx_paragraph_runs,
    editable_office_blocks,
    format_block, multiline_insertions, office_blocks, office_parts, office_run_text, open_package, parse_part,
    record_docx_block_edit, replace_office_blocks, rewrite_package, split_selected_word_runs,
    valid_text, word_mark_active,
)
import render_trace
from page_text import embedded_text, spread
from preview import (
    MAX_PREVIEW, WORKERS, PreviewError, WriterPreviewSession, convert, docx_layout_worker,
    page_dimensions, preview_cache_path,
    preview_path, preview_png, preview_raster, preview_with_cache_state, publish_preview, rhwp_command, run_converter,
)
from uploads import MAX_FILE

HANGUL_EXTENSIONS = ("hwp", "hwpx")
PAGE_CACHE_SIZE = 6
# Character formats applied to the resident macOS rhwp document before the legacy converters.
NATIVE_FORMATS = ("font", "size", "color")
SHAPE_EDITS = ("delete_shape", "shape_up", "shape_down", "shape_size")


def normalized(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text) if not char.isspace())


def hit_box(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def blank_word_block(archive, extension="docx"):
    tag = f"{{{WORD}}}"
    body = parse_part(archive, "word/document.xml").find(tag + "body")
    if body is None or [node.tag for node in body if node.tag != tag + "sectPr"] != [tag + "p"]:
        return None
    blocks = office_blocks(archive, extension, include_empty=True)
    first = next(blocks, None)
    if first and first[2] == "word/document.xml" and not first[-1] and next(blocks, None) is None:
        return first


def doc_navigation_blocks(data):
    """Annotate unambiguous top-level paragraphs and single-block table cells."""
    blocks = []
    by_paragraph = defaultdict(list)
    with open_package(data) as archive:
        for number, section, path, _, _, paragraph, runs in office_blocks(archive, "docx"):
            block = {"id": number, "section": section, "text": "".join(run.text for run in runs)}
            blocks.append(block)
            if path == "word/document.xml":
                by_paragraph[paragraph].append(block)
        tag = f"{{{WORD}}}"
        if by_paragraph:
            anchor = next(iter(by_paragraph))
            body = next(anchor.iterancestors(tag + "body"), None)
            if body is not None:
                for index, node in enumerate(body):
                    if node.tag == tag + "p" and len(by_paragraph[node]) == 1:
                        by_paragraph[node][0]["word_paragraph"] = index
                    elif node.tag == tag + "tbl":
                        cells = node.findall(f"{tag}tr/{tag}tc")
                        for ordinal, cell in enumerate(cells):
                            paragraphs = cell.findall(tag + "p")
                            if (len(paragraphs) == 1 and len(by_paragraph[paragraphs[0]]) == 1
                                    and all(child.tag in (tag + "tcPr", tag + "p") for child in cell)
                                    and cell.find(f"{tag}tcPr/{tag}vMerge") is None):
                                by_paragraph[paragraphs[0]][0]["word_cell"] = [index, ordinal]
    return blocks


def docx_navigation_blocks(data):
    blocks = []
    plain_body = None
    with open_package(data) as archive:
        for order, (identity, section, path, _, tag, paragraph, runs) in enumerate(
            office_blocks(archive, "docx", include_empty="stable")
        ):
            item = {"id": identity, "section": section, "text": "".join(map(office_run_text, runs))}
            if next(paragraph.iterancestors(tag + "tc"), None) is not None:
                item["in_word_cell"] = True
            if path == "word/document.xml" and docm_editable_paragraph(paragraph):
                parent = paragraph.getparent()
                # Use the same scope for estimating empty rows within this body or cell.
                item.update(word_order=order, scope=parent.getroottree().getpath(parent))
                item["docx_breaks"] = docx_paragraph_runs(paragraph) is not None
                if not normalized(item["text"]):
                    props = paragraph.find(f"{tag}r/{tag}rPr")
                    if props is None:
                        props = paragraph.find(f"{tag}pPr/{tag}rPr")
                    if props is not None:
                        size = props.find(tag + "sz")
                        points = size.get(tag + "val", "") if size is not None else ""
                        item["size"] = float(points) / 2 if points.isascii() and points.isdigit() and len(points) <= 4 else 11
                        face = props.find(tag + "rFonts")
                        if face is not None and (name := face.get(tag + "eastAsia") or face.get(tag + "ascii")):
                            item.update(fonts=[[0, name, item["size"], None]], font_names=[[0, name]])
                if parent.tag == tag + "body" and not normalized(item["text"]):
                    if plain_body is None:
                        plain_body = all(node.tag == tag + "sectPr" or
                                         node.tag == tag + "p" and docx_paragraph_runs(node) is not None
                                         for node in parent)
                    if plain_body:
                        margins = parent.find(f"{tag}sectPr/{tag}pgMar")
                        item["body_margins"] = [
                            int(value) if value.lstrip("-").isdigit() else 1440
                            for side in ("left", "top")
                            for value in [margins.get(tag + side, "") if margins is not None else ""]
                        ]
            blocks.append(item)
    return blocks


def docx_visual_rows(text, glyphs):
    """Map the PDF rows to source character offsets, including spaces between glyphs."""
    if "\n" not in text:
        return word_glyph_rows(text, glyphs)
    lines = []
    offset = first_glyph = 0
    for line in text.split("\n"):
        last_glyph = first_glyph + len(normalized(line))
        rows = word_glyph_rows(line, glyphs[first_glyph:last_glyph])
        lines.extend([[start + offset, y, xs] for start, y, xs in rows] or [[offset, None, []]])
        offset += len(line) + 1
        first_glyph = last_glyph
    anchors = iter([(index, row) for index, row in enumerate(lines) if row[1] is not None])
    before, after = None, next(anchors, None)
    for index, (start, y, _) in enumerate(lines):
        if y is not None:
            before, after = after, next(anchors, None)
            continue
        if before and after:
            step = (after[1][1] - before[1][1]) / (after[0] - before[0])
        else:
            box = glyphs[0 if after else -1][1]
            step = (box[3] - box[1]) * 1.25
        anchor, (_, center, xs) = before or after
        end = lines[index + 1][0] - 1 if index + 1 < len(lines) else len(text)
        lines[index] = [start, center + (index - anchor) * step, [xs[0]] * (end - start + 1)]
    return lines


def word_glyph_rows(text, glyphs):
    rows = []
    offset = 0
    for index, char in enumerate(text):
        length = len(normalized(char))
        group = glyphs[offset:offset + length]
        offset += length
        if not group:
            continue
        row = group[0][3]
        if not rows or row != rows[-1][0]:
            rows.append((row, []))
        rows[-1][1].append((index, hit_box([item[1] for item in group])))
    result = []
    for index, (_, boxes) in enumerate(rows):
        start = boxes[0][0] if index else 0
        end = rows[index + 1][1][0][0] if index + 1 < len(rows) else len(text)
        positions = [boxes[0][1][0]] * (end - start + 1)
        previous = start
        for offset, bounds in boxes:
            left = positions[previous - start]
            for slot in range(previous, offset):
                positions[slot - start] = left + (bounds[0] - left) * (slot - previous) / (offset - previous)
            positions[offset - start:offset - start + 2] = [bounds[0], bounds[2]]
            previous = offset + 1
        positions[previous - start:] = [boxes[-1][1][2]] * (end - previous + 1)
        bounds = hit_box([box for _, box in boxes])
        result.append([start, (bounds[1] + bounds[3]) / 2, positions])
    return result


def docx_empty_rows(blocks, locations, page_sizes):
    by_scope = defaultdict(list)
    mapped = {item["id"]: (page, item) for page, items in enumerate(locations) for item in items}
    for item in blocks:
        if "scope" in item:
            by_scope[item["scope"]].append(item)
    for items in by_scope.values():
        start = 0
        while start < len(items):
            if normalized(items[start]["text"]):
                start += 1
                continue
            end = start + 1
            while end < len(items) and not normalized(items[end]["text"]):
                end += 1
            before = mapped.get(items[start - 1]["id"]) if start else None
            after = mapped.get(items[end]["id"]) if end < len(items) else None
            empty_line_count = sum(item["text"].count("\n") + 1 for item in items[start:end])
            if (before or after) and not (before and after and before[0] != after[0]):
                page, anchor = before or after
                left, top, _, bottom = anchor["ink"]
                height = min(bottom - top, .014)
                previous = before[1]["word_rows"][-1][1] if before else None
                following = after[1]["word_rows"][0][1] if after else None
                step = height * 1.25
                if before and after:
                    step = (following - previous) / (empty_line_count + 1)
            elif not (before or after) and "body_margins" in items[start] and len(page_sizes) == 1:
                page = 0
                width, page_height = page_sizes[0]
                left, top = [margin / (20 * dimension)
                             for margin, dimension in zip(items[start]["body_margins"], (width, page_height))]
                height, step = 11 / page_height, 14 / page_height
                previous, following = top + height / 2 - step, None
            else:
                start = end
                continue
            if step > 0:
                center = (previous + step if previous is not None else
                          following - step * empty_line_count)
                for item in items[start:end]:
                    rows = docx_whitespace_rows(item["text"], center, left, step)
                    bottom = rows[-1][1] + height / 2
                    if 0 < center < bottom < 1:
                        bounds = [left, center - height / 2, max(left + .02, .9), bottom]
                        locations[page].append(dict(item, box=bounds, size=item.get("size", 11), blank_caret=True,
                                                    name="빈 문단", word_rows=rows))
                    center = rows[-1][1] + step
            start = end


def docx_whitespace_rows(text, center, left, step):
    rows = []
    offset = 0
    for index, line in enumerate(text.split("\n")):
        rows.append([offset, center + index * step, [left] * (len(line) + 1)])
        offset += len(line) + 1
    return rows


DOCX_COLOR_RANGE = "글자색을 적용할 글자를 먼저 선택하세요."
DOCX_FONT_RANGE = "글꼴이나 크기를 적용할 DOCX 글자 범위를 다시 선택하세요."


def color_docx_span(data, locations, endpoints, color):
    if not isinstance(color, str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", color):
        raise ValueError(DOCX_COLOR_RANGE)
    return format_docx_span(data, locations, endpoints, {"color": color}, DOCX_COLOR_RANGE)


def format_docx_span(data, locations, endpoints, style, range_error):
    if (not isinstance(endpoints, list) or len(endpoints) != 2
            or any(not isinstance(point, list) or len(point) != 2
                   or any(type(value) is not int for value in point) for point in endpoints)):
        raise ValueError(range_error)
    visible = {item["id"]: item for page in locations for item in page if "word_order" in item}
    try:
        (first, start), (last, end) = sorted(endpoints, key=lambda p: (visible[p[0]]["word_order"], p[1]))
    except KeyError:
        raise ValueError(range_error) from None
    if not (0 <= start <= len(visible[first]["text"]) and 0 <= end <= len(visible[last]["text"])):
        raise ValueError(range_error)
    parts = {}
    with open_package(data) as archive:
        guarded = "color" not in style
        if guarded:
            require_docx_formatting(archive)
        field_paragraphs = None
        active = False
        for identity, _, path, root, tag, paragraph, runs in office_blocks(
            archive, "docx", include_empty="stable"
        ):
            active |= identity == first
            if not active:
                continue
            length = sum(len(office_run_text(node)) for node in runs)
            low, high = start if identity == first else 0, end if identity == last else length
            if low < high:
                if identity not in visible or path != "word/document.xml":
                    raise ValueError("편집 가능한 DOCX 본문 글자 범위를 다시 선택하세요.")
                if guarded:
                    if field_paragraphs is None:
                        field_paragraphs = docm_field_paragraphs(root)
                    if paragraph in field_paragraphs or not docm_editable_paragraph(paragraph):
                        raise ValueError("필드나 검토 표시가 있는 DOCX 글자 범위는 서식을 변경할 수 없습니다.")
                _, selected = split_selected_word_runs(tag, runs, (low, high))
                format_block(tag, paragraph, selected, style)
                parts[path] = root
            if identity == last:
                if parts:
                    return rewrite_package(archive, parts)
                break
    raise ValueError(range_error)


def attach_word_marks(data, extension, pages):
    visible = {item["id"]: item for page in pages for item in page}
    if not visible:
        return
    with open_package(data) as archive:
        if extension != "doc":
            try:
                require_docx_formatting(archive, writing=True)
            except ValueError:
                return
        source_extension = "docx" if extension == "doc" else extension
        empty = "stable" if extension == "docx" else extension == "docm"
        blocks = office_blocks(archive, source_extension, include_empty=empty)
        if extension == "doc" and all(not item["text"] for item in visible.values()):
            blank = blank_word_block(archive)
            blocks = (blank,) if blank else ()
        root, styles = legacy_word_text.style_catalog(archive)
        fields = None
        for identity, _, path, document, _, paragraph, runs in blocks:
            item = visible.get(identity)
            if item is None or path != "word/document.xml":
                continue
            if fields is None:
                fields = docm_field_paragraphs(document)
            if (paragraph in fields or not docm_editable_paragraph(paragraph)
                    or "".join(map(office_run_text, runs)) != item["text"].replace("\v", "\n")):
                continue
            item["text_marks"] = legacy_word_text.mark_spans(root, styles, paragraph, runs)
            if extension == "doc":
                item["word_character_sizes"] = legacy_word_text.size_spans(root, styles, paragraph, runs)


def resident_mark_spans(spans, edits, identity):
    """Carry the source marks through resident edits without exporting the worker's catalog."""
    for edit in edits:
        if edit.op != "text" or edit.identity != identity or not spans:
            continue
        first, last = edit.first, edit.last
        new_end = len(edit.edited_text) - (len(edit.text) - last)
        at = lambda offset: next(mask for start, mask in reversed(spans) if start <= offset)
        pieces = [(start, mask) for start, mask in spans if start < first]
        if first < new_end:
            pieces.append((first, at(max(first - 1, 0))))
        if last < len(edit.text):
            pieces.append((new_end, at(last)))
            pieces.extend((start - last + new_end, mask) for start, mask in spans if start > last)
        result = []
        for start, mask in pieces or [(0, at(0))]:
            if not result or result[-1][1] != mask:
                result.append((start, mask))
        spans = result
    return spans


def word_locations(data, pdf, count, extension="docx", *, binary_word=False, cell_probes=None):
    groups = defaultdict(list)
    docx = extension == "docx" and not binary_word
    blocks = (doc_navigation_blocks(data) if binary_word else docx_navigation_blocks(data) if docx
              else editable_office_blocks(extension, data))
    scoped = {
        identity: (page - 1, tuple(cell["box"]))
        for page, probes in (cell_probes or {}).items()
        for _, cell in probes for identity, _, _ in cell.get("paragraphs", ())
    }
    for block in blocks:
        if needle := normalized(block["text"]):
            groups[(scoped.get(block["id"]), needle)].append(block)
    locations = [[] for _ in range(count)]
    if not docx and not groups and count == 1:
        with open_package(data) as archive:
            blank = blank_word_block(archive, extension)
        if blank:
            identity, _, _, _, tag, paragraph, _ = blank
            margins = paragraph.getparent().find(f"{tag}sectPr/{tag}pgMar")
            values = [margins.get(tag + side, "") if margins is not None else "" for side in ("left", "top")]
            left_twips, top_twips = [int(value) if value.lstrip("-").isdigit() else 1440 for value in values]
            width, height = page_dimensions(pdf)[0]
            left = min(.45, max(0, left_twips / (20 * width)))
            top = min(.8, max(0, top_twips / (20 * height)))
            bounds = [left, top, .85, min(1, top + 14 / height)]
            item = {"id": identity, "text": "", "name": "빈 문단", "box": bounds,
                    "size": 11, "blank_caret": True}
            face = paragraph.find(f"{tag}r/{tag}rPr/{tag}rFonts")
            if face is not None and (name := face.get(tag + "eastAsia") or face.get(tag + "ascii")):
                item.update(fonts=[[0, name, item["size"], None]], font_names=[[0, name]])
            locations[0].append(item)
            return locations
    glyphs = []
    page_glyphs = []
    for number in range(1, count+1):
        first = len(glyphs)
        glyphs.extend((char, box, number-1, row) for row, line in enumerate(embedded_text(pdf, number))
                      for value, box in line for char in normalized(value))
        page_glyphs.append(range(first, len(glyphs)))
        glyphs.append(("\x00", None, number-1, -1))
    haystack = "".join(item[0] for item in glyphs)
    occupied = bytearray(len(haystack))
    searches = {None: (range(len(glyphs)), haystack)}
    for scope in set(scoped.values()):
        page, bounds = scope
        indices = [index for index in page_glyphs[page] if cell_contains_glyph(bounds, glyphs[index][1])]
        searches[scope] = indices, "".join(glyphs[index][0] for index in indices)
    # Reserve text mapped to a cell before matching body paragraphs. A
    # paragraph split can leave the same adjacent text in the body and a cell.
    for scope, needle in sorted(groups, key=lambda key: (key[0] is None, -len(key[1]))):
        indices, search = searches[scope]
        positions = []
        start = search.find(needle)
        while start >= 0:
            end = start + len(needle)
            offsets = indices[start:end]
            if not any(occupied[index] for index in offsets):
                positions.append(offsets)
            start = search.find(needle, end)
        matches = groups[(scope, needle)]
        if not positions or len(positions) != len(matches):
            continue
        for offsets, block in zip(positions, matches):
            for index in offsets:
                occupied[index] = 1
            matched = [glyphs[index] for index in offsets]
            index = matched[0][2]
            boxes = [item[1] for item in matched]
            ink = hit_box(boxes)
            bounds = [ink[0], ink[1], max(ink[2], .9), ink[3]]
            locations[index].append(dict(block, box=bounds, ink=ink, size=11,
                                         name=block["text"][:60]))
            if docx and "word_order" in block:
                locations[index][-1]["word_rows"] = docx_visual_rows(block["text"], matched)
    if docx:
        docx_empty_rows(blocks, locations, page_dimensions(pdf))
        for items in locations:
            for item in items:
                item.pop("scope", None)
                item.pop("body_margins", None)
    return locations


def cell_contains_glyph(bounds, box):
    left, top, right, bottom = bounds
    return left <= (box[0] + box[2]) / 2 <= right and top <= (box[1] + box[3]) / 2 <= bottom


def attach_cell_edit(cell, value, glyphs, width, height, empty_origin=None, render_lines=()):
    left, top, right, bottom = cell["box"]
    if value is None or not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        return
    contained = [(char, box, 0, row) for row, line in enumerate(glyphs) for char, box in line
                 if left < (box[0]+box[2])/2 < right and top < (box[1]+box[3])/2 < bottom]
    expected = normalized(value)
    if normalized("".join(char for char, *_ in contained)) != expected:
        # The Hangul PDF may have no Unicode map for one of the rendered fonts.
        # Its render tree still identifies the source cell and supplies run bounds.
        if not render_lines or not expected:
            return
        contained = [(char, box, 0, row) for row, line in enumerate(render_lines) for char, box in line]
        if normalized("".join(char for char, *_ in contained)) != expected:
            return
    if not value.strip():
        x, y, size = empty_origin or (left + 6 / width, top + 8 / height, 11)
        if not left <= x < right or not top <= y < bottom:
            return
        rows, ink = [[0, y, [x] * (len(value) + 1)]], None
    else:
        matched = [(char, box, page, row) for letter, box, page, row in contained
                   for char in normalized(letter)]
        rows = docx_visual_rows(value, matched)
        if not rows or any(any(a > b for a, b in zip(xs, xs[1:])) for _, _, xs in rows):
            return
        ink = hit_box([box for _, box, _, _ in matched])
        # PDF loose glyph metrics may cross a border by a fraction of a point.
        if (ink[0] < left - .0005 or ink[2] > right + .0005
                or ink[1] < top - .0005 or ink[3] > bottom + .0005):
            return
        first = [box for _, box, _, row in matched if row == matched[0][3]]
        size = max(6, min(40, (max(b[3] for b in first) - min(b[1] for b in first)) * height * .8))
    cell["inline"] = {"text": value, "rows": rows, "ink": ink, "size": size}


def separate_cell_hits(tables):
    def overlaps(a, b):
        return min(a[2], b[2])-max(a[0], b[0]) > .0002 and min(a[3], b[3])-max(a[1], b[1]) > .0002

    for table in tables:
        bounds = table.get("box")
        if bounds is None:
            continue
        conflicts = any(other is not table and other.get("box") and overlaps(bounds, other["box"])
                        for other in tables)
        cells = table["cells"]
        for cell in cells:
            if conflicts or any(other is not cell and overlaps(cell["box"], other["box"]) for other in cells):
                cell.pop("inline", None)
                cell.pop("paragraphs", None)


def attach_docx_cell_paragraphs(cells, objects, width, height):
    by_id = {item["id"]: item for item in objects}
    for cell in cells:
        paragraphs = cell.get("paragraphs", ())
        if not paragraphs or any(identity not in by_id and normalized(text) for identity, text, _ in paragraphs):
            continue
        left, top, right, bottom = cell["box"]
        if any((item := by_id.get(identity)) and item.get("ink") and
               not left - .001 <= item["ink"][0] <= item["ink"][2] <= right + .001
               for identity, _, _ in paragraphs):
            continue
        step = 14 / height
        center = top + 8 / height
        for identity, text, order in paragraphs:
            item = by_id.get(identity)
            if item is None or not normalized(text):
                x = left + 6 / width
                rows = docx_whitespace_rows(text, center, x, step)
                bounds = [x, center - step / 2, right, rows[-1][1] + step / 2]
                if bounds[3] > bottom + .002:
                    continue
                if item is None:
                    item = dict(id=identity, text=text, word_order=order, in_word_cell=True)
                    objects.append(item)
                item.update(box=bounds, word_rows=rows, name="빈 문단", size=item.get("size", 11), blank_caret=True)
            else:
                item["box"] = [item["box"][0], item["box"][1], right, item["box"][3]]
            item.update(word_cell_box=cell["box"], docx_breaks=True)
            center = item["word_rows"][-1][1] + step


def safe_word_cell_probes(probes):
    result = {}
    for page, hits in probes.items():
        grouped = defaultdict(list)
        for index, cell in hits:
            grouped[index].append(cell)
        tables = [{"cells": cells, "box": hit_box([cell["box"] for cell in cells])} for cells in grouped.values()]
        separate_cell_hits(tables)
        result[page] = hits
    return result


def hwp_paragraphs(data):
    with open_package(data) as archive:
        for path in archive.namelist():
            match = re.fullmatch(r"Contents/section(\d+)\.xml", path)
            if match is None:
                continue
            section = int(match[1])
            root = parse_part(archive, path)
            for paragraph, node in enumerate(root.findall("{*}p")):
                chunks = []
                for item in node.iter():
                    if item.tag.endswith("}t") and next(item.iterancestors(tag=node.tag), None) is node:
                        chunks.append(text_with_breaks(item))
                yield (section, paragraph), "".join(chunks)


def rhwp(args, folder):
    with render_trace.span("hangul_cli", command=args[0]):
        return run_converter([rhwp_command(), *args], folder, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))


def hangul_line_runs(tree):
    body = next((item for item in tree["children"] if item["type"] == "Body"), {})
    for column in body.get("children", ()):
        for line in column.get("children", ()):
            if line["type"] == "TextLine" and "pi" in line:
                yield line["pi"], [
                    run for run in line.get("children", ())
                    if run["type"] == "TextRun" and run.get("text")
                ]


def hangul_fragments(source, pages, texts):
    """Join the engine's fragments in page order and verify them against source text."""
    fragments = defaultdict(dict)
    for placement in pages:
        for column in placement["columns"]:
            for item in column["items"]:
                if item["kind"] == "partialParagraph" and not item.get("isEndnote"):
                    address = placement["section"], item["paraIndex"]
                    fragments[address][placement["pageIndex"] + 1] = []
    if not fragments:
        return {}
    rhwp(["export-render-tree", str(source), "-o", str(source.parent)], source.parent)
    indexes = {placement["pageIndex"] + 1: placement["section"] for placement in pages}
    for page in sorted({page for parts in fragments.values() for page in parts}):
        tree = json.loads((source.parent / f"render_tree_{page:03d}.json").read_bytes())
        for paragraph, runs in hangul_line_runs(tree):
            parts = fragments.get((indexes[page], paragraph), {})
            if page in parts:
                parts[page].extend(run["text"] for run in runs)
    resolved = {}
    for address, parts in fragments.items():
        value = texts.get(address, "")
        # Canonicalization can expand a scalar. Only accept boundaries between
        # complete source characters, including in repeated text and ligatures.
        offsets = {0: 0}
        length = 0
        for index, char in enumerate(value):
            token = normalized(char)
            if token:
                offsets[length] = index if length else 0
                length += len(token)
        offsets[length] = len(value)
        ordered = [(page, normalized("".join(parts[page]))) for page in sorted(parts)]
        if not length or "".join(token for _, token in ordered) != normalized(value):
            continue
        start = 0
        spans = {}
        for page, token in ordered:
            end = start + len(token)
            if start not in offsets or end not in offsets or start == end:
                break
            spans[page] = offsets[start], offsets[end]
            start = end
        if len(spans) == len(parts):
            resolved[address] = spans
    return resolved


def native_hangul_fragments(frame, texts):
    """Check worker ranges against source and the body runs in the same frame."""
    geometry = frame["geometry"]
    placement = geometry["placement"]
    section, number = placement["section"], geometry["page"] + 1
    partial = {item["paraIndex"] for column in placement["columns"] for item in column["items"]
               if item["kind"] == "partialParagraph" and not item.get("isEndnote")}
    fragments = {}
    for item in frame["glyphs"]:
        paragraph = item["paragraph"]
        address = section, paragraph
        if (paragraph in partial and "first" in item
                and item["text"] == texts.get(address) and item["rows"]
                and 0 <= item["first"] <= item["last"] <= len(item["text"])):
            fragments[address] = {number: (item["first"], item["last"])}
    remaining = partial - {paragraph for _, paragraph in fragments}
    if remaining:
        visible = defaultdict(list)
        for paragraph, runs in hangul_line_runs(geometry["tree"]):
            if paragraph in remaining:
                visible[paragraph].extend(run["text"] for run in runs)
        for item in frame.get("fragments", ()):
            paragraph, first, last = item["paragraph"], item["first"], item["last"]
            if paragraph not in remaining:
                continue
            address = section, paragraph
            source = texts.get(address)
            if (source is not None and 0 <= first <= last <= len(source)
                    and source[first:last] == item["text"]
                    and normalized(item["text"]) == normalized("".join(visible[paragraph]))):
                fragments[address] = {number: (first, last)}
                remaining.remove(paragraph)
    return fragments, remaining


def hwp_locations(source, page, placement, text, *, rendered=None, fragments=None, blank=()):
    folder = source.parent
    number = page - 1
    section = placement["section"]
    if rendered is None:
        rhwp(["export-render-tree", str(source), "-p", str(number), "-o", str(folder)], folder)
        rendered = json.loads((folder/f"render_tree_{page:03d}.json").read_bytes())
    root = rendered
    width, height = root["bbox"]["w"], root["bbox"]["h"]
    body = next((item for item in root["children"] if item["type"] == "Body"), {})
    layout = {(item["paraIndex"], item["controlIndex"]): (item["table"], item["kind"] == "partialTable")
              for column in placement["columns"] for item in column["items"]
              if item["kind"] in ("table", "partialTable") and not item.get("isEndnote")}
    lines = defaultdict(list)
    empty_lines = {}
    table_cells = {}
    cell_text_geometry = {}
    tables = []
    for column in body.get("children", []):
        for item in column.get("children", []):
            if item["type"] == "TextLine" and "pi" in item:
                empty_lines.setdefault(item["pi"], item["bbox"])
                for run in item.get("children", []):
                    if run["type"] == "TextRun" and run.get("text"):
                        lines[item["pi"]].append(run)
            address = (item.get("pi"), item.get("ci"))
            if item["type"] == "Table" and address in layout:
                x, y, w, h = (item["bbox"][key] for key in ("x", "y", "w", "h"))
                table, fragment = layout[address]
                table_address = (section, *address)
                cells = table_cells.setdefault(table_address, {})
                for cell in item.get("children", []):
                    if not fragment and cell["type"] == "Cell":
                        coordinate = cell.get("row"), cell.get("col")
                        left, top, w_cell, h_cell = (cell["bbox"][key] for key in ("x", "y", "w", "h"))
                        line_nodes = [line for line in cell.get("children", []) if line["type"] == "TextLine"]
                        if line_nodes:
                            line = line_nodes[0]["bbox"]
                            origin = line["x"]/width, (line["y"] + line["h"]/2)/height, line["h"] * .6
                            rendered_lines = []
                            for text_line in line_nodes:
                                glyphs = []
                                for run in text_line.get("children", ()):
                                    if run["type"] != "TextRun" or not run.get("text"):
                                        continue
                                    rx, ry, rw, rh = (run["bbox"][key] for key in ("x", "y", "w", "h"))
                                    glyphs.extend(spread(run["text"], [rx/width, ry/height,
                                                                      (rx+rw)/width, (ry+rh)/height]))
                                rendered_lines.append(glyphs)
                            cell_text_geometry[table_address, coordinate] = origin, rendered_lines
                        cells[coordinate] = None if coordinate in cells else [
                            left/width, top/height, (left+w_cell)/width, (top+h_cell)/height]
                tables.append({"address": list(table_address), "box": [x/width, y/height, (x+w)/width, (y+h)/height],
                               "rows": table["rowCount"], "columns": table["colCount"], "fragment": fragment})
    full = {item["paraIndex"] for column in placement["columns"] for item in column["items"]
            if item["kind"] == "fullParagraph" and not item.get("isEndnote")}
    items = []
    partial = {paragraph: spans[page] for (sec, paragraph), spans in (fragments or {}).items()
               if sec == section and page in spans}
    for paragraph in sorted((full | partial.keys()) & lines.keys()):
        fragment = partial.get(paragraph)
        value = text.get((section, paragraph), "")
        if fragment is not None:
            value = value[slice(*fragment)]
        if not value or len(value) > 20000:
            continue
        # Match the saved paragraph against rendered runs, excluding generated list numbers.
        chunks = [(normalized(run["text"]), run["bbox"]) for run in lines[paragraph]]
        body_text = "".join(chars for chars, _ in chunks)
        needle = normalized(value)
        start = body_text.find(needle)
        if start < 0 or not needle or body_text.find(needle, start+len(needle)) >= 0:
            continue
        positions = []
        end = start + len(needle)
        offset = 0
        for chars, box in chunks:
            if chars and offset < end and offset+len(chars) > start:
                x, y, w, h = box["x"], box["y"], box["w"], box["h"]
                positions.append([x/width, y/height, (x+w)/width, (y+h)/height])
            offset += len(chars)
        if positions:
            ink = hit_box(positions)
            items.append({"id": hwp_id(section, paragraph), "name": value[:60], "text": value,
                          "box": [ink[0], ink[1], max(ink[2], .85), ink[3]], "ink": ink,
                          "size": max(8, min(40, (positions[0][3]-positions[0][1])*height*.75)),
                          **({"hangul_fragment": fragment} if fragment is not None else {})})
    # Empty paragraphs, such as one made by Enter at a paragraph end, accept a caret.
    blank = {paragraph for sec, paragraph in blank if sec == section}
    if text == {(section, 0): ""} and not tables and full == {0}:
        blank.add(0)
    for paragraph in sorted((full & blank) - set(lines)):
        if text.get((section, paragraph)) != "" or paragraph not in empty_lines:
            continue
        box = empty_lines[paragraph]
        x, y, w, h = (box[key] for key in ("x", "y", "w", "h"))
        if min(width, height, w, h) > 0:
            bounds = [x/width, y/height, (x+w)/width, (y+h)/height]
            items.append({"id": hwp_id(section, paragraph), "name": "빈 문단", "text": "", "box": bounds,
                          "blank_caret": True,
                          "ink": [bounds[0], bounds[1], (x + min(w, h * 2))/width, bounds[3]],
                          "size": max(8, min(40, h * .75))})
    items.sort(key=lambda item: item["id"])
    return items, tables, table_cells, cell_text_geometry


def exported_tables(source):
    return json.loads(rhwp(["export-tables", str(source), "--json"], source.parent))["tables"]


def edit_native_table(document, output, address, command, args, *, message, allow_resize=False):
    original = exported_tables(document)
    index = next((i for i, table in enumerate(original)
                  if [table["section"], table["paragraph"], table["control"]] == address), None)
    if index is None:
        raise ValueError(STALE_CELL)
    target = original[index]
    rhwp(["edit", command, str(document), "--table", str(target["index"]),
          *args, "-o", str(output)], output.parent)
    updated = exported_tables(output)
    identity = ["index", "section", "paragraph", "control"]
    if not allow_resize:
        identity += ["rows", "cols"]
    if (len(updated) != len(original) or original[:index] != updated[:index]
            or original[index+1:] != updated[index+1:]
            or any(target[key] != updated[index][key] for key in identity)):
        raise ValueError(message)
    return target, updated[index], updated


def regenerated_hwp_preview(source, before, after):
    # rhwp fills a blank preview from body paragraphs, excluding cell text.
    # Python's strip also removes four control characters that rhwp's trim keeps.
    placeholder = before.decode("utf-16le", errors="replace")
    if placeholder.strip() or any(char in placeholder for char in "\x1c\x1d\x1e\x1f"):
        return False
    # Serialize the pre-edit checkpoint independently. The verified conversion
    # supplies only the reference preview, so its other streams are never saved.
    reference = source.parent / "preview-reference.hwp"
    try:
        rhwp(["convert", str(source), str(reference), "--verify"], source.parent)
        with olefile.OleFileIO(reference) as document:
            return after == document.openstream("PrvText").read()
    except (OSError, PreviewError):
        return False


def verify_hwp_streams(source, output, section, message=GRID_MISMATCH, *, doc_info=False,
                       inline_cell_source=None):
    # Keep unrelated OLE streams verbatim, including the preview by default.
    with olefile.OleFileIO(io.BytesIO(source)) as old, olefile.OleFileIO(output) as new:
        if old.listdir(streams=True, storages=True) != new.listdir(streams=True, storages=True):
            raise ValueError(message)
        sections = (section,) if isinstance(section, int) else section
        excluded = {("BodyText", f"Section{index}") for index in sections}
        if doc_info:
            excluded.add(("DocInfo",))
        for path in old.listdir():
            if tuple(path) in excluded:
                continue
            before, after = old.openstream(path).read(), new.openstream(path).read()
            if before == after:
                continue
            if (path == ["PrvText"] and inline_cell_source is not None
                    and regenerated_hwp_preview(inline_cell_source, before, after)):
                continue
            raise ValueError(message)


def checkpoint_hwp_marks(source, original_xml, planned_xml, section):
    message = "HWP 글자 서식 변경에서 다른 문서 데이터를 보존할 수 없습니다."
    converted = convert_format("hwpx", "hwp", planned_xml)
    try:
        verify_hwp_streams(source, io.BytesIO(converted), section, message, doc_info=True)
    except ValueError:
        converted = object_move.hwp_section_patch(source, converted, section, message, doc_info=True)
        verify_hwp_streams(source, io.BytesIO(converted), section, message, doc_info=True)
    verify_partial_character_format(original_xml, planned_xml,
                                    convert_format("hwp", "hwpx", converted), section,
                                    coalesce_text_runs=True)
    return converted


def hangul_text_offset(source, original, section, paragraph):
    """Engine offset of the paragraph's first editable character."""
    if not original:
        return 0
    matches = json.loads(rhwp(["search", str(source), original, "--json"], source.parent))["matches"]
    address = [m for m in matches if m["section"] == section and m["paragraph"] == paragraph]
    if len(address) != 1:
        raise ValueError("한글 원본에서 선택한 문단을 정확히 확인할 수 없습니다.")
    return address[0]["charOffset"]


def split_hangul_paragraph(folder, extension, data, section, paragraph, caret):
    """Split one body paragraph at the caret and keep the source format."""
    source = folder / f"split-source.{extension}"
    source.write_bytes(data)
    before = hangul_xml(source)
    text = split_plan(before, section, paragraph, caret)
    offset = hangul_text_offset(source, text, section, paragraph)
    output = folder / f"split-output.{extension}"
    try:
        rhwp(["edit", "split-paragraph", str(source), "--section", str(section), "--para", str(paragraph),
              "--offset", str(offset + caret), "-o", str(output)], folder)
    except PreviewError as error:
        raise ValueError("한글 문단을 나눌 수 없습니다. 설치한 rhwp의 편집 명령을 확인하세요.") from error
    verify_split(before, hangul_xml(output), section, paragraph, caret)
    return output.read_bytes()


def change_hwp(source, original, value, section, paragraph, replacement=None):
    folder = source.parent
    offset = hangul_text_offset(source, original, section, paragraph)
    left, last, after = native_text_replacement(original, value, replacement)
    before = original[left:last]
    if not before and not after:
        return source.read_bytes()
    coordinates = ["--section", str(section), "--para", str(paragraph)]
    if insertions := multiline_insertions(before, after):
        # Insert from the end so characters between line breaks keep their original runs.
        for index, (position, text) in enumerate(reversed(insertions)):
            output = folder / f"lines-{index}{source.suffix}"
            rhwp(["edit", "insert-text", str(source), *coordinates, "--offset", str(offset+left+position),
                  "--text", text, "-o", str(output)], folder)
            source = output
        return source.read_bytes()
    flags = [*coordinates, "--offset", str(offset+left)]
    if before:
        output = folder/f"deleted{source.suffix}"
        rhwp(["edit", "delete-text", str(source), *flags, "--count", str(len(before)), "-o", str(output)], folder)
        source = output
    if after:
        output = folder/f"inserted{source.suffix}"
        rhwp(["edit", "insert-text", str(source), *flags, "--text", after, "-o", str(output)], folder)
        source = output
    return source.read_bytes()


def hangul_xml(source):
    if source.suffix == ".hwpx":
        return source.read_bytes()
    target = source.with_suffix(".hwpx")
    rhwp(["export-hwpx", str(source), str(target)], source.parent)
    return target.read_bytes()


def hangul_insert_order(data, section):
    with open_package(data) as archive:
        body = parse_part(archive, f"Contents/section{section}.xml")
    runs = []
    objects = []
    paragraphs = []
    offset = 0
    for paragraph in body.findall("{*}p"):
        paragraphs.append(offset)
        for run in paragraph.findall("{*}run"):
            for node in run:
                kind = node.tag.rsplit("}", 1)[-1]
                if kind == "t":
                    # Keep every text fragment and count line-break elements as caret positions.
                    value = (node.text or "") + "".join(
                        ("\n" if child.tag == HANGUL + "lineBreak" else "")
                        + "".join(child.itertext(with_tail=False)) + (child.tail or "")
                        for child in node
                    )
                    offset += len(value)
                    runs.append(value)
                elif kind in ("tbl", "rect", "ellipse", "polygon", "line"):
                    objects.append((offset, kind))
    return "".join(runs), objects, paragraphs


def insert_hangul_object(folder, extension, data, operation, value, section, paragraph, caret, body_text):
    source = folder/f"document.{extension}"
    source.write_bytes(data)
    original_xml = hangul_xml(source)
    if dict(hwp_paragraphs(original_xml)).get((section, paragraph)) != body_text:
        raise ValueError("삽입할 본문의 위치를 다시 선택하세요.")
    standalone = operation == "shape" and bool(body_text) and caret == len(body_text)
    leading_table = operation == "table" and caret == 0 and bool(body_text)
    native_paragraph = paragraph + int(standalone)
    coordinates = ["--section", str(section), "--para", str(native_paragraph)]
    flags = [*coordinates, "--offset", str(0 if standalone else caret)]
    if operation == "table":
        rows, columns = value
        flags += ["--rows", str(rows), "--cols", str(columns)]
    else:
        width, height = SHAPE_SIZE
        flags += ["--shape", HANGUL_SHAPES[value], "--width", str(width), "--height", str(height), "--treat-as-char"]
    destination = folder/f"updated.{extension}"
    if extension == "hwpx":
        with open_package(data):
            pass
    try:
        if standalone:
            # At a paragraph end, preserve the existing standalone shape tools.
            paragraph_source = folder / f"object-paragraph.{extension}"
            rhwp(["edit", "insert-paragraph", str(source), *coordinates, "-o", str(paragraph_source)], folder)
            source = paragraph_source
        elif leading_table:
            # rhwp appends a table when offset zero is used on a nonempty paragraph.
            # Split at zero to retain section controls and put the table before the text.
            paragraph_source = folder / f"object-paragraph.{extension}"
            rhwp(["edit", "split-paragraph", str(source), *coordinates, "--offset", "0",
                  "-o", str(paragraph_source)], folder)
            source = paragraph_source
        rhwp(["edit", f"insert-{operation}", str(source), *flags, "-o", str(destination)], folder)
    except PreviewError as error:
        raise ValueError("한글 개체를 삽입할 수 없습니다. 설치한 rhwp의 삽입 명령과 문서 편집 권한을 확인하세요.") from error
    updated_xml = hangul_xml(destination)
    result = destination.read_bytes()
    if value in ("triangle", "arrow"):
        # rhwp inserts an open triangle. Write a closed, native polygon through HWPX.
        polygon_source = hangul_xml(source) if standalone else original_xml
        updated_xml = close_hangul_polygon(polygon_source, updated_xml, section, native_paragraph, value)
        result = convert_format("hwpx", "hwp", updated_xml) if extension == "hwp" else updated_xml
        if extension == "hwp":
            destination.write_bytes(result)
            updated_xml = hangul_xml(destination)
    before, controls, paragraphs = hangul_insert_order(original_xml, section)
    after, inserted, _ = hangul_insert_order(updated_xml, section)
    kind = "tbl" if operation == "table" else {"rectangle": "rect", "ellipse": "ellipse",
                                               "triangle": "polygon", "arrow": "polygon"}[value]
    boundary = (paragraphs[paragraph] + caret, kind)
    expected = list(controls)
    expected.append(boundary)
    if before != after or sorted(expected) != sorted(inserted):
        raise ValueError("삽입 위치와 주변 본문을 확인할 수 없어 변경을 적용하지 않았습니다.")
    return result


NATIVE_HANGUL_REQUIRED = "한글 문서를 편집하려면 macOS 네이티브 렌더러가 필요합니다. GitDoc을 다시 시작하거나 설치하세요."
NATIVE_HANGUL_BREAK_UNSUPPORTED = "네이티브 워커에서 이 한글 문단을 나눌 수 없습니다."


def hangul_history_key(state):
    # Resident typing wraps the split package as a checkpoint with no edits.
    return id(state.source if isinstance(state, ResidentRevision) and not state.edits else state)


class PagedEditor:
    def __init__(self, extension, data):
        self.extension = extension
        self.native_executable = native_worker() if extension in HANGUL_EXTENSIONS else None
        self.native_required = native_editing_required(extension)
        if self.native_required:
            if problem := worker_problem(self.native_executable):
                raise PreviewError(f"{problem} {NATIVE_HANGUL_REQUIRED}")
            if problem := source_problem(extension, data):
                raise PreviewError(problem)
        self.source_extension = "docx" if extension == "doc" else extension
        if extension == "docm":
            try:
                with open_package(data) as archive:
                    office_parts(archive, extension)
                    if archive.testzip() is not None:
                        raise ValueError(DOCM_STRUCTURE)
            except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError, NotImplementedError) as error:
                raise ValueError(DOCM_STRUCTURE) from error
        self.data = open_doc(data) if extension == "doc" else data
        self.word_binary_source = data if extension == "doc" else None
        self.word_mark_states = set()
        self.structured_word_states = set()
        self.structured_word_export = None
        self.states = [self.data]
        self.position = 0
        self.track_changes = extension == "doc" and tracking_enabled(self.data)
        self.directory = tempfile.TemporaryDirectory(prefix="gitdoc-document-")
        self.current_source = None
        self.writer = (WriterPreviewSession(Path(self.directory.name))
                       if extension == "docx" and os.name == "posix"
                       and os.environ.get("GITDOC_DOCX_REUSE_WRITER") == "1" else None)
        self.warmed_preview = None
        self.docx_worker = docx_layout_worker() if extension == "docx" else None
        self.docx_layout_active = False
        self.docx_frames = None
        self.current_key = None
        self.current_preview = None
        self.rendered_pages = OrderedDict()
        self.rasters = OrderedDict()
        self.current_page = None
        self.hangul_page_sizes = None
        self.hangul_pdf = None
        self.move_layout = None
        self.object_moves = []
        self.word_move_boxes = {}
        self.hwp_move_xml = None
        self.texts = {}
        self.hangul_blank_paragraphs = set()
        # Caret before and after each Hangul paragraph split, keyed by the split state.
        self.hangul_break_history = {}
        self.locations = []
        self.page_objects = []
        self.page_count = 0
        self.tables = []
        self.doc_object_checks = {}
        self.cell_catalog = None
        self.word_cell_boxes = {}
        self.word_tables = []
        self.shapes = []
        self.page_shapes = []
        self.shape_xml = None
        self.hangul_formatting = set()
        self.hangul_paragraph_formatting = set()
        self.hangul_fonts = []
        self.word_format_copied = None
        self.word_text_copied = None
        self.word_selection_history = {}
        self.docx_break_history = {}
        self.word_styles = []
        self.word_headings = []
        self.hwp_shapes_allowed = True
        self.native = None
        self.native_fallback = None
        # Body texts expected after a resident-worker edit, keyed by the checkpoint digest.
        self.native_expected = {}
        self.native_caret = None
        self.native_draft_path = None
        self.native_draft_generation = 0
        self.hangul_fragment_cache = None
        self.native_text_applied = False
        if extension == "hwp":
            with olefile.OleFileIO(io.BytesIO(data)) as document:
                header = document.openstream("FileHeader").read(40)
                self.hwp_shapes_allowed = len(header) == 40 and not int.from_bytes(header[36:40], "little") & HWP_READ_ONLY

    def doc_object_check(self):
        state = self.states[self.position]
        source = state.source if isinstance(state, TextCheckpoint) else state
        return self.doc_object_checks.get(hashlib.sha256(source).digest())

    def verify_saved_objects(self, binary):
        check = self.doc_object_check()
        if check is not None:
            reopened = convert_format("doc", "docx", binary)
            legacy_word_tables.verify(self.data, reopened, widths=check)
            legacy_word_pictures.verify(self.data, reopened)
            verify_word_shapes(self.data, reopened)

    def final_data(self):
        if isinstance(state := self.states[self.position], ResidentRevision):
            return self.materialize_hangul(state)
        if self.extension != "doc":
            return self.data
        digest = hashlib.sha256(self.data).digest()
        if self.structured_word_export is not None and self.structured_word_export[0] == digest:
            return self.structured_word_export[1]
        if digest in self.structured_word_states:
            return verified_roundtrip(self.data)[0]
        mark_source = self.word_binary_source if id(state) in self.word_mark_states else None
        return verified_roundtrip(self.data, structure=False, mark_source=mark_source)[0]

    def close(self):
        self.close_writer()
        if self.native:
            self.native.close()
        if self.docx_frames is not None:
            self.docx_frames.close()
            self.docx_frames = None
        self.directory.cleanup()

    def take_saved_docx_frames(self, digest):
        if self.docx_layout_active and self.current_key == digest and self.docx_frames is not None:
            frames, self.docx_frames = self.docx_frames, None
            frames.keep_revision(digest)
            return frames

    def close_writer(self):
        if self.writer is not None:
            self.writer.close()
            self.writer = None

    def warm_preview(self, number, text_edit):
        """Prepare the draft's PDF and raster using the exact confirmation inputs."""
        started = time.perf_counter()
        data = self.apply(self.data, None, text_edit, None, None)
        render_trace.record("edit_apply", (time.perf_counter() - started) * 1000,
                            extension="docx", text_edit=True)
        key = hashlib.sha256(data).hexdigest()
        if self.docx_layout_active:
            # The Rust editor lays out each committed input directly.
            return key
        pdf = preview_path("docx", key, lambda: data, writer=self.writer, cache=Path(self.directory.name))
        previous = self.warmed_preview
        try:
            number = max(1, min(len(page_dimensions(pdf)), number))
            preview_png(pdf, number, prefer_pdfium=True)
        except Exception:
            if previous is None or previous[1] != pdf:
                pdf.unlink(missing_ok=True)
            raise
        if previous is not None and previous[1] != pdf:
            previous[1].unlink(missing_ok=True)
        self.warmed_preview = key, pdf
        return key

    def publish_warmed_preview(self, digest):
        warmed = self.warmed_preview
        if warmed is not None and warmed[0] == digest and warmed[1].name == preview_cache_path("docx", digest).name:
            try:
                publish_preview("docx", digest, warmed[1])
            except (OSError, PreviewError):
                # A saved revision can render through the normal cache on reopen.
                pass

    def disable_native(self, phase, error):
        if self.native:
            self.native.close()
            self.native = None
        if self.native_required:
            print(f"GitDoc native Hangul {phase} failed: {type(error).__name__}", file=sys.stderr)
            raise PreviewError(f"{native_failure(error)} {NATIVE_HANGUL_REQUIRED}") from error
        self.native_fallback = f"{phase}: {type(error).__name__}"
        print(f"GitDoc native Hangul fallback ({self.native_fallback})", file=sys.stderr)
        self.native_executable = None

    def require_native(self):
        """Hold the current revision in a live worker, or stop before an edit or save."""
        if not self.native_required:
            return
        if self.native is not None and not self.native.alive():
            self.reset_hangul_worker()
        if self.native is not None:
            return
        try:
            state = self.states[self.position]
            if isinstance(state, ResidentRevision):
                self.activate_hangul(state)
            else:
                self.native = NativeHangul(self.native_executable)
                self.native.load(self.extension, self.data, hashlib.sha256(self.data).hexdigest())
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.disable_native("open", error)

    def native_frame(self, data, number, key, follow_hangul=None):
        if not self.native_executable or not self.hwp_shapes_allowed:
            return None
        if self.native is None:
            self.native = NativeHangul(self.native_executable)
        self.native.load(self.extension, data, key)
        caret, self.native_caret = self.native_caret, None
        if follow_hangul:
            identity, offset = follow_hangul
            caret = {"section": identity >> 32, "paragraph": (identity & 0xffffffff) - 1,
                     "first": offset, "last": offset}
        return self.native.render(max(1, number), key != self.current_key, caret,
                                  follow_caret=bool(follow_hangul))

    def activate_hangul(self, state):
        """Replay from the compatibility checkpoint only when the resident base changed."""
        if self.native is None:
            self.native = NativeHangul(self.native_executable)
        if self.native.digest == state.key:
            return
        self.native.load(self.extension, state.source, state.source_key)
        for edit in state.edits:
            edit.apply(self.native, defer_export=True)
        self.native.digest = state.key

    def materialize_hangul(self, state):
        """Export the immutable revision and validate the original package boundaries."""
        if not state.edits:
            return state.source
        try:
            self.activate_hangul(state)
            data = self.native.checkpoint(self.native.revision)
        except (OSError, TimeoutError, KeyError, ValueError):
            self.reset_hangul_worker()
            raise
        sections = {edit.address[0] for edit in state.edits}
        doc_info = any(edit.op != "text" for edit in state.edits)
        if self.extension == "hwp":
            verify_hwp_streams(state.source, io.BytesIO(data), sections, doc_info=doc_info)
            return data
        data, _ = self.native_checkpoint(state.source, data, sections, doc_info=doc_info, mark_loaded=False)
        expected = dict(state.texts)
        for edit in state.edits:
            if edit.op == "text":
                expected[edit.address] = edit.edited_text
        if dict(hwp_paragraphs(data)) != expected:
            raise ValueError("native checkpoint changed unrelated body text")
        return data

    def reset_hangul_worker(self):
        if self.native is not None:
            self.native.close()
            self.native = None

    def show_resident_hangul(self, state, number, caret=None, *, follow=False, passive=False, viewport=None):
        """Pair the current raster and interaction geometry before publishing the revision."""
        try:
            self.activate_hangul(state)
            frame, catalog, pixels = self.native.render(
                number, False, caret, follow_caret=follow, passive=passive, viewport=viewport)
        except (OSError, TimeoutError, KeyError, ValueError):
            self.reset_hangul_worker()
            try:
                self.activate_hangul(state)
                frame, catalog, pixels = self.native.render(
                    number, False, caret, follow_caret=follow, passive=passive, viewport=viewport)
            except OSError as error:
                if self.native_required:
                    self.disable_native("replay", error)
                raise
        if catalog or frame.get("timings", {}).get("catalogExports") != 0:
            raise ValueError("resident Hangul frame returned a serialized catalog")
        return self.render_page(
            state.source, number, state.key, state.key != self.current_key, None, False,
            keep_inline_shape=None, table_layout=None, follow_word=None, follow_hangul=None,
            moved_object=None, preserve_hangul_text=False, passive=passive,
            resident=(state, (frame, catalog, pixels)),
        )

    def hangul_history_caret(self, index):
        if index == self.position:
            return None
        key = hangul_history_key(self.states[max(index, self.position)])
        change = self.hangul_break_history.get(key)
        return change[index > self.position] if change is not None else None

    def resident_hangul_page(self, number, operation, text_edit, target, value, selection, viewport):
        state = self.states[self.position]
        resident = isinstance(state, ResidentRevision)
        if resident and self.native is None:
            self.activate_hangul(state)
        if operation in ("undo", "redo") and not text_edit:
            index = max(0, min(len(self.states) - 1, self.position + (1 if operation == "redo" else -1)))
            next_state = self.states[index]
            if (isinstance(next_state, ResidentRevision) and next_state.source is self.data
                    and self.hangul_history_caret(index) is None):
                result = self.show_resident_hangul(next_state, number, viewport=viewport)
                self.position = index
                return dict(result, undo=index > 0, redo=index + 1 < len(self.states), dirty=index > 0)
        if resident and operation in (None, "page") and not text_edit:
            result = self.show_resident_hangul(state, number, viewport=viewport)
            return dict(result, undo=self.position > 0, redo=self.position + 1 < len(self.states),
                        dirty=self.position > 0)
        if not getattr(self.native, "resident_protocol", False):
            return None
        pending = None
        if operation in NATIVE_FORMATS and text_edit:
            pending = self.hangul_edit_command(number, None, text_edit, target, None, None)
            if pending is None:
                return None
        edit = self.hangul_edit_command(number, operation, None if pending else text_edit, target, value,
                                        selection, pending=pending)
        commands = (pending, edit) if pending else (edit,)
        if edit is None or (resident and len(state.edits) + len(commands) > 96):
            return None
        if resident:
            source, source_key, edits, base_texts, blank = (
                state.source, state.source_key, state.edits, state.texts, state.blank)
        else:
            source, source_key, edits = self.data, self.current_key, ()
            base_texts = dict(self.texts)
            # A section's empty first paragraph can carry layout controls and still accept text.
            blank = frozenset(self.hangul_blank_paragraphs | {
                (item["id"] >> 32, (item["id"] & 0xffffffff) - 1)
                for item in self.page_objects if item.get("blank_caret") and item.get("native_body")
            })
        base_state = ResidentRevision(source, source_key, source_key, (), base_texts, blank)
        def advance(*commands):
            return ResidentRevision(source, source_key, uuid4().hex, (*edits, *commands), base_texts, blank)

        next_state = advance(*commands)
        if edit.op != "text":
            first, last = edit.first, edit.last
            fragment = None
        else:
            selected = self.native_selected({"id": edit.identity}, None, body=True)
            fragment = selected.get("hangul_fragment")
            first = last = edit.first + len(edit.value)
            if type(offset := text_edit.get("hangul_caret")) is int:
                fragment_first = (fragment or (0, 0))[0]
                if 0 <= fragment_first + offset <= len(edit.edited_text):
                    first = last = fragment_first + offset
        caret = dict(section=edit.address[0], paragraph=edit.address[1], first=first, last=last)
        try:
            for command in commands:
                command.apply(self.native, defer_export=True)
            self.native.digest = next_state.key
        except (OSError, TimeoutError, KeyError, ValueError):
            self.reset_hangul_worker()
        try:
            result = self.show_resident_hangul(next_state, number, caret, follow=edit.op == "text", viewport=viewport)
        except (OSError, TimeoutError, KeyError, ValueError):
            self.reset_hangul_worker()
            raise
        history = []
        if edit.op == "text" and isinstance(text_edit.get("undo"), list):
            for step in text_edit["undo"][-22:]:
                if isinstance(step, dict) and step.get("sizes"):
                    continue
                value = step.get("text") if isinstance(step, dict) else step
                if not isinstance(value, str):
                    continue
                if fragment is not None:
                    value = edit.text[:fragment[0]] + value + edit.text[fragment[1]:]
                if value == edit.text:
                    continue
                start, end, insert = native_text_replacement(edit.text, value)
                if native_body_replacement(edit.text, value, start, end, insert, inferred=True):
                    history.append(advance(ResidentEdit("text", edit.identity, edit.text, start, end, insert)))
        if not resident:
            self.states[self.position] = base_state
        if pending:
            history.append(advance(pending))
        for previous in (*history, next_state):
            self.position = append_edit(self.states, self.position, self.data, previous)
        result["text_backend" if edit.op == "text" else "format_backend"] = "native-rhwp"
        if edit.op == "font":
            result["font_backend"] = "native-rhwp"
        if item := next((item for item in result["objects"] if item["id"] == edit.identity), None):
            offset, end = item.get("hangul_fragment") or (0, len(item["text"]))
            result.update(selected={"id": edit.identity},
                          hangul_selection=[min(max(i, offset), end) - offset for i in (first, last)])
        return dict(result, undo=True, redo=False, dirty=True)

    def hangul_edit_command(self, number, operation, text_edit, target, value, selection, *, pending=None):
        if not self.native or self.current_page != number or not self.hwp_shapes_allowed:
            return None
        if operation in NATIVE_FORMATS and not text_edit:
            selected = self.native_selected(target, None)
            if selected is None or not (operation == "font" and isinstance(value, str) and 0 < len(value) <= 256
                    or operation == "size" and type(value) is int and 7 <= value <= 72
                    or operation == "color" and isinstance(value, str) and re.fullmatch("[0-9A-Fa-f]{6}", value)):
                return None
            first, last = selected.get("hangul_fragment") or (0, len(selected["text"]))
            identity = selected["id"]
            address = identity >> 32, (identity & 0xffffffff) - 1
            original = self.texts[address]
            if pending and identity == pending.identity:
                original = pending.edited_text
                last += len(original) - len(pending.text)
            span = selection or [0, last - first]
            if (not isinstance(span, list) or len(span) != 2 or any(type(i) is not int for i in span)
                    or not 0 <= span[0] <= span[1] <= last - first):
                return None
            if span[0] == span[1] or selection is None:
                if operation == "color":
                    return None
                span = [0, last - first]
            return ResidentEdit(operation, identity, original, first + span[0], first + span[1], value)
        if text_edit and operation in (None, "page") and not (text_edit.get("sizes") or text_edit.get("marks")):
            selected = self.native_selected(text_edit.get("target") or target, None, body=True)
            if selected is None or not selected.get("native_body"):
                return None
            identity = selected["id"]
            original = self.texts[identity >> 32, (identity & 0xffffffff) - 1]
            first, last = selected.get("hangul_fragment") or (0, len(original))
            value = valid_text(text_edit["text"].replace("\t", " "), 20000, multiline=True)
            replacement = text_edit.get("hangul_replacement")
            start, end, inserted = native_text_replacement(original[first:last], value, replacement)
            edited = original[:first] + value + original[last:]
            start, end = start + first, end + first
            if (edited != original and (self.extension == "hwp" or "\n" not in original)
                    and native_body_replacement(
                    original, edited, start, end, inserted, inferred=replacement is None)):
                return ResidentEdit("text", identity, original, start, end, inserted)
        return None

    def native_selected(self, target, source, *, body=False):
        """The visible body paragraph that the resident worker may edit, or None."""
        identity = (target or {}).get("id")
        if (self.native is None or self.native.digest != self.current_key
                or (source is not None and hashlib.sha256(source).hexdigest() != self.current_key)
                or type(identity) is not int):
            return None
        selected = next((item for item in self.page_objects if item["id"] == identity), None)
        if selected and (body and selected.get("native_body")
                         or selected.get("hangul_format") and selected.get("glyph_boxes")):
            return selected
        return None

    def native_checkpoint(self, source, data, section, *, doc_info, mark_loaded=True):
        if self.extension == "hwp":
            verify_hwp_streams(source, io.BytesIO(data), section, doc_info=doc_info)
        else:
            sections = (section,) if isinstance(section, int) else section
            changed_sections = {f"Contents/section{index}.xml" for index in sections}
            mutable = changed_sections | {HANGUL_HEADER}
            with open_package(source) as before, open_package(data) as after:
                entries = set(before.namelist())
                if entries != set(after.namelist()) or any(
                        before.read(name) != after.read(name) for name in entries - mutable):
                    raise ValueError("native HWPX checkpoint changed unrelated parts")
                if not doc_info and before.read(HANGUL_HEADER) != after.read(HANGUL_HEADER):
                    def header_signature(package):
                        header = parse_part(package, HANGUL_HEADER)
                        effects = {HH + name for name in ("bold", "italic", "underline")}
                        for props in header.findall(f"{HH}refList/{HH}charProperties/{HH}charPr"):
                            markers = [(i, node) for i, node in enumerate(props) if node.tag in effects]
                            if (markers and len({node.tag for _, node in markers}) == len(markers)
                                    and markers[-1][0] - markers[0][0] + 1 == len(markers)):
                                first = markers[0][0]
                                nodes = sorted((node for _, node in markers), key=lambda node: node.tag)
                                props[first:first + len(nodes)] = nodes
                        return xml_signature(header)

                    # rhwp may serialize adjacent independent character effects in a
                    # different order. Keep the exact source header for text edits.
                    if header_signature(before) != header_signature(after):
                        raise ValueError("native HWPX text edit changed the header")
                    data = rewrite_package(before, {name: after.read(name) for name in changed_sections})
        key = hashlib.sha256(data).hexdigest()
        if mark_loaded:
            self.native.digest = key
        return data, key

    def native_format(self, number, source, target, operation, value, selection):
        selected = self.native_selected(target, source)
        if (selected is None or number != self.current_page
                or not (operation == "font" and isinstance(value, str)
                        or operation == "size" and type(value) is int and 7 <= value <= 72
                        or operation == "color" and isinstance(value, str)
                        and re.fullmatch("[0-9A-Fa-f]{6}", value))):
            return None
        if operation == "color" and not selection:
            # The legacy path asks for a range first; keep that behavior.
            return None
        span = selection or [0, len(selected["text"])]
        if (not isinstance(span, list) or len(span) != 2 or any(type(i) is not int for i in span)
                or not 0 <= span[0] <= span[1] <= len(selected["text"])):
            return None
        if span[0] == span[1]:
            if operation == "color":
                # The legacy path asks for a range first; keep that behavior.
                return None
            span = [0, len(selected["text"])]
        identity = selected["id"]
        data = self.native.format(identity, selected["text"], operation, value, span)
        data, key = self.native_checkpoint(source, data, identity >> 32, doc_info=True)
        self.native_expected = {key: dict(self.texts)}
        self.native_caret = {"section": identity >> 32, "paragraph": (identity & 0xffffffff) - 1,
                             "first": span[0], "last": span[1]}
        return data

    def native_text(self, source, identity, original, edited, replacement=None):
        """Single-paragraph insert, delete or selection replacement on the resident document."""
        selected = self.native_selected({"id": identity}, source, body=True)
        address = identity >> 32, (identity & 0xffffffff) - 1
        if selected is None or self.texts.get(address) != original or original == edited:
            return None
        first, last, inserted = native_text_replacement(original, edited, replacement)
        if (not native_body_replacement(original, edited, first, last, inserted, inferred=replacement is None)
                or not self.native_soft_break_source(source, identity, original)):
            return None
        try:
            data = self.native.text(identity, original, first, last, inserted)
            section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
            if self.extension == "hwpx" and "\n" in original:
                data = soft_break_checkpoint(source, data, section, paragraph, first, last, inserted)
            data, key = self.native_checkpoint(source, data, section, doc_info=False)
        except (OSError, ValueError, KeyError, BadZipFile, etree.XMLSyntaxError) as error:
            self.disable_native("text", error)
            return None
        self.native_expected = {key: {**self.texts, (section, paragraph): edited}}
        caret = first + len(inserted)
        self.native_caret = {"section": section, "paragraph": paragraph, "first": caret, "last": caret}
        self.native_text_applied = True
        return data

    def hangul_draft(self, number, revision, draft_generation, target, text, selection, focus,
                     composition=None, follow_caret=True, replacement=None):
        """Render a body draft against the active revision without changing editor history."""
        rejected = {"draft_rejected": True, "draft_generation": draft_generation,
                    "edit_digest": revision, "request_page": number, "target": target}
        if (not isinstance(target, dict) or target.get("cell") is not None
                or revision != self.current_key or type(number) is not int or number != self.current_page
                or type(follow_caret) is not bool
                or type(draft_generation) is not int
                or not self.native_draft_generation < draft_generation < 2**64
                or not isinstance(text, str)):
            return rejected
        state = self.states[self.position]
        if self.native is None and isinstance(state, ResidentRevision):
            self.activate_hangul(state)
        selected = self.native_selected(target, None, body=True)
        if selected is None or not selected.get("native_body"):
            return rejected
        identity = selected["id"]
        original = selected["text"]
        first_offset, last_offset = selected.get("hangul_fragment", (0, len(original)))
        if "hangul_fragment" in selected:
            original = self.texts[(identity >> 32, (identity & 0xffffffff) - 1)]
        limit = len(text)

        def bounds(span, upper=limit):
            return (isinstance(span, list) and len(span) == 2
                    and all(type(offset) is int for offset in span)
                    and 0 <= span[0] <= span[1] <= upper)

        if (type(focus) is not int or not 0 <= focus <= limit or not bounds(selection)
                or composition is not None and not bounds(composition)
                or len(original) - (last_offset - first_offset) + len(text) > 20_000):
            return rejected
        edited = original[:first_offset] + text + original[last_offset:]
        if replacement is not None:
            if not bounds(replacement, last_offset - first_offset):
                return rejected
            replacement = [first_offset + offset for offset in replacement]
        try:
            first, last, inserted = native_text_replacement(original, edited, replacement)
        except ValueError:
            return rejected
        if not native_body_replacement(original, edited, first, last, inserted, inferred=replacement is None):
            return rejected
        selection = [first_offset + offset for offset in selection]
        if composition is not None:
            composition = [first_offset + offset for offset in composition]
        self.native_draft_generation = draft_generation
        try:
            result = self.native.render_draft(
                number, draft_generation, identity, original, first, last, inserted, selection,
                first_offset + focus, composition, follow_caret,
            )
        except (OSError, ValueError, KeyError, OverflowError):
            # Leave the committed source and history as they were. Reopen the resident
            # worker on the next authoritative request using those bytes.
            self.native.close()
            self.native = None
            return rejected
        if result is None:
            return rejected
        frame, pixels = result
        raw = Path(self.directory.name) / f"draft-{draft_generation}.rgba"
        raw.write_bytes(pixels)
        if self.native_draft_path is not None and self.native_draft_path != raw:
            self.native_draft_path.unlink(missing_ok=True)
        self.native_draft_path = raw
        return dict(draft_page_frame(frame, raw, revision, draft_generation),
                    request_page=number, target={"id": identity})

    def native_soft_break_source(self, source, identity, original):
        if "\n" not in original or self.extension == "hwp":
            return True
        address = identity >> 32, (identity & 0xffffffff) - 1
        try:
            return has_plain_soft_breaks(source, *address, original)
        except (OSError, ValueError, KeyError, BadZipFile, etree.XMLSyntaxError):
            return False

    def cached_preview_image(self, pdf, number):
        revision_key = pdf, number
        if cached := self.rasters.get(revision_key):
            self.rasters.move_to_end(revision_key)
            return cached
        visual = page_raster_key(pdf, number)
        if visual is not None and (cached := self.rasters.get(visual)):
            self.rasters.move_to_end(visual)
            return cached
        image, pdfium = preview_raster(pdf, number, prefer_pdfium=True)
        # The fallback renderer may depend on inputs outside the PDF.
        key = visual if pdfium and visual is not None else revision_key
        with tempfile.NamedTemporaryFile(dir=self.directory.name, suffix=".png", delete=False) as output:
            output.write(image)
            png = Path(output.name)
        self.rasters[key] = png
        if len(self.rasters) > 2 * PAGE_CACHE_SIZE:
            _, evicted = self.rasters.popitem(last=False)
            self.rendered_pages = OrderedDict(
                (page, snapshot) for page, snapshot in self.rendered_pages.items()
                if snapshot["image"] != str(evicted)
            )
            evicted.unlink(missing_ok=True)
        return png

    def docx_revision(self, data, digest):
        if self.docx_frames is None:
            self.docx_frames = docx_frames.DocxFrames(PAGE_CACHE_SIZE)
        return self.docx_frames.revision(self.docx_worker, data, digest)

    def docx_frame(self, data, digest, number, follow_word=None, follow_order=None):
        revision = self.docx_revision(data, digest)
        locations = revision.locations
        number = max(1, min(len(locations), number))
        if follow_order is not None or follow_word is not None:
            number = next((page for page, items in enumerate(locations, 1)
                           if any((item["word_order"] == follow_order if follow_order is not None
                                   else item["id"] == follow_word) for item in items)), number)
        return revision, number, self.docx_frames.page(self.docx_worker, revision, number)

    def rust_docx_result(self, data, key, frame):
        revision, number, image = frame
        locations = revision.locations
        width, height = revision.size
        changed = locations is not self.locations or not self.docx_layout_active
        self.docx_layout_active = True
        self.close_writer()
        self.current_source, self.current_key, self.current_preview = data, key, None
        self.current_page, self.page_count = number, len(locations)
        self.current_page_size = width, height
        if changed:
            attach_word_marks(data, "docx", locations)
        self.page_objects = locations[number - 1]
        self.locations = locations
        self.tables, self.shapes, self.page_shapes, self.word_tables = [], [], [], []
        self.word_cell_boxes, self.word_move_boxes = {}, {}
        self.object_moves, self.move_layout = [], uuid4().hex
        self.rendered_pages.clear()
        neighbors = [
            {name: item[name] for name in ("id", "word_order", "word_rows")} | {"page": page}
            for page in (number - 1, number + 1) if 1 <= page <= self.page_count
            for item in locations[page - 1]
        ]
        search = ({"word_search_pages": [[(item["id"], item["text"]) for item in page] for page in locations]}
                  if changed else {})
        return dict(page=number, count=self.page_count, edit_digest=key, width=width, height=height,
                    image=str(image), immutable_image=True, docx_layout_backend="rust",
                    objects=self.page_objects, tables=[], shapes=[], object_moves=[], move_layout=self.move_layout,
                    word_neighbors=neighbors, fonts={}, font_families=editor_font_families(), **search)

    def render(self, data, number, *, keep_inline_shape=None, table_layout=None, follow_word=None, follow_hangul=None,
               moved_object=None, preserve_hangul_text=False, follow_word_order=None, tracking=False,
               break_frame=None):
        key = self.current_key if data is self.current_source else hashlib.sha256(data).hexdigest()
        changed = key != self.current_key
        # Only reuse frames when the conversion PDF predates this request.
        # Its name incorporates the font policy as well as the source digest.
        docx_preview, cached_pdf = (None, False)
        docx_fallback = None
        if self.extension == "docx":
            if self.docx_worker and not tracking:
                try:
                    frame = self.docx_frame(data, key, number, follow_word, follow_word_order)
                except (docx_layout.UnsupportedDocx, PreviewError, OSError, subprocess.SubprocessError,
                        json.JSONDecodeError, KeyError) as error:
                    docx_fallback = str(error) if isinstance(error, (docx_layout.UnsupportedDocx, PreviewError)) else (
                        "Rust 조판 도구를 실행할 수 없습니다.")
                else:
                    return self.rust_docx_result(data, key, frame)
            elif tracking:
                docx_fallback = "변경 추적 편집"
            else:
                docx_fallback = "Rust 조판 도구를 찾을 수 없습니다."
            if follow_word_order is not None:
                follow_word = next((item["id"] for item in docx_navigation_blocks(data)
                                    if item.get("word_order") == follow_word_order), None)
            warmed = self.warmed_preview
            draft_cache = warmed[1].parent if warmed is not None and warmed[0] == key else None
            docx_preview, cached_pdf = preview_with_cache_state(
                "docx", key, lambda: data, writer=self.writer, cache=draft_cache,
            )
        changed = changed or docx_preview != self.current_preview
        if cached_pdf and not changed:
            page = max(1, min(self.page_count, number))
            cached = self.rendered_pages.get(page)
            if (cached is not None and keep_inline_shape is None and table_layout is None
                    and follow_word is None and moved_object is None and not preserve_hangul_text):
                self.rendered_pages.move_to_end(page)
                self.current_source = data
                self.current_page = page
                self.current_page_size = cached["width"], cached["height"]
                self.page_objects, self.tables, self.page_shapes = (
                    cached["objects"], cached["tables"], cached["shapes"]
                )
                self.object_moves = cached["object_moves"]
                self.move_layout = uuid4().hex
                return dict(cached, move_layout=self.move_layout, docx_layout_fallback=docx_fallback)
        result = self.render_page(
            data, number, key, changed, docx_preview, cached_pdf, keep_inline_shape=keep_inline_shape,
            table_layout=table_layout, follow_word=follow_word, moved_object=moved_object,
            follow_hangul=follow_hangul,
            preserve_hangul_text=preserve_hangul_text, break_frame=break_frame,
        )
        if self.extension == "docx":
            self.docx_layout_active = False
            result.update(docx_layout_backend="libreoffice", docx_layout_fallback=docx_fallback)
        if cached_pdf:
            snapshot = dict(result)
            # The full search index is sent only when the layout changes.
            snapshot.pop("word_search_pages", None)
            page = result["page"]
            self.rendered_pages[page] = snapshot
            self.rendered_pages.move_to_end(page)
            if len(self.rendered_pages) > PAGE_CACHE_SIZE:
                self.rendered_pages.popitem(last=False)
        return result

    def passive_hangul_page(self, number, revision):
        if (self.extension not in HANGUL_EXTENSIONS or not self.current_key or revision != self.current_key
                or type(number) is not int or not 1 <= number <= self.page_count):
            raise ValueError("한글 미리보기 쪽 또는 리비전이 변경되었습니다.")
        if isinstance(state := self.states[self.position], ResidentRevision):
            return self.show_resident_hangul(state, number, passive=True)
        return self.render_page(
            self.data, number, revision, False, None, False, passive=True,
            keep_inline_shape=None, table_layout=None, follow_word=None, follow_hangul=None,
            moved_object=None, preserve_hangul_text=False,
        )

    def render_page(self, data, number, key, changed, docx_preview, cached_pdf, *,
                    keep_inline_shape, table_layout, follow_word, follow_hangul, moved_object,
                    preserve_hangul_text, passive=False, resident=None, break_frame=None):
        requested_page = number
        extension = self.source_extension
        direct_hangul_layout = True
        native_frame = None
        geometry_fallback = None
        sizes = None
        if extension in HANGUL_EXTENSIONS:
            if resident is not None:
                state, native_frame = resident
            elif passive:
                if self.hangul_pdf is not None:
                    pdf, sizes, direct_hangul_layout = self.hangul_pdf
                elif self.native is not None and self.native.digest == key:
                    native_frame = self.native.render(number, False, passive=True)
                else:
                    raise ValueError("한글 미리보기 엔진의 리비전이 변경되었습니다.")
            elif break_frame is not None:
                native_frame = break_frame
            elif self.native_executable:
                native_frame = self.native_frame(data, number, key, follow_hangul)
            if native_frame:
                native, native_xml, pixels = native_frame
                geometry = native["geometry"]
                render_bounds = geometry["tree"]["bbox"]
                count = geometry["pageCount"]
                number = geometry["page"] + 1
                width, height = (render_bounds[axis] * .75 for axis in ("w", "h"))
            elif not passive:
                if self.native_required:
                    raise PreviewError(NATIVE_HANGUL_REQUIRED)
                try:
                    pdf = preview_path(extension, key, lambda: data, hangul_editor=True)
                except PreviewError:
                    direct_hangul_layout = False
                    pdf = preview_path(extension, key, lambda: data)
        else:
            pdf = docx_preview or preview_path(extension, key, lambda: data)
        if not native_frame:
            if sizes is None:
                sizes = page_dimensions(pdf)
            count = len(sizes)
            number = max(1, min(count, number))
            width, height = sizes[number-1]
        texts, locations = self.texts, self.locations
        blank_texts = self.hangul_blank_paragraphs
        shapes, shape_xml = self.shapes, self.shape_xml
        formatting = self.hangul_formatting
        paragraph_formats, hangul_fonts = self.hangul_paragraph_formatting, self.hangul_fonts
        moves = []
        movement_boxes = {}
        word_move_boxes = self.word_move_boxes
        hwp_move_xml = self.hwp_move_xml
        inline_limits = {}
        native_cells = None if changed and resident is None else self.cell_catalog
        word_cell_boxes, word_tables_base = self.word_cell_boxes, self.word_tables
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            if extension in HANGUL_EXTENSIONS:
                source = folder/f"document.{extension}"
                if not native_frame:
                    source.write_bytes(data)
                if resident is not None:
                    texts = dict(state.texts)
                    blank_texts = set(state.blank)
                    for edit in state.edits:
                        if edit.op == "text":
                            texts[edit.address] = edit.edited_text
                            if edit.edited_text:
                                blank_texts.discard(edit.address)
                            else:
                                blank_texts.add(edit.address)
                elif changed:
                    content = (native_xml if extension == "hwp" else data) if native_frame else hangul_xml(source)
                    texts = dict(hwp_paragraphs(content))
                    blank_texts = blank_paragraphs(content)
                    expected_texts = self.native_expected.pop(key, None) if native_frame else None
                    if expected_texts is None and preserve_hangul_text:
                        expected_texts = self.texts
                    if expected_texts is not None and texts != expected_texts:
                        raise ValueError("native checkpoint changed unrelated body text")
                    shapes = shape_catalog(content, hangul=True) if self.hwp_shapes_allowed else []
                    formatting, paragraph_formats, hangul_fonts = (
                        formatting_catalog(content) if self.hwp_shapes_allowed else (set(), set(), [])
                    )
                    shape_xml = content if (shapes or paragraph_formats) and extension == "hwp" else None
                    hwp_move_xml = content if self.hwp_shapes_allowed and extension == "hwp" else None
                if native_frame:
                    placement, rendered = geometry["placement"], geometry["tree"]
                else:
                    # A cached count is safe for this revision. For new bytes,
                    # query page one before using indices from the PDF.
                    probe = 1 if changed else min(number, self.page_count)
                    layout = json.loads(rhwp(["dump-pages", str(source), "-p", str(probe-1), "--json"], folder))
                    if layout["pageCount"] != count:
                        # An incomplete direct PDF must not limit the editor's
                        # navigation range while the engine has more pages.
                        if direct_hangul_layout:
                            direct_hangul_layout = False
                            pdf = preview_path(extension, key, lambda: data)
                            sizes = page_dimensions(pdf)
                        count = layout["pageCount"]
                        if len(sizes) != count:
                            raise PreviewError("한글 조판 결과와 미리보기의 쪽 수가 일치하지 않습니다.")
                        number = max(1, min(count, requested_page))
                        width, height = sizes[number - 1]
                    if number != probe:
                        layout = json.loads(rhwp(
                            ["dump-pages", str(source), "-p", str(number-1), "--json"], folder))
                    placement = layout["pages"][0]
                if native_frame:
                    fragments, unresolved = native_hangul_fragments(native, texts)
                else:
                    fragments = {}
                    unresolved = any(item["kind"] == "partialParagraph" and not item.get("isEndnote")
                                     for column in placement["columns"] for item in column["items"])
                needs_legacy_follow = follow_hangul and (not native_frame or "caretPage" not in native)
                if needs_legacy_follow or unresolved:
                    if resident is not None:
                        raise ValueError("resident Hangul geometry is unavailable")
                    if native_frame:
                        geometry_fallback = (
                            "caret and fragment geometry" if needs_legacy_follow and unresolved else
                            "caret geometry" if needs_legacy_follow else "unverified fragment range"
                        )
                        render_trace.record("hangul_geometry_fallback", 0, reason=geometry_fallback,
                                            page=number, version=render_trace.version(key))
                    if self.hangul_fragment_cache is None or self.hangul_fragment_cache[0] != key:
                        if native_frame:
                            source.write_bytes(data)
                        layout = json.loads(rhwp(["dump-pages", str(source), "--json"], folder))
                        if layout["pageCount"] != count:
                            raise ValueError("Hangul pagination differs between the renderers")
                        pages = layout["pages"]
                        self.hangul_fragment_cache = key, pages, hangul_fragments(source, pages, texts)
                    _, pages, legacy_fragments = self.hangul_fragment_cache
                    fragments = {**legacy_fragments, **fragments}
                    if needs_legacy_follow:
                        identity, offset = follow_hangul
                        address = identity >> 32, (identity & 0xffffffff) - 1
                        spans = legacy_fragments.get(address, {})
                        destination = next((page for page, (first, last) in spans.items()
                                            if first <= offset < last), None)
                        if destination is None and spans and offset == len(texts.get(address, "")):
                            destination = max(spans)
                        if destination is None:
                            destination = next((page["pageIndex"] + 1 for page in pages
                                                if page["section"] == address[0]
                                                and any(item["kind"] == "fullParagraph"
                                                        and item["paraIndex"] == address[1]
                                                        and not item.get("isEndnote")
                                                        for column in page["columns"]
                                                        for item in column["items"])), number)
                        if destination != number:
                            number = destination
                            if native_frame:
                                catalog = native["tables"]
                                native, _, pixels = self.native.render(number, False)
                                native["tables"] = catalog
                                geometry = native["geometry"]
                                placement, rendered = geometry["placement"], geometry["tree"]
                                width, height = (geometry["tree"]["bbox"][axis] * .75 for axis in ("w", "h"))
                                resident_fragments, _ = native_hangul_fragments(native, texts)
                                fragments = {**legacy_fragments, **resident_fragments}
                            else:
                                placement = pages[number - 1]
                                width, height = sizes[number - 1]
                if not native_frame:
                    tree = folder / f"render_tree_{number:03d}.json"
                    if not tree.exists():
                        rhwp(["export-render-tree", str(source), "-p", str(number-1), "-o", str(folder)], folder)
                    rendered = json.loads(tree.read_bytes())
                objects, tables, page_cells, cell_geometry = hwp_locations(
                    source, number, placement, texts, rendered=rendered, fragments=fragments, blank=blank_texts)
                render_bounds = rendered["bbox"]
                if (not passive and self.hwp_shapes_allowed and direct_hangul_layout
                        and abs(render_bounds["w"] - width * 96 / 72) < 1
                        and abs(render_bounds["h"] - height * 96 / 72) < 1):
                    movement_xml = data if extension == "hwpx" else hwp_move_xml
                    if movement_xml is not None:
                        with open_package(movement_xml) as archive:
                            try:
                                _, _, body = object_move.source_body(archive, placement["section"])
                            except ValueError:
                                pass
                            else:
                                movement_boxes = object_move.hangul_move_layout(body, rendered, placement)
                                glyph_lines = (native_glyph_lines(native["glyphs"], render_bounds["w"], render_bounds["h"])
                                               if native_frame else embedded_text(pdf, number, tight=True))
                                rows = object_move.rendered_text_rows(
                                    body, movement_boxes, glyph_lines, normalized)
                                moves = object_move.page_moves(body, movement_boxes, rows)
                if len(placement["columns"]) == 1:
                    for item in placement["columns"][0]["items"]:
                        if item["kind"] != "fullParagraph" or item.get("isEndnote"):
                            continue
                        segments = item.get("lineSegs") or {}
                        edges = [segments.get(key) or {} for key in ("first", "last")]
                        area = placement["bodyArea"]
                        widths = [area["width"] * 25.4 / 96]
                        widths.extend(edge["segmentWidth"] / HWP_UNITS_PER_MM for edge in edges
                                      if edge.get("segmentWidth", 0) > 0)
                        width_limit = min(widths)
                        height_limit = area["height"] * 25.4 / 96
                        inline_limits[(placement["section"], item["paraIndex"])] = (width_limit, height_limit)
                if native_frame and resident is None and changed and self.hwp_shapes_allowed:
                    native_cells = cell_catalog(content, native["tables"])
                elif tables and native_cells is None:
                    native_cells = {}
                    if self.hwp_shapes_allowed:
                        try:
                            native_cells = cell_catalog(content if changed else hangul_xml(source),
                                                        exported_tables(source))
                        except PreviewError:
                            pass
                glyphs = embedded_text(pdf, number) if tables and not native_frame else []
                native_cell_rows = {
                    (tuple(item["address"]), tuple(item["coordinate"])): item
                    for item in native.get("cell_rows", ())
                } if native_frame else {}
                for table in tables:
                    address = tuple(table["address"])
                    supported, grid, spans, layout, subdivision, repeat_header, page_mode, inline = (native_cells or {}).get(
                        address, ({}, False, {}, {}, False, None, None, {}))
                    table["repeat_header"] = repeat_header
                    table["page_mode"] = page_mode
                    cells = []
                    for coordinate, box in sorted(page_cells[address].items()):
                        if box is None:
                            continue
                        cell = {"coordinate": list(coordinate), "text": supported.get(coordinate),
                                "box": box, "layout": coordinate in layout}
                        span = tuple(spans.get(coordinate) or layout.get(coordinate) or (1, 1))
                        if span != (1, 1):
                            cell["span"] = list(span)
                        if coordinate in spans:
                            cell["split"] = True
                        origin, render_lines = cell_geometry.get((address, coordinate), (None, ()))
                        attach_cell_edit(cell, inline.get(coordinate), glyphs, width, height, origin, render_lines)
                        exact = native_cell_rows.get((address, coordinate))
                        if exact and cell.get("inline") and exact["text"] == cell["inline"]["text"]:
                            cell["inline"]["rows"] = native_visual_rows(
                                exact["rows"], render_bounds["w"], render_bounds["h"])
                        cells.append(cell)
                    table["cells"] = cells
                    table["editable_grid"] = grid and len(table["cells"]) == table["rows"] * table["columns"]
                    table["subdivision"] = subdivision and table["editable_grid"]
                    table["layout_grid"] = (len(layout) == table["rows"] * table["columns"]
                                            and len(table["cells"]) == len(layout)
                                            and all(span == (1, 1) for span in layout.values()))
                separate_cell_hits(tables)
                if table_layout is not None:
                    matching = [table for table in tables if table["address"] == table_layout["address"]]
                    if (len(matching) != 1
                            or {tuple(c["coordinate"]) for c in matching[0]["cells"]}
                            != table_layout["coordinates"]):
                        raise ValueError("표가 현재 쪽을 벗어나 변경을 적용하지 않았습니다.")
                    if table_layout["sizing"]:
                        left, top, right, bottom = matching[0]["box"]
                        area = placement["bodyArea"]
                        usable_right = min(1, (area["x"] + area["width"] + 1) / (width * 96 / 72))
                        usable_bottom = min(1, (area["y"] + area["height"] + 1) / (height * 96 / 72))
                        if left < 0 or top < 0 or right > usable_right or bottom > usable_bottom:
                            raise ValueError("표가 현재 쪽의 본문 영역을 벗어나 변경을 적용하지 않았습니다.")
                for item in objects:
                    identity = item["id"]
                    address = identity >> 32, (identity & 0xffffffff) - 1
                    item["hangul_format"] = "hangul_fragment" not in item and address in formatting
                    item["hangul_paragraph_format"] = "hangul_fragment" not in item and address in paragraph_formats
            else:
                if changed:
                    word_tables_base = word_tables(data)
                    if self.extension == "doc":
                        word_tables_base = legacy_word_tables.catalog(data, word_tables_base)
                    elif self.extension == "docx" and word_tables_base:
                        cell_probe = folder / "cells"
                        cell_probe.mkdir()
                        try:
                            word_cell_boxes = safe_word_cell_probes(docx_table_cells.probe_boxes(data, cell_probe, pdf))
                        except PreviewError:
                            word_cell_boxes = {}
                    locations = word_locations(data, pdf, count, extension,
                                               binary_word=self.extension == "doc", cell_probes=word_cell_boxes)
                    shapes = shape_catalog(data, hangul=False, binary_word=self.extension == "doc")
                tables = word_tables_base
                if changed and word_cell_boxes:
                    for page, probes in word_cell_boxes.items():
                        page_width, page_height = sizes[page - 1]
                        attach_docx_cell_paragraphs([cell for _, cell in probes], locations[page - 1],
                                                    page_width, page_height)
                if changed:
                    attach_word_marks(data, self.extension, locations)
                if follow_word is not None:
                    number = next((page for page, items in enumerate(locations, 1)
                                   if any(item["id"] == follow_word for item in items)), number)
                    width, height = sizes[number-1]
                objects = locations[number-1]
                if self.extension == "docx" and word_cell_boxes:
                    glyphs = embedded_text(pdf, number)
                    grouped = defaultdict(list)
                    for index, probe in word_cell_boxes.get(number, ()):
                        cell = dict(probe)
                        cell.pop("paragraphs", None)
                        attach_cell_edit(cell, cell["text"], glyphs, width, height)
                        if "inline" in cell and any(item["id"] == cell["word_id"] for item in objects):
                            cell["inline"]["word_id"] = cell["word_id"]
                        grouped[index].append(cell)
                    tables = [dict(table, cells=grouped[i],
                                   box=hit_box([cell["box"] for cell in grouped[i]])) if grouped[i] else table
                              for i, table in enumerate(tables)]
                    separate_cell_hits(tables)
                if self.extension == "docx":
                    try:
                        if changed:
                            def render_markers(content):
                                diagnostic = folder / "object-markers"
                                diagnostic.mkdir()
                                source, destination = diagnostic / "markers.docx", diagnostic / "markers.pdf"
                                source.write_bytes(content)
                                with WORKERS:
                                    convert(source, destination, "docx")
                                if not destination.is_file() or not 0 < destination.stat().st_size <= MAX_PREVIEW:
                                    raise PreviewError(object_move.UNVERIFIED)
                                return destination

                            word_move_boxes = object_move.word_move_layout(
                                data, pdf, render_markers, page_dimensions, embedded_text)
                        with open_package(data) as archive:
                            _, _, body = object_move.source_body(archive)
                        movement_boxes = {
                            address: box for address, (page, box) in word_move_boxes.items() if page == number
                        }
                        rows = object_move.rendered_text_rows(
                            body, movement_boxes, embedded_text(pdf, number, tight=True), normalized)
                        moves = object_move.page_moves(body, movement_boxes, rows)
                    except (PdfiumError, PreviewError, ValueError):
                        word_move_boxes = {}
        if extension in HANGUL_EXTENSIONS:
            resizable_tables = {tuple(table["address"]) for table in tables if table["layout_grid"]}
            for move in moves:
                if move["kind"] == "table" and not move.get("reason"):
                    move["resize"] = tuple(move["address"]) in resizable_tables
        if moved_object is not None:
            kind, address, destination, old_box, gesture = moved_object
            match = next((move for move in moves if move["kind"] == kind and move["address"] == address), None)
            if (count != self.page_count or number != self.current_page or match is None
                    or gesture != "text" and match["box"] == old_box):
                raise ValueError(object_move.SIZE if gesture == "resize" else object_move.BOUNDARY)
            if gesture == "resize":
                if extension in HANGUL_EXTENSIONS:
                    area = placement["bodyArea"]
                    right, bottom = match["box"][2:]
                    if (right * width * 96 / 72 > area["x"] + area["width"] + 1
                            or bottom * height * 96 / 72 > area["y"] + area["height"] + 1):
                        raise ValueError(object_move.SIZE)
                if native_frame:
                    # The native frame has no PDF. Compare the page text in the
                    # shared layout result with the committed page instead.
                    def object_text(items):
                        return normalized("".join(item["text"] for item in items))
                    if object_text(self.page_objects) != object_text(objects):
                        raise ValueError(object_move.SIZE)
                else:
                    before = preview_path(extension, self.current_key, lambda: self.data,
                                          **({"hangul_editor": direct_hangul_layout}
                                             if extension in HANGUL_EXTENSIONS else {}))
                    def page_text(path):
                        return normalized("".join(value for line in embedded_text(path, number)
                                                  for value, _ in line))
                    if page_text(before) != page_text(pdf):
                        raise ValueError(object_move.SIZE)
            elif ("paragraph", destination) not in movement_boxes:
                raise ValueError(object_move.BOUNDARY)
        page_shapes = [
            dict(shape, inline_limits=inline_limits[tuple(shape["address"][:2])])
            if len(shape["address"]) == 3 else shape
            for shape in shapes
            if len(shape["address"]) == 2 or tuple(shape["address"][:2]) in inline_limits
        ]
        if self.extension == "doc":
            page_shapes.extend(legacy_word_pictures.catalog(data))
        if keep_inline_shape is not None and not any(
                shape["address"] == keep_inline_shape for shape in page_shapes):
            raise ValueError("도형을 현재 쪽의 같은 문단 안에 배치할 수 없어 변경을 적용하지 않았습니다.")
        font_xml = data if extension == "hwpx" else (hwp_move_xml or shape_xml)
        declared_fonts = None
        if font_xml:
            declared_fonts, has_effects, declared_sizes, declared_marks = declared_character_readers(font_xml)
            if self.hwp_shapes_allowed:
                for item in objects:
                    if not (item.get("hangul_format") or item.get("blank_caret")
                            or "hangul_fragment" in item):
                        continue
                    identity = item["id"]
                    address = identity >> 32, (identity & 0xffffffff) - 1
                    if "hangul_fragment" in item and address not in formatting:
                        continue
                    original = state.texts.get(address) if resident is not None else texts.get(address)
                    if original is None:
                        continue
                    marks = declared_marks(identity, original)
                    if resident is not None:
                        marks = resident_mark_spans(marks, state.edits, identity)
                    if marks and (fragment := item.get("hangul_fragment")):
                        first, last = fragment
                        mask = next(mask for start, mask in reversed(marks) if start <= first)
                        marks = [(0, mask)] + [(start - first, mask) for start, mask in marks
                                               if first < start < last]
                    if marks:
                        item["text_marks"] = marks
            names_at = declared_fonts
            fragment_spans = {item["id"]: item["hangul_fragment"] for item in objects
                              if "hangul_fragment" in item}
            if fragment_spans:
                def declared_fonts(identity, value):
                    if identity not in fragment_spans:
                        return names_at(identity, value)
                    address = identity >> 32, (identity & 0xffffffff) - 1
                    return names_at(identity, texts[address])[slice(*fragment_spans[identity])]

            for item in objects:
                if item.get("hangul_format") and has_effects(item["id"]):
                    item["hangul_character_effects"] = True
        if resident is not None:
            fallback = declared_fonts
            current_faces = {
                hwp_id(placement["section"], glyph["paragraph"]):
                    glyph["faces"][glyph["first"]:glyph["last"]]
                for glyph in native["glyphs"]
            }

            def declared_fonts(identity, value):
                return current_faces.get(identity) or (fallback(identity, value) if fallback else [])
        font_directory = Path(self.directory.name) / "fonts"
        if native_frame:
            editable_paragraphs = {
                glyph["paragraph"]: glyph for glyph in native["glyphs"]
                if (glyph["rows"] or glyph["text"] == "") and native_body_text(glyph["text"])
                and ("\n" not in glyph["text"] or glyph.get("softBreakAddresses"))
            }
            for item in objects:
                address = item["id"] >> 32, (item["id"] & 0xffffffff) - 1
                glyph = editable_paragraphs.get(address[1])
                if (native.get("draftProtocol") == 1 and glyph
                        and (address in formatting or item.get("blank_caret") and glyph["text"] == ""
                             or resident is not None and address in state.blank)
                        and glyph["text"] == texts.get(address)
                        and item["text"] == glyph["text"][glyph["first"]:glyph["last"]]
                        and self.native_soft_break_source(data, item["id"], glyph["text"])):
                    item["native_body"] = True
            fonts = native_fonts(objects, native["glyphs"], declared_fonts,
                                 render_bounds["w"], render_bounds["h"], font_directory)
            raw = Path(self.directory.name) / ("passive.rgba" if passive else "page.rgba")
            raw.write_bytes(pixels)
            background = {"native_frame": {"path": str(raw), "width": native["width"], "height": native["height"],
                                           "revision": key, "page": number, "tree_builds": native["treeBuilds"],
                                           "worker_revision": native["revision"],
                                           "raster_patch": native.get("patch"),
                                           "timings": native.get("timings", {}),
                                           "edit": self.native.last_edit if self.native else None,
                                           "calls": dict(self.native.calls) if self.native else {}}}
            if geometry_fallback is not None:
                background["native_frame"]["geometry_fallback"] = geometry_fallback
            if "caretPage" in native:
                background["native_frame"]["caret_page"] = native["caretPage"] + 1
            caret = native.get("caret")
            if caret and caret.get("rects"):
                # Caret and selection come from the same layout revision as these pixels.
                background["native_frame"]["caret"] = dict(
                    caret, id=hwp_id(caret["section"], caret["paragraph"]),
                    rects=native_frame_rects(caret["rects"], render_bounds["w"], render_bounds["h"]))
        else:
            if cached_pdf:
                png = self.cached_preview_image(pdf, number)
            else:
                png = Path(self.directory.name) / ("passive.png" if passive else "document.png")
                png.write_bytes(preview_png(pdf, number, prefer_pdfium=True))
            fonts = use_rendered_fonts(
                objects, pdf, number, font_directory,
                declared_fonts=declared_fonts,
            )
            if font_xml:
                # Use declared sizes when the PDF paints glyphs as unsearchable outlines.
                for item in objects:
                    if item.get("hangul_character_effects") and not item.get("glyph_boxes"):
                        item["hangul_character_sizes"] = declared_sizes(item["id"], item["text"])
            background = {"image": str(png)}
            if cached_pdf:
                background["immutable_image"] = True
            if self.native_fallback:
                background["native_fallback"] = self.native_fallback
        if passive:
            if number != requested_page or count != self.page_count:
                raise ValueError("한글 미리보기 쪽과 편집 조판이 일치하지 않습니다.")
            return {"page": number, "count": count, "edit_digest": key, "width": width, "height": height,
                    "objects": objects, "tables": tables, **background}
        hangul_sizes = {}
        if extension in HANGUL_EXTENSIONS:
            self.hangul_pdf = None if native_frame else (pdf, sizes, direct_hangul_layout)
            if changed or not native_frame:
                self.hangul_page_sizes = native_frame[0].get("page_sizes") if native_frame else sizes
            hangul_sizes = {"hangul_page_sizes": self.hangul_page_sizes}
        if self.extension == "doc" and changed:
            self.word_styles, self.word_headings = legacy_word_text.presentation_catalog(data, locations)
        families = editor_font_families()
        hangul_families = editor_hangul_font_families(hangul_fonts) if extension in HANGUL_EXTENSIONS else []
        if changed:
            self.rendered_pages.clear()
        self.current_source = data if docx_preview is not None else None
        self.current_key = key
        self.current_preview = docx_preview
        self.current_page = number
        self.current_page_size = width, height
        self.move_layout = uuid4().hex
        self.object_moves, self.word_move_boxes = moves, word_move_boxes
        self.hwp_move_xml = hwp_move_xml
        self.page_objects = objects
        self.page_count = count
        self.tables, self.shapes, self.shape_xml = tables, shapes, shape_xml
        self.page_shapes = page_shapes
        self.cell_catalog = native_cells
        self.word_cell_boxes, self.word_tables = word_cell_boxes, word_tables_base
        self.texts, self.locations = texts, locations
        self.hangul_blank_paragraphs = blank_texts
        self.hangul_formatting, self.hangul_fonts = formatting, hangul_fonts
        self.hangul_paragraph_formatting = paragraph_formats
        neighbors = []
        if self.extension == "docx":
            for page in (number - 1, number + 1):
                if 1 <= page <= count:
                    neighbors.extend({"page": page, "id": item["id"], "word_order": item["word_order"],
                                      "word_rows": item["word_rows"]}
                                     for item in locations[page - 1] if item.get("word_rows"))
        search = {}
        if self.extension == "docx" and changed:
            search["word_search_pages"] = [
                [(item["id"], item["text"]) for item in items if isinstance(item.get("text"), str)]
                for items in locations
            ]
        return {"page": number, "edit_digest": key, "count": count, "width": width, "height": height,
                "objects": objects, "tables": tables, "shapes": self.page_shapes, "hangul_fonts": hangul_fonts,
                **({"hangul_body_bottom": (placement["bodyArea"]["y"] + placement["bodyArea"]["height"])
                   / render_bounds["h"]} if extension in HANGUL_EXTENSIONS else {}),
                "object_moves": moves, "move_layout": self.move_layout,
                "word_neighbors": neighbors, "hangul_language_fonts": language_font_catalog(font_xml) if font_xml else {},
                **background, **search, **hangul_sizes, "fonts": fonts, "font_families": families,
                "word_styles": self.word_styles, "word_headings": self.word_headings,
                "hangul_font_families": hangul_families}

    def page(self, number, operation=None, text_edit=None, target=None, value=None, selection=None,
             text_span=None, font_revision=None, hangul_viewport=None, **_):
        if (operation == "font" and self.extension in HANGUL_EXTENSIONS and font_revision is not None
                and (font_revision != self.current_key or number != self.current_page)):
            raise ValueError("문서가 변경되었습니다. 글꼴을 바꿀 범위를 다시 선택하세요.")
        if self.extension in HANGUL_EXTENSIONS:
            self.require_native()
            state = self.states[self.position]
            if frame := self.resident_hangul_page(number, operation, text_edit, target, value,
                                                  selection, hangul_viewport):
                return frame
            if isinstance(state, ResidentRevision):
                if operation not in ("undo", "redo"):
                    # Compatibility commands consume bytes and rebuild their catalogs.
                    previous_key = self.current_key
                    previous_layout = self.move_layout
                    self.data = self.materialize_hangul(state)
                    self.states[self.position] = self.data
                    self.render(self.data, self.current_page)
                    if isinstance(value, dict) and value.get("digest") == previous_key:
                        value = dict(value, digest=self.current_key)
                    if isinstance(value, dict) and value.get("layout") == previous_layout:
                        value = dict(value, layout=self.move_layout)
                else:
                    self.data = state.source
        started = time.perf_counter()
        index = self.position
        source = self.data
        insertion_anchor = None
        found = {}
        follow_word = None
        expected = None
        moved_object = None
        selection_change = None
        break_selection = None
        break_base = None
        copied = self.word_format_copied
        copied_text = self.word_text_copied
        text_anchor = None
        native_format_applied = False
        self.native_text_applied = False
        self.native_caret = None
        follow_hangul = None
        hangul_break = None
        history_text = text_edit
        break_frame = None
        if text_edit and self.extension in HANGUL_EXTENSIONS:
            identity = (text_edit.get("target") or target or {}).get("id")
            if type(identity) is int:
                text_anchor = self.texts.get((identity >> 32, (identity & 0xffffffff) - 1))
                item = next((obj for obj in self.page_objects if obj["id"] == identity), {})
                fragment = item.get("hangul_fragment")
                caret = text_edit.get("hangul_caret")
                if type(caret) is int and 0 <= caret <= len(text_edit["text"]):
                    follow_hangul = identity, (fragment[0] if fragment else 0) + caret
                if fragment is not None:
                    first, last = fragment

                    def whole_paragraph(step):
                        step = step if isinstance(step, dict) else {"text": step}
                        if not isinstance(value := step.get("text"), str):
                            raise ValueError("편집 이력의 본문을 확인하세요.")
                        sizes = valid_size_runs(step.get("sizes", ()), value, 7, 72)
                        marks = valid_mark_runs(step.get("marks", ()), value, 15)
                        return dict(step, text=text_anchor[:first] + value + text_anchor[last:],
                                    sizes=[(a + first, b + first, size) for a, b, size in sizes],
                                    marks=[(a + first, b + first, mask, active) for a, b, mask, active in marks])

                    steps = []
                    for step in text_edit.get("undo") or ():
                        try:
                            steps.append(whole_paragraph(step))
                        except ValueError:
                            continue
                    history_text = dict(whole_paragraph(text_edit), undo=steps)
        track_changes = self.track_changes
        structured_export = None
        if self.extension == "doc" and track_changes and operation not in (
                None, "page", "find", "track_changes", "undo", "redo", "word_heading",
                "word_copy_format", "word_copy_text"):
            raise ValueError("일반 텍스트 입력 이외의 편집은 DOC 변경 추적을 끈 뒤 사용하세요.")
        if operation == LEGACY_WORD_OPERATION:
            if self.extension != "doc" or text_edit is not None:
                raise ValueError("DOC 구조를 편집하려면 DOC의 본문 입력을 먼저 완료하세요.")
            candidate = apply_edits(source, value)
            preserve_review(source, candidate)
            structured_export, updated = verified_roundtrip(candidate)
        elif operation == "track_changes":
            if self.extension not in ("doc", "docx") or type(value) is not bool:
                raise ValueError("Word의 변경 추적 설정을 확인하세요.")
            updated = self.apply(source, None, text_edit, target, None) if text_edit else source
            if self.extension == "doc" and value != track_changes:
                updated = set_tracking(updated, value)
            track_changes = value
        elif self.extension == "docx" and operation in (
                "color", "font", "size", *legacy_word_text.CHARACTER_MARKS) and text_span is not None:
            if text_edit:
                raise ValueError("입력을 반영한 뒤 글자 범위를 다시 선택하세요.")
            if operation == "color":
                updated = color_docx_span(source, self.locations, text_span, value)
            else:
                if track_changes:
                    raise ValueError("변경 추적을 끈 뒤 글꼴이나 글자 크기를 바꾸세요.")
                if operation == "font" and (not isinstance(value, str) or not valid_text(value, 100).strip()):
                    raise ValueError("글꼴 이름을 확인하세요.")
                if operation == "size" and (type(value) is not int or not 6 <= value <= 120):
                    raise ValueError("글자 크기를 확인하세요.")
                if operation in legacy_word_text.CHARACTER_MARKS and type(value) is not bool:
                    raise ValueError(DOCX_FONT_RANGE)
                updated = format_docx_span(source, self.locations, text_span, {operation: value}, DOCX_FONT_RANGE)
        elif operation == "docx_text_break":
            identity = (target or {}).get("id")
            item = next((item for item in self.page_objects if item["id"] == identity), None)
            if (self.extension != "docx" or track_changes or self.current_page != number
                    or not isinstance(value, dict) or value.get("digest") != self.current_key
                    or type(value.get("soft")) is not bool or not item or not item.get("docx_breaks")
                    or item.get("in_word_cell") and not item.get("word_cell_box")
                    or text_edit and text_edit.get("target") != target):
                raise ValueError(BREAK_TARGET)
            ordinal = break_ordinal(source, identity)
            cell_edit = value.get("cell_edit")
            if cell_edit is not None:
                if not isinstance(cell_edit, dict) or text_edit:
                    raise ValueError(BREAK_TARGET)
                cell = next((cell for table in self.tables if table["address"] == cell_edit.get("address")
                             for cell in table.get("cells", ()) if cell["coordinate"] == cell_edit.get("coordinate")), {})
                if (cell.get("inline") or {}).get("word_id") != identity:
                    raise ValueError(BREAK_TARGET)
                pending = self.edit_inline_cell(source, cell_edit)
            else:
                pending = self.apply(source, None, text_edit, target, None) if text_edit else source
            break_base = pending
            updated = insert_text_break(pending, ordinal, selection, soft=value["soft"])
            old_id = break_target(pending, ordinal)
            next_ordinal = ordinal if value["soft"] else ordinal + 1
            next_id = break_target(updated, next_ordinal)
            caret = selection[0] + 1 if value["soft"] else 0
            break_selection = ((old_id, selection), (next_id, [caret, caret]))
        elif operation == "hangul_text_break":
            identity = (target or {}).get("id")
            item = next((item for item in self.page_objects if item["id"] == identity), None)
            if (self.extension not in HANGUL_EXTENSIONS or self.current_page != number
                    or type(identity) is not int or item is None or not isinstance(item.get("text"), str)
                    or not isinstance(value, dict) or value.get("digest") != self.current_key
                    or not isinstance(selection, list) or len(selection) != 2
                    or any(type(offset) is not int or offset < 0 for offset in selection)
                    or text_edit and (text_edit.get("target") or {}).get("id") != identity):
                raise ValueError(HANGUL_BREAK_TARGET)
            if not self.hwp_shapes_allowed:
                raise ValueError("보호된 한글 문서의 문단을 나눌 수 없습니다.")
            pending = (self.apply(source, None, text_edit, target, None, native_text_only=self.native_required)
                       if text_edit else source)
            break_base = pending
            section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
            first = (item.get("hangul_fragment") or (0, 0))[0]
            start, end = sorted(selection)
            start, end = first + start, first + end
            # Enter leaves the caret at the start of the new paragraph, on its page.
            follow_hangul = hwp_id(section, paragraph + 1), 0
            candidate = self.native_paragraph_break(pending, identity, start, end, number, follow_hangul)
            if candidate is None:
                if self.native_required:
                    if self.native_text_applied:
                        self.reset_hangul_worker()
                    raise PreviewError(NATIVE_HANGUL_BREAK_UNSUPPORTED)
                updated = self.split_paragraph(pending, section, paragraph, start, end)
            else:
                updated, break_frame = candidate
            hangul_break = (identity, start), follow_hangul
        elif operation == "undo":
            index = max(0, index-1)
            updated = self.states[index]
            if isinstance(updated, ResidentRevision):
                updated = self.materialize_hangul(updated)
                self.states[index] = updated
        elif operation == "redo":
            index = min(len(self.states)-1, index+1)
            updated = self.states[index]
            if isinstance(updated, ResidentRevision):
                updated = self.materialize_hangul(updated)
                self.states[index] = updated
        elif operation == "find":
            updated = self.apply(source, None, text_edit, target, None) if text_edit else source
            number, found = self.find_text(updated, number, value)
        elif self.extension == "doc" and operation == "word_heading":
            if text_edit or type(value) is not int or not any(item["id"] == value for item in self.word_headings):
                raise ValueError("입력한 변경을 반영한 뒤 제목을 다시 선택하세요.")
            follow_word = value
            found = {"selected": {"id": value}, "text_selection": [0, 0], "text_selection_focus": True}
            updated = source
        elif self.extension == "doc" and operation == "word_defaults":
            if text_edit:
                raise ValueError("입력한 변경을 반영한 뒤 문서 기본 서식을 바꾸세요.")
            updated = legacy_word_text.apply_defaults(source, value)
            follow_word = (target or {}).get("id")
        elif self.extension == "doc" and operation in (
                "word_copy_format", "word_copy_text", "word_paste_text", "replace_current", "word_case"):
            if text_edit:
                raise ValueError("본문 변경을 반영한 뒤 글자 범위를 다시 선택하세요.")
            identity = (target or {}).get("id")
            item = next((item for item in self.page_objects if item["id"] == identity), None)
            if item is None:
                raise ValueError("글자 범위를 다시 선택하세요.")
            updated = source
            if operation == "word_copy_format":
                copied = legacy_word_text.copy_format(source, identity, selection)
            elif operation == "word_copy_text":
                copied_text = legacy_word_text.copy_text(source, identity, selection)
            else:
                if operation == "replace_current":
                    updated, span, expected = legacy_word_text.replace_current(source, identity, selection, value)
                elif operation == "word_case":
                    updated, span, expected = legacy_word_text.change_case(source, identity, selection, value)
                else:
                    updated, span, expected = legacy_word_text.paste_text(source, identity, selection, copied_text, value)
                if expected.strip():
                    follow_word = identity
                    found = {"selected": target, "text_selection": span,
                             "text_selection_focus": operation != "replace_current"}
                    selection_change = ((item["text"], selection), (expected, span))
        elif operation == "move_page_object":
            updated, moved_object = self.move_page_object(source, number, text_edit, value)
        elif operation == "table_clipboard":
            updated, found = self.table_clipboard(source, number, text_edit, value)
        elif operation == "replace_all":
            if self.track_changes:
                raise ValueError("모두 바꾸려면 먼저 변경 추적을 끄세요.")
            pending = self.apply(source, None, text_edit, target, None) if text_edit else source
            extension = self.source_extension
            if extension in HANGUL_EXTENSIONS and not self.hwp_shapes_allowed:
                raise ValueError("보호된 한글 문서는 바꿀 수 없습니다.")
            updated = replace_all(extension, pending, value)
            found = {"replace_applied": True}
        elif (text_edit or operation) and not (operation == "page" and not text_edit):
            updated = None
            if (operation in NATIVE_FORMATS and self.extension in HANGUL_EXTENSIONS
                    and not text_edit and self.native):
                try:
                    updated = self.native_format(number, source, target, operation, value, selection)
                    native_format_applied = updated is not None
                except (OSError, ValueError, KeyError, BadZipFile) as error:
                    self.disable_native(operation, error)
            if updated is None:
                updated = self.apply(source, operation, text_edit, target, value, selection)
            if self.extension == "doc" and operation in (
                    legacy_word_text.PARAGRAPH | legacy_word_text.CHARACTER | {legacy_word_text.PASTE_FORMAT}):
                follow_word = (target or {}).get("id")
            if self.extension in HANGUL_EXTENSIONS and operation in ("table", "shape"):
                identity = target["id"]
                original = next(item["text"] for item in self.page_objects if item["id"] == identity)
                body_text = (valid_text(text_edit["text"].replace("\t", " "), 20000, multiline=True)
                             if text_edit and text_edit["target"]["id"] == identity else original)
                insertion_anchor = identity, body_text, selection[0]
        else:
            updated = source
        if isinstance(updated, TextCheckpoint):
            draft = {"target": updated.target, "text": updated.value,
                     "sizes": updated.sizes, "marks": updated.marks}
            if self.extension in HANGUL_EXTENSIONS:
                identity = updated.target["id"]
                updated = self.replace_hangul_text(updated.source, identity, updated.anchor, updated.value,
                                                   updated.sizes, marks=updated.marks)
            else:
                updated = self.apply(updated.source, None, draft, None, None)
        new_doc_object_edit = self.extension == "doc" and (
            operation in legacy_word_tables.COMMANDS or operation in ("doc_picture", "doc_shape_color")
        )
        previous_object_check = self.doc_object_check() if self.extension == "doc" else None
        if new_doc_object_edit and updated != source:
            updated = prepare_legacy_shapes(updated, preserve_rgb=True)
        if (self.extension == "doc" and not self.track_changes and updated != source
                and operation not in ("undo", "redo", LEGACY_WORD_OPERATION)):
            preserve_review(source, updated)
        if len(updated) > MAX_FILE:
            raise ValueError("문서가 최대 파일 크기를 초과했습니다.")
        history_selection = None
        docx_selection = break_selection[1] if break_selection else None
        if self.extension == "docx" and operation in ("undo", "redo") and index != self.position:
            change = self.docx_break_history.get(id(self.states[max(index, self.position)]))
            if change is not None:
                docx_selection = change[operation == "redo"]
        if docx_selection is not None:
            follow_word, span = docx_selection
            found = {"selected": {"id": follow_word}, "text_selection": span, "text_selection_focus": True}
            if break_selection is not None:
                found["docx_text_break"] = True
        if self.extension == "doc" and operation in ("undo", "redo") and index != self.position:
            history_selection = self.word_selection_history.get(id(self.states[max(index, self.position)]))
        if history_selection is not None:
            identity, before, after = history_selection
            expected, span = before if operation == "undo" else after
            follow_word = identity
            found = {"selected": {"id": identity}, "text_selection": span, "text_selection_focus": True}
        elif self.extension == "doc" and operation in ("undo", "redo") and selection is not None:
            identity = (target or {}).get("id")
            selected = next((item for item in self.page_objects if item["id"] == identity), None)
            if (selected is not None and isinstance(selection, list) and len(selection) == 2
                    and all(type(offset) is int for offset in selection)
                    and 0 <= selection[0] <= selection[1] <= len(selected["text"])
                    and editable_office_blocks("docx", source) == editable_office_blocks("docx", updated)):
                follow_word = identity
                found = {"selected": target, "text_selection": selection, "text_selection_focus": True}
        if self.extension in HANGUL_EXTENSIONS and operation in ("undo", "redo"):
            follow_hangul = self.hangul_history_caret(index)
        selected_shape = None
        if operation in ("shape_up", "shape_down", "shape_size") and len(value["address"]) == 3:
            selected_shape = value["address"]
        layout = None
        if operation in ("edit_table_layout", "edit_table_subdivision"):
            chosen = next(table for table in self.tables if table["address"] == value["address"])
            coordinates = {tuple(cell["coordinate"]) for cell in chosen["cells"]}
            if operation == "edit_table_subdivision":
                start = tuple(value["coordinate"])
                counts = (value["rows"], value["columns"])
                coordinates = {subdivision_axes(cell, start, counts)[0] for cell in coordinates - {start}}
                coordinates.update(subdivision_children(start, counts))
            layout = {"address": value["address"], "coordinates": coordinates,
                      "sizing": operation == "edit_table_subdivision" or value.get("change") in ("width", "height")}
        layout_order = None
        if self.extension == "docx" and text_edit and type(offset := text_edit.get("docx_caret")) is int:
            item = next((item for item in self.page_objects if item["id"] == text_edit["target"]["id"]), {})
            layout_order = item.get("word_order")
        render_options = dict(follow_word_order=layout_order, tracking=track_changes,
                              keep_inline_shape=selected_shape, table_layout=layout,
                              follow_word=follow_word, follow_hangul=follow_hangul, moved_object=moved_object)
        break_backend = None
        if hangul_break:
            break_backend = "native-rhwp" if break_frame else {"hwp": "rhwp-cli", "hwpx": "hwpx-xml"}[self.extension]
        render_trace.record("edit_apply", (time.perf_counter() - started) * 1000, extension=self.extension,
                            operation=operation, text_edit=bool(text_edit), backend=break_backend)
        # PDF, layout analysis and raster for the exact layout of this edit version;
        # the PNG is ready on disk when this span ends, before the shell decodes it.
        previous_key = self.current_key
        with render_trace.span("frame_ready", extension=self.extension) as trace:
            try:
                result = self.render(updated, number, preserve_hangul_text=native_format_applied,
                                     break_frame=break_frame, **render_options)
            except (OSError, ValueError, KeyError, BadZipFile, etree.XMLSyntaxError) as error:
                if not self.native_executable:
                    raise
                self.disable_native("render", error)
                trace["native_fallback"] = True
                if self.native_text_applied and self.extension in HANGUL_EXTENSIONS:
                    # The edit has not entered history yet. Replay it with the legacy converter.
                    trace["replayed"] = True
                    return self.page(number, operation, text_edit, target, value, selection, text_span, font_revision)
                if native_format_applied:
                    updated = self.apply(source, operation, text_edit, target, value, selection)
                    native_format_applied = False
                result = self.render(updated, number, **render_options)
            digest = result.get("edit_digest")
            trace.update(version=render_trace.version(digest), changed_layout=digest != previous_key,
                         page=result.get("page"), count=result.get("count"),
                         backend=result.get("docx_layout_backend", "native" if result.get("native_frame") else "pdf"))
        if operation in NATIVE_FORMATS and self.extension in HANGUL_EXTENSIONS:
            backend = "native-rhwp" if native_format_applied else "legacy"
            result["format_backend"] = backend
            if operation == "font":
                result["font_backend"] = backend
            if not native_format_applied and "native_fallback" not in result:
                result["native_fallback"] = f"{operation}: unsupported selection or native worker unavailable"
        if text_edit and self.extension in HANGUL_EXTENSIONS:
            result["text_backend"] = "native-rhwp" if self.native_text_applied else "legacy"
        if hangul_break:
            result["break_backend"] = break_backend
            result["break_render_backend"] = "native-rhwp" if result.get("native_frame") else "pdf"
            render_trace.record("hangul_enter_revision", 0, version=render_trace.version(result["edit_digest"]),
                                page=result["page"], edit_backend=break_backend,
                                render_backend=result["break_render_backend"])
            metrics = (result.get("native_frame") or {}).get("edit") or {}
            prefix = metrics.get("reusedPrefixPages") if break_frame else None
            if prefix and not text_edit:
                result["hangul_reuse_prefix"] = {
                    "base": previous_key, "pages": prefix,
                }
        if follow_hangul:
            identity, offset = follow_hangul
            selected = next((item for item in result["objects"] if item["id"] == identity), None)
            if selected is not None:
                first, _ = selected.get("hangul_fragment", (0, 0))
                local = max(0, min(offset - first, len(selected["text"])))
                result.update(selected={"id": identity}, hangul_selection=[local, local])
        # A deletion can remove a block and renumber following blocks. Never select its successor.
        if expected is not None and found and not any(
                item["id"] == follow_word and item["text"] == expected for item in result["objects"]):
            found = {}
        if docx_selection is not None:
            caret = next((item for item in result["objects"] if item["id"] == follow_word), None)
            if caret is None:
                found = {"caret_unavailable": True}
            elif cell_box := caret.get("word_cell_box"):
                for table in result["tables"]:
                    cell = next((cell for cell in table.get("cells", ()) if cell["box"] == cell_box), None)
                    if cell:
                        found["table_selection"] = {"address": table["address"], "coordinate": cell["coordinate"]}
                        break
        if layout_order is not None and not found:
            item = next((item for item in result["objects"] if item.get("word_order") == layout_order), None)
            if item:
                caret = max(0, min(offset, len(item["text"])))
                found = {"selected": {"id": item["id"]}, "text_selection": [caret, caret],
                         "text_selection_focus": True, "docx_input": True}
        result.update(found)
        changed = index == self.position and updated != source
        if changed:
            preserves_word_marks = self.extension == "doc" and (
                id(source) in self.word_mark_states
                or operation in legacy_word_text.CHARACTER_MARKS and type(value) is bool
                or bool(text_edit and text_edit.get("marks"))
            )
            history_input = None if self.track_changes else history_text
            index = append_edit(self.states, index, source, updated, history_input, anchor=text_anchor,
                                separate_operation=operation not in (None, "page", "find"),
                                operation_base=break_base)
            if preserves_word_marks:
                self.word_mark_states.add(id(updated))
            if self.word_mark_states:
                self.word_mark_states.intersection_update(map(id, self.states))
            if break_selection is not None:
                self.docx_break_history[id(updated)] = break_selection
            if self.docx_break_history:
                retained = {id(state) for state in self.states}
                self.docx_break_history = {key: val for key, val in self.docx_break_history.items() if key in retained}
            if hangul_break is not None:
                self.hangul_break_history[hangul_history_key(updated)] = hangul_break
            if self.hangul_break_history:
                retained = {hangul_history_key(state) for state in self.states}
                self.hangul_break_history = {key: val for key, val in self.hangul_break_history.items()
                                             if key in retained}
            if structured_export is not None:
                digest = hashlib.sha256(updated).digest()
                self.structured_word_export = digest, structured_export
                self.structured_word_states.add(digest)
            elif self.structured_word_states and hashlib.sha256(source).digest() in self.structured_word_states:
                self.structured_word_states.add(hashlib.sha256(updated).digest())
        self.position = index
        self.data = updated
        if changed and (new_doc_object_edit or previous_object_check is not None):
            widths = bool(previous_object_check) or (
                operation == "doc_table" and value.get("change") in ("fit_contents", "distribute")
            )
            self.doc_object_checks[hashlib.sha256(updated).digest()] = widths
            live = {hashlib.sha256(state.source if isinstance(state, TextCheckpoint) else state).digest()
                    for state in self.states}
            self.doc_object_checks = {key: check for key, check in self.doc_object_checks.items() if key in live}
        self.track_changes = (tracking_enabled(updated) if self.extension == "doc"
                              and operation in ("undo", "redo") else track_changes)
        self.word_format_copied = copied
        self.word_text_copied = copied_text
        if self.extension == "doc":
            result.update(word_format_copied=copied is not None, word_text_copied=copied_text is not None)
            if self.word_selection_history and updated != source:
                retained = {id(state) for state in self.states}
                self.word_selection_history = {key: value for key, value in self.word_selection_history.items()
                                               if key in retained}
            if selection_change is not None and found:
                self.word_selection_history[id(updated)] = (follow_word, *selection_change)
        if self.extension in HANGUL_EXTENSIONS and operation in HANGUL_FORMATS and selection:
            result["hangul_selection"] = selection
        if insertion_anchor is not None:
            caret = self.inserted_caret(*insertion_anchor, table=operation == "table")
            if caret is not None:
                identity, offset = caret
                result["selected"] = {"id": identity}
                result["hangul_selection"] = [offset, offset]
        if selected_shape is not None:
            result["shape_selection"] = selected_shape
        if self.extension == "doc" and operation == "doc_shape_color":
            result["shape_selection"] = value["address"]
        if self.extension == "doc" and operation == "doc_picture" and "address" in value:
            if value["change"] != "delete":
                result["shape_selection"] = value["address"]
        if self.extension == "doc" and operation in legacy_word_tables.COMMANDS:
            address, coordinate = value["address"], value["coordinate"]
            if operation == "edit_table_span" and value["change"] == "merge":
                coordinate = list(map(min, zip(coordinate, value["end"])))
            result["table_selection"] = {"address": address, "coordinate": coordinate}
        if operation == "edit_inline_cell":
            result["table_selection"] = {key: value[key] for key in ("address", "coordinate")}
        if layout is not None:
            result["table_selection"] = {key: value[key] for key in ("address", "coordinate", "end") if key in value}
        return dict(result, undo=index > 0, redo=index+1 < len(self.states), dirty=index > 0,
                    track_changes=self.track_changes)

    def move_page_object(self, source, number, text_edit, value):
        if (self.extension not in ("docx", "hwp", "hwpx") or self.track_changes or text_edit
                or not isinstance(value, dict) or type(number) is not int or number != self.current_page
                or value.get("digest") != self.current_key or self.move_layout is None
                or value.get("layout") != self.move_layout):
            raise ValueError(object_move.STALE)
        kind, address = value.get("kind"), value.get("address")
        destination, edge, offset = value.get("destination"), value.get("edge"), value.get("offset")
        if not isinstance(address, list) or any(type(i) is not int for i in address):
            raise ValueError(object_move.STALE)
        move = next((move for move in self.object_moves
                     if move["kind"] == kind and move["address"] == address), None)
        if move is None or move.get("reason"):
            raise ValueError(move["reason"] if move is not None else object_move.UNSAFE)
        if "size_delta" in value:
            return self.resize_page_object(source, move, value["size_delta"])
        if not isinstance(destination, list) or any(type(i) is not int for i in destination):
            raise ValueError(object_move.STALE)
        if (edge == "text" and type(offset) is not int or not any(
                target["address"] == destination and target["edge"] == edge and
                (target.get("offset") == offset or any(stop[0] == offset for stop in target.get("stops", ())))
                for target in move["targets"])):
            raise ValueError(object_move.BOUNDARY)
        section = address[0] if self.extension in HANGUL_EXTENSIONS else None
        updated, new_address, new_destination, order = object_move.reorder(
            self.hwp_move_xml if self.extension == "hwp" else source, kind, address, destination, edge,
            section=section, offset=offset)
        if self.extension == "hwp":
            updated = self.save_hwp_object(source, updated, section, order)
        return updated, (kind, list(new_address), new_destination, move["box"], edge)

    def save_hwp_object(self, source, updated, section, order):
        converted = convert_format("hwpx", "hwp", updated) if None in order else None
        binary = object_move.hwp_reorder(source, section, order, converted)
        verify_hwp_streams(source, io.BytesIO(binary), section, object_move.UNVERIFIED)
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            document = Path(work) / "object.hwp"
            document.write_bytes(binary)
            object_move.verify_hwp_order(updated, hangul_xml(document), section)
        return binary

    def table_clipboard(self, source, number, text_edit, value):
        """Copy, cut or paste a selected body table as a native fragment of this format."""
        clip = table_clipboard
        if self.extension not in HANGUL_EXTENSIONS:
            raise ValueError(clip.SCOPE)
        if not self.hwp_shapes_allowed:
            raise ValueError(clip.PROTECTED)
        action = value.get("action") if isinstance(value, dict) else None
        if (action not in ("copy", "cut", "paste") or text_edit or type(number) is not int
                or number != self.current_page or value.get("digest") != self.current_key
                or hashlib.sha256(source).hexdigest() != self.current_key):
            raise ValueError(object_move.STALE)
        xml = self.hwp_move_xml if self.extension == "hwp" else source
        if xml is None:
            raise ValueError(clip.PROTECTED)
        label = self.extension.upper()
        if action in ("copy", "cut"):
            address = value.get("address")
            if (self.move_layout is None or value.get("layout") != self.move_layout
                    or value.get("kind") != "table"):
                raise ValueError(object_move.STALE)
            move = next((move for move in self.object_moves
                         if move["kind"] == "table" and move["address"] == address), None)
            if move is None:
                raise ValueError(clip.SELECT)
            if move.get("reason"):
                raise ValueError(clip.UNSUPPORTED)
            if action == "copy":
                fragment, updated = clip.copy_table(self.extension, source, xml, address), source
            else:
                fragment, updated = clip.cut_table(self.extension, source, xml, address, self.hangul_package)
            # The source is removed only by returning `updated` after the fragment is kept.
            clip.CLIPBOARD.keep(fragment)
            verb = "복사했" if action == "copy" else "잘라냈"
            message = (f"표를 {verb}습니다. GitDoc 안에서 서식 정의가 같은 {label} 문서의 "
                       "본문 문단 처음·끝이나 선택한 표 뒤에 붙여 넣을 수 있습니다.")
            return updated, {"table_clipboard": {"action": action, "text": fragment.text,
                                                 "address": address, "message": message}}
        fragment = clip.CLIPBOARD.resolve(value.get("clipboard"))
        section, paragraph, edge = self.table_destination(value.get("destination"))
        updated = clip.paste_table(self.extension, source, xml, fragment, section, paragraph, edge,
                                   self.hangul_package)
        return updated, {"table_clipboard": {"action": "paste", "message": "표를 붙여 넣었습니다."}}

    def table_destination(self, destination):
        clip = table_clipboard
        if not isinstance(destination, dict):
            raise ValueError(clip.BOUNDARY)
        if "table" in destination:
            address = destination["table"]
            if not any(move["kind"] == "table" and move["address"] == address and not move.get("reason")
                       for move in self.object_moves) or len(address) != 3:
                raise ValueError(clip.SELECT)
            return address[0], address[1], "after"
        identity, offset = destination.get("id"), destination.get("offset")
        if type(identity) is not int or type(offset) is not int:
            raise ValueError(clip.BOUNDARY)
        item = next((item for item in self.page_objects if item["id"] == identity), None)
        address = identity >> 32, (identity & 0xffffffff) - 1
        text = self.texts.get(address)
        if item is None or text is None:
            raise ValueError(clip.BOUNDARY)
        fragment = item.get("hangul_fragment")
        offset += fragment[0] if fragment else 0
        if offset == len(text):
            return address[0], address[1], "after"
        if offset == 0:
            return address[0], address[1], "before"
        raise ValueError(clip.BOUNDARY)

    def hangul_package(self, binary):
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            document = Path(work) / f"table.{self.extension}"
            document.write_bytes(binary)
            return hangul_xml(document)

    def resize_page_object(self, source, move, delta):
        if not move.get("resize"):
            raise ValueError(object_move.UNSAFE_RESIZE)
        if (not isinstance(delta, list) or len(delta) != 2 or
                any(type(axis) not in (int, float) or not -1 < axis < 1 for axis in delta)):
            raise ValueError(object_move.SIZE)
        address, kind, box = move["address"], move["kind"], move["box"]
        deltas = [axis * length for axis, length in zip(delta, self.current_page_size)]
        section = address[0] if self.extension in HANGUL_EXTENSIONS else None
        if kind == "table" and section is not None:
            updated = self.resize_hangul_table(source, address, deltas)
        else:
            original = self.hwp_move_xml if self.extension == "hwp" else source
            updated, order = object_move.page_resize(original, kind, address, deltas,
                                                      (box[3] - box[1]) * self.current_page_size[1],
                                                      section=section)
            if self.extension == "hwp":
                updated = self.save_hwp_object(source, updated, section, order)
        return updated, (kind, address, None, box, "resize")

    def resize_hangul_table(self, source, address, deltas):
        table = next(table for table in self.tables if table["address"] == address)
        xml = self.hwp_move_xml if self.extension == "hwp" else source
        with open_package(xml) as archive:
            _, _, body = object_move.source_body(archive, address[0])
            selected = next((block for block in body.blocks + body.inline
                             if block.kind == "table" and list(block.address) == address), None)
            if selected is None:
                raise ValueError(object_move.UNSAFE_RESIZE)
            cells = grid_cells(selected.control)
            coordinates = [table["rows"] - 1, table["columns"] - 1]
            corner = cells[tuple(coordinates)].find(HANGUL + "cellSz")
            changes = []
            for axis, name, delta in zip((1, 0), ("width", "height"), deltas):
                if abs(delta) < 72 / 25.4 / 2:
                    continue
                old = int(corner.get(name)) / HWP_UNITS_PER_MM
                size = round(old + delta * 25.4 / 72)
                # Hangul stores an explicit row height. Protect populated strips
                # from shrinkage that could hide text after wrapping or resizing.
                if size < old and any(cell["coordinate"][axis] == coordinates[axis]
                                      and cell.get("text") != "" for cell in table["cells"]):
                    raise ValueError(object_move.SIZE)
                changes.append((name, size))
        for name, size in changes:
            source = self.change_cell_layout(source, table, coordinates, {"change": name, "value": size})
        return source

    def find_text(self, data, number, value):
        if self.extension not in HANGUL_EXTENSIONS:
            locations = self.locations
            if data != self.data:
                digest = hashlib.sha256(data).hexdigest()
                draft = None
                if self.docx_layout_active and not self.track_changes:
                    try:
                        draft = self.docx_revision(data, digest)
                    except (docx_layout.UnsupportedDocx, PreviewError, OSError, subprocess.SubprocessError,
                            json.JSONDecodeError, KeyError):
                        pass
                if draft is not None:
                    locations = draft.locations
                else:
                    pdf = preview_path(self.source_extension, digest, lambda: data)
                    locations = word_locations(data, pdf, len(page_dimensions(pdf)), self.source_extension)
            return find_next(min(number, len(locations)), len(locations), value, lambda page: locations[page - 1])
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            source = folder / f"document.{self.extension}"
            source.write_bytes(data)
            texts = self.texts if data == self.data else dict(hwp_paragraphs(hangul_xml(source)))
            count = self.page_count
            if data != self.data:
                key = hashlib.sha256(data).hexdigest()
                try:
                    pdf = preview_path(self.extension, key, lambda: data, hangul_editor=True)
                except PreviewError:
                    pdf = preview_path(self.extension, key, lambda: data)
                count = len(page_dimensions(pdf))

            def page_objects(page):
                if page == self.current_page and data == self.data:
                    return self.page_objects
                placement = json.loads(rhwp(["dump-pages", str(source), "-p", str(page - 1), "--json"],
                                            folder))["pages"][0]
                return hwp_locations(source, page, placement, texts)[0]

            return find_next(min(number, count), count, value, page_objects)

    def inserted_caret(self, identity, body_text, offset, *, table):
        visible = {item["id"]: item["text"] for item in self.page_objects
                   if item.get("glyph_boxes") or item["text"] == ""}
        if visible.get(identity) == body_text:
            return identity, offset
        if table:
            # rhwp splits a paragraph around a table, with empty control paragraphs in between.
            section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
            prefix, suffix = body_text[:offset], body_text[offset:]
            if self.texts.get((section, paragraph)) == prefix and suffix:
                following = paragraph + 1
                while self.texts.get((section, following)) == "":
                    following += 1
                after = hwp_id(section, following)
                if visible.get(after) == suffix:
                    return after, 0
                if prefix and visible.get(identity) == prefix:
                    return identity, offset

    def native_paragraph_break(self, source, identity, start, end, number, follow):
        """Edit the loaded rhwp document and validate its checkpoint before publishing."""
        if not getattr(self.native, "paragraph_break", False):
            return None
        section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
        address = (section, paragraph)
        key = hashlib.sha256(source).hexdigest()
        pending_text = self.native_text_applied and self.native.digest == key and key in self.native_expected
        if pending_text:
            original = self.native_expected[key].get(address)
        elif key == self.current_key and (self.native_selected({"id": identity}, None, body=True) or {}).get("native_body"):
            original = self.texts.get(address)
        else:
            return None
        if original is None or not 0 <= start <= end <= len(original) or "\n" in original:
            return None
        with render_trace.span("hangul_native_break", extension=self.extension) as trace:
            try:
                before = self.hwp_move_xml if self.extension == "hwp" else source
                if pending_text and self.extension == "hwp":
                    with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                        pending = Path(work) / "pending.hwp"
                        pending.write_bytes(source)
                        before = hangul_xml(pending)
                # The old worker has no split opcode. Its compatibility route is selected
                # before sending an edit, so a preview can still use that worker to render.
                if split_plan(before, section, paragraph, start) != original:
                    return None
                checkpoint = self.native.edit("paragraphBreak", identity, original, start, end, insert="")
                trace.update(typeset_pages=self.native.last_edit.get("typesetPages"),
                             edit_ms=self.native.last_edit.get("editMs"),
                             mutation_ms=self.native.last_edit.get("mutationMs"),
                             checkpoint_ms=self.native.last_edit.get("checkpointMs"),
                             reused_prefix_pages=self.native.last_edit.get("reusedPrefixPages"),
                             layout_update=self.native.last_edit.get("layoutUpdate"))
                if self.extension == "hwp":
                    verify_hwp_streams(source, io.BytesIO(checkpoint), section)
                else:
                    # Preserve original HWPX parts and stable IDs using the package editor.
                    checkpoint = split_hwpx(source, section, paragraph, start, end, laid_out=checkpoint)
                self.native.digest = hashlib.sha256(checkpoint).hexdigest()
                with render_trace.span("hangul_break_render", extension=self.extension) as render:
                    frame = self.native_frame(checkpoint, number, self.native.digest, follow)
                    meta, catalog, _ = frame
                    render.update(page=meta["geometry"]["page"] + 1, tree_builds=meta["treeBuilds"],
                                  layout_ms=meta["timings"]["layoutMs"], glyph_ms=meta["timings"]["glyphMs"],
                                  raster_ms=meta["timings"]["rasterMs"], catalog_ms=meta["timings"]["catalogMs"])
                if "caretPage" not in meta or not (meta.get("caret") or {}).get("rects"):
                    raise ValueError(HANGUL_BREAK_TARGET)
                if self.extension == "hwp":
                    verify_split(before, catalog, section, paragraph, start, end=end)
                return checkpoint, frame
            except (OSError, ValueError, TypeError, KeyError, BadZipFile, PreviewError, etree.XMLSyntaxError) as error:
                if self.native_required:
                    self.disable_native("paragraph break", error)
                trace["fallback"] = True
                self.reset_hangul_worker()
                return None

    def split_paragraph(self, source, section, paragraph, start, end):
        """Enter in a Hangul body paragraph: replace any selection, then start a new paragraph."""
        if self.extension == "hwpx":
            return split_hwpx(source, section, paragraph, start, end)
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            if start != end:
                document = folder / f"document.{self.extension}"
                document.write_bytes(source)
                text = dict(hwp_paragraphs(hangul_xml(document))).get((section, paragraph))
                if text is None or not 0 <= start < end <= len(text):
                    raise ValueError(HANGUL_BREAK_TARGET)
                source = self.replace_hangul_text(source, hwp_id(section, paragraph), text, text[:start] + text[end:])
            return split_hangul_paragraph(folder, self.extension, source, section, paragraph, start)

    def replace_hangul_text(self, source, identity, original, edited, ranges=(), replacement=None, *,
                            marks=(), native_only=False):
        sizes = valid_size_runs(ranges, edited, 7, 72)
        marks = valid_mark_runs(marks, edited, 15)
        if (sizes or marks) and not self.hwp_shapes_allowed:
            raise ValueError("보호된 한글 문서의 글자 크기를 바꿀 수 없습니다.")
        if self.native_required and self.native is None:
            raise PreviewError(NATIVE_HANGUL_REQUIRED)
        native = self.native_text(source, identity, original, edited, replacement) if not sizes and self.native else None
        if native and not marks:
            return native
        if native_only:
            if sizes or not native and edited != original:
                raise PreviewError(NATIVE_HANGUL_BREAK_UNSUPPORTED)
            return self.native_marks(native or source, identity, edited, marks) if marks else source
        section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
        if (self.extension == "hwp" and sizes and not marks and original == edited
                and self.native_selected({"id": identity}, source)):
            try:
                data = self.native.sizes(identity, original, sizes)
                data, key = self.native_checkpoint(source, data, section, doc_info=True)
                self.native_expected = {key: dict(self.texts)}
                return data
            except (OSError, ValueError, KeyError, BadZipFile) as error:
                self.disable_native("sizes", error)
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            input_file = folder / f"document.{self.extension}"
            input_file.write_bytes(source)
            if native:
                changed = native
            elif original != edited:
                changed = change_hwp(input_file, original, edited, section, paragraph, replacement if marks else None)
            else:
                changed = source
            if not sizes and not marks:
                return changed
        return self.format_hangul_text(changed, identity, edited, sizes, marks)

    def format_hangul_text(self, source, identity, text, sizes, marks):
        """Apply pending character sizes and marks to a paragraph that already contains the text."""
        section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
        xml = source
        if self.extension == "hwp":
            with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                input_file = Path(work) / "document.hwp"
                input_file.write_bytes(source)
                xml = hangul_xml(input_file)
        result = format_paragraph(xml, section, paragraph, "size", None,
                                  original=text, character_sizes=sizes, character_marks=marks)
        if self.extension != "hwp" or result == xml:
            return source if result == xml else result
        if marks:
            return checkpoint_hwp_marks(source, xml, result, section)
        return convert_format("hwpx", "hwp", result)

    def native_marks(self, source, identity, text, marks):
        """Format pending input, then hold that revision in the worker for the Enter that follows."""
        try:
            data = self.format_hangul_text(source, identity, text, (), marks)
        except Exception:
            # The worker may already hold the typed text. The next request reloads the published revision.
            self.reset_hangul_worker()
            raise
        key = hashlib.sha256(data).hexdigest()
        try:
            self.native.load(self.extension, data, key)
        except (OSError, ValueError, KeyError) as error:
            self.disable_native("marks", error)
        self.native_expected = {key: {**self.texts, (identity >> 32, (identity & 0xffffffff) - 1): text}}
        self.native_text_applied = True
        return data

    def change_cell_layout(self, source, chosen, coordinate, value):
        change, amount = value.get("change"), value.get("value")
        end = value.get("end", coordinate)
        if (not isinstance(end, list) or len(end) != 2 or any(type(i) is not int for i in end)
                or not any(cell["coordinate"] == end and cell["layout"] for cell in chosen["cells"])):
            raise ValueError(STALE_CELL)
        paint = None
        if change in ("border", "background"):
            if "value" not in value:
                raise ValueError("적용할 테두리나 배경을 지정하세요.")
            paint = paint_request(change, amount)
        if change in ("width", "height"):
            if not chosen["layout_grid"]:
                raise ValueError(UNSAFE_SIZE)
            if type(amount) is not int or not 2 <= amount <= 180:
                raise ValueError("셀 너비와 높이는 2~180 mm로 입력하세요.")
        elif paint is None and (not isinstance(change, str) or amount not in CELL_LAYOUT_COMMANDS.get(change, ())):
            raise ValueError(UNSAFE_LAYOUT)
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            document = Path(work)/f"document.{self.extension}"
            document.write_bytes(source)
            native = next((table for table in exported_tables(document)
                           if [table["section"], table["paragraph"], table["control"]] == chosen["address"]), None)
            if native is None:
                raise ValueError(STALE_CELL)
            xml = hangul_xml(document)
            if paint is not None:
                plan = plan_cell_paint(xml, native, tuple(coordinate), tuple(end), paint)
                if plan is None:
                    return source
                if self.extension == "hwpx":
                    return plan.document
                return self.save_native_cell_paint(document, source, xml, native, plan)
            changed, commands = format_cells(xml, native, tuple(coordinate), tuple(end), change, amount)
            if not commands:
                return source
            if self.extension == "hwpx":
                return changed
            if len(commands) > 200:
                raise ValueError("HWP에서는 한 번에 최대 200개 셀 또는 문단을 바꿀 수 있습니다.")
            for index, (command, flags) in enumerate(commands):
                output = document.parent / f"layout-{index % 2}.hwp"
                if output.exists():
                    output.unlink()
                rhwp(["edit", command, str(document), "--table", str(native["index"]), *flags,
                      "-o", str(output)], document.parent)
                document = output
            verify_hwp_streams(source, document, native["section"], LAYOUT_MISMATCH,
                               doc_info=change == "horizontal")
            verify_cell_layout(xml, changed, hangul_xml(document), native, change)
            return document.read_bytes()

    def save_native_cell_paint(self, document, source, xml, native, plan):
        original_refs = paint_references(xml, native)
        changes = sum(original_refs[key] != value for key, value in plan.references.items())
        if changes > 100:
            raise ValueError("HWP에서는 한 번에 최대 100개 셀의 테두리나 배경을 바꿀 수 있습니다.")
        folder = document.parent
        stage = 0

        def write_cell(coordinate, props):
            nonlocal document, stage
            output = folder / f"cell-paint-{stage % 2}.hwp"
            if output.exists():
                output.unlink()
            command, flags = cell_properties_command(*coordinate, props)
            rhwp(["edit", command, str(document), "--table", str(native["index"]), *flags,
                  "-o", str(output)], folder)
            document = output
            stage += 1

        aliases = {}
        current = original_refs
        for style, (coordinate, props) in plan.new_styles.items():
            write_cell(coordinate, props)
            current = paint_references(hangul_xml(document), native)
            if current.keys() != original_refs.keys() or current[coordinate] is None:
                raise ValueError(PAINT_MISMATCH)
            aliases[style] = current[coordinate]
        for coordinate, style in plan.references.items():
            desired = aliases.get(style, style)
            if current[coordinate] != desired:
                if desired is None:
                    raise ValueError(PAINT_MISMATCH)
                # rhwp paints both sides of a shared edge. Reassign references without repainting neighbors.
                write_cell(coordinate, {"borderFillId": int(desired)})
        verify_hwp_streams(source, document, native["section"], PAINT_MISMATCH, doc_info=True)
        verify_cell_paint(xml, plan, hangul_xml(document), native, aliases)
        return document.read_bytes()

    def change_grid(self, source, chosen, coordinate, value):
        if not chosen.get("editable_grid"):
            raise ValueError(UNSAFE_GRID)
        change = value.get("change")
        if not isinstance(change, str) or change not in GRID_OPERATIONS:
            raise ValueError("줄·칸 편집 명령을 다시 선택하세요.")
        command, axis, deleting, direction = GRID_OPERATIONS[change]
        dimension = ("rows", "columns")[axis]
        if deleting:
            if chosen[dimension] <= 1:
                raise ValueError("마지막 줄이나 칸은 삭제할 수 없습니다.")
            if value.get("confirmed") is not True:
                raise ValueError("줄 또는 칸과 그 안의 내용을 삭제하려면 확인하세요.")
        axis_name = ("row", "col")[axis]
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            document, output = (folder/f"{name}.{self.extension}" for name in ("document", "edited"))
            document.write_bytes(source)
            flags = ["--" + axis_name, str(coordinate[axis])]
            if direction:
                flags.append(direction)
            native, modified, after = edit_native_table(
                document, output, chosen["address"], command, flags,
                message=GRID_MISMATCH, allow_resize=True)
            binary = self.extension == "hwp"
            rewritten = verify_grid(hangul_xml(document), hangul_xml(output), native,
                                    modified, change, coordinate, binary)
            if binary:
                verify_hwp_streams(source, output, native["section"])
            else:
                output.write_bytes(rewritten)
                if exported_tables(output) != after:
                    raise ValueError(GRID_MISMATCH)
            if axis == 1 and not deleting:
                number = self.current_page
                placement = json.loads(rhwp(["dump-pages", str(output), "-p", str(number-1), "--json"],
                                            folder))["pages"][0]
                _, visible, _, _ = hwp_locations(output, number, placement, {})
                grid = next((table for table in visible if table["address"] == chosen["address"]), None)
                if grid is None or grid["box"][0] < 0 or grid["box"][2] > 1:
                    raise ValueError("칸을 추가하면 표가 쪽 너비를 벗어납니다.")
            return output.read_bytes()

    def subdivide_cell(self, source, chosen, coordinate, value):
        if not chosen["subdivision"] or value.get("end") is not None:
            raise ValueError(UNSAFE_SUBDIVISION)
        counts = (value.get("rows"), value.get("columns"))
        if (any(type(count) is not int or not 1 <= count <= MAX_SUBDIVISION for count in counts)
                or counts == (1, 1)):
            raise ValueError("나눌 행·열 수를 각각 1~6으로 지정하세요. 적어도 한쪽은 2 이상이어야 합니다.")
        if (chosen["rows"]+counts[0]-1) * (chosen["columns"]+counts[1]-1) > 1000:
            raise ValueError("나눈 뒤 표의 격자가 1,000칸을 초과할 수 없습니다.")

        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            document, output = (folder/f"{name}.{self.extension}" for name in ("document", "edited"))
            document.write_bytes(source)
            row, col = coordinate
            args = ["--row", str(row), "--col", str(col), "--rows", str(counts[0]), "--cols", str(counts[1]),
                    "--equal-row-height"]
            native, modified, after = edit_native_table(document, output, chosen["address"], "split-cell-into", args,
                                                        message=SUBDIVISION_MISMATCH, allow_resize=True)
            binary = self.extension == "hwp"
            rewritten = verify_subdivision(hangul_xml(document), hangul_xml(output), native, modified,
                                           tuple(coordinate), counts, binary)
            if binary:
                verify_hwp_streams(source, output, native["section"], SUBDIVISION_MISMATCH)
            else:
                output.write_bytes(rewritten)
                if exported_tables(output) != after:
                    raise ValueError(SUBDIVISION_MISMATCH)
            return output.read_bytes()

    def change_span(self, source, chosen, coordinate, selected, value):
        change = value.get("change")
        if change == "merge":
            end = value.get("end")
            if (not chosen["editable_grid"] or selected.get("span") or not isinstance(end, list)
                    or len(end) != 2 or any(type(i) is not int for i in end)
                    or not any(cell["coordinate"] == end for cell in chosen["cells"]) or end == coordinate):
                raise ValueError("같은 표에서 병합되지 않은 일반 셀 범위를 선택하세요.")
            start = tuple(map(min, zip(coordinate, end)))
            end = tuple(map(max, zip(coordinate, end)))
        elif change == "split" and selected.get("span") and value.get("end") is None:
            start = tuple(coordinate)
            end = tuple(offset + size - 1 for offset, size in zip(start, selected["span"]))
        else:
            raise ValueError(UNSAFE_SPAN)
        if (end[0]-start[0]+1) * (end[1]-start[1]+1) > 1000:
            raise ValueError("한 번에 1,000개를 초과하는 셀 범위는 편집할 수 없습니다.")

        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            document, output = (folder/f"{name}.{self.extension}" for name in ("document", "edited"))
            document.write_bytes(source)
            args = ["--row", str(start[0]), "--col", str(start[1])]
            if change == "merge":
                args += ["--end-row", str(end[0]), "--end-col", str(end[1])]
            command = "merge-cells" if change == "merge" else "split-cell"
            native, modified, after = edit_native_table(
                document, output, chosen["address"], command, args, message=SPAN_MISMATCH)
            binary = self.extension == "hwp"
            rewritten = verify_span(hangul_xml(document), hangul_xml(output), native, modified,
                                    start, end, change == "split", binary)
            if binary:
                verify_hwp_streams(source, output, native["section"], SPAN_MISMATCH)
            else:
                output.write_bytes(rewritten)
                if exported_tables(output) != after:
                    raise ValueError(SPAN_MISMATCH)
            return output.read_bytes()

    def edit_inline_cell(self, source, value):
        if (self.extension not in ("docx", *HANGUL_EXTENSIONS) or not isinstance(value, dict)
                or value.get("digest") != self.current_key or self.track_changes):
            raise ValueError(UNSAFE_CELL)
        address, coordinate = value.get("address"), value.get("coordinate")
        if (not isinstance(address, list) or not isinstance(coordinate, list)
                or any(type(i) is not int for i in address + coordinate)):
            raise ValueError(UNSAFE_CELL)
        tables = [table for table in self.tables if table["address"] == address]
        if len(tables) != 1:
            raise ValueError(UNSAFE_CELL)
        cell = next((cell for cell in tables[0].get("cells", ()) if cell["coordinate"] == coordinate), None)
        if cell is None or "inline" not in cell:
            raise ValueError(UNSAFE_CELL)
        original = cell["inline"]["text"]
        changes = validate_edits(original, value.get("text"), value.get("changes"))
        if value["text"] == original:
            return source
        if self.extension == "docx":
            return docx_table_cells.replace(source, address[0], tuple(coordinate), original, changes)
        with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
            folder = Path(work)
            document = folder / f"source.{self.extension}"
            document.write_bytes(source)
            native = next((table for table in exported_tables(document)
                           if [table["section"], table["paragraph"], table["control"]] == address), None)
            if native is None:
                raise ValueError(UNSAFE_CELL)
            expected = replace_inline_cell(hangul_xml(document), native, tuple(coordinate), original, changes)
            if self.extension == "hwpx":
                return expected
            row, col = coordinate
            base = ["--table", str(native["index"]), "--row", str(row), "--col", str(col)]
            current = document
            for i, (start, end, inserted) in enumerate(changes):
                at = [*base, "--offset", str(start)]
                # Insert before deleting so replacement inherits the style at the left edge.
                if inserted:
                    out = folder / f"insert-{i}.hwp"
                    rhwp(["edit", "insert-text-in-cell", str(current), *at, "--text", inserted,
                          "-o", str(out)], folder)
                    current = out
                if start != end:
                    out = folder / f"delete-{i}.hwp"
                    rhwp(["edit", "delete-text-in-cell", str(current), *base,
                          "--offset", str(start+len(inserted)), "--count", str(end-start),
                          "-o", str(out)], folder)
                    current = out
            verify_hwp_streams(source, current, native["section"], UNSAFE_CELL, inline_cell_source=document)
            verify_cell(expected, hangul_xml(current), native, tuple(coordinate), inline=True)
            return current.read_bytes()

    def apply(self, source, operation, text_edit, target, value, selection=None, *, native_text_only=False):
        if operation == "edit_inline_cell":
            if text_edit:
                raise ValueError(UNSAFE_CELL)
            return self.edit_inline_cell(source, value)
        if self.extension == "doc" and operation == "doc_shape_color":
            if text_edit or not isinstance(value, dict) or value.get("digest") != self.current_key:
                raise ValueError("편집할 도형을 다시 선택하세요.")
            return edit_legacy_shape_color(source, value.get("address"), value.get("colors"))
        if self.extension == "doc" and operation == "doc_picture":
            identity = (target or {}).get("id")
            selected = next((item for item in self.page_objects if item["id"] == identity), None)
            if (text_edit or not isinstance(value, dict) or value.get("digest") != self.current_key
                    or (value.get("change") == "insert" and selected is None)):
                raise ValueError(legacy_word_pictures.UNSAFE)
            return legacy_word_pictures.apply(source, value, identity,
                                              blank=bool(selected and selected.get("blank_caret")))
        if self.extension == "doc" and operation in legacy_word_tables.COMMANDS:
            if text_edit or not isinstance(value, dict) or value.get("digest") != self.current_key:
                raise ValueError(legacy_word_tables.UNSAFE)
            return legacy_word_tables.apply(source, operation, value)
        if operation == "docx_command":
            if (self.extension != "docx" or not isinstance(value, dict)
                    or value.get("digest") != self.current_key):
                raise ValueError("현재 DOCX 페이지에서 편집 명령을 다시 실행하세요.")
            if text_edit:
                raise ValueError("입력 중인 본문을 먼저 반영하세요.")
            identity = (target or {}).get("id")
            if identity is not None and (type(identity) is not int or not any(
                    item["id"] == identity for item in self.page_objects)):
                raise ValueError("편집할 DOCX 본문을 다시 선택하세요.")
            if self.track_changes:
                raise ValueError("이 명령을 실행하려면 먼저 변경 추적을 끄세요.")
            command = value.get("command")
            if not isinstance(command, str):
                raise ValueError("DOCX 편집 명령을 확인하세요.")
            if command in DOCX_SHAPE_COMMANDS and not any(
                    shape["address"] == value.get("address") for shape in self.page_shapes):
                raise ValueError("편집할 DOCX 도형을 다시 선택하세요.")
            if command in DOCX_TABLE_COMMANDS and not any(
                    table["address"] == value.get("address") for table in self.tables):
                raise ValueError("편집할 DOCX 표를 다시 선택하세요.")
            return apply_docx_command(source, value, identity, selection, blank_word_block, desktop=True)
        if self.extension in HANGUL_EXTENSIONS and operation in HANGUL_FORMATS:
            identity = (target or {}).get("id")
            selected = next((item for item in self.page_objects if item["id"] == identity), None)
            draft_format = text_edit and (text_edit.get("target") or {}).get("id") == identity
            capability = "hangul_paragraph_format" if operation in PARAGRAPH else "hangul_format"
            blank_font = operation == "font" and selected and selected.get("blank_caret")
            explicit_mark = operation in HANGUL_MARKS and type(value) is bool
            supported_mark = explicit_mark and selected and "text_marks" in selected
            if (type(identity) is not int or not selected or not self.hwp_shapes_allowed
                    or (text_edit and not draft_format)
                    or not (selected.get(capability) or blank_font or supported_mark
                            or (draft_format and not selected["text"]))):
                raise ValueError("서식을 적용할 수 있는 본문 문단을 선택하세요.")
            section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
            data = (self.shape_xml or self.hwp_move_xml) if self.extension == "hwp" else source
            text = self.texts[(section, paragraph)]
            fragment = selected.get("hangul_fragment") if explicit_mark else None
            if explicit_mark and (not supported_mark or not isinstance(selection, list)
                                  or len(selection) != 2 or selection[0] == selection[1]):
                raise ValueError("서식을 적용할 한글 글자 범위를 다시 선택하세요.")
            if draft_format:
                source = self.apply(source, None, text_edit, target, None)
                edited = valid_text(text_edit["text"].replace("\t", " "), 20000, multiline=True)
                text = (text[:fragment[0]] + edited + text[fragment[1]:]) if fragment else edited
                if self.extension == "hwp":
                    with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                        document = Path(work) / "draft.hwp"
                        document.write_bytes(source)
                        data = hangul_xml(document)
                else:
                    data = source
            if fragment and all(type(index) is int for index in selection):
                limit = len(edited) if draft_format else len(selected["text"])
                if not 0 <= selection[0] < selection[1] <= limit:
                    raise ValueError("서식을 적용할 한글 글자 범위를 다시 선택하세요.")
                selection = [fragment[0] + index for index in selection]
            if operation in CHARACTER and selection is not None:
                if (not isinstance(selection, list) or len(selection) != 2
                        or any(type(index) is not int for index in selection)
                        or not 0 <= selection[0] <= selection[1] <= len(text)):
                    raise ValueError("서식을 적용할 한글 글자 범위를 다시 선택하세요.")
                if selection[0] == selection[1]:
                    selection = None
            else:
                selection = None
            if operation == "color" and selection is None:
                raise ValueError("글자 색을 바꿀 범위를 먼저 선택하세요.")
            if operation in PARTIAL_CHARACTER and selection is None:
                raise ValueError("글자 서식을 바꿀 범위를 먼저 선택하세요.")
            if operation == "font_language" and selection is None:
                raise ValueError("문자별 글꼴을 바꿀 범위를 먼저 선택하세요.")
            changed = format_paragraph(data, section, paragraph, operation, value,
                                       selection=selection, original=text)
            if changed == data:
                return source
            if self.extension == "hwp" and operation == "font_language":
                converted = convert_format("hwpx", "hwp", changed)
                verify_hwp_streams(source, io.BytesIO(converted), section, doc_info=True,
                                   message="HWP 변환 중 다른 데이터가 달라져 글꼴 변경을 적용하지 않았습니다.")
                verify_partial_character_format(data, changed, convert_format("hwp", "hwpx", converted), section)
                return converted
            if self.extension == "hwp" and operation in PARTIAL_CHARACTER:
                if operation == "shade" and value == "none":
                    raise ValueError("현재 HWP 편집기는 글자 음영 해제를 지원하지 않습니다.")
                props = ({"shadeColor": "#" + value.upper()} if operation == "shade" else
                         {"superscript": value == "super", "subscript": value == "sub"})
                first, last = selection
                with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                    folder = Path(work)
                    document, output = folder / "source.hwp", folder / "changed.hwp"
                    document.write_bytes(source)
                    rhwp(["edit", "apply-char-format", str(document), "--section", str(section),
                          "--para", str(paragraph), "--offset", str(first), "--count", str(last - first),
                          "--props", json.dumps(props), "-o", str(output)], folder)
                    verify_hwp_streams(source, output, section, doc_info=True)
                    verify_partial_character_format(data, changed, hangul_xml(output), section)
                    return output.read_bytes()
            if self.extension != "hwp":
                return changed
            if explicit_mark:
                return checkpoint_hwp_marks(source, data, changed, section)
            return convert_format("hwpx", "hwp", changed)
        if operation in SHAPE_EDITS:
            address = value.get("address") if isinstance(value, dict) else None
            chosen = next((shape for shape in self.page_shapes
                           if shape["address"] == address and shape["kind"] != "picture"), None)
            if (text_edit or not isinstance(address, list) or any(type(i) is not int for i in address)
                    or value.get("digest") != self.current_key or chosen is None):
                raise ValueError("편집할 도형을 다시 선택하세요.")
            size = value.get("size")
            if (operation == "shape_size" and (not isinstance(size, list) or len(size) != 2
                    or not all(type(number) is int and 2 <= number <= limit for number, limit in zip(size, (180, 250))))):
                raise ValueError("도형 너비는 2~180 mm, 높이는 2~250 mm로 입력하세요.")
            inline = len(address) == 3
            if inline and operation == "shape_size" and any(
                    dimension > limit for dimension, limit in zip(size, chosen["inline_limits"])):
                raise ValueError("도형 크기가 현재 본문 영역을 벗어납니다.")
            changed = apply_shape(self.shape_xml if self.extension == "hwp" else source,
                                  address, operation, size, hangul=self.extension in HANGUL_EXTENSIONS,
                                  binary_word=self.extension == "doc", extension=self.source_extension)
            if self.extension == "hwp":
                converted = convert_format("hwpx", "hwp", changed)
                if inline:
                    # rhwp-native insertions leave DocInfo/preview streams that the HWPX converter
                    # re-serializes differently. Patch only the edited body section into the original.
                    message = "HWP 변환 중 다른 문서 데이터가 달라져 도형 편집을 적용하지 않았습니다."
                    patched = object_move.hwp_section_patch(source, converted, address[0], message)
                    verify_hwp_streams(source, io.BytesIO(patched), address[0], message)
                    verify_inline_hwp(changed, convert_format("hwp", "hwpx", patched), address[0])
                    return patched
                return converted
            return prepare_legacy_shapes(changed) if self.extension == "doc" else changed
        if (operation in ("edit_table_cell", "edit_table_grid", "edit_table_span", "edit_table_layout",
                          "edit_table_subdivision") and self.extension in HANGUL_EXTENSIONS):
            if not isinstance(value, dict):
                raise ValueError(STALE_CELL)
            address, coordinate = value.get("address"), value.get("coordinate")
            if (text_edit or value.get("digest") != self.current_key or not isinstance(address, list)
                    or not isinstance(coordinate, list) or any(type(i) is not int for i in address + coordinate)):
                raise ValueError(STALE_CELL)
            chosen = next((table for table in self.tables if table["address"] == address), {})
            selected = next((cell for cell in chosen.get("cells", []) if cell["coordinate"] == coordinate), None)
            if selected is None:
                raise ValueError(STALE_CELL)
            if operation == "edit_table_subdivision":
                return self.subdivide_cell(source, chosen, coordinate, value)
            if operation == "edit_table_layout":
                if not selected.get("layout"):
                    raise ValueError(UNSAFE_LAYOUT)
                return self.change_cell_layout(source, chosen, coordinate, value)
            if operation == "edit_table_span":
                return self.change_span(source, chosen, coordinate, selected, value)
            if operation == "edit_table_grid":
                return self.change_grid(source, chosen, coordinate, value)
            if selected.get("span") or selected.get("text") is None:
                raise ValueError(STALE_CELL)
            value = cell_value(value.get("text"))
            if value == selected["text"]:
                return source
            with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                document = Path(work)/f"document.{self.extension}"
                document.write_bytes(source)
                tables = exported_tables(document)
                native = next(table for table in tables
                              if [table["section"], table["paragraph"], table["control"]] == address)
                if self.extension == "hwpx":
                    return replace_cell(source, native, tuple(coordinate), value)
                output = Path(work)/"edited.hwp"
                row, col = coordinate
                expected = replace_cell(hangul_xml(document), native, tuple(coordinate), value)
                rhwp(["edit", "set-cell", str(document), "--table", str(native["index"]),
                      "--row", str(row), "--col", str(col), "--keep-style", "--text", value,
                      "-o", str(output)], Path(work))
                verify_cell(expected, hangul_xml(output), native, tuple(coordinate))
                return output.read_bytes()
        if operation in ("repeat_table_header", "edit_table_pagination"):
            data = value if isinstance(value, dict) else {}
            address = data.get("address")
            chosen = next((item for item in self.tables if item["address"] == address), None)
            if operation == "repeat_table_header":
                field, setting = "repeat_header", data.get("enabled")
                valid = type(setting) is bool
                edit, props = set_repeated_header, {"repeatHeader": setting}
                prompt = "쪽을 나눌 수 있고 제목 셀이 지정된 표를 다시 선택하세요."
                message = "제목 줄 반복과 주변 내용을 확인할 수 없어 변경을 적용하지 않았습니다."
            else:
                field, setting = "page_mode", data.get("mode")
                valid = (isinstance(setting, str) and setting in TABLE_PAGE_MODES
                         and isinstance(address, list) and all(type(index) is int for index in address))
                edit, props = set_table_page_mode, {"pageBreak": TABLE_PAGE_MODES[setting] if valid else None}
                prompt = message = TABLE_PAGINATION_ERROR
            if (self.extension not in HANGUL_EXTENSIONS or text_edit or not valid
                    or data.get("digest") != self.current_key or chosen is None or chosen.get(field) is None):
                raise ValueError(prompt)
            if chosen[field] == setting:
                return source
            with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                folder = Path(work)
                document = folder / f"document.{self.extension}"
                document.write_bytes(source)
                target = next((table for table in exported_tables(document)
                               if [table["section"], table["paragraph"], table["control"]] == address), None)
                if target is None:
                    raise ValueError(message)
                if self.extension == "hwpx":
                    return edit(source, target, setting)
                expected = edit(hangul_xml(document), target, setting)
                output = folder / "changed.hwp"
                edit_native_table(document, output, address, "set-table-props",
                                  ["--props", json.dumps(props)], message=message)
                verify_hwp_streams(source, output, target["section"], message)
                verify_inline_hwp(expected, hangul_xml(output), target["section"], message=message)
                return output.read_bytes()
        if operation == "delete_table":
            address = value.get("address") if isinstance(value, dict) else None
            if (text_edit or not isinstance(address, list) or any(type(i) is not int for i in address)
                    or value.get("digest") != self.current_key
                    or not any(table["address"] == address and not table.get("fragment") for table in self.tables)):
                raise ValueError("삭제할 표를 다시 선택하세요.")
            if self.extension not in HANGUL_EXTENSIONS:
                return delete_word_table(source, address[0], extension=self.source_extension)
            section, paragraph, control = address
            with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                folder = Path(work)
                document = folder/f"document.{self.extension}"
                output = folder/f"deleted.{self.extension}"
                document.write_bytes(source)
                rhwp(["edit", "delete-control", str(document), "--section", str(section),
                      "--para", str(paragraph), "--ctrl", str(control), "-o", str(output)], folder)
                return output.read_bytes()
        if operation in ("table", "shape"):
            value = insertion_value(operation, value, word_layout=self.extension in ("docx", "docm"))
            if self.extension in HANGUL_EXTENSIONS:
                identity = (target or {}).get("id")
                selected = next((item for item in self.page_objects if item["id"] == identity), None)
                if not self.hwp_shapes_allowed:
                    raise ValueError("보호된 한글 문서에는 표나 도형을 삽입할 수 없습니다.")
                if selected and selected["text"] and not selected.get("glyph_boxes"):
                    raise ValueError("이 문단은 화면의 글자 위치와 원본을 정확히 연결할 수 없습니다.")
                body_text = selected["text"] if selected else ""
                if text_edit:
                    draft = (text_edit.get("target") or {}).get("id")
                    if not any(item["id"] == draft for item in self.page_objects):
                        raise ValueError("입력 중인 본문을 다시 선택하세요.")
                    if draft == identity:
                        body_text = valid_text(text_edit["text"].replace("\t", " "), 20000, multiline=True)
                if (not selected or not isinstance(selection, list) or len(selection) != 2
                        or any(type(offset) is not int for offset in selection)
                        or selection[0] != selection[1] or not 0 <= selection[0] <= len(body_text)):
                    raise ValueError("한글 본문에 커서를 놓아 표나 도형을 삽입할 위치를 지정하세요.")
                if text_edit:
                    source = self.apply(source, None, text_edit, target, None)
                section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
                with tempfile.TemporaryDirectory(dir=self.directory.name) as work:
                    return insert_hangul_object(Path(work), self.extension, source, operation, value,
                                                section, paragraph, selection[0], body_text)
            if text_edit:
                if self.source_extension == "docm" and (not text_edit["text"].strip() or "\n" in text_edit["text"]):
                    raise ValueError("본문 입력을 먼저 반영한 뒤 표 또는 도형의 위치를 선택하세요.")
                source = self.apply(source, None, text_edit, None, None)
            candidates = [item["id"] for item in self.page_objects]
            if target and target.get("id") in candidates:
                if self.source_extension == "docm":
                    candidates = [target["id"]]
                else:
                    candidates.insert(0, target["id"])
            elif target and self.source_extension == "docm":
                raise ValueError("편집할 DOCM 본문 문단을 다시 선택하세요.")
            return insert_word_object(source, operation, value, candidates, self.page_count == 1,
                                      legacy=self.extension == "doc", extension=self.source_extension)
        selected = (text_edit or {}).get("target") or target
        if selected is None:
            raise ValueError("편집할 문단을 선택하세요.")
        identity = selected["id"]
        edited = None if not text_edit else valid_text(text_edit["text"].replace("\t", " "), 20000, multiline=True)
        if self.extension in HANGUL_EXTENSIONS:
            section, paragraph = identity >> 32, (identity & 0xffffffff) - 1
            original = self.texts.get((section, paragraph))
            if original is None or edited is None or (
                not original and not any(item["id"] == identity for item in self.page_objects)
            ):
                raise ValueError("편집할 한글 문단을 확인하세요.")
            sizes = text_edit.get("sizes", ())
            replacement = text_edit.get("hangul_replacement")
            marks = valid_mark_runs(text_edit.get("marks", ()), edited, 15)
            item = next((obj for obj in self.page_objects if obj["id"] == identity), {})
            if fragment := item.get("hangul_fragment"):
                first, last = fragment
                sizes = [(start + first, end + first, size)
                         for start, end, size in valid_size_runs(sizes, edited)]
                marks = [(a + first, b + first, mask, active) for a, b, mask, active in marks]
                if replacement is not None:
                    start, end, _ = native_text_replacement(original[first:last], edited, replacement)
                    replacement = [first + start, first + end]
                edited = valid_text(original[:first] + edited + original[last:], 20000, multiline=True)
            return self.replace_hangul_text(source, identity, original, edited, sizes, replacement, marks=marks,
                                            native_only=native_text_only)
        legacy_format = self.extension == "doc" and operation in (
            legacy_word_text.CHARACTER | legacy_word_text.PARAGRAPH | {legacy_word_text.PASTE_FORMAT})
        if legacy_format and text_edit and (target or {}).get("id") != identity:
            raise ValueError("서식을 적용할 문단을 다시 선택하세요.")
        if legacy_format:
            item = next((item for item in self.page_objects if item["id"] == identity), None)
            if item is None:
                raise ValueError("서식을 적용할 본문 문단을 다시 선택하세요.")
        if (legacy_format and operation not in ("font", "size")
                and (item["text"] or operation not in legacy_word_text.EXISTING_FORMATS)):
            if text_edit:
                original = item["text"]
                if edited is not None and (not edited.strip() or "\n" in edited):
                    raise ValueError("입력한 문단 변경을 먼저 반영한 뒤 서식을 적용하세요.")
                if original != edited or text_edit.get("sizes") or text_edit.get("marks"):
                    source = self.apply(source, None, text_edit, target, None)
            return legacy_word_text.apply_format(source, identity, operation, value, selection, self.word_format_copied)
        with open_package(source) as archive:
            include_empty = "stable" if self.extension == "docx" else self.source_extension == "docm"
            blocks = office_blocks(archive, self.source_extension, include_empty=include_empty)
            block = next((item for item in blocks if item[0] == identity), None)
            if block is None and not include_empty:
                include_empty = True
                block = blank_word_block(archive, self.source_extension)
                if block is not None and block[0] != identity:
                    block = None
            if block is None:
                raise ValueError("편집할 Word 문단을 확인하세요.")
            runs = block[-1]
            explicit_mark = (operation in (*legacy_word_text.CHARACTER_MARKS, "superscript", "subscript")
                             and type(value) is bool)
            if explicit_mark or text_edit and text_edit.get("marks"):
                if self.extension != "doc":
                    require_docx_formatting(archive, writing=True)
                if not any(item["id"] == identity and "text_marks" in item for item in self.page_objects):
                    raise ValueError("서식을 적용할 편집 가능한 본문을 다시 선택하세요.")
            original = "".join(map(office_run_text, runs))
            if self.track_changes and edited is not None and edited != original:
                if operation not in (None, "page") or valid_size_runs(text_edit.get("sizes", ()), edited):
                    raise ValueError("서식을 바꾸기 전에 추적할 텍스트 입력을 먼저 반영하세요.")
                return record_docx_block_edit(archive, block, edited)
            tag = block[4]
            style = {}
            toggle = {"bold": "b", "italic": "i", "underline": "u"}
            character_operations = {"font", "size"}
            if self.source_extension == "docm":
                toggle.update({"strike": "strike", "superscript": "vertAlign", "subscript": "vertAlign"})
                character_operations.update(toggle)
                character_operations.update(("color", "highlight"))
            elif self.extension == "docx":
                character_operations.update(("bold", "italic", "underline", "color", "strike"))
                if explicit_mark:
                    toggle["strike"] = "strike"
            content = original if edited is None else edited
            character_selection = None
            if operation in character_operations and selection is not None:
                if (not isinstance(selection, list) or len(selection) != 2
                        or any(type(index) is not int for index in selection)
                        or not 0 <= selection[0] <= selection[1] <= len(content)):
                    raise ValueError("서식을 적용할 글자 범위를 다시 선택하세요.")
                if selection[0] != selection[1]:
                    character_selection = selection
            if operation == "color" and self.extension == "docx":
                if character_selection is None:
                    raise ValueError(DOCX_COLOR_RANGE)
                if not isinstance(value, str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
                    raise ValueError("글자 색을 확인하세요.")
            toggle_word_mark = None
            if explicit_mark and operation in toggle:
                if character_selection is None:
                    raise ValueError("서식을 적용할 글자 범위를 다시 선택하세요.")
                if operation in ("superscript", "subscript"):
                    style["script"] = operation if value else "baseline"
                else:
                    style[operation] = value
            elif operation in toggle and self.source_extension != "docm":
                if character_selection is None:
                    style[operation] = not word_mark_active(operation, runs)
                else:
                    toggle_word_mark = operation
            elif operation in toggle:
                properties = []
                offset = 0
                for run in runs:
                    end = offset + len(run.text)
                    if character_selection is None or offset < character_selection[1] and end > character_selection[0]:
                        properties.append(run.getparent().find(f"{tag}rPr/{tag}{toggle[operation]}"))
                    offset = end
                if operation in ("superscript", "subscript"):
                    active = properties and all(
                        prop is not None and prop.get(tag + "val") == operation for prop in properties)
                    style["script"] = "baseline" if active else operation
                else:
                    active = all(
                        prop is not None and prop.get(tag + "val", "1") not in ("0", "false", "off", "none")
                        for prop in properties)
                    style[operation] = not properties or not active
            elif operation in ("font", "size", "color", "align"):
                style[operation] = value
            elif operation == "highlight" and self.source_extension == "docm":
                if not isinstance(value, str) or value not in (*WORD_HIGHLIGHTS, "none"):
                    raise ValueError("강조색을 선택하세요.")
                style["highlight"] = WORD_HIGHLIGHTS.get(value, "none")
            elif operation == "word_paragraph" and self.source_extension == "docm":
                style["paragraph"] = value
        sizes = valid_size_runs(text_edit.get("sizes", ()), content) if text_edit else ()
        marks = valid_mark_runs(text_edit.get("marks", ()), content,
                                63 if self.extension == "docm" else 15) if text_edit else ()
        replacement = text_edit.get("word_replacement") if text_edit else None
        if not style and not toggle_word_mark and not sizes and not marks and content == original:
            return source
        return replace_office_blocks(
            self.source_extension, source, [{"id": identity, "text": content, "style": style}],
            allow_line_breaks=True, include_empty=include_empty, font_selection=character_selection,
            character_sizes=sizes, toggle_word_mark=toggle_word_mark, character_marks=marks,
            anchored_replacement=replacement, paged_marks=explicit_mark,
        )
