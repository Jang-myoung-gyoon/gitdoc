"""Text and paragraph commands for the legacy Word canvas working copy."""

from copy import deepcopy
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree

from editing import (WORD, XML_SPACE, format_block, office_blocks, office_run_text, open_package, parse_part,
                     replace_run_span, rewrite_package, split_selected_word_runs, valid_text)

W = f"{{{WORD}}}"
CHARACTER_MARKS = {"bold": "b", "italic": "i", "underline": "u", "strike": "strike"}
CHARACTER = {*CHARACTER_MARKS, "font", "size", "color", "word_highlight", "word_script", "word_clear"}
HIGHLIGHTS = ("yellow", "green", "cyan", "magenta", "blue", "red", "none")
SCRIPTS = ("superscript", "subscript", "baseline")
# CT_PPr order matters when a paragraph already contains unrelated native properties.
PARAGRAPH_ORDER = ("pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr",
                   "widowControl", "numPr", "suppressLineNumbers", "pBdr", "shd", "tabs",
                   "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
                   "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing",
                   "ind", "contextualSpacing", "mirrorIndents", "suppressOverlap", "jc",
                   "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl", "divId",
                   "cnfStyle", "rPr", "sectPr", "pPrChange")
FLOW = {"keep_next": "keepNext", "keep_lines": "keepLines", "widow_control": "widowControl"}
MEASURES = {
    "space_before": ("spacing", "before", 0, 72),
    "space_after": ("spacing", "after", 0, 72),
    "left_indent": ("ind", "left", 0, 288),
    "right_indent": ("ind", "right", 0, 288),
    "first_line": ("ind", "firstLine", -144, 144),
}
PARAGRAPH = {"word_paragraph", "word_style", "word_style_define", "word_list", "align"}
EXISTING_FORMATS = {"bold", "italic", "underline", "color", "align", "font", "size"}
PASTE_FORMAT = "word_paste_format"
NUMBERING = "word/numbering.xml"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
PKG_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
DIRECT_FORMAT = {
    "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline",
    "shadow", "emboss", "imprint", "color", "spacing", "w", "kern", "position", "sz", "szCs",
    "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign",
}
DIRECT_TAGS = {W + name for name in DIRECT_FORMAT}
NUMBERING_ORDER = ("ilvl", "numId", "numberingChange", "ins")


def property_node(parent, name, order=()):
    node = parent.find(W + name)
    if node is None:
        node = etree.Element(W + name)
        after = set(order[order.index(name) + 1:]) if name in order else set()
        index = next((index for index, child in enumerate(parent) if child.tag in
                      {W + entry for entry in after}), len(parent))
        parent.insert(index, node)
    return node


def boolean(node):
    return node.get(W + "val", "1") not in ("0", "false", "off", "none")


def validate_range(selection, text, *, required=False, allow_caret=False):
    if selection is None and not required:
        return 0, len(text)
    if (not isinstance(selection, list) or len(selection) != 2
            or any(type(index) is not int for index in selection)
            or not 0 <= selection[0] <= selection[1] <= len(text)
            or (not allow_caret and selection[0] == selection[1])):
        raise ValueError("적용할 글자 범위를 다시 선택하세요.")
    return tuple(selection)


def body_block(archive, identity, *, body_only=True):
    block = next((item for item in office_blocks(archive, "docx") if item[0] == identity), None)
    if block is None or (body_only and block[2] != "word/document.xml"):
        raise ValueError("편집할 Word 본문 문단을 다시 선택하세요.")
    return block


def style_catalog(archive):
    if "word/styles.xml" not in archive.namelist():
        return None, {}
    root = parse_part(archive, "word/styles.xml")
    return root, {node.get(W + "styleId"): node for node in root.findall(W + "style")
                  if node.get(W + "styleId")}


