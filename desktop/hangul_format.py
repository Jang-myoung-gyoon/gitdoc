"""Apply Hangul paragraph and character formatting with copy-on-write properties."""

import re
from copy import deepcopy
from functools import lru_cache

from lxml import etree

from desktop.document_objects import HANGUL
from editing import open_package, parse_part, rewrite_package
from font_policy import editor_font_families

HEADER = "Contents/header.xml"
HH = "{http://www.hancom.co.kr/hwpml/2011/head}"
ALIGNMENTS = {"left": "LEFT", "center": "CENTER", "right": "RIGHT",
              "justify": "JUSTIFY", "distribute": "DISTRIBUTE"}
TOGGLES = {"bold": "bold", "italic": "italic", "underline": "underline", "strike": "strikeout"}
MARK_FLAGS = {"underline": "type", "strike": "shape"}


def mark_active(node, operation):
    prop = node.find(HH + TOGGLES[operation])
    flag = MARK_FLAGS.get(operation)
    return prop is not None and (flag is None or prop.get(flag, "NONE") not in ("", "NONE"))


PARTIAL_CHARACTER = {"script", "shade"}
FONT_LANGUAGES = ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user")
CHARACTER = {*TOGGLES, *PARTIAL_CHARACTER, "size", "color", "font", "font_language", "width", "tracking"}
MARGINS = {"indent": "intent", "space_before": "prev", "space_after": "next"}
PARAGRAPH = {"align", "spacing", *MARGINS}
OPERATIONS = CHARACTER | PARAGRAPH
UNSUPPORTED = "선택한 한글 문단에 이 서식을 적용할 수 없습니다."

def text_with_breaks(node):
    return (node.text or "") + "".join(
        "\n" + (item.tail or "") for item in node.findall(HANGUL + "lineBreak")
    )


def set_text_with_breaks(node, value):
    for child in list(node):
        node.remove(child)
    first, *rest = value.split("\n")
    node.text = first
    for line in rest:
        etree.SubElement(node, HANGUL + "lineBreak").tail = line


def plain_runs(paragraph):
    # Keep section, list and anchor controls in their original runs.
    runs = paragraph.findall(HANGUL + "run")
    texts = []
    for run in runs:
        nodes = run.findall(HANGUL + "t")
        if any(child.tag != HANGUL + "lineBreak" for node in nodes for child in node) or (
                nodes and len(nodes) != len(run)):
            return []
        if any(text_with_breaks(node) for node in nodes):
            texts.append(run)
    return texts


def fonts_by_language(header):
    groups = header.findall(f"{HH}refList/{HH}fontfaces/{HH}fontface")
    return {group.get("lang", "").lower(): {
        font.get("face"): font.get("id") for font in group.findall(HH + "font")
        if font.get("face") and font.get("id")
    } for group in groups}


def font_map(header):
    languages = fonts_by_language(header)
    common = set.intersection(*(set(faces) for faces in languages.values())) if languages else set()
    return {face: {lang: faces[face] for lang, faces in languages.items()} for face in common}


def language_font_catalog(data):
    with open_package(data) as archive:
        languages = fonts_by_language(parse_part(archive, HEADER))
    return {lang: sorted(languages[lang], key=str.casefold)
            for lang in FONT_LANGUAGES if languages.get(lang)}


def add_font(header, face):
    groups = header.findall(f"{HH}refList/{HH}fontfaces/{HH}fontface")
    if not groups or not isinstance(face, str) or face not in editor_font_families():
        raise ValueError("문서에 등록되어 있거나 설치된 글꼴을 선택하세요.")
    for group in groups:
        fonts = group.findall(HH + "font")
        if any(font.get("face") == face for font in fonts):
            continue
        ids = [font.get("id", "") for font in fonts]
        if any(not ident.isascii() or not ident.isdigit() for ident in ids):
            raise ValueError(UNSUPPORTED)
        ident = max(map(int, ids), default=-1) + 1
        if ident > 65535:
            raise ValueError(UNSUPPORTED)
        node = etree.Element(HH + "font", id=str(ident), face=face, type="TTF", isEmbedded="0")
        group.insert(group.index(fonts[-1]) + 1 if fonts else 0, node)
        group.set("fontCnt", str(len(fonts) + 1))
    return font_map(header)


