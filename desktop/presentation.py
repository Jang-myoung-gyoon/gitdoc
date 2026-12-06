"""Native presentation editor operations on a private working copy of the PPTX."""

import hashlib
import io
import math
import os
import re
import tempfile
import time
from collections import Counter, deque
from copy import deepcopy
from difflib import SequenceMatcher
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import nsuri, qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.parts.slide import NotesSlidePart
from pptx.util import Pt

from desktop.edit_history import TextCheckpoint, append_edit, valid_size_runs
from desktop.find_replace import find_next, replace_all
from desktop.editor_fonts import use_rendered_fonts
from desktop.slide_native import Unsupported, native_slide_enabled, render_native_slide
from desktop.slide_rust import rust_text_package
from editing import SLIDE, format_block, open_package, replace_run_span, valid_text, XML_SPACE
from font_policy import editor_font_families
from page_text import embedded_text
from preview import (CACHE, PreviewError, convert, page_dimensions, preview_cache_path, preview_path,
                     preview_png, publish_preview, read_page_dimensions)
from page_alignment import reuse_fingerprints
from uploads import MAX_FILE

ALIGN = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER,
         "right": PP_ALIGN.RIGHT, "justify": PP_ALIGN.JUSTIFY}
SHAPES = {"rectangle": MSO_SHAPE.RECTANGLE, "ellipse": MSO_SHAPE.OVAL,
          "triangle": MSO_SHAPE.ISOSCELES_TRIANGLE, "arrow": MSO_SHAPE.RIGHT_ARROW}
EMU = 12700
RELATIONSHIP_NS = f"{{{nsuri('r')}}}"


def save(presentation):
    output = io.BytesIO()
    presentation.save(output)
    data = output.getvalue()
    if len(data) > MAX_FILE:
        raise ValueError("프레젠테이션이 최대 파일 크기를 초과했습니다.")
    return data


def signature(slide):
    return hashlib.sha256(slide.part.blob).digest()


def frame_at(shape, target):
    if "cell" in target:
        row, col = target["cell"]
        cell = shape.table.cell(row, col)
        if cell.is_spanned:
            raise ValueError("병합된 셀의 시작 위치를 선택하세요.")
        return cell.text_frame
    if shape.has_text_frame:
        return shape.text_frame
    raise ValueError("편집 가능한 텍스트를 선택하세요.")


def replace_paragraph_text(paragraph, value):
    previous = paragraph.text
    if previous == value:
        return
    nodes = list(paragraph._p.iter(qn("a:t")))
    runs = [node for node in nodes if node.text]
    if not previous and nodes:
        nodes[0].text = value
        if value.strip() != value:
            nodes[0].set(XML_SPACE, "preserve")
        return
    if not runs or previous != "".join(node.text for node in runs):
        paragraph.text = value
        return
    offsets = [0]
    for node in runs:
        offsets.append(offsets[-1] + len(node.text))
    if max(len(previous), len(value)) <= 4000:
        opcodes = SequenceMatcher(None, previous, value, autojunk=False).get_opcodes()
    else:
        left = 0
        while left < min(len(previous), len(value)) and previous[left] == value[left]:
            left += 1
        right = 0
        while right < min(len(previous), len(value)) - left and previous[-1-right] == value[-1-right]:
            right += 1
        opcodes = [("replace", left, len(previous)-right, left, len(value)-right)]
    for operation, start, end, first, last in reversed(opcodes):
        if operation != "equal":
            replace_run_span(runs, offsets, start, end, value[first:last])
    for node in runs:
        if node.text and node.text.strip() != node.text:
            node.set(XML_SPACE, "preserve")


def split_edited_paragraph(paragraphs, values):
    # First edit the original runs, then distribute them over the new paragraphs.
    extra = len(values) - len(paragraphs)
    if extra <= 0:
        return False
    index = next((i for i, paragraph in enumerate(paragraphs) if paragraph.text != values[i]),
                 len(paragraphs) - 1)
    if any(p.text != value for p, value in zip(paragraphs[index + 1:], values[index + extra + 1:])):
        return False
    paragraph = paragraphs[index]
    element = paragraph._p
    run_tag, text_tag = qn("a:r"), qn("a:t")
    properties = (qn("a:pPr"), qn("a:endParaRPr"))
    if element.find(run_tag) is None or any(child.tag not in (*properties, run_tag) or
           (child.tag == run_tag and child.find(text_tag) is None) for child in element):
        return False
    replace_paragraph_text(paragraph, "\n".join(values[index:index + extra + 1]))
    # A styled empty source may be created by the previous Enter.
    runs = element.findall(run_tag)
    for run in runs:
        element.remove(run)
    template = deepcopy(element)
    current = element
    for run in runs:
        for number, value in enumerate((run.find(text_tag).text or "").split("\n")):
            if number:
                following = deepcopy(template)
                current.addnext(following)
                current = following
            fragment = deepcopy(run)
            content = fragment.find(text_tag)
            content.text = value
            if value.strip() != value:
                content.set(XML_SPACE, "preserve")
            end = current.find(properties[1])
            current.insert(current.index(end) if end is not None else len(current), fragment)
    return True