def presentation_catalog(data, locations):
    with open_package(data) as archive:
        _, styles = style_catalog(archive)
        choices = [{"id": key, "name": node.get(W + "val")} for key, style in styles.items()
                   if style.get(W + "type") == "paragraph" and style.find(W + "semiHidden") is None
                   and (node := style.find(W + "name")) is not None and node.get(W + "val")]
        visible = {item["id"]: item["text"] for items in locations for item in items}
        headings = []
        seen = set()
        for identity, _, path, _, _, paragraph, _ in office_blocks(archive, "docx"):
            if path != "word/document.xml" or paragraph.getparent().tag != W + "body" or paragraph in seen:
                continue
            seen.add(paragraph)
            if identity not in visible:
                continue
            props = paragraph.find(W + "pPr")
            if props is None:
                continue
            level = props.find(W + "outlineLvl")
            if level is None and (style := props.find(W + "pStyle")) is not None:
                level = next((node for entry in chain(styles, style.get(W + "val"))
                              if (node := entry.find(f"{W}pPr/{W}outlineLvl")) is not None), None)
            if level is not None and (depth := level.get(W + "val")) in tuple(map(str, range(9))):
                title = visible[identity]
                headings.append({"id": identity, "level": int(depth) + 1, "text": title[:180]})
        return choices, headings


def default_paragraph_style(styles):
    default = next((style for style in styles.values() if style.get(W + "type") == "paragraph"
                    and style.get(W + "default") in ("1", "true", "on")), None)
    if default is None:
        # Some DOC importers convey Word's Normal style ID without setting w:default.
        normal = styles.get("Normal")
        if normal is not None and normal.get(W + "type") == "paragraph":
            default = normal
    return default


def apply_defaults(data, value):
    option = value.get("property")
    with open_package(data) as archive:
        root, styles = style_catalog(archive)
        default = default_paragraph_style(styles)
        if default is None:
            raise ValueError("문서의 기본 문단 스타일을 확인할 수 없습니다.")
        order = ("pPr", "rPr", "tblPr", "trPr", "tcPr")
        if option == "font":
            font = value.get("value")
            if not isinstance(font, str) or not (font := valid_text(font.strip(), 120)):
                raise ValueError("문서 기본 글꼴 이름을 확인하세요.")
            props = property_node(default, "rPr", order)
            fonts = property_node(props, "rFonts")
            for key in tuple(fonts.attrib):
                if key.lower().endswith("theme"):
                    del fonts.attrib[key]
            fonts.attrib.update({W + script: font for script in ("ascii", "hAnsi", "eastAsia", "cs")})
        elif option in ("space_before", "space_after", "line_spacing"):
            paragraph_format(property_node(default, "pPr", order), option, value.get("value"))
        else:
            raise ValueError("문서 기본 간격 또는 글꼴을 선택하세요.")
        return rewrite_package(archive, {"word/styles.xml": root})


def chain(styles, key):
    visited = set()
    while key in styles and key not in visited:
        visited.add(key)
        style = styles[key]
        yield style
        base = style.find(W + "basedOn")
        key = base.get(W + "val") if base is not None else None


def inherited_run_styles(roots, styles, paragraph, run):
    para_style = paragraph.find(f"{W}pPr/{W}pStyle")
    default = default_paragraph_style(styles)
    char_style = (run.find(f"{W}rPr/{W}rStyle") if run is not None
                  else paragraph.find(f"{W}pPr/{W}rPr/{W}rStyle"))
    default_char = next((style.get(W + "styleId") for style in styles.values()
                         if style.get(W + "type") == "character" and style.get(W + "default") in ("1", "true")), None)
    yield from chain(styles, char_style.get(W + "val") if char_style is not None else default_char)
    style = para_style if para_style is not None else default
    if style is not None:
        yield from chain(styles, style.get(W + ("val" if para_style is not None else "styleId")))
    defaults = roots.find(f"{W}docDefaults/{W}rPrDefault") if roots is not None else None
    if defaults is not None:
        yield defaults


