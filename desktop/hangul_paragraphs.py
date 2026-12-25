"""Verify paragraph splits and edits around existing HWPX line breaks."""

import re
from copy import deepcopy

from lxml import etree

from desktop.document_objects import HANGUL
from desktop.hangul_format import HEADER, HH, set_text_with_breaks
from editing import open_package, parse_part, rewrite_package

BREAK_TARGET = "문단을 나눌 본문 위치를 다시 선택하세요."
BREAK_UNSUPPORTED = "이 한글 문단은 Enter로 나눌 수 없습니다. Shift+Enter로 줄을 바꾸세요."
BREAK_MISMATCH = "문단 나누기 결과에서 본문과 서식을 확인할 수 없어 변경을 적용하지 않았습니다."
SOFT_BREAK_MISMATCH = "한글 문단의 기존 줄바꿈과 글자 서식을 확인할 수 없습니다."
SECTION = re.compile(r"Contents/section(\d+)\.xml")
CHARACTER_EFFECTS = {HH + name for name in ("bold", "italic", "underline")}


def style_signature(node, *, independent_effects=CHARACTER_EFFECTS):
    """Compare header properties by content. Binary HWP can renumber their IDs."""
    if node is None:
        return None
    attributes = tuple(sorted((key, value) for key, value in node.attrib.items() if key != "id"))
    children = [style_signature(child, independent_effects=independent_effects) for child in node]
    if node.tag == HH + "charPr":
        effects = [index for index, child in enumerate(node) if child.tag in independent_effects]
        if (effects and effects[-1] - effects[0] + 1 == len(effects)
                and len({node[index].tag for index in effects}) == len(effects)):
            children[effects[0]:effects[-1] + 1] = sorted(children[index] for index in effects)
    return node.tag, attributes, (node.text or "").strip(), tuple(children)


def node_text(node):
    # Same caret units as the saved paragraph text: a line break is one character.
    return (node.text or "") + "".join(
        ("\n" if child.tag == HANGUL + "lineBreak" else "")
        + "".join(child.itertext(with_tail=False)) + (child.tail or "")
        for child in node
    )


def plain_paragraph(paragraph):
    """Text runs whose caret offsets equal the engine's character offsets."""
    return all(child.tag == HANGUL + "lineBreak"
               for node in paragraph.iter(HANGUL + "t") for child in node)


def soft_break_paragraph(root, paragraph):
    """Return the source node and styled scalars when its text axis has only soft breaks."""
    items = root.findall(HANGUL + "p")
    if not 0 <= paragraph < len(items):
        raise ValueError(BREAK_TARGET)
    target = items[paragraph]
    characters = []
    for run in target:
        if run.tag == HANGUL + "linesegarray":
            if any(segment.tag != HANGUL + "lineseg" or len(segment) for segment in run):
                raise ValueError(SOFT_BREAK_MISMATCH)
            continue
        if run.tag != HANGUL + "run" or set(run.attrib) != {"charPrIDRef"}:
            raise ValueError(SOFT_BREAK_MISMATCH)
        style = run.get("charPrIDRef")
        for node in run:
            if node.tag != HANGUL + "t" or node.attrib or any(
                br.tag != HANGUL + "lineBreak" or br.attrib or br.text or len(br) for br in node
            ):
                raise ValueError(SOFT_BREAK_MISMATCH)
            if any("\n" in value for value in (node.text or "", *(br.tail or "" for br in node))):
                raise ValueError(SOFT_BREAK_MISMATCH)
            characters.extend((char, style) for char in node_text(node))
    return target, characters


def has_plain_soft_breaks(data, section, paragraph, original):
    with open_package(data) as archive:
        _, characters = soft_break_paragraph(parse_part(archive, f"Contents/section{section}.xml"), paragraph)
    return "\n" in original and "".join(char for char, _ in characters) == original


def soft_break_checkpoint(source, exported, section, paragraph, first, last, inserted):
    """Keep source parts and siblings; copy the engine's verified edit and line layout."""
    path = f"Contents/section{section}.xml"
    with open_package(source) as original, open_package(exported) as edited:
        root = parse_part(original, path)
        old, before = soft_break_paragraph(root, paragraph)
        new, after = soft_break_paragraph(parse_part(edited, path), paragraph)
        end = first + len(inserted)
        if not 0 <= first <= last <= len(before) or any(char == "\n" for char, _ in before[first:last]):
            raise ValueError(SOFT_BREAK_MISMATCH)
        neighboring_styles = {before[at][1] for at in (first - 1, last) if 0 <= at < len(before)}
        if (after[:first] != before[:first] or after[end:] != before[last:]
                or "".join(char for char, _ in after[first:end]) != inserted
                or any(style not in neighboring_styles for _, style in after[first:end])
                or any(old.get(key) != new.get(key) for key in ("paraPrIDRef", "styleIDRef"))):
            raise ValueError(SOFT_BREAK_MISMATCH)
        old[:] = list(new)
        return rewrite_package(original, {path: root})