def resize_paragraphs(frame, values):
    if split_edited_paragraph(frame.paragraphs, values):
        return
    for number, value in enumerate(values):
        if number >= len(frame.paragraphs):
            new = frame.add_paragraph()
            old_properties = frame.paragraphs[number - 1]._p.pPr
            if old_properties is not None:
                new._p.insert(0, deepcopy(old_properties))
        replace_paragraph_text(frame.paragraphs[number], value)
    for paragraph in frame.paragraphs[len(values):]:
        frame._txBody.remove(paragraph._p)

def split_format_runs(paragraph, start, end):
    """Split only runs intersecting a selected character range."""
    if start == end:
        return list(paragraph._p.iter(qn("a:t")))
    index = 0
    selected = []
    for element in list(paragraph._p):
        if element.tag == qn("a:br"):
            index += 1
            continue
        content = element.find(qn("a:t"))
        if content is None:
            continue
        value = content.text or ""
        first, last = max(0, start - index), min(len(value), end - index)
        index += len(value)
        if first >= last or element.tag != qn("a:r"):
            continue
        for a, b in ((0, first), (first, last), (last, len(value))):
            if a == b:
                continue
            clone = deepcopy(element)
            item = clone.find(qn("a:t"))
            item.text = value[a:b]
            if item.text.strip() != item.text:
                item.set(XML_SPACE, "preserve")
            element.addprevious(clone)
            if a == first and b == last:
                selected.append(item)
        paragraph._p.remove(element)
    return selected


def format_text(frame, tool, value, selection):
    if tool in ("bold", "italic", "underline"):
        attr = {"bold":"b","italic":"i","underline":"u"}[tool]
        active = any(node.get(attr) in ("1", "true", "sng") for p in frame.paragraphs
                     for node in p._p.iter(qn("a:rPr")))
        value = not active if value is None else bool(value)
    start, end = sorted(selection or [0, 0])
    index = 0
    for paragraph in frame.paragraphs:
        length = len(paragraph.text)
        first, last = start-index, end-index
        index += length + 1
        if start != end and (last <= 0 or first >= length):
            continue
        if tool == "align":
            paragraph.alignment = ALIGN[value]
        elif tool == "spacing":
            paragraph.line_spacing = {"1": 1.0, "1.5": 1.5, "2": 2.0}[value]
        elif tool == "indent":
            paragraph.level = min(8, max(0, paragraph.level + int(value)))
        elif tool in ("bullet", "number"):
            props = paragraph._p.get_or_add_pPr()
            choice = qn("a:buChar" if tool == "bullet" else "a:buAutoNum")
            already = props.find(choice) is not None
            for name in ("a:buChar", "a:buAutoNum", "a:buBlip", "a:buNone"):
                if (old := props.find(qn(name))) is not None:
                    props.remove(old)
            node = OxmlElement("a:buNone" if already else "a:buChar" if tool == "bullet" else "a:buAutoNum")
            if not already:
                node.set("char" if tool == "bullet" else "type", "•" if tool == "bullet" else "arabicPeriod")
            boundary = next((item for item in props if item.tag in {qn("a:tabLst"), qn("a:defRPr"), qn("a:extLst")}), None)
            if boundary is None:
                props.append(node)
            else:
                boundary.addprevious(node)
        else:
            runs = split_format_runs(paragraph, first, last)
            if tool == "highlight":
                for run in runs:
                    props = run.getparent().get_or_add_rPr()
                    if (old := props.find(qn("a:highlight"))) is not None:
                        props.remove(old)
                    highlight = OxmlElement("a:highlight")
                    color = OxmlElement("a:srgbClr")
                    color.set("val", value)
                    highlight.append(color)
                    boundary = next((item for item in props if item.tag in {
                        qn("a:latin"), qn("a:ea"), qn("a:cs"), qn("a:sym"),
                        qn("a:hlinkClick"), qn("a:hlinkMouseOver"), qn("a:rtl"), qn("a:extLst")
                    }), None)
                    if boundary is None:
                        props.append(highlight)
                    else:
                        boundary.addprevious(highlight)
            else:
                format_block(f"{{{SLIDE}}}", paragraph._p, runs, {tool: value})