def active_mark(roots, styles, paragraph, run, mark):
    direct = run.find(f"{W}rPr/{W}{mark}") if run is not None else paragraph.find(f"{W}pPr/{W}rPr/{W}{mark}")
    if mark == "vertAlign" and direct is not None:
        return direct.get(W + "val", "baseline")
    if direct is not None:
        return boolean(direct)
    inherited = inherited_run_styles(roots, styles, paragraph, run)
    if mark == "vertAlign":
        return next((prop.get(W + "val", "baseline") for style in inherited
                     if (prop := style.find(f"{W}rPr/{W}{mark}")) is not None), "baseline")
    if mark == "u":
        return next((boolean(prop) for style in inherited
                     if (prop := style.find(f"{W}rPr/{W}{mark}")) is not None), False)
    # Bold, italic and strike are toggle properties in style definitions.
    return bool(sum(boolean(prop) for style in inherited
                    if (prop := style.find(f"{W}rPr/{W}{mark}")) is not None) % 2)


def mark_spans(roots, styles, paragraph, runs):
    def mask(run):
        result = 0
        for bit, mark in enumerate(CHARACTER_MARKS.values()):
            if active_mark(roots, styles, paragraph, run, mark) or (
                    mark == "strike" and active_mark(roots, styles, paragraph, run, "dstrike")):
                result |= 1 << bit
        script = active_mark(roots, styles, paragraph, run, "vertAlign")
        return result | {"superscript": 16, "subscript": 32}.get(script, 0)

    spans, offset = [], 0
    for content in runs:
        if value := office_run_text(content):
            active = mask(content.getparent())
            if not spans or spans[-1][1] != active:
                spans.append((offset, active))
            offset += len(value)
    return spans or [(0, mask(paragraph.find(W + "r")))]


def size_spans(roots, styles, paragraph, runs):
    def points(run):
        direct = run if run is not None else paragraph.find(W + "pPr")
        prop = direct.find(f"{W}rPr/{W}sz") if direct is not None else None
        if prop is None:
            prop = next((size for style in inherited_run_styles(roots, styles, paragraph, run)
                         if (size := style.find(f"{W}rPr/{W}sz")) is not None), None)
        value = prop.get(W + "val", "") if prop is not None else ""
        return int(value) / 2 if value.isascii() and value.isdecimal() and len(value) <= 5 and int(value) else None

    spans, offset = [], 0
    for content in runs:
        if value := office_run_text(content):
            size = points(content.getparent())
            if not spans or spans[-1][1] != size:
                spans.append((offset, size))
            offset += len(value)
    return spans or [(0, points(paragraph.find(W + "r")))]



def character_format(archive, paragraph, runs, operation, value, selection):
    original = "".join(run.text for run in runs)
    span = validate_range(selection, original, allow_caret=operation in EXISTING_FORMATS)
    if span[0] == span[1]:
        span = 0, len(original)
    if span != (0, len(original)):
        _, runs = split_selected_word_runs(W, runs, span)
    if operation == "color" and (not isinstance(value, str) or len(value) != 6
                                 or any(char not in "0123456789abcdefABCDEF" for char in value)):
        raise ValueError("글자 색을 확인하세요.")
    if operation in CHARACTER_MARKS:
        mark = CHARACTER_MARKS[operation]
        root, styles = style_catalog(archive)
        enabled = value if type(value) is bool else not all(
            active_mark(root, styles, paragraph, node.getparent(), mark) for node in runs)
        if operation == "strike" and type(value) is bool:
            format_block(W, paragraph, runs, {"strike": enabled})
            return
        if operation != "strike":
            format_block(W, paragraph, runs, {operation: enabled})
            return
        value = "1" if enabled else "0"
    elif operation in ("font", "size", "color"):
        format_block(W, paragraph, runs, {operation: value})
        return
    elif operation == "word_highlight" and value in HIGHLIGHTS:
        mark = "highlight"
    elif operation == "word_script" and value in SCRIPTS:
        mark = "vertAlign"
    elif operation != "word_clear":
        raise ValueError("지원하는 글자 서식을 선택하세요.")

    for content in runs:
        run = content.getparent()
        props = run.find(W + "rPr")
        if operation == "word_clear":
            if props is not None:
                for child in list(props):
                    if child.tag in DIRECT_TAGS:
                        props.remove(child)
        else:
            if props is None:
                props = etree.Element(W + "rPr")
                run.insert(0, props)
            property_node(props, mark).set(W + "val", value)