def blank_paragraph(paragraph):
    """An empty body paragraph without section, list or object controls."""
    if any(child.tag not in (HANGUL + "run", HANGUL + "linesegarray") for child in paragraph):
        return False
    return all(node.tag == HANGUL + "t" and len(node) == 0 and not node.text
               for run in paragraph.findall(HANGUL + "run") for node in run)


def sections(data):
    with open_package(data) as archive:
        header = parse_part(archive, HEADER)
        roots = {int(match[1]): parse_part(archive, path) for path in archive.namelist()
                 if (match := SECTION.fullmatch(path))}
    return header, roots


def blank_paragraphs(data):
    _, roots = sections(data)
    return {(section, index) for section, root in roots.items()
            for index, paragraph in enumerate(root.findall(HANGUL + "p")) if blank_paragraph(paragraph)}


def section_structure(header, root):
    """Characters with their character style, controls and paragraph starts in source order."""
    characters = {node.get("id"): style_signature(node) for node in header.iter(HH + "charPr")}
    paragraphs = {node.get("id"): style_signature(node) for node in header.iter(HH + "paraPr")}
    chars, controls, starts = [], [], []
    for paragraph in root.findall(HANGUL + "p"):
        starts.append((len(chars), paragraphs.get(paragraph.get("paraPrIDRef")), paragraph.get("styleIDRef")))
        for run in paragraph.findall(HANGUL + "run"):
            style = characters.get(run.get("charPrIDRef"))
            for node in run:
                if node.tag == HANGUL + "t":
                    chars.extend((char, style) for char in node_text(node))
                else:
                    controls.append((len(chars), etree.QName(node).localname))
    return chars, controls, starts


def split_target(root, paragraph, start, end):
    """Validate the target before the engine changes the document."""
    items = root.findall(HANGUL + "p") if root is not None else []
    if not 0 <= paragraph < len(items):
        raise ValueError(BREAK_TARGET)
    node = items[paragraph]
    if not plain_paragraph(node):
        raise ValueError(BREAK_UNSUPPORTED)
    text = "".join(node_text(item) for run in node.findall(HANGUL + "run") for item in run.findall(HANGUL + "t"))
    if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(text):
        raise ValueError(BREAK_TARGET)
    return node, text


def split_plan(data, section, paragraph, caret):
    _, roots = sections(data)
    return split_target(roots.get(section), paragraph, caret, caret)[1]


def plain_hwpx_runs(target):
    """Keep section settings on the first paragraph and reject positioned controls."""
    seen_text = False
    for child in target:
        if child.tag == HANGUL + "linesegarray":
            continue
        if child.tag != HANGUL + "run" or len(child.attrib) != 1 or "charPrIDRef" not in child.attrib:
            raise ValueError(BREAK_UNSUPPORTED)
        for node in child:
            if node.tag == HANGUL + "t":
                if any(br.attrib or br.text or len(br) for br in node):
                    raise ValueError(BREAK_UNSUPPORTED)
                seen_text = True
            elif seen_text or not (node.tag == HANGUL + "secPr" or
                                  node.tag == HANGUL + "ctrl" and len(node) == 1
                                  and node[0].tag == HANGUL + "colPr"):
                raise ValueError(BREAK_UNSUPPORTED)
        yield child