def text_properties(frame, width, height, scale):
    sx, sy = scale
    paragraphs = frame.paragraphs
    return {"text": frame.text, "inset": [frame.margin_left/width*sx, frame.margin_top/height*sy],
            "grow_text": frame.auto_size == MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT,
            "size": next((run.font.size.pt for p in paragraphs for run in p.runs if run.font.size is not None), 18),
            "align": [next((name for name, value in ALIGN.items() if p.alignment == value), "left")
                      for p in paragraphs]}


def objects(shapes, width, height, offset=(0, 0), scale=(1, 1), parent=None):
    items = []
    for shape in shapes:
        if None in (shape.left, shape.top, shape.width, shape.height):
            continue
        sx, sy = scale
        x, y = offset[0] + shape.left*sx, offset[1] + shape.top*sy
        w, h = shape.width*sx, shape.height*sy
        box = [x/width, y/height, (x+w)/width, (y+h)/height]
        item = {"id": shape.shape_id, "parent": parent, "box": box, "name": shape.name,
                "group": shape.shape_type == MSO_SHAPE_TYPE.GROUP}
        items.append(item)
        if shape.has_text_frame:
            item.update(text_properties(shape.text_frame, width, height, scale))
        if shape.has_table:
            table = shape.table
            row_y = y
            for row, row_data in enumerate(table.rows):
                col_x = x
                for col, col_data in enumerate(table.columns):
                    cell = table.cell(row, col)
                    if not cell.is_spanned:
                        cell_width = sum(table.columns[i].width for i in range(col, col+cell.span_width))
                        cell_height = sum(table.rows[i].height for i in range(row, row+cell.span_height))
                        items.append(dict(item, cell=[row, col],
                                          box=[col_x/width, row_y/height,
                                               (col_x+cell_width*sx)/width, (row_y+cell_height*sy)/height],
                                          **text_properties(cell.text_frame, width, height, scale)))
                    col_x += col_data.width*sx
                row_y += row_data.height*sy
        if item["group"]:
            transform = shape._element.grpSpPr.xfrm
            if transform.chExt is not None and transform.chExt.cx and transform.chExt.cy:
                scales = w/transform.chExt.cx, h/transform.chExt.cy
                offsets = x-transform.chOff.x*scales[0], y-transform.chOff.y*scales[1]
                items.extend(objects(shape.shapes, width, height, offsets, scales, shape.shape_id))
    return items