def paragraph_format(props, option, value):
    if option == "direction" and value in ("ltr", "rtl"):
        property_node(props, "bidi", PARAGRAPH_ORDER).set(W + "val", "1" if value == "rtl" else "0")
    elif option in MEASURES:
        node, attribute, minimum, maximum = MEASURES[option]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("문단 값의 단위와 범위를 확인하세요.")
        prop = property_node(props, node, PARAGRAPH_ORDER)
        if option == "first_line":
            for key in ("firstLine", "hanging", "firstLineChars", "hangingChars"):
                prop.attrib.pop(W + key, None)
            attribute = "hanging" if value < 0 else "firstLine"
        elif node == "spacing":
            for suffix in ("Lines", "Autospacing"):
                prop.attrib.pop(W + attribute + suffix, None)
        else:
            # start/end and character-based indent can override the legacy point values.
            for alias in (attribute, "start" if attribute == "left" else "end"):
                prop.attrib.pop(W + alias, None)
                prop.attrib.pop(W + alias + "Chars", None)
        prop.set(W + attribute, str(abs(value) * 20))
    elif option == "right_tab" and type(value) is int and value in (72, 144, 216):
        tabs = property_node(props, "tabs", PARAGRAPH_ORDER)
        position = value * 20
        tab = next((child for child in tabs if child.get(W + "pos") == str(position)), None)
        if tab is None:
            tab = etree.Element(W + "tab", {W + "pos": str(position)})
            at = next((index for index, child in enumerate(tabs)
                       if int(child.get(W + "pos", "0")) > position), len(tabs))
            tabs.insert(at, tab)
        tab.set(W + "val", "right")
        tab.attrib.pop(W + "leader", None)
    elif option == "line_spacing" and type(value) is int and value in (240, 360, 480):
        property_node(props, "spacing", PARAGRAPH_ORDER).attrib.update(
            {W + "line": str(value), W + "lineRule": "auto"})
    elif option in FLOW and type(value) is bool:
        property_node(props, FLOW[option], PARAGRAPH_ORDER).set(W + "val", str(int(value)))
    elif option == "bottom_border" and type(value) is bool:
        borders = property_node(props, "pBdr", PARAGRAPH_ORDER)
        border = property_node(borders, "bottom", ("top", "left", "bottom", "right", "between", "bar"))
        border.attrib.clear()
        border.attrib.update({W + "val": "single", W + "sz": "4", W + "space": "1", W + "color": "auto"}
                             if value else {W + "val": "nil"})
    elif option == "shading" and value in ("FFF2CC", "DDEBF7", "clear"):
        shading = property_node(props, "shd", PARAGRAPH_ORDER)
        shading.attrib.clear()
        shading.attrib.update({W + "val": "clear", W + "fill": "auto" if value == "clear" else value})
    else:
        raise ValueError("지원하는 문단 서식을 선택하세요.")