def declared_character_readers(data):
    with open_package(data) as archive:
        header = parse_part(archive, HEADER)

    @lru_cache(maxsize=8)
    def read_paragraphs(section):
        with open_package(data) as archive:
            root = parse_part(archive, f"Contents/section{section}.xml")
            return root.findall(HANGUL + "p")

    faces = {group.get("lang", "").lower(): {
        font.get("id"): font.get("face", "") for font in group.findall(HH + "font")
    } for group in header.findall(f"{HH}refList/{HH}fontfaces/{HH}fontface")}
    char_properties = header.findall(f"{HH}refList/{HH}charProperties/{HH}charPr")
    properties = {node.get("id"): dict(ref.attrib) for node in char_properties
                  if (ref := node.find(HH + "fontRef")) is not None}
    effect_ids = {node.get("id") for node in char_properties if has_character_effects(node)}
    heights = {node.get("id"): int(height) / 100 for node in char_properties
               if (height := node.get("height", "")).isascii() and height.isdigit() and len(height) <= 7}

    marks = {node.get("id"): sum(1 << bit for bit, op in enumerate(TOGGLES)
                                if mark_active(node, op)) for node in char_properties}
    styles = {node.get("id"): node.get("charPrIDRef") for node in
              header.findall(f"{HH}refList/{HH}styles/{HH}style")}

    def paragraph_at(identity):
        section, index = identity >> 32, (identity & 0xffffffff) - 1
        paragraphs = read_paragraphs(section)
        return paragraphs[index] if 0 <= index < len(paragraphs) else None

    def runs_at(identity):
        paragraph = paragraph_at(identity)
        return paragraph.findall(HANGUL + "run") if paragraph is not None else []

    def names_at(identity, expected):
        runs = runs_at(identity)
        if not runs:
            return []
        chunks, names = [], []
        for run in runs:
            value = "".join(text_with_breaks(node) for node in run.findall(HANGUL + "t"))
            chunks.append(value)
            mapping = properties.get(run.get("charPrIDRef"), {})
            for char in value:
                language = "latin" if char.isascii() else "hangul"
                names.append(faces.get(language, {}).get(mapping.get(language), ""))
        if "".join(chunks) != expected:
            return []
        if not expected:
            mapping = properties.get(runs[0].get("charPrIDRef"), {})
            return [faces.get("hangul", {}).get(mapping.get("hangul"), "")]
        return names

    def effects_at(identity):
        return bool(effect_ids) and any(run.get("charPrIDRef") in effect_ids for run in runs_at(identity))

    def sizes_at(identity, expected):
        offset = 0
        spans, chunks = [], []
        for run in runs_at(identity):
            value = "".join(text_with_breaks(node) for node in run.findall(HANGUL + "t"))
            if not value:
                continue
            size = heights.get(run.get("charPrIDRef"))
            if not size:
                return []
            if not spans or spans[-1][1] != size:
                spans.append([offset, size])
            offset += len(value)
            chunks.append(value)
        return spans if "".join(chunks) == expected else []

    def marks_at(identity, expected):
        spans, chunks, offset = [], [], 0
        for run in runs_at(identity):
            value = "".join(text_with_breaks(node) for node in run.findall(HANGUL + "t"))
            mask = marks.get(run.get("charPrIDRef"))
            if value:
                if mask is None or len(run) != 1:
                    return []
                if not spans or spans[-1][1] != mask:
                    spans.append((offset, mask))
                chunks.append(value)
                offset += len(value)
        if "".join(chunks) != expected:
            return []
        if not expected and (paragraph := paragraph_at(identity)) is not None:
            run = paragraph.find(HANGUL + "run")
            ref = run.get("charPrIDRef") if run is not None else styles.get(paragraph.get("styleIDRef"))
            return [(0, marks.get(ref, 0))]
        return spans

    return names_at, effects_at, sizes_at, marks_at


def has_character_effects(node):
    if node.get("shadeColor", "none").lower() != "none" or node.get("symMark", "NONE") != "NONE":
        return True
    markers = ("bold", "italic", "supscript", "subscript", "emboss", "engrave")
    decorations = (("underline", "type"), ("strikeout", "shape"), ("outline", "type"), ("shadow", "type"))
    return any(node.find(HH + tag) is not None for tag in markers) or any(
        (prop := node.find(HH + tag)) is not None and prop.get(flag, "NONE") not in ("", "NONE")
        for tag, flag in decorations
    )


def declared_font_names(data, identity, expected):
    names_at, _, _, _ = declared_character_readers(data)
    return names_at(identity, expected)