def split_hwpx(data, section, paragraph, start, end, *, laid_out=None):
    """Split the source XML without round-tripping the HWPX package through rhwp."""
    part = f"Contents/section{section}.xml"
    with open_package(data) as archive:
        if part not in archive.namelist():
            raise ValueError(BREAK_TARGET)
        if any(name.lower().startswith("meta-inf/") and "signature" in name.lower()
               for name in archive.namelist()):
            raise ValueError(BREAK_UNSUPPORTED)
        root = parse_part(archive, part)
        target, text = split_target(root, paragraph, start, end)
        runs = list(plain_hwpx_runs(target))
        # Use a fresh paragraph ID. Existing IDs can be referenced by anchored content.
        used = {int(ident) for name in archive.namelist() if SECTION.fullmatch(name)
                for node in (root if name == part else parse_part(archive, name)).iter(HANGUL + "p")
                if (ident := node.get("id", "")).isascii() and ident.isdigit()}
        new_id = next((ident for ident in range(len(used) + 1) if ident not in used))
        following = target.makeelement(target.tag, attrib={**target.attrib, "id": str(new_id)})
        for flag in ("pageBreak", "columnBreak"):
            if flag in following.attrib:
                following.set(flag, "0")
        following.tail = target.tail
        target.addnext(following)
        layout_tag = HANGUL + "linesegarray"
        original_rows = target.findall(layout_tag)
        for layout in original_rows:
            target.remove(layout)

        offset = 0
        current_style = runs[0].get("charPrIDRef") if runs else "0"
        for run in runs:
            suffix = run.makeelement(run.tag, attrib=run.attrib)
            for node in run.findall(HANGUL + "t"):
                value = node_text(node)
                limit = offset + len(value)
                if offset <= start and (offset < limit or not offset):
                    current_style = run.get("charPrIDRef")
                if limit > start:
                    if offset >= end:
                        suffix.append(node)
                    else:
                        if limit > end:
                            remainder = deepcopy(node)
                            set_text_with_breaks(remainder, value[end - offset:])
                            suffix.append(remainder)
                        if offset < start:
                            set_text_with_breaks(node, value[:start - offset])
                        else:
                            run.remove(node)
                offset = limit
            if len(suffix):
                following.append(suffix)
            if not len(run) and not run.text:
                target.remove(run)

        for item, empty in ((target, start == 0), (following, end == len(text))):
            if empty and not item.findall(f"{HANGUL}run/{HANGUL}t"):
                run = etree.SubElement(item, HANGUL + "run", charPrIDRef=current_style)
                etree.SubElement(run, HANGUL + "t")
        if laid_out is not None:
            laid_out = verify_split(data, laid_out, section, paragraph, start, end=end)
            edited = root.findall(HANGUL + "p")
            reference = laid_out.findall(HANGUL + "p")
            for item, native in zip(edited[paragraph:paragraph + 2], reference[paragraph:paragraph + 2]):
                layout = native.find(layout_tag)
                if layout is not None:
                    item.append(deepcopy(layout))
            for item, native in zip(edited[paragraph + 2:], reference[paragraph + 2:]):
                old_rows = item.findall(f"{layout_tag}/{HANGUL}lineseg")
                new_rows = native.findall(f"{layout_tag}/{HANGUL}lineseg")
                # Only carry the new vertical positions of matching stored rows.
                if len(old_rows) == len(new_rows) and all(
                        {k: v for k, v in old.attrib.items() if k != "vertpos"}
                        == {k: v for k, v in new.attrib.items() if k != "vertpos"}
                        and new.get("vertpos") is not None for old, new in zip(old_rows, new_rows)):
                    for old, new in zip(old_rows, new_rows):
                        old.set("vertpos", new.get("vertpos"))
        elif start and len(original_rows) == 1:
            layout = original_rows[0]
            if start == end == len(text):
                target.append(layout)
            elif all(node.tag == HANGUL + "t" for run in runs for node in run):
                # For a plain paragraph the lineseg positions use the same UTF-16 axis.
                offsets = [row.get("textpos", "") for row in layout]
                if offsets and offsets[0] == "0" and all(value.isascii() and value.isdecimal() for value in offsets):
                    cut = len(text[:start].encode("utf-16-le")) // 2
                    layout[:] = [row for row, offset in zip(layout, offsets) if int(offset) < cut]
                    target.append(layout)
        result = rewrite_package(archive, {part: root})
    verify_split(data, result, section, paragraph, start, end=end)
    return result


def verify_split(before, after, section, paragraph, caret, *, end=None):
    """Check all surviving characters, styles, controls and paragraph boundaries."""
    old_header, old_roots = sections(before)
    new_header, new_roots = sections(after)
    if old_roots.keys() != new_roots.keys():
        raise ValueError(BREAK_MISMATCH)
    for number, root in old_roots.items():
        old = section_structure(old_header, root)
        new = section_structure(new_header, new_roots[number])
        if number != section:
            if old != new:
                raise ValueError(BREAK_MISMATCH)
            continue
        chars, controls, starts = old
        if not 0 <= paragraph < len(starts):
            raise ValueError(BREAK_MISMATCH)
        offset, paragraph_style, style = starts[paragraph]
        removed = 0 if end is None else end - caret
        cut = offset + caret
        expected = [*starts[:paragraph + 1], (cut, paragraph_style, style),
                    *((start - removed, prop, ref) for start, prop, ref in starts[paragraph + 1:])]
        if removed:
            chars = chars[:cut] + chars[cut + removed:]
            # Controls in the split target are restricted to the leading section settings.
            controls = [(position - removed if position >= cut + removed else position, kind)
                        for position, kind in controls]
        if new != (chars, controls, expected):
            raise ValueError(BREAK_MISMATCH)
    return new_roots[section]
