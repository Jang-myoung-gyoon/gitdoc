"""Eligibility and OOXML input for the desktop Rust body compositor."""

import re
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from zipfile import BadZipFile

from fontTools.ttLib import TTFont, TTLibError
from lxml import etree

from editing import (
    OPC_REL, OPC_TYPE, VBA_REL, WORD, WORD_PART, WORD_REL, XML_SPACE,
    docx_paragraph_runs, office_blocks, office_parts, open_package, parse_part,
)
from font_policy import EDITOR_FONTS, face_index, family_key, installed_fonts
from formats import MACRO_CONTENT_TYPES

W = f"{{{WORD}}}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
BODY_LIMIT = 40_000
SUPPORTED_CHARACTERS = re.compile(r"[\x20-\x7e\n\u00a0\u2013\u2014\u2018-\u201d\u3000\uac00-\ud7a3]*")
MAIN_CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "docm": MACRO_CONTENT_TYPES["docm"],
}
PAPER = (12240, 15840)
MARGINS = (1440, 1440, 1440, 1440)


class UnsupportedDocx(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise UnsupportedDocx(reason)


def attributes(node, *names):
    require(set(node.attrib) <= {W + name for name in names}, "지원 범위 밖의 Word 속성")
    return {name.removeprefix(W): value for name, value in node.attrib.items()}


def children(node, *names):
    if node is None:
        return {}
    result = {}
    for child in node:
        require(child.tag in {W + name for name in names} and child.tag not in result,
                "지원 범위 밖의 Word 구조 또는 서식")
        result[child.tag] = child
    return {name.removeprefix(W): child for name, child in result.items()}


def leaf(node, *names):
    require(not len(node), "중첩 Word 속성")
    return attributes(node, *names)


def integer(value, low, high):
    require(value is not None and re.fullmatch(r"[0-9]{1,6}", value) is not None, "지원 범위 밖의 수치")
    value = int(value)
    require(low <= value <= high, "지원 범위 밖의 조판 크기")
    return value


def toggle(node):
    value = leaf(node, "val").get("val", "1")
    require(value in {"1", "0", "true", "false", "on", "off"}, "지원 범위 밖의 Word 속성")
    return value in {"1", "true", "on"}


@dataclass(frozen=True)
class Character:
    latin: str = "NanumMyeongjo"
    korean: str = "NanumMyeongjo"
    size: float = 11
    color: tuple = (0, 0, 0)
    bold: bool = False
    italic: bool = False
    underline: bool = False
    spacing: float = 0


@dataclass(frozen=True)
class Paragraph:
    before: float = 0
    after: float = 0
    line: float = 1
    rule: str = "auto"
    align: str = "left"
    new_page: bool = False
    keep_lines: bool = False
    keep_next: bool = False


def character_format(node, base):
    if node is None:
        return base
    attributes(node)
    props = children(node, "rFonts", "b", "i", "u", "sz", "szCs", "color", "lang", "spacing")
    changes = {}
    if "rFonts" in props:
        fonts = leaf(props["rFonts"], "ascii", "hAnsi", "eastAsia", "cs", "hint")
        require(fonts.get("hint", "default") in {"default", "eastAsia"}, "복합 문자 글꼴")
        latin = fonts.get("ascii") or fonts.get("hAnsi") or base.latin
        require(fonts.get("ascii", latin) == fonts.get("hAnsi", latin), "서로 다른 라틴 글꼴")
        changes.update(latin=latin, korean=fonts.get("eastAsia", base.korean))
    for prop, key in (("b", "bold"), ("i", "italic")):
        if prop in props:
            changes[key] = toggle(props[prop])
    if "u" in props:
        value = leaf(props["u"], "val").get("val")
        require(value in {"single", "none"}, "지원 범위 밖의 밑줄")
        changes["underline"] = value == "single"
    if "sz" in props:
        changes["size"] = integer(leaf(props["sz"], "val").get("val"), 12, 240) / 2
    if "szCs" in props:
        integer(leaf(props["szCs"], "val").get("val"), 12, 240)
    if "spacing" in props:
        value = leaf(props["spacing"], "val").get("val", "")
        require(re.fullmatch(r"\+?[0-9]{1,6}", value) is not None and int(value) <= 60,
                "지원 범위 밖의 글자 간격")
        changes["spacing"] = int(value) / 20
    if "color" in props:
        value = leaf(props["color"], "val").get("val")
        require(value == "auto" or value is not None and re.fullmatch("[0-9a-fA-F]{6}", value),
                "테마 또는 지원 범위 밖의 글자색")
        changes["color"] = (0, 0, 0) if value == "auto" else tuple(bytes.fromhex(value))
    if "lang" in props:
        leaf(props["lang"], "val", "eastAsia", "bidi")
    return replace(base, **changes)


def paragraph_format(node, base, *, style_id=None, allow_keep_next=False):
    if node is None:
        return base, None
    attributes(node)
    props = children(node, "pStyle", "spacing", "jc", "pageBreakBefore", "keepLines",
                     "keepNext", "rPr", "widowControl")
    changes = {}
    if "pStyle" in props:
        require(style_id is not None and leaf(props["pStyle"], "val").get("val") == style_id,
                "기본 본문 외 문단 스타일")
    if "jc" in props:
        value = leaf(props["jc"], "val").get("val")
        require(value in {"start", "end", "left", "center", "right"}, "지원 범위 밖의 문단 정렬")
        changes["align"] = {"start": "left", "end": "right"}.get(value, value)
    if "spacing" in props:
        spacing = leaf(props["spacing"], "before", "after", "line", "lineRule")
        for side in ("before", "after"):
            if side in spacing:
                changes[side] = integer(spacing[side], 0, 4800) / 20
        if "line" in spacing or "lineRule" in spacing:
            rule = spacing.get("lineRule", "auto")
            require(rule in {"auto", "exact", "atLeast"} and "line" in spacing,
                    "지원 범위 밖의 줄간격")
            changes.update(rule="at_least" if rule == "atLeast" else rule,
                           line=integer(spacing["line"], 1, 4800) / (240 if rule == "auto" else 20))
    if "pageBreakBefore" in props:
        changes["new_page"] = toggle(props["pageBreakBefore"])
    if "keepLines" in props:
        changes["keep_lines"] = toggle(props["keepLines"])
    if "keepNext" in props:
        require(allow_keep_next, "기본 스타일의 다음 문단과 함께 유지")
        changes["keep_next"] = toggle(props["keepNext"])
    if "widowControl" in props:
        toggle(props["widowControl"])
    return replace(base, **changes), props.get("rPr")


def default_formats(archive):
    base, paragraph, style_id = Character(), Paragraph(), None
    if "word/styles.xml" not in archive.namelist():
        return base, paragraph, style_id
    styles = parse_part(archive, "word/styles.xml")
    require(styles.tag == W + "styles", "Word 스타일 구조")
    defaults = styles.find(W + "docDefaults")
    props = children(defaults, "rPrDefault", "pPrDefault")
    if "rPrDefault" in props:
        base = character_format(children(props["rPrDefault"], "rPr").get("rPr"), base)
    if "pPrDefault" in props:
        paragraph, mark = paragraph_format(children(props["pPrDefault"], "pPr").get("pPr"), paragraph)
        require(mark is None, "기본 문단 기호 서식")
    paragraph_styles = [style for style in styles.findall(W + "style") if style.get(W + "type") == "paragraph"]
    normal = [style for style in paragraph_styles if style.get(W + "default") in ("1", "true", "on")]
    if not normal:
        normal = [style for style in paragraph_styles if style.get(W + "styleId") == "Normal"]
    require(len(normal) <= 1, "여러 기본 문단 스타일")
    if normal:
        props = children(normal[0], "name", "qFormat", "uiPriority", "pPr", "rPr")
        style_id = normal[0].get(W + "styleId")
        paragraph, mark = paragraph_format(props.get("pPr"), paragraph)
        require(mark is None, "기본 문단 기호 서식")
        base = character_format(props.get("rPr"), base)
    for style in styles.findall(W + "style"):
        if style.get(W + "type") == "character" and style.get(W + "default") in ("1", "true", "on"):
            children(style, "name", "uiPriority", "qFormat", "semiHidden", "unhideWhenUsed")
    return base, paragraph, style_id


def dimensions(section):
    props = children(section, "pgSz", "pgMar")
    if section is not None:
        require(all(key.startswith(W + "rsid") for key in section.attrib), "복합 구역")
    size = leaf(props["pgSz"], "w", "h", "orient", "code") if "pgSz" in props else {}
    require(size.get("orient", "portrait") in {"portrait", "landscape"}, "지원 범위 밖의 용지 방향")
    width, height = (integer(size.get(key, str(default)), 1440, 28800) / 20
                     for key, default in zip(("w", "h"), PAPER))
    margins = leaf(props["pgMar"], "left", "top", "right", "bottom", "header", "footer", "gutter") if "pgMar" in props else {}
    require(margins.get("gutter", "0") == "0", "제본 여백")
    bounds = [integer(margins.get(side, str(default)), 0, 14400) / 20
              for side, default in zip(("left", "top", "right", "bottom"), MARGINS)]
    require(bounds[0] + bounds[2] + 24 < width and bounds[1] + bounds[3] + 24 < height,
            "본문 영역이 너무 작습니다")
    return width, height, bounds


def package_body(archive, extension):
    # Reuse the editor's story and block validation. Explicit relationships
    # can introduce content even when the usual Word part filenames are absent.
    _, stories = office_parts(archive, extension)
    require(stories == [WORD_PART], "머리글·바닥글 또는 다른 Word 본문 영역")
    relations = parse_part(archive, "_rels/.rels")
    main = [node for node in relations.findall(OPC_REL + "Relationship")
            if node.get("Type") == WORD_REL + "officeDocument"]
    require(len(main) == 1 and main[0].get("Target", "").removeprefix("/") == WORD_PART
            and not main[0].get("TargetMode"), "Word 패키지 본문 경로")
    types = parse_part(archive, "[Content_Types].xml")
    require(any(node.get("PartName") == "/" + WORD_PART and
                node.get("ContentType") == MAIN_CONTENT_TYPES[extension]
                for node in types.findall(OPC_TYPE + "Override")), "Word 패키지 형식")
    if "word/_rels/document.xml.rels" in archive.namelist():
        rels = parse_part(archive, "word/_rels/document.xml.rels")
        targets = {
            "styles": "styles.xml", "settings": "settings.xml",
            "fontTable": "fontTable.xml", "theme": "theme/theme1.xml",
            "numbering": "numbering.xml", "webSettings": "webSettings.xml",
        }
        targets = {WORD_REL + name: target for name, target in targets.items()}
        if extension == "docm":
            # The macro project does not affect layout. It is neither read nor run here.
            targets[VBA_REL] = "vbaProject.bin"
        require(all(targets.get(rel.get("Type")) == rel.get("Target")
                    and rel.get("Target") is not None and not rel.get("TargetMode") for rel in rels),
                "복합 Word 관계")
    if "word/fontTable.xml" in archive.namelist():
        fonts = parse_part(archive, "word/fontTable.xml")
        require(not any(node.tag.startswith(W + "embed") for node in fonts.iter() if isinstance(node.tag, str)),
                "임베디드 글꼴")
    if "word/settings.xml" in archive.namelist():
        settings = parse_part(archive, "word/settings.xml")
        children(settings, "zoom", "proofState", "defaultTabStop", "characterSpacingControl", "compat",
                 "rsids", "themeFontLang", "clrSchemeMapping", "decimalSymbol", "listSeparator",
                 "trackRevisions", "displayBackgroundShape", "doNotHyphenateCaps")
        for tag in ("trackRevisions", "displayBackgroundShape"):
            node = settings.find(W + tag)
            require(node is None or not toggle(node), "변경 추적 또는 페이지 배경")
        compat = settings.find(W + "compat")
        if compat is not None:
            require(all(node.tag == W + "compatSetting" and
                        node.get(W + "name") == "compatibilityMode" and
                        node.get(W + "val") in {"14", "15"} for node in compat),
                    "Word 호환성 조판 설정")
        spacing = settings.find(W + "characterSpacingControl")
        require(spacing is None or leaf(spacing, "val").get("val") == "doNotCompress",
                "동아시아 글자 간격 설정")
    root = parse_part(archive, WORD_PART)
    require(root.tag == W + "document" and len(root) == 1 and root[0].tag == W + "body"
            and set(root.attrib) <= {MC + "Ignorable"}, "일반 Word 본문 구조")
    body = root[0]
    require(not body.attrib, "지원 범위 밖의 Word 본문 속성")
    section = body[-1] if len(body) and body[-1].tag == W + "sectPr" else None
    paragraphs = list(body) if section is None else list(body)[:-1]
    require(0 < len(paragraphs) <= 1000 and all(node.tag == W + "p" for node in paragraphs),
            "표·도형 또는 복합 Word 본문")
    return paragraphs, section


@lru_cache(maxsize=512)
def face_style(path, index, size, mtime):
    try:
        with TTFont(path, fontNumber=index, lazy=True) as font:
            if "fvar" in font or not {"head", "OS/2"} <= set(font.keys()):
                return
            flags = font["head"].macStyle
            weight = font["OS/2"].usWeightClass
            if weight in (400, 700):
                return weight == 700, bool(flags & 2)
    except (OSError, TTLibError, KeyError, ValueError):
        return None


def font_face(family, bold, italic):
    if family_key(family) == "nanummyeongjo":
        weight = "Bold" if bold else "Regular"
        path = EDITOR_FONTS / f"NanumMyeongjo-{weight}.ttf"
        if path.is_file():
            return str(path), 0, italic
    _, _, manifest = installed_fonts()
    key = family_key(family)
    candidates = {(item["path"], item["index"]) for alias, item in face_index(manifest).items()
                  if family_key(item["family"]) == key or alias == key}
    for path, index in sorted(candidates):
        source = Path(path)
        if source.suffix.lower() in {".ttf", ".otf", ".ttc", ".otc"}:
            stats = source.stat()
            if face_style(path, index, stats.st_size, stats.st_mtime_ns) == (bold, italic):
                return path, index, False
    raise UnsupportedDocx("지원하는 글꼴 파일 또는 정확한 글꼴 변형 없음")


def run_content(paragraph, default, mark, register):
    runs, spans, names = [], [], []
    offset = 0
    previous_script = None
    for run in paragraph.findall(W + "r"):
        require(all(name.startswith(W + "rsid") for name in run.attrib), "복합 런 속성")
        require(len(run.findall(W + "rPr")) <= 1, "중복 런 속성")
        style = character_format(run.find(W + "rPr"), default)
        for node in run:
            if node.tag == W + "rPr":
                continue
            require(node.tag == W + "br" or set(node.attrib) <= {XML_SPACE}, "복합 텍스트 속성")
            text = "\n" if node.tag == W + "br" else node.text or ""
            require(SUPPORTED_CHARACTERS.fullmatch(text) is not None
                    and (node.tag == W + "br" or "\n" not in text), "지원 범위 밖의 문자")
            for korean, letters in groupby(text, lambda char: "\uac00" <= char <= "\ud7a3"):
                piece = "".join(letters)
                family = style.korean if korean else style.latin
                item = dict(text=piece, font=register(family, style.bold, style.italic),
                            size=style.size, color=style.color, underline=style.underline,
                            spacing=style.spacing)
                # Word can split equivalent formatting into several XML runs.
                # Shape the equivalent adjacent parts together.
                if runs and all(runs[-1][key] == item[key] for key in item if key != "text") and previous_script == korean:
                    runs[-1]["text"] += piece
                else:
                    runs.append(item)
                previous_script = korean
                span = [family, style.size, style.color]
                if not spans or spans[-1][1:] != span:
                    spans.append([offset, *span])
                if not names or names[-1][1] != family:
                    names.append([offset, family])
                offset += len(piece)
    if not runs:
        style = character_format(mark, default)
        family = style.latin
        runs.append(dict(text="", font=register(family, style.bold, style.italic),
                         size=style.size, color=style.color, underline=style.underline,
                         spacing=style.spacing))
        spans.append([0, family, style.size, style.color])
        names.append([0, family])
    return runs, spans, names


def model(data, extension="docx"):
    fonts, font_indexes, items, layout = [], {}, [], []
    total = 0

    def register(family, bold, italic):
        key = family, bold, italic
        if key not in font_indexes:
            require(len(fonts) < 16, "너무 많은 글꼴 변형")
            path, index, slant = font_face(family, bold, italic)
            fonts.append(dict(path=path, index=index, slant=slant))
            font_indexes[key] = len(fonts) - 1
        return font_indexes[key]

    try:
        with open_package(data) as archive:
            paragraphs, section = package_body(archive, extension)
            width, height, margins = dimensions(section)
            default, default_paragraph, style_id = default_formats(archive)
            # DOCM shares this body markup. Its editor numbers blocks differently,
            # so these IDs serve only the saved-version pages for that format.
            blocks = list(office_blocks(archive, "docx", include_empty="stable"))
            require(len(blocks) == len(paragraphs), "독립적으로 편집할 수 없는 문단")
            for (identity, group, _, _, _, _, _), paragraph in zip(blocks, paragraphs):
                require(docx_paragraph_runs(paragraph) is not None and
                        len(paragraph.findall(W + "pPr")) <= 1, "변경 추적, 필드 또는 복합 본문")
                require(all(name.startswith(W + "rsid") or name in (W14 + "paraId", W14 + "textId")
                            for name in paragraph.attrib), "복합 문단 속성")
                props, mark = paragraph_format(paragraph.find(W + "pPr"), default_paragraph,
                                               style_id=style_id, allow_keep_next=True)
                runs, spans, names = run_content(paragraph, default, mark, register)
                value = "".join(run["text"] for run in runs)
                total += len(value)
                require(total <= BODY_LIMIT, "지원 범위 밖의 본문 길이")
                items.append(dict(id=identity, section=group, text=value, name=value[:60] or "빈 문단",
                                  size=spans[0][2], docx_breaks=True, blank_caret=not value,
                                  fonts=spans, font_names=names, align=[props.align]))
                layout.append(dict(vars(props), id=identity, runs=runs))
    except UnsupportedDocx:
        raise
    except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError, TypeError, ValueError) as error:
        raise UnsupportedDocx("Word 패키지 또는 글꼴을 읽을 수 없습니다") from error
    return dict(width=width, height=height, margins=margins, fonts=fonts, paragraphs=layout), items