def numbering_package(archive):
    if NUMBERING in archive.namelist():
        return parse_part(archive, NUMBERING), {}
    rel_path = "word/_rels/document.xml.rels"
    rels = parse_part(archive, rel_path)
    types = parse_part(archive, "[Content_Types].xml")
    rel_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering"
    if any(rel.get("Type") == rel_type for rel in rels):
        raise ValueError("문서의 번호 정의 경로를 확인할 수 없습니다.")
    ids = {rel.get("Id") for rel in rels}
    identity = 1
    while f"rId{identity}" in ids:
        identity += 1
    etree.SubElement(rels, PKG_REL + "Relationship", Id=f"rId{identity}",
                     Type=rel_type, Target="numbering.xml")
    etree.SubElement(types, PKG_TYPES + "Override", PartName="/" + NUMBERING,
                     ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml")
    root = etree.Element(W + "numbering", nsmap={"w": WORD})
    return root, {rel_path: rels, "[Content_Types].xml": types}


def top_level_definition(paragraph, nums, definitions):
    if paragraph is None or paragraph.tag != W + "p":
        return None
    numbering = paragraph.find(f"{W}pPr/{W}numPr")
    if numbering is None:
        return None
    level = numbering.find(W + "ilvl")
    entry = numbering.find(W + "numId")
    if entry is None or (level is not None and level.get(W + "val") != "0"):
        return None
    num = nums.get(entry.get(W + "val"))
    if num is None or (reference := num.find(W + "abstractNumId")) is None:
        return None
    definition = definitions.get(reference.get(W + "val"))
    if definition is None:
        return None
    # LibreOffice can expand single-level DOC rules to nine level definitions
    # without writing multiLevelType. The paragraph's own ilvl is the anchor.
    fmt = definition.find(f"{W}lvl[@{W}ilvl='0']/{W}numFmt")
    if fmt is not None:
        return entry.get(W + "val"), reference.get(W + "val"), fmt.get(W + "val")
    return None


def paragraph_list(archive, paragraph, props, value):
    if value == "remove":
        numbering = property_node(props, "numPr", PARAGRAPH_ORDER)
        if (level := numbering.find(W + "ilvl")) is not None:
            numbering.remove(level)
        property_node(numbering, "numId", NUMBERING_ORDER).set(W + "val", "0")
        return {}
    if value not in ("bullet", "decimal", "restart"):
        raise ValueError("지원하는 목록 종류를 선택하세요.")
    root, updates = numbering_package(archive)
    definitions = {node.get(W + "abstractNumId"): node for node in root.findall(W + "abstractNum")}
    nums = {node.get(W + "numId"): node for node in root.findall(W + "num")}
    current = top_level_definition(paragraph, nums, definitions)
    previous = top_level_definition(paragraph.getprevious(), nums, definitions)
    if value == "restart" and (current is None or current[2] != "decimal"):
        raise ValueError("한 수준의 번호 매기기 목록을 선택하세요.")
    if value != "restart" and previous is not None and previous[2] == value:
        set_list_level(props, previous[0])
        return {}
    if value != "restart" and current is not None and current[2] == value:
        return {}

    abstract_id = str(max(map(int, definitions), default=-1) + 1)
    if value == "restart":
        # The DOC filter can attach a startOverride only to the first item and
        # start the following item over again. A separate definition keeps one list.
        definition = deepcopy(definitions[current[1]])
        definition.set(W + "abstractNumId", abstract_id)
        property_node(definition.find(f"{W}lvl[@{W}ilvl='0']"), "start", ("start", "numFmt")).set(W + "val", "1")
    else:
        definition = etree.Element(W + "abstractNum", {W + "abstractNumId": abstract_id})
        etree.SubElement(definition, W + "multiLevelType", {W + "val": "singleLevel"})
        level = etree.SubElement(definition, W + "lvl", {W + "ilvl": "0"})
        for tag, attr in (("start", "1"), ("numFmt", value), ("lvlText", "•" if value == "bullet" else "%1."),
                          ("lvlJc", "left")):
            etree.SubElement(level, W + tag, {W + "val": attr})
        etree.SubElement(etree.SubElement(level, W + "pPr"), W + "ind",
                         {W + "left": "360", W + "hanging": "360"})
    nsids = {node.get(W + "val") for item in definitions.values() for node in item.findall(W + "nsid")}
    nsid = int(abstract_id)
    while f"{nsid:08X}" in nsids:
        nsid += 1
    property_node(definition, "nsid", ("nsid", "multiLevelType", "tmpl", "name", "lvl")).set(W + "val", f"{nsid:08X}")
    first_num = next(iter(nums.values()), None)
    tail = root.find(W + "numIdMacAtCleanup")
    successor = first_num if first_num is not None else tail
    root.insert(root.index(successor) if successor is not None else len(root), definition)
    num_id = str(max(map(int, nums), default=0) + 1)
    num = etree.Element(W + "num", {W + "numId": num_id})
    tail = root.find(W + "numIdMacAtCleanup")
    root.insert(root.index(tail) if tail is not None else len(root), num)
    etree.SubElement(num, W + "abstractNumId", {W + "val": abstract_id})
    if value == "restart":
        # Move the contiguous remainder of the old list to the new instance.
        following = paragraph.getnext()
        while following is not None:
            if following.tag != W + "p":
                break
            reference = following.find(f"{W}pPr/{W}numPr/{W}numId")
            if reference is None or reference.get(W + "val") != current[0]:
                break
            if top_level_definition(following, nums, definitions) is None:
                raise ValueError("하위 수준 항목이 이어지는 목록은 다시 시작할 수 없습니다.")
            set_list_level(following.find(W + "pPr"), num_id)
            following = following.getnext()
    set_list_level(props, num_id)
    return {NUMBERING: root, **updates}


def set_list_level(props, num_id):
    numbering = property_node(props, "numPr", PARAGRAPH_ORDER)
    property_node(numbering, "ilvl", NUMBERING_ORDER).set(W + "val", "0")
    property_node(numbering, "numId", NUMBERING_ORDER).set(W + "val", num_id)


def write_parts(archive, parts):
    output = rewrite_package(archive, parts)
    if NUMBERING not in parts or NUMBERING in archive.namelist():
        return output
    buffer = BytesIO(output)
    with ZipFile(buffer, "a", compression=ZIP_DEFLATED) as package:
        package.writestr(NUMBERING, etree.tostring(parts[NUMBERING], encoding="UTF-8", xml_declaration=True))
    return buffer.getvalue()


def copy_format(data, identity, selection):
    with open_package(data) as archive:
        _, _, _, _, _, _, runs = body_block(archive, identity)
        first, last = validate_range(selection, "".join(run.text for run in runs), required=True)
        _, selected = split_selected_word_runs(W, runs, (first, last))
        formats = []
        for content in selected:
            props = content.getparent().find(W + "rPr")
            formats.append({child.tag: (dict(child.attrib), child) for child in props
                            if child.tag in DIRECT_TAGS} if props is not None else {})
        if any({key: item[0] for key, item in style.items()} !=
               {key: item[0] for key, item in formats[0].items()} for style in formats):
            raise ValueError("같은 직접 서식이 적용된 글자 범위를 선택하세요.")
        return [deepcopy(item[1]) for item in formats[0].values()]


def paste_format(runs, selection, copied):
    if copied is None:
        raise ValueError("먼저 글자 서식을 복사하세요.")
    first, last = validate_range(selection, "".join(run.text for run in runs), required=True)
    _, selected = split_selected_word_runs(W, runs, (first, last))
    for content in selected:
        run = content.getparent()
        props = run.find(W + "rPr")
        if props is None:
            props = etree.Element(W + "rPr")
            run.insert(0, props)
        for child in list(props):
            if child.tag in DIRECT_TAGS:
                props.remove(child)
        change = props.find(W + "rPrChange")
        at = props.index(change) if change is not None else len(props)
        props[at:at] = [deepcopy(node) for node in copied]


STYLE_PRESENTATION = {W + name for name in (
    "keepNext", "keepLines", "widowControl", "pBdr", "shd", "tabs", "bidi", "spacing", "ind", "jc", "outlineLvl",
)}


def define_paragraph_style(archive, props, value):
    name = valid_text(value.get("name", ""), 60).strip()
    mode = value.get("mode")
    if not name or mode not in ("create", "update"):
        raise ValueError("문단 스타일 이름과 작업을 확인하세요.")
    root, styles = style_catalog(archive)
    if root is None:
        raise ValueError("이 문서의 스타일 정의를 확인할 수 없습니다.")
    existing = next((style for style in styles.values()
                     if (node := style.find(W + "name")) is not None
                     and node.get(W + "val", "").casefold() == name.casefold()), None)
    if mode == "create":
        if existing is not None:
            raise ValueError("이미 등록된 문단 스타일 이름입니다.")
        counter = 1
        while (identity := f"GitDocParagraph{counter}") in styles:
            counter += 1
        style = etree.SubElement(root, W + "style", {W + "type": "paragraph",
                                                     W + "customStyle": "1", W + "styleId": identity})
        etree.SubElement(style, W + "name", {W + "val": name})
        base = props.find(W + "pStyle")
        if base is None and (default := default_paragraph_style(styles)) is not None:
            base_id = default.get(W + "styleId")
        else:
            base_id = base.get(W + "val") if base is not None else None
        if base_id in styles:
            etree.SubElement(style, W + "basedOn", {W + "val": base_id})
        etree.SubElement(style, W + "qFormat")
    else:
        if existing is None or existing.get(W + "type") != "paragraph":
            raise ValueError("문서에 있는 문단 스타일 이름을 입력하세요.")
        style = existing
        identity = style.get(W + "styleId")
    overrides = [child for child in props if child.tag in STYLE_PRESENTATION]
    if not overrides and mode == "update":
        raise ValueError("현재 문단에 옮길 직접 문단 서식이 없습니다.")
    dest = property_node(style, "pPr", ("pPr", "rPr", "tblPr", "trPr", "tcPr"))
    for child in overrides:
        target = property_node(dest, etree.QName(child).localname, PARAGRAPH_ORDER)
        target.attrib.update(child.attrib)
        if len(child):
            target[:] = [deepcopy(entry) for entry in child]
        props.remove(child)
    property_node(props, "pStyle", PARAGRAPH_ORDER).set(W + "val", identity)
    return {"word/styles.xml": root}


def apply_format(data, identity, operation, value, selection, copied=None):
    with open_package(data) as archive:
        _, _, path, root, _, paragraph, runs = body_block(
            archive, identity, body_only=operation not in EXISTING_FORMATS)
        parts = {path: root}
        if operation in CHARACTER:
            character_format(archive, paragraph, runs, operation, value, selection)
        elif operation == PASTE_FORMAT:
            paste_format(runs, selection, copied)
        else:
            props = paragraph.find(W + "pPr")
            if props is None:
                props = etree.Element(W + "pPr")
                paragraph.insert(0, props)
            if operation == "align" and value in ("left", "center", "right", "justify"):
                property_node(props, "jc", PARAGRAPH_ORDER).set(W + "val", "both" if value == "justify" else value)
            elif operation == "word_style":
                _, styles = style_catalog(archive)
                if not isinstance(value, str) or value not in styles or styles[value].get(W + "type") != "paragraph":
                    raise ValueError("문서에 있는 문단 스타일을 선택하세요.")
                property_node(props, "pStyle", PARAGRAPH_ORDER).set(W + "val", value)
            elif operation == "word_paragraph":
                paragraph_format(props, value.get("property"), value.get("value"))
            elif operation == "word_style_define":
                parts.update(define_paragraph_style(archive, props, value))
            elif operation == "word_list":
                parts.update(paragraph_list(archive, paragraph, props, value))
            else:
                raise ValueError("지원하는 문단 서식을 선택하세요.")
        return write_parts(archive, parts)


def change_case(data, identity, selection, mode):
    if mode not in ("upper", "lower"):
        raise ValueError("대소문자 변환 방식을 선택하세요.")
    transform = str.upper if mode == "upper" else str.lower
    with open_package(data) as archive:
        _, _, path, root, _, _, runs = body_block(archive, identity)
        text = "".join(run.text for run in runs)
        first, last = validate_range(selection, text, required=True)
        selected = text[first:last]
        changed = transform(selected)
        complete = valid_text(text[:first] + changed + text[last:], 20000)
        span = [first, first + len(changed)]
        if changed == selected:
            return data, span, complete
        _, fragments = split_selected_word_runs(W, runs, (first, last))
        offset = 0
        for fragment in fragments:
            # Context affects which Greek sigma lowercasing produces, but not its length.
            end = offset + len(transform(fragment.text))
            fragment.text = changed[offset:end]
            offset = end
        return rewrite_package(archive, {path: root}), span, complete


def replace_current(data, identity, selection, value):
    query = valid_text(value.get("find", ""), 300)
    replacement = valid_text(value.get("replacement", ""), 2000)
    with open_package(data) as archive:
        _, _, path, root, _, _, runs = body_block(archive, identity)
        text = "".join(run.text for run in runs)
        first, last = validate_range(selection, text, required=True)
        if not query or query == replacement or text[first:last] != query:
            raise ValueError("찾은 일치 범위를 다시 선택하세요.")
        starts = [0]
        for run in runs:
            starts.append(starts[-1] + len(run.text))
        replace_run_span(runs, starts, first, last, replacement)
        for run in runs:
            if run.text and run.text.strip() != run.text:
                run.set(XML_SPACE, "preserve")
        return rewrite_package(archive, {path: root}), [first, first + len(replacement)], text[:first] + replacement + text[last:]


def copy_text(data, identity, selection):
    with open_package(data) as archive:
        _, _, _, _, _, paragraph, runs = body_block(archive, identity)
        start, end = validate_range(selection, "".join(run.text for run in runs), required=True)
        _, selected = split_selected_word_runs(W, runs, (start, end))
        items = []
        last_link = None
        for node in selected:
            run = node.getparent()
            parent = run.getparent()
            if parent is not paragraph and (parent.tag != W + "hyperlink" or parent.getparent() is not paragraph):
                raise ValueError("일반 본문과 하이퍼링크의 글자만 서식과 함께 복사할 수 있습니다.")
            piece = etree.Element(W + "r")
            if (props := run.find(W + "rPr")) is not None:
                props = deepcopy(props)
                if (change := props.find(W + "rPrChange")) is not None:
                    props.remove(change)
                piece.append(props)
            piece.append(deepcopy(node))
            if parent is paragraph:
                items.append(piece)
                last_link = None
            else:
                if parent is not last_link:
                    items.append(etree.Element(W + "hyperlink", dict(parent.attrib)))
                    last_link = parent
                items[-1].append(piece)
        return items


def paste_text(data, identity, selection, copied, mode):
    if copied is None or mode not in ("source", "merge", "text"):
        raise ValueError("먼저 서식과 함께 복사할 글자를 선택하세요.")
    with open_package(data) as archive:
        _, _, path, root, _, paragraph, runs = body_block(archive, identity)
        original = "".join(run.text for run in runs)
        start, end = validate_range(selection, original, required=True, allow_caret=True)
        after = start == end == len(original)
        span = (start, end) if start < end else (start - 1, start) if after else (start, start + 1)
        _, selected = split_selected_word_runs(W, runs, span)
        fragments = [node.getparent() for node in selected]
        if any(run.getparent() is not paragraph for run in fragments):
            raise ValueError("링크나 다른 개체가 걸치지 않는 본문 위치를 선택하세요.")
        anchor = fragments[0]
        destination = anchor.find(W + "rPr")
        items = deepcopy(copied)
        pasted = "".join(node.text for item in items for node in item.iter(W + "t"))
        complete = valid_text(original[:start] + pasted + original[end:], 20000)
        if mode == "text":
            run = etree.Element(W + "r")
            if destination is not None:
                props = deepcopy(destination)
                if (change := props.find(W + "rPrChange")) is not None:
                    props.remove(change)
                run.append(props)
            etree.SubElement(run, W + "t", {XML_SPACE: "preserve"}).text = pasted
            items = [run]
        elif mode == "merge":
            emphasis = {W + name for name in ("b", "i", "bCs", "iCs", "u", "strike", "vertAlign")}
            for item in items:
                for run in item.iter(W + "r"):
                    source = run.find(W + "rPr")
                    merged = etree.Element(W + "rPr")
                    if destination is not None:
                        merged.extend(deepcopy(child) for child in destination if child.tag != W + "rPrChange")
                    if source is not None:
                        for child in source:
                            if child.tag in emphasis:
                                found = merged.find(child.tag)
                                if found is not None:
                                    merged.remove(found)
                                merged.append(deepcopy(child))
                        run.remove(source)
                    if len(merged):
                        run.insert(0, merged)
        location = paragraph.index(anchor) + int(after)
        paragraph[location:location] = items
        if start < end:
            for run in fragments:
                paragraph.remove(run)
        return rewrite_package(archive, {path: root}), [start, start + len(pasted)], complete