def first_text_box(width, height):
    x, y = min(Pt(48), width // 10), min(Pt(48), height // 10)
    return x, y, width - 2 * x, min(Pt(40), height // 4)


def text_hits(items, pdf, page):
    # Match rendered text within its owning object. Ambiguous glyph matches
    # keep the full editable shape bounds instead of binding another object.
    lines = embedded_text(pdf, page)
    glyphs = [glyph for line in lines for glyph in line if not glyph[0].isspace()]
    letters = "".join(char for char, _ in glyphs)
    for item in items:
        word = "".join(char for char in item.get("text", "") if not char.isspace())
        if not word:
            continue
        x, y, right, bottom = item["box"]
        matches = []
        start = letters.find(word)
        while start >= 0:
            boxes = [box for _, box in glyphs[start:start+len(word)]]
            hit = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                   max(b[2] for b in boxes), max(b[3] for b in boxes)]
            mx, my = (hit[0]+hit[2])/2, (hit[1]+hit[3])/2
            if x-.015 <= mx <= right+.015 and y-.015 <= my <= bottom+.015:
                matches.append(hit)
            start = letters.find(word, start+len(word))
        if len(matches) == 1:
            item["ink"] = matches[0]


def find_shape(shapes, shape_id):
    for shape in shapes:
        if shape.shape_id == shape_id:
            return shape
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            child = find_shape(shape.shapes, shape_id)
            if child is not None:
                return child
    return None


def copy_slide_relationships(source_part, target_part, element, replacements):
    remap = {}
    for rel in source_part.rels.values():
        value = rel.target_ref if rel.is_external else replacements.get(rel.target_part, rel.target_part)
        remap[rel.rId] = target_part.relate_to(value, rel.reltype, rel.is_external)
    for el in element.iter():
        for key, value in list(el.attrib.items()):
            if key.startswith(RELATIONSHIP_NS) and value in remap:
                el.set(key, remap[value])


def duplicate_slide(source, target):
    replacements = {}
    if source.has_notes_slide:
        notes = source.notes_slide.part
        package = target.part.package
        notes_xml = deepcopy(notes._element)
        copied_notes = NotesSlidePart(package.next_partname("/ppt/notesSlides/notesSlide%d.xml"),
                                      notes.content_type, package, notes_xml)
        replacements[notes] = copied_notes
        # The notes page points back to its owning slide and shares the existing notes master.
        copy_slide_relationships(notes, copied_notes, notes_xml, {**replacements, source.part: target.part})

    clone = deepcopy(source._element)
    copy_slide_relationships(source.part, target.part, clone, replacements)
    target.part._element = clone
    # The Slide lazy proxy has already been created by add_slide.
    target._element = clone


def move_layer(node, forward, extreme=False):
    step = type(node).getnext if forward else type(node).getprevious
    reserved = {qn("p:nvGrpSpPr"), qn("p:grpSpPr"), qn("p:extLst")}
    sibling = step(node)
    if sibling is None or sibling.tag in reserved:
        return
    if extreme:
        while (next_node := step(sibling)) is not None and next_node.tag not in reserved:
            sibling = next_node
    if forward:
        sibling.addnext(node)
    else:
        sibling.addprevious(node)


def ungroup(shape):
    node = shape._element
    xfrm = node.grpSpPr.xfrm
    if shape.rotation or xfrm.get("flipH") in ("1", "true") or xfrm.get("flipV") in ("1", "true"):
        raise ValueError("회전되거나 뒤집힌 그룹은 그룹 해제를 지원하지 않습니다.")
    if not xfrm.chExt.cx or not xfrm.chExt.cy:
        raise ValueError("그룹의 크기를 확인하세요.")
    sx, sy = shape.width/xfrm.chExt.cx, shape.height/xfrm.chExt.cy
    for child in list(shape.shapes):
        child.left = round(shape.left+(child.left-xfrm.chOff.x)*sx)
        child.top = round(shape.top+(child.top-xfrm.chOff.y)*sy)
        child.width = round(child.width*sx)
        child.height = round(child.height*sy)
        node.addprevious(child._element)
    node.getparent().remove(node)


SLIDE_NUMBER_FIELD = re.compile(rb"<(?:[\w.-]+:)?fld\b[^>]*\btype=[\"']slidenum[\"']")


def isolation_blocker(presentation, index):
    """Return why one slide cannot be rendered from a one-slide copy, or None.

    Only slides whose pixels cannot depend on their neighbours qualify. Anything
    that can see deck position or other slides keeps the full-deck conversion.
    """
    slides = presentation.slides
    if len(slides) < 2:
        return "single-slide"
    slide = slides[index]
    if slide._element.get("show") in ("0", "false"):
        return "hidden-slide"
    if SLIDE_NUMBER_FIELD.search(slide.part.blob):
        return "slide-number-field"
    for relationship in slide.part.rels.values():
        if relationship.is_external:
            continue
        if relationship.reltype == RT.SLIDE:
            return "slide-link"
    return None


def isolated_slide(data, index):
    """Build a one-slide PPTX with the original master, layout and theme parts.

    Returns (bytes, None) or (None, reason) when the full deck must be converted.
    """
    presentation = Presentation(io.BytesIO(data))
    if not 0 <= index < len(presentation.slides):
        return None, "slide-index"
    reason = isolation_blocker(presentation, index)
    if reason:
        return None, reason
    entries = presentation.slides._sldIdLst
    keep = entries[index]
    for entry in list(entries):
        if entry is not keep:
            presentation.part.drop_rel(entry.rId)
            entries.remove(entry)
    root = presentation.part._element
    # Custom shows and section lists name slide ids; neither affects pixels.
    for node in list(root):
        if node.tag == qn("p:custShowLst"):
            root.remove(node)
    for ext_list in root.findall(qn("p:extLst")):
        for ext in list(ext_list):
            if any(child.tag.endswith("}sectionLst") for child in ext):
                ext_list.remove(ext)
    try:
        return save(presentation), None
    except ValueError:
        return None, "isolated-size"


class Deck:
    def __init__(self, data, digest=None):
        with open_package(data):
            pass
        self.data = self.original_data = data
        self.states = [data]
        self.position = 0
        self.directory = tempfile.TemporaryDirectory(prefix="gitdoc-slide-")
        self.pdfs = {}
        self.render_stats = Counter()
        self.edit_stats = Counter()
        # Pilot measurements: one entry per text save and slide render.
        self.timings = deque(maxlen=512)
        original = Presentation(io.BytesIO(data))
        self.original_ids = [slide.slide_id for slide in original.slides]
        self.original_signature = [signature(slide) for slide in original.slides]
        self.digest = digest
        self._base_preview = None
        self.base_loaded = not digest
        if digest and not native_slide_enabled():
            self.load_base_preview()

    def load_base_preview(self):
        # Converting the whole deck needs LibreOffice. With the native slide
        # renderer enabled this runs only when a slide falls back.
        self.base_loaded = True
        try:
            path = preview_path("pptx", self.digest, lambda: self.original_data)
            if len(page_dimensions(path)) == len(self.original_ids):
                self._base_preview = path
        except (OSError, PreviewError):
            pass

    @property
    def base_preview(self):
        if not self.base_loaded:
            self.load_base_preview()
        return self._base_preview

    @base_preview.setter
    def base_preview(self, path):
        self.base_loaded = True
        self._base_preview = path

    def close(self):
        self.directory.cleanup()

    def source_page(self, presentation, index, data=None):
        slides = presentation.slides
        slide = slides[index]
        unchanged = (self.base_preview is not None and
                     len(slides) == len(self.original_ids) and slide.slide_id == self.original_ids[index] and
                     slide._element.get("show") not in ("0", "false") and
                     signature(slide) == self.original_signature[index] and
                     [entry.id for entry in slides._sldIdLst] == self.original_ids)
        if unchanged:
            self.render_stats["base-cache"] += 1
            return self.base_preview, index + 1

        data = self.data if data is None else data
        key = hashlib.sha256(data).digest(), index
        if key in self.pdfs:
            self.render_stats["slide-cache"] += 1
            return self.pdfs[key], 1
        expected = None
        if self.base_preview is not None:
            sizes = page_dimensions(self.base_preview)
            expected = sizes[0] if len(set(sizes)) == 1 else None
        with tempfile.TemporaryDirectory(dir=self.directory.name) as run:
            folder = Path(run)
            pdf = None
            reason = "disabled" if os.environ.get("DOCVERS_SLIDE_ISOLATION") == "0" else None
            if reason is None:
                # Impress imports only this slide plus its master, layout and theme.
                try:
                    single, reason = isolated_slide(data, index)
                except (AttributeError, KeyError, ValueError):
                    single, reason = None, "isolated-build"
                if single is not None:
                    pdf = self.convert_slide(folder / "single", single, None, expected)
                    reason = None if pdf else "isolated-render"
            if pdf is None:
                # The complete slide order stays available to Impress for
                # numbering and links. Only the requested PDF page is exported.
                self.render_stats[f"fallback:{reason}"] += 1
                pdf = self.convert_slide(folder / "deck", data, str(index+1), None)
                if pdf is None:
                    raise ValueError("선택한 슬라이드의 미리보기를 만들 수 없습니다.")
                self.render_stats["full-deck"] += 1
            else:
                self.render_stats["isolated"] += 1
            dst = Path(self.directory.name) / (key[0].hex() + f"-{index}.pdf")
            pdf.replace(dst)
        if len(self.pdfs) >= 32:
            self.pdfs.pop(next(iter(self.pdfs))).unlink(missing_ok=True)
        self.pdfs[key] = dst
        return dst, 1

    @staticmethod
    def convert_slide(folder, data, page_range, expected):
        folder.mkdir()
        source, pdf = folder / "slide.pptx", folder / "slide.pdf"
        source.write_bytes(data)
        try:
            convert(source, pdf, "pptx", page_range=page_range, hidden_slides=True)
            if not pdf.is_file():
                return None
            sizes = read_page_dimensions(pdf)
        except PreviewError:
            if page_range is None:
                return None
            raise
        if len(sizes) != 1:
            return None
        if expected is not None and any(abs(a - b) > 0.5 for a, b in zip(sizes[0], expected)):
            return None
        return pdf

    def render(self, presentation, index, data=None):
        started, stats = time.perf_counter(), Counter(self.render_stats)
        result = self.render_slide(presentation, index, data)
        paths = sorted((self.render_stats - stats).elements())
        self.timings.append({"stage": "render", "backend": "+".join(paths),
                             "seconds": time.perf_counter() - started})
        return result

    def render_slide(self, presentation, index, data=None):
        slides = presentation.slides
        index = max(0, min(len(slides)-1, index))
        slide = slides[index]
        width, height = presentation.slide_width, presentation.slide_height
        items = objects(slide.shapes, width, height)
        if not slide.shapes:
            x, y, w, h = first_text_box(width, height)
            items.append({"id": 0, "name": "빈 슬라이드", "text": "", "blank_caret": True,
                          "size": 18, "box": [x/width, y/height, (x+w)/width, (y+h)/height]})
        png = Path(self.directory.name) / "slide.png"
        result = {"page": index+1, "count": len(slides), "width": width/EMU, "height": height/EMU,
                  "objects": items, "image": str(png), "font_families": editor_font_families()}
        if native_slide_enabled():
            try:
                pixels, fields, fonts, _ = render_native_slide(presentation, index,
                                                               Path(self.directory.name) / "fonts")
            except (Unsupported, OSError, ValueError, KeyError) as error:
                # Support is decided before drawing; a font or raster failure is
                # reported separately. Both keep the LibreOffice frame below.
                reason = error.args[0] if isinstance(error, Unsupported) else "native-error"
                self.render_stats[f"native-fallback:{reason}"] += 1
                result["slide_fallback"] = reason
            else:
                self.render_stats["native"] += 1
                png.write_bytes(pixels)
                for item in items:
                    if "cell" not in item and item["id"] in fields:
                        item.update(fields[item["id"]])
                return dict(result, fonts=fonts, slide_backend="native")
        pdf, page = self.source_page(presentation, index, data)
        png.write_bytes(preview_png(pdf, page, prefer_pdfium=True))
        try:
            text_hits(items, pdf, page)
        except (OSError, ValueError, RuntimeError):
            pass
        fonts = use_rendered_fonts(items, pdf, page, Path(self.directory.name) / "fonts")
        return dict(result, fonts=fonts, slide_backend="libreoffice")

    def prime_preview(self, digest):
        # A deck shown only through native frames never converted its base
        # preview; reusing it would start LibreOffice just to save.
        if not self.base_loaded or self.base_preview is None:
            return
        deck = Presentation(io.BytesIO(self.data))
        slides = deck.slides
        if [item.slide_id for item in slides] != self.original_ids:
            return
        changed = [i for i, slide in enumerate(slides) if signature(slide) != self.original_signature[i]]
        if not changed or any(slide._element.get("show") in ("0", "false") for slide in slides):
            return
        known = PdfReader(self.base_preview)
        sources = {i: self.source_page(deck, i) for i in changed}
        prepared = {i: PdfReader(path).pages[number - 1] for i, (path, number) in sources.items()}
        with PdfWriter() as writer:
            for index, page in enumerate(known.pages):
                writer.add_page(prepared.get(index, page))
            with tempfile.TemporaryDirectory(dir=CACHE) as run:
                output = Path(run) / "preview.pdf"
                writer.write(output)
                if publish_preview("pptx", digest, output):
                    reuse_fingerprints(self.base_preview, preview_cache_path("pptx", digest), sources)

    def page(self, number, operation=None, text_edit=None, text_page=None, patch_text=False, **fields):
        source = self.data
        deck = Presentation(io.BytesIO(source))
        index = number - 1
        if not 0 <= index < len(deck.slides):
            raise ValueError("슬라이드 번호를 확인하세요.")
        edit_index = index if text_page is None else text_page - 1
        text_change = {}
        if text_edit is not None:
            target = text_edit["target"]
            shape_id = self.edit_text(deck, edit_index, target, text_edit["text"], text_edit.get("sizes", ()),
                                      change=text_change)
            if target["id"] == 0 and fields.get("target") == target and edit_index == index:
                fields["target"] = {"id": shape_id}
        if operation in ("undo", "redo"):
            position = self.position + (-1 if operation == "undo" else 1)
            if 0 <= position < len(self.states):
                state = self.states[position]
                if isinstance(state, TextCheckpoint):
                    checkpoint = Presentation(io.BytesIO(state.source))
                    self.edit_text(checkpoint, state.anchor, state.target, state.value, state.sizes)
                    state = save(checkpoint)
                result = self.render(Presentation(io.BytesIO(state)), index, state)
                self.position = position
                self.data = state
            else:
                result = self.render(deck, index)
        else:
            selected = None
            found = {}
            output = None
            if operation == "find":
                page, found = find_next(number, len(deck.slides), fields["value"],
                                        lambda page: objects(deck.slides[page - 1].shapes,
                                                             deck.slide_width, deck.slide_height))
                index = page - 1
                if text_edit is not None:
                    output = save(deck)
            elif operation == "replace_all":
                pending = save(deck) if text_edit is not None else source
                output = replace_all("pptx", pending, fields["value"])
                found = {"replace_applied": True}
            elif operation and operation != "page":
                index, selected = self.apply(deck, index, operation, **fields)
                output = save(deck)
            elif text_edit is not None:
                output = self.text_output(source, deck, text_change or None, text_edit["target"])
            if patch_text and operation == "align" and selected is not None:
                shape = find_shape(deck.slides[index].shapes, selected["id"])
                result = {"patch": dict(selected, **text_properties(
                    frame_at(shape, selected), deck.slide_width, deck.slide_height, (1, 1)))}
            else:
                result = self.render(Presentation(io.BytesIO(output)) if output is not None else deck, index, output)
            result.update(found)
            if selected is not None:
                result["selected"] = selected
            if output is not None and output != source:
                self.position = append_edit(self.states, self.position, source, output, text_edit, anchor=edit_index,
                                            separate_operation=operation not in (None, "page", "find"))
                self.data = output
        return dict(result, undo=self.position > 0, redo=self.position+1 < len(self.states),
                    dirty=self.position > 0)

    def text_output(self, source, deck, text_change, target):
        """Save a pure text edit, using the opt-in Rust package when it matches exactly."""
        started = time.perf_counter()
        output = save(deck)
        rust, reason = rust_text_package(source, output, text_change, target)
        backend = "rust-text" if rust is not None else "python-pptx"
        self.edit_stats[backend if rust is not None else f"fallback:{reason}"] += 1
        self.timings.append({"stage": "edit", "backend": backend,
                             "seconds": time.perf_counter() - started})
        return output if rust is None else rust

    def edit_text(self, deck, index, target, value, size_ranges=(), change=None):
        shapes = deck.slides[index].shapes
        shape = find_shape(shapes, target["id"])
        if shape is None and target == {"id": 0} and not shapes:
            shape = shapes.add_textbox(*first_text_box(deck.slide_width, deck.slide_height))
        if shape is None:
            raise ValueError("편집할 개체를 찾을 수 없습니다.")
        value = valid_text(value.replace("\t", " ").replace("\r", "").replace("\v", "\n"), 20000, multiline=True)
        frame = frame_at(shape, target)
        values = value.split("\n")
        if change is not None:
            before = frame.paragraphs
            edited = next((p for p, new in zip(before, values) if p.text != new), None)
            change.update(before=[p.text for p in before], after=values,
                          runs=0 if edited is None else sum(1 for node in edited._p.iter(qn("a:t")) if node.text))
        resize_paragraphs(frame, values)
        sizes = valid_size_runs(size_ranges, value)
        if change is not None:
            change["sized"] = bool(sizes)
        for first, last, size in sizes:
            format_text(frame, "size", size, (first, last))
        return shape.shape_id

    def apply(self, deck, index, operation, target=None, ids=(), value=None, selection=None):
        slide = deck.slides[index]
        shapes = slide.shapes
        if operation in ("slide_earlier", "slide_later"):
            entries = deck.slides._sldIdLst
            destination = index + (-1 if operation == "slide_earlier" else 1)
            if not 0 <= destination < len(entries):
                raise ValueError("슬라이드를 더 이동할 수 없습니다.")
            current, neighbor = entries[index], entries[destination]
            if operation == "slide_earlier":
                neighbor.addprevious(current)
            else:
                neighbor.addnext(current)
            return destination, None
        if operation in ("new_slide", "duplicate_slide", "delete_slide"):
            entries = deck.slides._sldIdLst
            if operation == "delete_slide":
                if len(entries) <= 1:
                    raise ValueError("마지막 슬라이드는 삭제할 수 없습니다.")
                entry = entries[index]
                deck.part.drop_rel(entry.rId)
                entries.remove(entry)
                return min(index, len(entries)-1), None
            layout = slide.slide_layout if operation == "duplicate_slide" else min(
                slide.slide_layout.slide_master.slide_layouts, key=lambda item: len(item.placeholders))
            new = deck.slides.add_slide(layout)
            if operation == "duplicate_slide":
                duplicate_slide(slide, new)
            entries[index].addnext(entries[-1])
            return index+1, None

        if operation in ("textbox", "image", "shape", "table"):
            offset = .025*(len(shapes) % 6)
            x, y = int(deck.slide_width*(.11+offset)), int(deck.slide_height*(.12+offset))
            w, h = int(deck.slide_width*.36), int(deck.slide_height*.24)
            if operation == "textbox":
                shape = shapes.add_textbox(x, y, w, h)
                frame = shape.text_frame
                frame.text = "텍스트 입력"
                for run in frame.paragraphs[0].runs:
                    run.font.size = Pt(24)
            elif operation == "image":
                path = Path(value)
                if path.suffix.lower() not in (".png", ".jpg", ".jpeg") or path.stat().st_size > 15*1024*1024:
                    raise ValueError("15MB 이하 PNG 또는 JPEG 이미지를 선택하세요.")
                shape = shapes.add_picture(str(path), x, y, width=w)
                if shape.height > h*2:
                    shape.width = round(shape.width*h*2/shape.height)
                    shape.height = h*2
            elif operation == "shape":
                shape = shapes.add_shape(SHAPES[value], x, y, w//2, h)
                shape.fill.solid()
                shape.fill.fore_color.rgb = RGBColor(38, 104, 197)
            else:
                rows, cols = value
                if not 1 <= rows <= 12 or not 1 <= cols <= 12:
                    raise ValueError("행과 열은 각각 1~12까지 선택하세요.")
                shape = shapes.add_table(rows, cols, x, y, w, h)
            return index, {"id": shape.shape_id}

        if operation == "group":
            selected = [shape for shape in shapes if shape.shape_id in ids]
            if len(selected) < 2:
                raise ValueError("그룹으로 묶을 개체를 두 개 이상 선택하세요.")
            if any(shape.is_placeholder for shape in selected):
                raise ValueError("슬라이드 레이아웃의 자리 표시자는 그룹으로 묶을 수 없습니다.")
            group = shapes.add_group_shape(selected)
            return index, {"id": group.shape_id}

        shape = find_shape(shapes, target["id"]) if target else None
        if shape is None:
            raise ValueError("슬라이드 개체를 먼저 선택하세요.")
        if operation in ("forward", "backward", "front", "back"):
            move_layer(shape._element, operation in ("forward", "front"), operation in ("front", "back"))
        elif operation == "ungroup" and shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            ungroup(shape)
            return index, None
        elif operation == "delete_object":
            shape._element.getparent().remove(shape._element)
            return index, None
        elif operation == "align_object":
            choices = {"left": ("left", 0), "horizontal": ("left", (deck.slide_width-shape.width)//2),
                       "right": ("left", deck.slide_width-shape.width), "top": ("top", 0),
                       "vertical": ("top", (deck.slide_height-shape.height)//2),
                       "bottom": ("top", deck.slide_height-shape.height)}
            if shape._element.getparent() is not shapes._spTree:
                raise ValueError("슬라이드에 직접 배치된 개체를 선택하세요.")
            attribute, coordinate = choices[value]
            setattr(shape, attribute, coordinate)
        elif operation == "resize_object":
            dx, dy = value
            if any(not math.isfinite(v) or abs(v) > 2 for v in value):
                raise ValueError("개체 크기를 확인하세요.")
            shape.width = max(4*EMU, shape.width+round(dx*deck.slide_width))
            shape.height = max(4*EMU, shape.height+round(dy*deck.slide_height))
        elif operation == "move_object":
            dx, dy = value
            if any(not math.isfinite(v) or abs(v) > 2 for v in value):
                raise ValueError("개체 이동 위치를 확인하세요.")
            shape.left += round(dx*deck.slide_width)
            shape.top += round(dy*deck.slide_height)
        else:
            if operation in ("color", "highlight") and not re.fullmatch("[0-9A-Fa-f]{6}", value):
                raise ValueError("텍스트 색상을 확인하세요.")
            if operation == "size" and not 6 <= value <= 120:
                raise ValueError("글자 크기는 6~120pt까지 설정할 수 있습니다.")
            if operation == "font":
                value = valid_text(value, 100).strip()
                if not value:
                    raise ValueError("글꼴 이름을 입력하세요.")
            format_text(frame_at(shape, target), operation, value, selection)
        return index, target