def formatting_catalog(data):
    with open_package(data) as archive:
        if any("signature" in name.lower() for name in archive.namelist()
               if name.lower().startswith("meta-inf/")):
            return set(), set(), []
        header = parse_part(archive, HEADER)
        styles = {node.get("id") for node in header.findall(f"{HH}refList/{HH}paraProperties/{HH}paraPr")}
        paragraphs = set()
        paragraph_styles = set()
        for path in archive.namelist():
            if match := re.fullmatch(r"Contents/section(\d+)\.xml", path):
                section = int(match[1])
                root = parse_part(archive, path)
                for index, para in enumerate(root.findall(HANGUL + "p")):
                    if plain_runs(para):
                        paragraphs.add((section, index))
                    if para.get("paraPrIDRef") in styles:
                        paragraph_styles.add((section, index))
        return paragraphs, paragraph_styles, sorted(font_map(header))


def property_nodes(header, family):
    group = header.find(f"{HH}refList/{HH}{family}Properties")
    if group is None:
        raise ValueError(UNSUPPORTED)
    nodes = {node.get("id"): node for node in group.findall(HH + family + "Pr")}
    if len(nodes) != len(group) or any(ident is None or not ident.isascii() or not ident.isdigit()
                                      for ident in nodes):
        raise ValueError(UNSUPPORTED)
    return group, nodes


def property_signature(node):
    return (node.tag, dict(node.attrib), node.text, tuple(property_signature(child) for child in node))


def verify_partial_character_format(original, expected, reopened, section, *, coalesce_text_runs=False):
    from desktop.hangul_cells import xml_signature
    from desktop.hangul_paragraphs import style_signature as semantic_style

    def style_signature(node):
        if coalesce_text_runs:
            return semantic_style(node, independent_effects={HH + tag for tag in TOGGLES.values()})
        clone = deepcopy(node)
        clone.attrib.pop("id")
        return etree.tostring(clone, method="c14n", exclusive=True)

    part = f"Contents/section{section}.xml"
    with open_package(original) as before, open_package(expected) as planned, open_package(reopened) as saved:
        old_header, new_header = (parse_part(archive, HEADER) for archive in (before, saved))
        _, old = property_nodes(old_header, "char")
        group, new = property_nodes(new_header, "char")
        compare = style_signature if coalesce_text_runs else property_signature
        if any(key not in new or compare(node) != compare(new[key]) for key, node in old.items()):
            raise ValueError(UNSUPPORTED)
        if xml_signature(old_header, skip={group.tag}) != xml_signature(new_header, skip={group.tag}):
            raise ValueError(UNSUPPORTED)
        _, wanted = property_nodes(parse_part(planned, HEADER), "char")
        # Binary HWP allocates new character property IDs independently of the XML plan.
        expected_styles = {key: style_signature(prop) for key, prop in wanted.items()}
        canonical_ids = {signature: key for key, signature in expected_styles.items()}

        def section_signature(archive, styles):
            root = parse_part(archive, part)
            references = {key: canonical_ids.get(signature) for key, signature in styles.items()}
            for run in root.iter(HANGUL + "run"):
                ref = references.get(run.get("charPrIDRef"))
                if ref is None:
                    raise ValueError(UNSUPPORTED)
                run.set("charPrIDRef", ref)
            if coalesce_text_runs:
                # HWP stores equal adjacent character runs as a single style transition.
                # Canonicalize only text-only runs. All control nodes stay in the comparison.
                for paragraph in root.iter(HANGUL + "p"):
                    prior = None
                    for run in list(paragraph):
                        if (run.tag != HANGUL + "run" or len(run) != 1 or run[0].tag != HANGUL + "t"
                                or run[0].attrib or any(node.tag != HANGUL + "lineBreak" for node in run[0])):
                            prior = None
                        elif prior is not None and prior.attrib == run.attrib:
                            set_text_with_breaks(prior[0], text_with_breaks(prior[0]) + text_with_breaks(run[0]))
                            paragraph.remove(run)
                        else:
                            prior = run
            return xml_signature(root, skip={HANGUL + "linesegarray"}, synthetic_ids=True)

        saved_styles = {key: expected_styles[key] if key in old else style_signature(prop)
                        for key, prop in new.items()}
        if section_signature(planned, expected_styles) != section_signature(saved, saved_styles):
            raise ValueError(UNSUPPORTED)


def clone_properties(group, nodes, targets, attribute, update):
    changed = False
    for target in targets:
        ident = target.get(attribute)
        if ident not in nodes:
            raise ValueError(UNSUPPORTED)
        original = nodes[ident]
        modified = deepcopy(original)
        update(modified)
        if property_signature(modified) == property_signature(original):
            continue
        for existing, node in nodes.items():
            modified.set("id", existing)
            if property_signature(modified) == property_signature(node):
                ident = existing
                break
        else:
            ident = str(max(map(int, nodes)) + 1)
            modified.set("id", ident)
            group.append(modified)
            nodes[ident] = modified
            group.set("itemCnt", str(len(group)))
        target.set(attribute, ident)
        changed = True
    return changed


def paragraph_update(node, operation, value):
    if operation == "align" and isinstance(value, str) and value in ALIGNMENTS:
        align = node.find(HH + "align")
        if align is not None:
            align.set("horizontal", ALIGNMENTS[value])
            return
    if operation == "spacing" and type(value) is int and 80 <= value <= 300:
        items = list(node.iter(HH + "lineSpacing"))
        if items:
            for item in items:
                item.set("type", "PERCENT")
                item.set("value", str(value))
                item.set("unit", "HWPUNIT")
            return
    if operation == "spacing" and isinstance(value, dict):
        mode = {"fixed": "FIXED", "minimum": "AT_LEAST"}.get(value.get("mode"))
        if mode and type(value.get("points")) is int and 6 <= value["points"] <= 72:
            items = list(node.iter(HH + "lineSpacing"))
            if items:
                for item in items:
                    item.set("type", mode)
                    item.set("value", str(hwpx_measure(item, value["points"])))
                    item.set("unit", "HWPUNIT")
                return
    if operation in MARGINS and type(value) is int and (
            -36 if operation == "indent" else 0) <= value <= 72:
        fields = [child for margin in node.iter(HH + "margin") for child in margin
                  if etree.QName(child).localname == MARGINS[operation]]
        if fields:
            for item in fields:
                item.set("value", str(hwpx_measure(item, value)))
                item.set("unit", "HWPUNIT")
            return
    raise ValueError(UNSUPPORTED)

def hwpx_measure(node, points):
    # HwpUnitChar switch cases use half the absolute HWPUNIT value.
    half = any(parent.get(HANGUL + "required-namespace", "").endswith("/HwpUnitChar")
               for parent in node.iterancestors(HANGUL + "case"))
    return points * (50 if half else 100)


def character_update(node, operation, value, active, fonts):
    if operation in ("bold", "italic"):
        tag = HH + operation
        prop = node.find(tag)
        if active and prop is None:
            node.insert(6, etree.Element(tag))
        elif not active and prop is not None:
            node.remove(prop)
    elif operation == "underline":
        underline = node.find(HH + "underline")
        if underline is None:
            underline = etree.Element(HH + "underline", shape="SOLID", color="#000000")
            following = next((child for child in node if child.tag in {
                HH + name for name in ("strikeout", "outline", "shadow", "emboss", "engrave")
            }), None)
            if following is None:
                node.append(underline)
            else:
                following.addprevious(underline)
        underline.set("type", "BOTTOM" if active else "NONE")
    elif operation == "strike":
        strike = node.find(HH + "strikeout")
        if strike is None:
            strike = etree.Element(HH + "strikeout", color="#000000")
            following = next((child for child in node if child.tag in
                              {HH + "outline", HH + "shadow", HH + "emboss", HH + "engrave"}), None)
            if following is None:
                node.append(strike)
            else:
                following.addprevious(strike)
        strike.set("shape", "SOLID" if active else "NONE")
    elif operation in ("width", "tracking"):
        tag, low, high = ("ratio", 50, 200) if operation == "width" else ("spacing", -50, 50)
        prop = node.find(HH + tag)
        if prop is None or type(value) is not int or not low <= value <= high:
            raise ValueError(UNSUPPORTED)
        for language in ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user"):
            prop.set(language, str(value))
    elif operation == "size" and type(value) is int and 7 <= value <= 72:
        node.set("height", str(value * 100))
    elif operation == "color" and isinstance(value, str) and re.fullmatch("[0-9A-Fa-f]{6}", value):
        node.set("textColor", "#" + value.upper())
    elif operation == "shade" and isinstance(value, str) and (
        value == "none" or re.fullmatch("[0-9A-Fa-f]{6}", value)
    ):
        node.set("shadeColor", value if value == "none" else "#" + value.upper())
    elif operation == "script" and value in ("normal", "super", "sub"):
        script = {"super": "supscript", "sub": "subscript"}.get(value)
        for tag in ("supscript", "subscript"):
            if tag != script:
                for prop in node.findall(HH + tag):
                    node.remove(prop)
        if script is not None and node.find(HH + script) is None:
            etree.SubElement(node, HH + script)
    elif operation == "font" and isinstance(value, str) and value in fonts:
        ref = node.find(HH + "fontRef")
        if ref is None:
            raise ValueError(UNSUPPORTED)
        for key, ident in fonts[value].items():
            ref.set(key, ident)
    elif operation == "font_language":
        if not isinstance(value, dict):
            raise ValueError(UNSUPPORTED)
        lang, face = value.get("language"), value.get("face")
        ref = node.find(HH + "fontRef")
        if lang not in FONT_LANGUAGES or not isinstance(face, str) or ref is None or face not in fonts.get(lang, {}):
            raise ValueError("선택한 문자 종류에 등록된 글꼴을 선택하세요.")
        ref.set(lang, fonts[lang][face])
    else:
        raise ValueError(UNSUPPORTED)


def selected_runs(paragraph, selection, original):
    runs = []
    for run in paragraph.findall(HANGUL + "run"):
        texts = run.findall(HANGUL + "t")
        if texts:
            if len(run) != 1:
                raise ValueError(UNSUPPORTED)
            runs.append((run, text_with_breaks(texts[0])))
    if "".join(value for _, value in runs) != original:
        raise ValueError(UNSUPPORTED)

    start, end = selection
    offset = 0
    for run, value in runs:
        left, right = max(0, start-offset), min(len(value), end-offset)
        offset += len(value)
        if left >= right:
            continue
        if left:
            prefix = deepcopy(run)
            set_text_with_breaks(prefix[0], value[:left])
            run.addprevious(prefix)
        if right < len(value):
            suffix = deepcopy(run)
            set_text_with_breaks(suffix[0], value[right:])
            run.addnext(suffix)
        set_text_with_breaks(run[0], value[left:right])
        yield run


def format_paragraph(data, section, index, operation, value, *, selection=None, original=None, character_sizes=(), character_marks=()):
    part = f"Contents/section{section}.xml"
    with open_package(data) as archive:
        if any("signature" in name.lower() for name in archive.namelist()
               if name.lower().startswith("meta-inf/")):
            raise ValueError(UNSUPPORTED)
        header = parse_part(archive, HEADER)
        root = parse_part(archive, part)
        paragraphs = root.findall(HANGUL + "p")
        if not 0 <= index < len(paragraphs):
            raise ValueError(UNSUPPORTED)
        paragraph = paragraphs[index]
        runs = plain_runs(paragraph)
        if character_sizes or character_marks:
            group, nodes = property_nodes(header, "char")
            changed = False
            for first, last, size in character_sizes:
                targets = list(selected_runs(paragraph, (first, last), original))
                if not targets:
                    raise ValueError(UNSUPPORTED)
                changed |= clone_properties(group, nodes, targets, "charPrIDRef",
                                            lambda node: character_update(node, "size", size, True, {}))
            for first, last, mask, enabled in character_marks:
                targets = list(selected_runs(paragraph, (first, last), original))
                if not targets:
                    raise ValueError(UNSUPPORTED)

                def apply_marks(node):
                    for bit, op in enumerate(TOGGLES):
                        if mask & (1 << bit):
                            active = bool(enabled & (1 << bit))
                            if mark_active(node, op) != active:
                                character_update(node, op, None, active, {})

                changed |= clone_properties(group, nodes, targets, "charPrIDRef", apply_marks)
        elif operation in PARAGRAPH:
            group, nodes = property_nodes(header, "para")
            changed = clone_properties(group, nodes, [paragraph], "paraPrIDRef",
                             lambda node: paragraph_update(node, operation, value))
        elif operation in CHARACTER:
            if operation in PARTIAL_CHARACTER | {"font_language"} and selection is None:
                raise ValueError(UNSUPPORTED)
            if not runs and operation == "font" and original == "" and selection is None:
                runs = paragraph.findall(HANGUL + "run")
            if not runs and selection is None:
                raise ValueError(UNSUPPORTED)
            if selection is not None:
                runs = list(selected_runs(paragraph, selection, original))
                if not runs:
                    raise ValueError(UNSUPPORTED)
            group, nodes = property_nodes(header, "char")
            fonts = font_map(header) if operation == "font" else {}
            if operation == "font" and isinstance(value, str) and value not in fonts:
                fonts = add_font(header, value)
            if operation == "font_language":
                fonts = fonts_by_language(header)
            active = True
            if operation in TOGGLES:
                properties = [nodes.get(run.get("charPrIDRef")) for run in runs]
                if any(prop is None for prop in properties):
                    raise ValueError(UNSUPPORTED)
                active = value if type(value) is bool else not all(
                    mark_active(prop, operation) for prop in properties)

            def update(node):
                if operation not in TOGGLES or mark_active(node, operation) != active:
                    character_update(node, operation, value, active, fonts)

            changed = clone_properties(group, nodes, runs, "charPrIDRef", update)
        else:
            raise ValueError(UNSUPPORTED)
        if not changed:
            return data
        if (segments := paragraph.find(HANGUL + "linesegarray")) is not None:
            paragraph.remove(segments)
        return rewrite_package(archive, {HEADER: header, part: root})
