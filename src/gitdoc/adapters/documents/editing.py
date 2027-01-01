"""Modify a copy of a document for GitDoc's existing draft review flow."""

import csv
import io
import os
import posixpath
import re
from bisect import bisect_left, bisect_right
from copy import copy, deepcopy
from datetime import datetime, timezone
from functools import lru_cache
from itertools import islice
from math import isfinite
from pathlib import Path
from time import perf_counter
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile
from zlib import error as CompressionError

from lxml import etree
from office_oxide import EditableDocument, OfficeOxideError, XlsxWriter
from pypdf.errors import PyPdfError

from delimited import CONTROL as DELIMITED_CONTROL, TABLE_NAME, address as cell_address, update_fields
from extract import ZIP_MARKERS, UnsupportedOdp, odp_slides, ordered_parts
from gitdoc.adapters.documents import legacy_ppt
from gitdoc.adapters.documents.conversion import convert_for_edit
from gitdoc.adapters.documents.hangul import hancom_replace
from gitdoc.adapters.documents.legacy_word import (
    OPERATION as LEGACY_WORD_OPERATION, edit_doc, open_doc, verified_roundtrip,
)
from gitdoc.adapters.documents.odp import replace_odp_text
from gitdoc.adapters.documents.odt import NATIVE_TEXT_EDIT, edit_odt, inspect_odt
from gitdoc.adapters.documents.oxide import replace_package, worksheet_package
from gitdoc.adapters.documents.pdf import edit_pdf, read_pdf_notes
from gitdoc.application.use_cases.formats import edit
from gitdoc.domain.editing import MAX_REPLACEMENTS, replacement_fields, valid_text
from gitdoc.domain.formats import (
    DELIMITED_EXTENSIONS, EDIT_MODES as MODES, MACRO_CONTENT_TYPES, OFFICE_EDIT_FORMATS,
    WORD_OOXML_EXTENSIONS, WORKBOOK_EXTENSIONS,
)

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SLIDE = "http://schemas.openxmlformats.org/drawingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
XLSX_RUST_ENV = "DOCVERS_XLSX_RUST_CELLS"
PLAIN_SHEET = "xl/worksheets/sheet1.xml"
SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
WORD_PART = "word/document.xml"
WORD_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
OPC_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
OPC_TYPE = "{http://schemas.openxmlformats.org/package/2006/content-types}"
PACKAGE_SIGNATURE_REL = "http://schemas.openxmlformats.org/package/2006/relationships/digital-signature/"
PACKAGE_SIGNATURE_TYPE = "application/vnd.openxmlformats-package.digital-signature-"
XML_SIGNATURE = "{http://www.w3.org/2000/09/xmldsig#}"
VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
WORD_HIGHLIGHTS = {"000000": "black", "FFFFFF": "white", "1E59B5": "blue",
                   "CE2B38": "red", "FFFF00": "yellow", "1D8053": "green"}
DOCM_STRUCTURE = "DOCM 패키지 구조를 지원하지 않거나 파일이 손상되었습니다."
WORD_STORIES = {
    "document": "document", "header": "hdr", "footer": "ftr",
    "footnotes": "footnotes", "endnotes": "endnotes",
}


def parse_part(package, name):
    if package.getinfo(name).file_size > 16 * 1024 * 1024:
        raise ValueError("편집할 문서 구성 요소가 너무 큽니다.")
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    root = etree.fromstring(package.read(name), parser=parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("문서 XML에 지원하지 않는 선언이 있습니다.")
    return root


def rewrite_package(package, parts, *, additions=None, add_parts=False):
    def payload(part):
        return part if isinstance(part, bytes) else etree.tostring(part, encoding="UTF-8", xml_declaration=True)

    output = io.BytesIO()
    with ZipFile(output, "w") as updated:
        updated.comment = package.comment
        for entry in package.infolist():
            data = payload(parts[entry.filename]) if entry.filename in parts else package.read(entry)
            updated.writestr(copy(entry), data)
        if add_parts:
            for name in sorted(parts.keys() - set(package.namelist())):
                updated.writestr(name, payload(parts[name]), compress_type=ZIP_DEFLATED)
        for name, part in (additions or {}).items():
            updated.writestr(name, payload(part), compress_type=ZIP_DEFLATED)
    return output.getvalue()


def open_package(data):
    archive = ZipFile(io.BytesIO(data))
    try:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if sum(entry.file_size for entry in entries) > 100 * 1024 * 1024 or len(names) != len(entries):
            raise ValueError("편집할 수 있는 문서 크기를 초과했거나 패키지 항목이 중복됩니다.")
        if package_has_signature(archive, names):
            raise ValueError("패키지에 디지털 서명된 문서는 편집할 수 없습니다.")
    except Exception:
        archive.close()
        raise
    return archive


def package_has_signature(archive, names):
    if any(name.lower().startswith("_xmlsignatures/") for name in names):
        return True
    if "[Content_Types].xml" not in names:
        return False
    types = parse_part(archive, "[Content_Types].xml")
    if any("digital-signature" in (node.get("ContentType") or "").lower() for node in types):
        return True
    if "_rels/.rels" not in names:
        return False
    return any((node.get("Type") or "").lower().startswith(PACKAGE_SIGNATURE_REL)
               for node in parse_part(archive, "_rels/.rels").findall(OPC_REL + "Relationship"))


def text_groups(paragraph, namespace, *, native_docm=False):
    tag = f"{{{namespace}}}"
    separators = {tag + name for name in ("tab", "br", "cr", "fldChar", "instrText")}
    if namespace == WORD:
        separators.update(tag + name for name in ("fldSimple", "footnoteReference", "endnoteReference"))
    if native_docm:
        separators.update(tag + name for name in (
            "drawing", "pict", "object",
            "bookmarkStart", "bookmarkEnd", "commentRangeStart", "commentRangeEnd", "commentReference",
        ))
    runs = []
    link = None
    for node in paragraph.iterdescendants():
        if next(node.iterancestors(tag=tag + "p"), None) is not paragraph:
            continue
        if namespace == WORD and next(node.iterancestors(tag=tag + "fldSimple"), None) is not None:
            continue
        if node.tag in separators:
            if runs:
                yield runs
                runs = []
        if node.tag == tag + "t" and node.text:
            if native_docm:
                owner = next(node.iterancestors(tag=tag + "hyperlink"), None)
                if runs and owner is not link:
                    yield runs
                    runs = []
                link = owner
            runs.append(node)
    if runs:
        yield runs


def docx_paragraph_runs(paragraph):
    """Return the text and soft breaks of a plain, directly editable paragraph."""
    tag = f"{{{WORD}}}"
    if (not docm_editable_paragraph(paragraph)
            or any(child.tag not in (tag + "pPr", tag + "r") for child in paragraph)):
        return None
    nodes = []
    for run in paragraph.findall(tag + "r"):
        for node in run:
            if node.tag == tag + "rPr":
                continue
            if (node.tag == tag + "br" and not node.attrib
                    or node.tag == tag + "t" and not len(node)):
                nodes.append(node)
            else:
                return None
    return nodes


def office_run_text(node):
    return "\n" if node.tag == f"{{{WORD}}}br" else node.text or ""


def edit_runs(runs, find, replacement, limit):
    original = "".join(node.text for node in runs)
    matches = list(islice(re.finditer(re.escape(find), original), limit + 1))
    if len(matches) > limit:
        raise ValueError("한 번에 바꿀 수 있는 문구 수를 초과했습니다. 찾을 문구를 구체화하세요.")
    if not matches:
        return 0
    starts = [0]
    for node in runs:
        starts.append(starts[-1] + len(node.text))
    for match in reversed(matches):
        replace_run_span(runs, starts, match.start(), match.end(), replacement)
    if matches:
        for node in runs:
            if (node.text or "").strip() != node.text:
                node.set(XML_SPACE, "preserve")
    return len(matches)


def replace_run_span(runs, starts, start, end, replacement):
    if start == end:
        # At a run boundary, new text inherits the formatting of the preceding character.
        index = max(0, bisect_left(starts, start) - 1)
        node = runs[index]
        offset = start - starts[index]
        value = node.text or ""
        node.text = value[:offset] + replacement + value[offset:]
        return
    first = min(len(runs) - 1, bisect_right(starts, start) - 1)
    last = max(first, bisect_left(starts, end) - 1)
    left, right = runs[first], runs[last]
    suffix = (right.text or "")[end - starts[last]:]
    left.text = (left.text or "")[:start - starts[first]] + replacement + (suffix if left is right else "")
    if left is not right:
        right.text = suffix
        for node in runs[first + 1:last]:
            node.text = ""


def multiline_insertions(before, after):
    """Return insertion-only edits that preserve the text around added line breaks."""
    if after.count("\n") <= before.count("\n") or len(after) <= len(before):
        return None
    edits = []
    next_character = 0
    for index, char in enumerate(before):
        match = after.find(char, next_character)
        if match < 0:
            return None
        if match > next_character:
            edits.append((index, after[next_character:match]))
        next_character = match + 1
    if next_character < len(after):
        edits.append((len(before), after[next_character:]))
    return edits


def oxide_text_parts(extension, data, find, replacement, expected, count):
    """Use the Rust editor's XML when it preserves GitDoc's edit and formatting."""
    try:
        edited = replace_package(data, extension, find, replacement, count, opener=EditableDocument.from_bytes)
        if edited is None:
            return expected
        with open_package(edited) as archive:
            parts = {}
            for name, reference in expected.items():
                candidate = parse_part(archive, name)
                if etree.tostring(candidate, method="c14n") != etree.tostring(reference, method="c14n"):
                    return expected
                parts[name] = archive.read(name)
            return parts
    except (OfficeOxideError, BadZipFile, KeyError, ValueError, etree.LxmlError):
        return expected


def docm_layout(archive, names):
    """Verify the DOCM layout and locate the linked Word stories and settings."""
    if any(entry.flag_bits & 1 for entry in archive.infolist()):
        raise ValueError("암호화된 DOCM 문서는 편집할 수 없습니다.")
    if len({name.casefold() for name in names}) != len(names):
        raise ValueError(DOCM_STRUCTURE)
    try:
        types = parse_part(archive, "[Content_Types].xml")
        declarations = [node for node in types.findall(OPC_TYPE + "Override")
                        if node.get("PartName") == "/" + WORD_PART]
        if not declarations:
            declarations = [node for node in types.findall(OPC_TYPE + "Default")
                            if node.get("Extension") == "xml"]
        if (types.tag != OPC_TYPE + "Types" or len(declarations) != 1
                or declarations[0].get("ContentType") != MACRO_CONTENT_TYPES["docm"]):
            raise ValueError(DOCM_STRUCTURE)
        signature_type = "digital-signature"
        if any(signature_type in (node.get("ContentType") or "").lower() for node in types):
            raise ValueError("패키지에 디지털 서명된 DOCM 문서는 편집할 수 없습니다.")

        package_main = []
        settings = []
        stories = {WORD_PART}
        for name in sorted(names):
            if name != "_rels/.rels" and not re.fullmatch(r"(?:.*/)?_rels/[^/]+\.rels", name):
                continue
            root = parse_part(archive, name)
            relations = root.findall(OPC_REL + "Relationship")
            ids = [node.get("Id") for node in relations]
            if (root.tag != OPC_REL + "Relationships" or len(relations) != len(root.findall("*"))
                    or not all(ids) or len(set(ids)) != len(ids)):
                raise ValueError(DOCM_STRUCTURE)
            for node in relations:
                kind = node.get("Type", "")
                if "/digital-signature/" in kind.lower():
                    raise ValueError("패키지에 디지털 서명된 DOCM 문서는 편집할 수 없습니다.")
                if name == "_rels/.rels" and kind == WORD_REL + "officeDocument":
                    package_main.append(docm_target(node, "", names))
                elif name == "word/_rels/document.xml.rels":
                    relationship = kind.rsplit("/", 1)[-1]
                    if relationship == "settings":
                        if kind != WORD_REL + relationship:
                            raise ValueError(DOCM_STRUCTURE)
                        settings.append(docm_target(node, "word", names))
                    elif relationship in ("header", "footer", "footnotes", "endnotes"):
                        if kind != WORD_REL + relationship:
                            raise ValueError(DOCM_STRUCTURE)
                        target = docm_target(node, "word", names)
                        if word_story(target) != relationship:
                            raise ValueError(DOCM_STRUCTURE)
                        stories.add(target)
                    elif relationship == "vbaProject":
                        docm_target(node, "word", names)
                elif kind.rsplit("/", 1)[-1].startswith("vbaProjectSignature"):
                    parent_directory = name.rsplit("_rels/", 1)[0].rstrip("/")
                    docm_target(node, parent_directory, names)

        if package_main != [WORD_PART] or len(settings) > 1:
            raise ValueError(DOCM_STRUCTURE)
        # Inspect a conventional settings part as well when a producer left it unlinked.
        return set(settings) | ({"word/settings.xml"} & names), stories
    except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError, NotImplementedError) as error:
        raise ValueError(DOCM_STRUCTURE) from error


def docm_target(relation, directory, names):
    if relation.get("TargetMode", "Internal") != "Internal":
        raise ValueError(DOCM_STRUCTURE)
    target = unquote(relation.get("Target", ""))
    if not target or any(char in target for char in "\\:#?"):
        raise ValueError(DOCM_STRUCTURE)
    path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(directory, target))
    if path not in names or path.startswith("../"):
        raise ValueError(DOCM_STRUCTURE)
    return path


def package_signature_status(archive, names, types, relationships, target):
    if not package_has_signature(archive, names):
        return "absent"

    def part_type(name):
        media_types = [node.get("ContentType", "").lower() for node in types.findall(OPC_TYPE + "Override")
                       if node.get("PartName") == "/" + name]
        if not media_types:
            suffix = posixpath.splitext(name)[1][1:].lower()
            media_types = [node.get("ContentType", "").lower() for node in types.findall(OPC_TYPE + "Default")
                           if node.get("Extension", "").lower() == suffix]
        return media_types[0] if len(media_types) == 1 else None

    origins = [node for node in relationships() if node.get("Type") == PACKAGE_SIGNATURE_REL + "origin"]
    origin = target(origins[0], "", allow_empty=True) if len(origins) == 1 else None
    if not origin or part_type(origin) != PACKAGE_SIGNATURE_TYPE + "origin":
        return "incomplete"
    signatures = [target(node, origin) for node in relationships(origin)
                  if node.get("Type") == PACKAGE_SIGNATURE_REL + "signature"]
    if not signatures or None in signatures or len(set(signatures)) != len(signatures):
        return "incomplete"
    for name in signatures:
        if part_type(name) != PACKAGE_SIGNATURE_TYPE + "xmlsignature+xml":
            return "incomplete"
        root = parse_part(archive, name)
        if (root.tag != XML_SIGNATURE + "Signature"
                or root.find(XML_SIGNATURE + "SignedInfo") is None
                or not (root.findtext(XML_SIGNATURE + "SignatureValue") or "").strip()):
            return "incomplete"
    return "present_unverified"


def office_part_readable(archive, name):
    """Read through EOF so ZIP validates the member's checksum."""
    try:
        with archive.open(name) as member:
            while member.read(64 * 1024):
                pass
    except (BadZipFile, EOFError, OSError, NotImplementedError, RuntimeError, CompressionError):
        return False
    return True


def office_macro_status(extension, data):
    """Inspect stored OPC relationships. This does not validate signature bytes or trust."""
    if extension not in MACRO_CONTENT_TYPES:
        raise ValueError("DOCM·XLSM·PPTM 문서를 선택하세요.")
    unreadable = dict(vba_project="unreadable", vba_signature="unreadable", package_signature="unreadable")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = set(archive.namelist())
            if (sum(entry.file_size for entry in entries) > 100 * 1024 * 1024 or
                    len({name.casefold() for name in names}) != len(entries) or
                    any(entry.flag_bits & 1 for entry in entries)):
                return unreadable

            def relationships(part=""):
                directory, basename = posixpath.split(part)
                path = posixpath.join(directory, "_rels", basename + ".rels")
                if path not in names:
                    return []
                root = parse_part(archive, path)
                if root.tag != OPC_REL + "Relationships":
                    raise ValueError("잘못된 관계 파트입니다.")
                return root.findall(OPC_REL + "Relationship")

            def target(relation, source, *, allow_empty=False):
                try:
                    name = docm_target(relation, posixpath.dirname(source), names)
                except ValueError:
                    return None
                entry = archive.getinfo(name)
                return name if not entry.is_dir() and (entry.file_size or allow_empty) else None

            main = ZIP_MARKERS[extension]
            if main not in names:
                return unreadable
            types = parse_part(archive, "[Content_Types].xml")
            if types.tag != OPC_TYPE + "Types":
                return unreadable
            content_types = [(node.get("ContentType") or "").lower() for node in types]
            projects = [node for node in relationships(main) if node.get("Type") == VBA_REL]
            project_marked = (bool(projects) or "application/vnd.ms-office.vbaproject" in content_types or
                              any(posixpath.basename(name).lower() == "vbaproject.bin" for name in names))
            project = target(projects[0], main) if len(projects) == 1 else None
            signatures = [node for node in relationships(project) if node.get("Type", "").startswith(
                VBA_REL + "Signature")] if project else []
            signature_marked = (bool(signatures) or
                                any(kind.startswith("application/vnd.ms-office.vbaprojectsignature")
                                    for kind in content_types) or
                                any(posixpath.basename(name).lower().startswith("vbaprojectsignature")
                                    for name in names))
            signature = "absent"
            if signature_marked:
                signature_parts = [target(node, project) for node in signatures]
                if (not signature_parts or None in signature_parts or project in signature_parts or
                        len(set(signature_parts)) != len(signature_parts)):
                    signature = "incomplete"
                elif all(office_part_readable(archive, name) for name in signature_parts):
                    signature = "present_unverified"
                else:
                    signature = "unreadable"
            try:
                package_signature = package_signature_status(archive, names, types, relationships, target)
            except (BadZipFile, EOFError, ValueError, etree.XMLSyntaxError, OSError,
                    NotImplementedError, RuntimeError, CompressionError):
                package_signature = "unreadable"
            project_status = "incomplete" if project_marked else "absent"
            if project:
                project_status = "present" if office_part_readable(archive, project) else "unreadable"
            return dict(vba_project=project_status, vba_signature=signature, package_signature=package_signature)
    except (BadZipFile, EOFError, KeyError, etree.XMLSyntaxError, ValueError, OSError,
            NotImplementedError, RuntimeError, CompressionError):
        return unreadable


def word_story(path):
    match = re.fullmatch(r"word/(?:(header|footer)\d+|(document|footnotes|endnotes))\.xml", path)
    return (match[1] or match[2]) if match else None


def office_parts(archive, extension, *, reviewing=False):
    names = set(archive.namelist())
    if extension in WORD_OOXML_EXTENSIONS:
        macro = extension == "docm"
        if macro:
            settings_parts, stories = docm_layout(archive, names)
        else:
            settings_parts = {"word/settings.xml"} & names
            stories = {name for name in names if word_story(name)}
        tag = f"{{{WORD}}}"
        for path in settings_parts:
            settings = parse_part(archive, path)
            if macro and settings.tag != tag + "settings":
                raise ValueError(DOCM_STRUCTURE)
            if any(node.get(tag + "enforcement") in ("1", "true", "on")
                   for node in settings.findall(".//{*}documentProtection")):
                raise ValueError("편집이 제한된 Word 문서입니다.")
            if macro and settings.find(tag + "writeProtection") is not None:
                raise ValueError("쓰기 보호가 설정된 DOCM 문서는 편집할 수 없습니다.")
            tracking = settings.find(tag + "trackRevisions")
            if macro and not reviewing and tracking is not None and tracking.get(tag + "val") not in ("0", "false", "off"):
                raise ValueError("변경 추적이 켜진 DOCM에서는 기존 변경 추적 검토만 지원합니다.")
        paths = sorted(stories, key=lambda name: (name != WORD_PART, name))
        if macro:
            for path in paths:
                root = parse_part(archive, path)
                if root.tag != tag + WORD_STORIES[word_story(path)] or (
                        path == WORD_PART and len(root.findall(tag + "body")) != 1):
                    raise ValueError(DOCM_STRUCTURE)
        return WORD, paths
    if extension in ("pptx", "pptm"):
        return SLIDE, [path for _, path in ordered_parts(archive, ZIP_MARKERS[extension], "sldId", ())]
    raise ValueError("본문 편집을 지원하는 DOCX 또는 PPTX 문서를 선택하세요.")


def tracked_docx_body(archive, extension="docx"):
    office_parts(archive, extension, reviewing=True)
    root = parse_part(archive, "word/document.xml")
    body = root.find(f"{{{WORD}}}body")
    if root.tag != f"{{{WORD}}}document" or body is None:
        raise ValueError("변경 추적을 읽을 수 있는 Word 본문이 없습니다.")
    return root, body


def tracked_body_changes(body):
    tag = f"{{{WORD}}}"
    revisions = {tag + "ins": ("insertion", tag + "t"), tag + "del": ("deletion", tag + "delText")}
    containers = {body.tag, tag + "tbl", tag + "tr", tag + "tc"}
    change_id = 0
    for paragraph_number, paragraph in enumerate(body.iter(tag + "p"), 1):
        if any(parent.tag not in containers for parent in paragraph.iterancestors() if parent is not body.getparent()):
            continue
        for change in paragraph.iterchildren(*revisions):
            kind, text_tag = revisions[change.tag]
            runs = list(change)
            if not runs or not all(
                run.tag == tag + "r" and
                run.find(text_tag) is not None and
                all(child.tag in (tag + "rPr", text_tag) for child in run) and
                not any(run.iter(tag + "rPrChange"))
                for run in runs
            ):
                continue
            change_id += 1
            yield change_id, paragraph_number, kind, text_tag, change


def docx_tracked_changes(data, *, extension="docx"):
    """Read editable tracked insertions and deletions from a Word OOXML main body."""
    tag = f"{{{WORD}}}"
    try:
        with open_package(data) as archive:
            _, body = tracked_docx_body(archive, extension)
            changes = []
            for change_id, paragraph, kind, text_tag, change in tracked_body_changes(body):
                text = "".join(node.text or "" for run in change for node in run.iterchildren(text_tag))
                changes.append({
                    "id": change_id, "paragraph": paragraph, "kind": kind,
                    "author": (change.get(tag + "author") or "")[:200],
                    "date": (change.get(tag + "date") or "")[:64],
                    "text": text[:2000], "text_truncated": len(text) > 2000,
                })
            return changes
    except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError) as error:
        raise ValueError("Word 변경 추적을 읽을 수 없습니다.") from error


def resolve_docx_tracked_change(data, change_id, action, *, extension="docx"):
    if type(change_id) is not int or change_id < 1 or action not in ("accept", "reject"):
        raise ValueError("변경 번호와 수락 또는 거절 작업을 확인하세요.")
    with open_package(data) as archive:
        root, body = tracked_docx_body(archive, extension)
        for number, _, kind, text_tag, change in tracked_body_changes(body):
            if number != change_id:
                continue
            if (kind, action) in (("insertion", "accept"), ("deletion", "reject")):
                for run in list(change):
                    if kind == "deletion":
                        for node in run.iterchildren(text_tag):
                            node.tag = f"{{{WORD}}}t"
                    change.addprevious(run)
            change.getparent().remove(change)
            return rewrite_package(archive, {"word/document.xml": root})
    raise ValueError("이 버전에서 처리할 수 있는 변경 번호가 없습니다.")


def record_docx_block_edit(archive, block, replacement):
    """Record one inline text change while preserving the source runs."""
    _, _, path, root, tag, paragraph, nodes = block
    unsupported = "변경 추적은 본문의 일반 텍스트 범위를 지원합니다. 필드나 기존 변경 표시를 가로지르는 범위는 편집할 수 없습니다."
    if path != "word/document.xml" or not all(
        parent.tag in {tag + name for name in ("body", "tbl", "tr", "tc", "document")}
        for parent in paragraph.iterancestors()
    ):
        raise ValueError(unsupported)
    original = "".join(node.text for node in nodes)
    valid_text(replacement, 20000)
    runs = []
    for node in paragraph:
        if node.tag == tag + "pPr":
            continue
        marked = node.tag in (tag + "ins", tag + "del")
        children = list(node) if marked else [node]
        text_tag = tag + ("delText" if node.tag == tag + "del" else "t")
        text = []
        for run in children:
            texts = run.findall(text_tag)
            if (run.tag != tag + "r" or len(texts) > 1
                    or any(child.tag not in (tag + "rPr", text_tag) for child in run)
                    or any(run.iter(tag + "rPrChange"))):
                raise ValueError(unsupported)
            text.extend(item.text or "" for item in texts)
        if not children:
            raise ValueError(unsupported)
        runs.append((node, "" if node.tag == tag + "del" else "".join(text),
                     children[0], children[-1]))
    if "".join(text for _, text, _, _ in runs) != original:
        raise ValueError(unsupported)

    start = next((i for i, (a, b) in enumerate(zip(original, replacement)) if a != b),
                 min(len(original), len(replacement)))
    suffix = 0
    while (suffix < min(len(original), len(replacement)) - start
           and original[-1-suffix] == replacement[-1-suffix]):
        suffix += 1
    end = len(original) - suffix
    inserted_text = replacement[start:len(replacement)-suffix]

    used = set()
    for name in archive.namelist():
        if re.fullmatch(r"word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml", name):
            part = root if name == path else parse_part(archive, name)
            used.update(int(value) for item in part.iter()
                        if (value := item.get(tag + "id")) and re.fullmatch(r"[0-9]{1,18}", value))
    revision_id = 0
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def revision(kind):
        nonlocal revision_id
        while revision_id in used:
            revision_id += 1
        used.add(revision_id)
        return etree.Element(tag + kind, {tag + "id": str(revision_id),
                                         tag + "author": "GitDoc", tag + "date": timestamp})

    def text_run(template, value, *, deleted=False):
        result = deepcopy(template) if template is not None else etree.Element(tag + "r")
        for child in result.findall(tag + "t"):
            result.remove(child)
        child = etree.SubElement(result, tag + ("delText" if deleted else "t"))
        child.set(XML_SPACE, "preserve")
        child.text = value
        return result

    deletion = revision("del") if end > start else None
    before, after = [], []
    offset = 0
    inherited, replaced = None, None
    for node, text, first_run, last_run in runs:
        limit = offset + len(text)
        if limit <= start:
            before.append(node)
            if node.tag != tag + "del" and (text or inherited is None):
                inherited = last_run
        elif offset >= end:
            after.append(node)
            if node.tag != tag + "del" and inherited is None:
                inherited = first_run
        else:
            if node.tag != tag + "r":
                raise ValueError(unsupported)
            local_start = max(0, start - offset)
            local_end = min(len(text), end - offset)
            if not text:
                before.append(node)
            if local_start:
                before.append(text_run(node, text[:local_start]))
            if local_end > local_start:
                deletion.append(text_run(node, text[local_start:local_end], deleted=True))
                if replaced is None:
                    replaced = node
            if local_end < len(text):
                after.append(text_run(node, text[local_end:]))
            if local_start or inherited is None:
                inherited = node
        offset = limit
    for node, _, _, _ in runs:
        paragraph.remove(node)
    paragraph.extend(before)
    if deletion is not None:
        paragraph.append(deletion)
    if inserted_text:
        insertion = revision("ins")
        insertion.append(text_run(replaced if replaced is not None else inherited, inserted_text))
        paragraph.append(insertion)
    paragraph.extend(after)
    return rewrite_package(archive, {path: root})


def docm_field_paragraphs(root):
    """Include paragraphs covered by complex fields that cross a paragraph boundary."""
    tag = f"{{{WORD}}}"
    paragraphs = set()
    depth = 0
    for node in root.iter(tag + "p", tag + "fldChar"):
        if node.tag == tag + "p":
            if depth:
                paragraphs.add(node)
        elif node.get(tag + "fldCharType") == "begin":
            depth += 1
        elif node.get(tag + "fldCharType") == "end":
            depth = max(0, depth - 1)
    return paragraphs


def docm_has_edit_barrier(node):
    tag = f"{{{WORD}}}"
    blocked = (tag + name for name in (
        "sdt", "fldSimple", "fldChar", "instrText", "ins", "del", "moveFrom", "moveTo",
        "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
        "pPrChange", "rPrChange", "tcPrChange", "trPrChange", "tblPrChange",
        "permStart", "permEnd",
    ))
    return next(node.iter(*blocked), None) is not None


def docm_editable_paragraph(paragraph):
    # Direct edits must not rewrite field results, locked controls, or unresolved revisions.
    tag = f"{{{WORD}}}"
    containers = {tag + name for name in (
        "document", "body", "tbl", "tr", "tc", "hdr", "ftr",
        "footnotes", "footnote", "endnotes", "endnote",
    )}
    return (all(node.tag in containers for node in paragraph.iterancestors())
            and not docm_has_edit_barrier(paragraph))


def office_replace(extension, data, find, replacement):
    parts = {}
    count = 0
    with open_package(data) as archive:
        namespace, paths = office_parts(archive, extension)
        for name in paths:
            root = parse_part(archive, name)
            changed = 0
            field_paragraphs = docm_field_paragraphs(root) if extension == "docm" else ()
            for paragraph in root.iter(f"{{{namespace}}}p"):
                if extension == "docm" and (paragraph in field_paragraphs or not docm_editable_paragraph(paragraph)):
                    continue
                for runs in text_groups(paragraph, namespace, native_docm=extension == "docm"):
                    changed += edit_runs(runs, find, replacement, MAX_REPLACEMENTS - count - changed)
            if changed:
                parts[name] = root
                count += changed
        if not count:
            raise ValueError("편집 가능한 텍스트에서 찾을 문구가 없습니다.")
        if extension in ("docx", "pptx"):
            parts = oxide_text_parts(extension, data, find, replacement, parts, count)
        return rewrite_package(archive, parts)


def office_blocks(archive, extension, *, include_empty=False):
    namespace, paths = office_parts(archive, extension)
    tag = f"{{{namespace}}}"
    number = 0
    for section, path in enumerate(paths, 1):
        root = parse_part(archive, path)
        name = Path(path).stem
        if namespace == SLIDE:
            group = f"슬라이드 {section}"
        else:
            group = {"document": "본문", "footnotes": "각주", "endnotes": "미주"}.get(
                name, name.replace("header", "머리글 ").replace("footer", "바닥글 "))
        field_paragraphs = docm_field_paragraphs(root) if extension == "docm" else ()
        for ordinal, paragraph in enumerate(root.iter(tag + "p")):
            plain = (docx_paragraph_runs(paragraph)
                     if extension == "docx" and include_empty == "stable" and path == WORD_PART else None)
            runs = [node for node in plain if office_run_text(node)] if plain is not None else None
            groups = ([runs] if runs else []) if runs is not None else list(
                text_groups(paragraph, namespace, native_docm=extension == "docm"))
            if include_empty and not groups and all(
                child.tag in {tag + "pPr", tag + "endParaRPr"} or
                child.tag == tag + "r" and all(
                    item.tag == tag + "rPr" or item.tag == tag + "t" and not item.text for item in child
                ) for child in paragraph
            ):
                if include_empty == "stable":
                    # The paged DOCX editor needs empty caret targets without changing existing block IDs.
                    yield (section << 48) + (1 << 32) + ordinal, group, path, root, tag, paragraph, []
                    continue
                groups = [[]]
            if extension == "docm" and (paragraph in field_paragraphs or not docm_editable_paragraph(paragraph)):
                number += len(groups)
                continue
            for runs in groups:
                number += 1
                yield number, group, path, root, tag, paragraph, runs


def odt_edit_targets(data):
    try:
        return inspect_odt(data, open_package, parse_part)
    except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError, RecursionError) as error:
        raise ValueError("ODT 문서 구조를 읽을 수 없습니다.") from error


# Native ODP block IDs live above converted PPTX numbering so a stale ID can never
# address a different paragraph of the converted copy.
ODP_NATIVE_BLOCK = 1 << 40


def odp_native_blocks(data):
    """Read a simple ODP without conversion; raises UnsupportedOdp outside scope."""
    blocks = []
    for slide in odp_slides(data):
        section = f"슬라이드 {slide['number']}" + (" · 숨김" if slide["hidden"] else "")
        for text in slide["paragraphs"]:
            blocks.append({"id": ODP_NATIVE_BLOCK + len(blocks) + 1, "section": section,
                           "text": text, "hidden": slide["hidden"]})
    return blocks


def odp_converted_changes(native, converted, changes):
    """Map native ODP block IDs to the converted PPTX paragraphs with the same text."""
    try:
        with open_package(converted) as archive:
            targets = [(number, "".join(map(office_run_text, runs)))
                       for number, *_, runs in office_blocks(archive, "pptx", include_empty=True)]
    except (BadZipFile, KeyError, etree.XMLSyntaxError, OSError) as error:
        raise ValueError("ODP 변환본을 읽을 수 없습니다. 원본은 바뀌지 않았습니다.") from error
    if [block["text"] for block in native] == [text for _, text in targets]:
        pairs = zip(native, targets)
    else:
        filled = [block for block in native if block["text"]]
        matches = [target for target in targets if target[1]]
        if [block["text"] for block in filled] != [text for _, text in matches]:
            raise ValueError("ODP 변환본의 슬라이드 텍스트가 원본과 달라 편집할 수 없습니다. 원본은 바뀌지 않았습니다.")
        pairs = zip(filled, matches)
    mapping = {block["id"]: number for block, (number, _) in pairs}
    if any(change.get("id") not in mapping for change in changes):
        raise ValueError("편집할 단락 또는 변경 내용을 확인하세요.")
    return [dict(change, id=mapping[change["id"]]) for change in changes]


def editable_office_blocks(extension, data):
    if extension == "odt":
        return odt_edit_targets(data)["blocks"]
    if extension == "ppt" and legacy_ppt.enabled():
        return legacy_ppt.blocks(read_ppt_edit_deck(data))
    if extension == "odp":
        try:
            return odp_native_blocks(data)
        except UnsupportedOdp:
            pass  # The existing conversion path keeps handling ODPs outside the reading scope.
    target = OFFICE_EDIT_FORMATS.get(extension, extension)
    if target != extension:
        data = convert_for_edit(extension, target, data)
    with open_package(data) as archive:
        return [{"id": number, "section": section, "text": "".join(run.text for run in runs)}
                for number, section, _, _, _, _, runs in office_blocks(
                    archive, target, include_empty=extension not in ("docx", "pptx"))]


WORD_FLOW = {
    "keep_next": "keepNext", "keep_lines": "keepLines",
    "page_break_before": "pageBreakBefore", "widow_control": "widowControl",
}
WORD_SPACING = {"space_before": "before", "space_after": "after", "line_spacing": "line"}
WORD_INDENT = {"indent_left": "left", "indent_right": "right", "first_line": "firstLine"}
WORD_PARAGRAPH_ORDER = (
    "pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr",
    "suppressLineNumbers", "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku",
    "wordWrap", "overflowPunct", "topLinePunct", "autoSpaceDE", "autoSpaceDN",
    "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing",
    "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment",
    "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr", "sectPr", "pPrChange",
)


def word_paragraph_property(properties, tag, name):
    current = properties.find(tag + name)
    if current is not None:
        return current
    position = WORD_PARAGRAPH_ORDER.index(name)
    later = {tag + item for item in WORD_PARAGRAPH_ORDER[position + 1:]}
    index = next((index for index, child in enumerate(properties) if child.tag in later), len(properties))
    node = etree.Element(tag + name)
    properties.insert(index, node)
    return node


def format_word_paragraph(tag, paragraph, settings):
    properties = paragraph.find(tag + "pPr")
    if properties is None:
        properties = etree.Element(tag + "pPr")
        paragraph.insert(0, properties)
    for name, value in settings.items():
        if name in WORD_FLOW:
            node = word_paragraph_property(properties, tag, WORD_FLOW[name])
            node.set(tag + "val", str(int(value)))
        elif name in WORD_SPACING:
            attribute = WORD_SPACING[name]
            node = word_paragraph_property(properties, tag, "spacing")
            if name == "line_spacing":
                node.set(tag + "lineRule", "auto")
            else:
                for suffix in ("Lines", "Autospacing"):
                    node.attrib.pop(tag + attribute + suffix, None)
            node.set(tag + attribute, str(value))
        else:
            attribute = WORD_INDENT[name]
            node = word_paragraph_property(properties, tag, "ind")
            if name == "first_line":
                for other in ("firstLine", "hanging", "firstLineChars", "hangingChars"):
                    node.attrib.pop(tag + other, None)
                attribute = "hanging" if value < 0 else attribute
            else:
                alias = "start" if name == "indent_left" else "end"
                for other in (attribute + "Chars", alias, alias + "Chars"):
                    node.attrib.pop(tag + other, None)
            node.set(tag + attribute, str(abs(value)))


def validate_word_paragraph(settings):
    if not isinstance(settings, dict) or not settings:
        raise ValueError("문단 서식을 확인하세요.")
    for name, value in settings.items():
        if name in WORD_FLOW and type(value) is bool:
            continue
        if type(value) is int and (
            name in ("space_before", "space_after", "indent_left", "indent_right") and 0 <= value <= 1440
            or name == "first_line" and -1440 <= value <= 1440
            or name == "line_spacing" and 120 <= value <= 720
        ):
            continue
        raise ValueError("문단 서식을 확인하세요.")


def format_block(tag, paragraph, runs, style):
    word = tag == f"{{{WORD}}}"
    align = style.get("align")
    if align:
        properties = paragraph.find(tag + "pPr")
        if properties is None:
            properties = etree.Element(tag + "pPr")
            paragraph.insert(0, properties)
        if word:
            justification = word_paragraph_property(properties, tag, "jc")
            justification.set(tag + "val", "both" if align == "justify" else align)
        else:
            properties.set("algn", {"left": "l", "center": "ctr", "right": "r", "justify": "just"}[align])
    if "paragraph" in style:
        format_word_paragraph(tag, paragraph, style["paragraph"])
    if not (style.keys() - {"align", "paragraph"}):
        return
    for content in runs:
        run = content.getparent()
        if run.tag != tag + "r":
            continue
        properties = run.find(tag + "rPr")
        if properties is None:
            properties = etree.Element(tag + "rPr")
            run.insert(0, properties)
        for name, attribute in (("bold", "b"), ("italic", "i"), ("underline", "u"),
                                ("size", "sz"), ("font", "rFonts")):
            if name not in style:
                continue
            value = style[name]
            if word:
                prop = properties.find(tag + attribute)
                if name == "underline" and value and prop is not None and (
                        prop.get(tag + "val", "single") not in ("0", "false", "off", "none")):
                    continue
                if prop is None:
                    prop = etree.SubElement(properties, tag + attribute)
                if name == "font":
                    for script in ("ascii", "hAnsi", "eastAsia", "cs"):
                        prop.set(tag + script, value)
                    for attr in tuple(prop.attrib):
                        if attr.lower().endswith("theme"):
                            del prop.attrib[attr]
                else:
                    val = str(value * 2) if name == "size" else ("single" if value else "none") if name == "underline" else str(int(value))
                    prop.set(tag + "val", val)
                    if name == "size":
                        complex_size = properties.find(tag + "szCs")
                        if complex_size is None:
                            complex_size = etree.Element(tag + "szCs")
                            prop.addnext(complex_size)
                        complex_size.set(tag + "val", val)
            elif name == "font":
                for script in ("latin", "ea", "cs"):
                    prop = properties.find(tag + script)
                    if prop is None:
                        prop = etree.Element(tag + script)
                        later = ("ea", "cs", "sym", "hlinkClick", "hlinkMouseOver", "rtl", "extLst")
                        order = later[later.index(script) + 1:] if script in later else later
                        index = next((i for i, child in enumerate(properties) if child.tag in {tag + name for name in order}), len(properties))
                        properties.insert(index, prop)
                    prop.set("typeface", value)
            else:
                val = str(value * 100) if name == "size" else ("sng" if value else "none") if name == "underline" else str(int(value))
                properties.set(attribute, val)
        if word:
            for name, attribute, value in (
                ("strike", "strike", "1" if style.get("strike") else "0"),
                ("script", "vertAlign", style.get("script")),
                ("highlight", "highlight", style.get("highlight")),
            ):
                if name not in style:
                    continue
                if name == "strike" and style["strike"]:
                    double_strike = properties.find(tag + "dstrike")
                    if double_strike is not None and double_strike.get(tag + "val", "1") not in (
                        "0", "false", "off", "none"
                    ):
                        continue
                prop = properties.find(tag + attribute)
                if prop is None:
                    prop = etree.SubElement(properties, tag + attribute)
                prop.set(tag + "val", value)
                if name == "strike" and not style["strike"]:
                    double_strike = properties.find(tag + "dstrike")
                    if double_strike is None:
                        double_strike = etree.SubElement(properties, tag + "dstrike")
                    double_strike.set(tag + "val", "0")
        if "color" in style:
            color = style["color"].upper()
            if word:
                prop = properties.find(tag + "color")
                if prop is None:
                    prop = etree.SubElement(properties, tag + "color")
                prop.attrib.clear()
                prop.set(tag + "val", color)
            else:
                fills = {tag + name for name in ("noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill")}
                for child in tuple(properties):
                    if child.tag in fills:
                        properties.remove(child)
                fill = etree.Element(tag + "solidFill")
                line = properties.find(tag + "ln")
                properties.insert(properties.index(line) + 1 if line is not None else 0, fill)
                etree.SubElement(fill, tag + "srgbClr", val=color)


def split_selected_word_runs(tag, runs, selection):
    start, end = selection
    all_runs, selected = [], []
    offset = 0
    for content in runs:
        value = office_run_text(content)
        left, right = max(0, start - offset), min(len(value), end - offset)
        offset += len(value)
        if left >= right:
            all_runs.append(content)
        else:
            run = content.getparent()
            if run.tag != tag + "r":
                raise ValueError("이 글자 범위의 글꼴을 바꿀 수 없습니다.")
            properties = run.find(tag + "rPr")
            position = run.index(content)
            before = [child for child in run[:position] if child is not properties]
            after = list(run[position + 1:])
            if not before and not after and left == 0 and right == len(value):
                all_runs.append(content)
                selected.append(content)
                continue
            for preceding, fragment_text, following, is_selected in (
                (before, value[:left], [], False), ([], value[left:right], [], True),
                ([], value[right:], after, False),
            ):
                if not preceding and not following and not fragment_text:
                    continue
                fragment = run.makeelement(run.tag, attrib=dict(run.attrib))
                if properties is not None:
                    fragment.append(deepcopy(properties))
                fragment.extend(preceding)
                if fragment_text:
                    node = deepcopy(content)
                    if node.tag != tag + "br":
                        node.text = fragment_text
                    if node.text and node.text.strip() != node.text:
                        node.set(XML_SPACE, "preserve")
                    all_runs.append(node)
                    if is_selected:
                        selected.append(node)
                    fragment.append(node)
                fragment.extend(following)
                run.addprevious(fragment)
            run.getparent().remove(run)
    return all_runs, selected


def word_mark_active(operation, runs):
    tag = f"{{{WORD}}}"
    mark = {"bold": "b", "italic": "i", "underline": "u"}[operation]
    return all(
        (prop := run.getparent().find(f"{tag}rPr/{tag}{mark}")) is not None
        and prop.get(tag + "val", "1") not in ("0", "false", "off", "none")
        for run in runs
    )


def replace_office_blocks(extension, data, changes, *, allow_line_breaks=False, include_empty=False,
                          font_selection=None, character_sizes=(), toggle_word_mark=None,
                          character_marks=(), anchored_replacement=None, paged_marks=False):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 1000:
        raise ValueError("한 번에 변경할 텍스트 단락은 1~1,000개까지 선택하세요.")
    edits = {}
    for change in changes:
        block_id = change["id"]
        if type(block_id) is not int or block_id < 1 or block_id in edits:
            raise ValueError("단락 번호를 확인하세요.")
        style = change.get("style", {})
        if any(type(style.get(key, False)) is not bool for key in ("bold", "italic", "underline", "strike")) or (
            "align" in style and style["align"] not in ("left", "center", "right", "justify")
        ) or ("size" in style and (type(style["size"]) is not int or not 6 <= style["size"] <= 120)):
            raise ValueError("단락 서식을 확인하세요.")
        if "font" in style and not valid_text(style["font"], 100).strip():
            raise ValueError("글꼴 이름을 확인하세요.")
        if "color" in style and not re.fullmatch(r"[0-9A-Fa-f]{6}", style["color"]):
            raise ValueError("글자 색을 확인하세요.")
        supported = {"bold", "italic", "underline", "align", "size", "font", "color"}
        if extension == "docx" and paged_marks:
            supported.add("strike")
        if extension == "docm":
            supported.update(("strike", "script", "highlight", "paragraph"))
            if "paragraph" in style:
                validate_word_paragraph(style["paragraph"])
            if (type(style.get("strike", False)) is not bool
                    or style.get("script", "baseline") not in ("baseline", "superscript", "subscript")
                    or style.get("highlight", "none") not in (*WORD_HIGHLIGHTS.values(), "none")):
                raise ValueError("글자 서식을 확인하세요.")
        if style.keys() - supported:
            raise ValueError("지원하는 단락 서식을 선택하세요.")
        edits[block_id] = valid_text(change["text"], 20000, multiline=allow_line_breaks), style
    parts = {}
    with open_package(data) as archive:
        for number, _, path, root, tag, paragraph, runs in office_blocks(
            archive, extension, include_empty=include_empty
        ):
            if number not in edits:
                continue
            replacement, style = edits.pop(number)
            original = "".join(map(office_run_text, runs))
            # Adapt soft breaks in the edited paragraph to the character-run
            # replacement algorithm. Serialize them back as breaks below.
            if original != replacement:
                for run in runs:
                    if run.tag == tag + "br":
                        run.tag = tag + "t"
                        run.text = "\n"
            if not runs and (replacement or style):
                content = paragraph.find(f"{tag}r/{tag}t")
                if content is None:
                    run = paragraph.find(tag + "r")
                    if run is None:
                        run = etree.Element(tag + "r")
                        end_properties = paragraph.find(tag + "endParaRPr")
                        paragraph.insert(paragraph.index(end_properties) if end_properties is not None else len(paragraph), run)
                    if tag == f"{{{WORD}}}" and run.find(tag + "rPr") is None:
                        inherited = paragraph.find(f"{tag}pPr/{tag}rPr")
                        if inherited is not None:
                            run.insert(0, deepcopy(inherited))
                    content = etree.SubElement(run, tag + "t", {XML_SPACE: "preserve"})
                elif tag == f"{{{WORD}}}" and content.getparent().find(tag + "rPr") is None:
                    inherited = paragraph.find(f"{tag}pPr/{tag}rPr")
                    if inherited is not None:
                        content.getparent().insert(0, deepcopy(inherited))
                content.text = replacement
                runs = [content]
            elif original != replacement:
                prefix = len(os.path.commonprefix((original, replacement)))
                suffix = len(os.path.commonprefix((original[prefix:][::-1], replacement[prefix:][::-1])))
                starts = [0]
                for run in runs:
                    starts.append(starts[-1] + len(run.text))
                if anchored_replacement is not None:
                    first, last = anchored_replacement
                    remaining = len(original) - last
                    if not (0 <= first <= last <= len(original)
                            and first + remaining <= len(replacement)
                            and original[:first] == replacement[:first]
                            and original[last:] == replacement[len(replacement) - remaining:]):
                        raise ValueError("편집할 글자 위치를 다시 확인하세요.")
                    prefix, suffix = first, remaining
                old_middle = original[prefix:len(original) - suffix]
                new_middle = replacement[prefix:len(replacement) - suffix]
                if insertions := multiline_insertions(old_middle, new_middle):
                    for position, text in reversed(insertions):
                        offset = prefix + position
                        replace_run_span(runs, starts, offset, offset, text)
                else:
                    replace_run_span(runs, starts, prefix, len(original) - suffix, new_middle)
                for run in runs:
                    if run.text and run.text.strip() != run.text:
                        run.set(XML_SPACE, "preserve")
            if "paragraph" in style and WORD_FLOW.keys() & style["paragraph"].keys() and (
                    path != WORD_PART or paragraph.getparent().tag != tag + "body"):
                raise ValueError("페이지 흐름은 DOCM의 최상위 본문 문단에서 설정하세요.")
            for first, last, mask, enabled in character_marks:
                runs, targets = split_selected_word_runs(tag, runs, (first, last))
                marks = {name: bool(enabled & (1 << bit)) for bit, name in
                         enumerate(("bold", "italic", "underline", "strike")) if mask & (1 << bit)}
                if mask & 48:
                    marks["script"] = {16: "superscript", 32: "subscript"}.get(enabled & 48, "baseline")
                format_block(tag, paragraph, targets, marks)
            if style or toggle_word_mark:
                targets = runs
                if font_selection is not None:
                    runs, targets = split_selected_word_runs(tag, runs, font_selection)
                if toggle_word_mark:
                    style = {**style, toggle_word_mark: not word_mark_active(toggle_word_mark, targets)}
                format_block(tag, paragraph, targets, style)
            for first, last, size in character_sizes:
                runs, targets = split_selected_word_runs(tag, runs, (first, last))
                format_block(tag, paragraph, targets, {"size": size})
            if allow_line_breaks:
                for run in runs:
                    lines = (run.text or "").split("\n")
                    if len(lines) < 2:
                        continue
                    run.text = lines[0]
                    current = run
                    for text in lines[1:]:
                        line_break = etree.Element(tag + "br")
                        current.addnext(line_break)
                        current = etree.Element(tag + "t", {XML_SPACE: "preserve"})
                        current.text = text
                        line_break.addnext(current)
            if original != replacement or style or character_sizes or character_marks:
                parts[path] = root
        if edits or not parts:
            raise ValueError("편집할 단락 또는 변경 내용을 확인하세요.")
        return rewrite_package(archive, parts)


def cell_position(address):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
    if not match:
        raise ValueError("A1과 같은 셀 주소를 입력하세요.")
    letters, row = match.groups()
    col = 0
    for letter in letters:
        col = col * 26 + ord(letter) - 64
    if int(row) > 1048576 or col > 16384:
        raise ValueError("엑셀 셀 주소 범위를 확인하세요.")
    return int(row), col


MAX_PASTE_CELLS = 1000
MAX_PASTE_TEXT = 256 * 1024


def paste_cells(anchor, text):
    if not text or len(text) > MAX_PASTE_TEXT:
        raise ValueError("붙여넣을 셀을 입력하세요. 한 번에 최대 262,144자까지 붙여넣을 수 있습니다.")
    row, column = cell_position(anchor.strip().upper())
    edits = []
    try:
        for y, record in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True)):
            # A blank line in clipboard text represents one empty cell.
            for x, value in enumerate(record or [""]):
                if len(edits) == MAX_PASTE_CELLS:
                    raise ValueError("한 번에 최대 1,000개 셀을 붙여넣을 수 있습니다.")
                edits.append((cell_address(row + y - 1, column + x - 1),
                              "clear" if not value else "text", value))
    except csv.Error as error:
        raise ValueError("붙여넣기 데이터의 따옴표 또는 필드 경계를 확인하세요.") from error
    return edits


def verify_cell_value(kind, value):
    if kind not in ("text", "number", "formula", "clear"):
        raise ValueError("셀 값 종류를 선택하세요.")
    if kind == "number":
        if (not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,3})?", value)
            or not isfinite(float(value))):
            raise ValueError("숫자 형식이 올바르지 않습니다.")
    if kind == "formula" and (not value.startswith("=") or not value[1:].strip()):
        raise ValueError("수식은 =으로 시작해야 합니다.")


def write_sheet_cell(sheet_data, namespace, address, kind, value, row, col, shared):
    row_node = next((node for node in sheet_data if node.get("r") == str(row)), None)
    cell = next((node for node in row_node if node.get("r") == address), None) if row_node is not None else None
    if kind == "clear" and (cell is None or all(
            cell.find("{*}" + name) is None for name in ("f", "v", "is"))):
        return False
    if row_node is None:
        row_node = etree.Element(namespace + "row", r=str(row))
        next_row = next((node for node in sheet_data if int(node.get("r", 0)) > row), None)
        sheet_data.insert(sheet_data.index(next_row) if next_row is not None else len(sheet_data), row_node)
    if cell is None:
        cell = etree.Element(namespace + "c", r=address)
        next_cell = next((node for node in row_node if node.tag == namespace + "c"
                          and cell_position(node.get("r", ""))[1] > col), None)
        row_node.insert(row_node.index(next_cell) if next_cell is not None else len(row_node), cell)
    formula = cell.find("{*}f")
    if formula is not None and formula.get("t") in ("array", "shared", "dataTable"):
        raise ValueError("공유·배열 수식 셀은 기존 편집기에서 수정하세요.")
    cached = cell.findtext("{*}v")
    same_number = kind == "number" and cell.get("t", "n") == "n" and cached == value and formula is None
    same_formula = kind == "formula" and formula is not None and formula.text == value[1:]
    same_text = kind == "text" and formula is None and (
        cell.get("t") == "inlineStr" and "".join(
            node.text or "" for node in cell.findall("./{*}is//{*}t")
        ) == value
        or cell.get("t") == "s" and cached in shared and shared[cached] == value
    )
    if same_number or same_formula or same_text:
        return False
    for child in list(cell):
        if child.tag in (namespace + "v", namespace + "f", namespace + "is"):
            cell.remove(child)
    cell.attrib.pop("t", None)
    if kind == "text":
        cell.set("t", "inlineStr")
        inline = etree.Element(namespace + "is")
        etree.SubElement(inline, namespace + "t", {XML_SPACE: "preserve"}).text = value
        cell.insert(0, inline)
    elif kind != "clear":
        new = etree.Element(namespace + ("f" if kind == "formula" else "v"))
        new.text = value[1:] if kind == "formula" else value
        cell.insert(0, new)
    return True


def update_worksheet(archive, path, edits, shared):
    root = parse_part(archive, path)
    if root.find("{*}sheetProtection") is not None:
        raise ValueError("보호된 시트입니다.")
    sheet_data = root.find("{*}sheetData")
    if sheet_data is None:
        raise ValueError("편집할 수 없는 시트입니다.")
    namespace = root.tag.rsplit("}", 1)[0] + "}"
    merged_ranges = []
    for merged in root.findall("./{*}mergeCells/{*}mergeCell"):
        endpoints = merged.get("ref", "").split(":")
        if len(endpoints) == 2:
            merged_ranges.append((*cell_position(endpoints[0]), *cell_position(endpoints[1])))
    formula_ranges = []
    for formula in sheet_data.findall(".//{*}f"):
        endpoints = formula.get("ref", "").split(":")
        if formula.get("t") in ("array", "shared", "dataTable") and len(endpoints) == 2:
            formula_ranges.append((*cell_position(endpoints[0]), *cell_position(endpoints[1])))
    dimensions = root.find("{*}dimension")
    limits = None
    if dimensions is not None and dimensions.get("ref"):
        endpoints = dimensions.get("ref").split(":")
        limits = (*cell_position(endpoints[0]), *cell_position(endpoints[-1]))
    changed = False
    for address, kind, value, row, col in edits:
        if any(top <= row <= bottom and left <= col <= right and (row, col) != (top, left)
               for top, left, bottom, right in merged_ranges):
            raise ValueError("병합 셀의 왼쪽 위 주소에서 편집하세요.")
        if any(top <= row <= bottom and left <= col <= right
               for top, left, bottom, right in formula_ranges):
            raise ValueError("공유·배열 수식 셀은 기존 편집기에서 수정하세요.")
        if not write_sheet_cell(sheet_data, namespace, address, kind, value, row, col, shared):
            continue
        changed = True
        if limits and not (limits[0] <= row <= limits[2] and limits[1] <= col <= limits[3]):
            root.remove(dimensions)
            limits = None
    return root if changed else None


@lru_cache(maxsize=1)
def plain_workbook_parts():
    """Use the pinned writer's default style and relationship profile."""
    writer = XlsxWriter()
    writer.add_sheet("Sheet1")
    with open_package(writer.to_bytes()) as archive:
        return {path: archive.read(path) for path in archive.namelist()
                if path not in (ZIP_MARKERS["xlsx"], PLAIN_SHEET)}


def plain_worksheet(archive):
    if sum(entry.file_size for entry in archive.infolist()) > 4 * 1024 * 1024:
        return None
    defaults = plain_workbook_parts()
    if (set(archive.namelist()) != defaults.keys() | {ZIP_MARKERS["xlsx"], PLAIN_SHEET}
            or any(archive.read(path) != content for path, content in defaults.items())):
        return None
    workbook = parse_part(archive, ZIP_MARKERS["xlsx"])
    sheets = workbook.find(SHEET_NS + "sheets")
    if (workbook.tag != SHEET_NS + "workbook" or workbook.attrib or len(workbook) != 1
            or sheets is None or sheets.attrib or len(sheets) != 1):
        return None
    sheet = sheets[0]
    if (sheet.tag != SHEET_NS + "sheet" or len(sheet) or not sheet.get("name") or sheet.get("sheetId") != "1"
            or sheet.get(f"{{{WORD_REL.rstrip('/')}}}id") != "rId1" or len(sheet.attrib) != 3):
        return None
    root = parse_part(archive, PLAIN_SHEET)
    if (root.tag != SHEET_NS + "worksheet" or root.attrib or len(root) != 1
            or root[0].tag != SHEET_NS + "sheetData" or root[0].attrib):
        return None
    addresses = set()
    previous_row = 0
    for row in root[0]:
        number = row.get("r", "")
        if (row.tag != SHEET_NS + "row" or len(row.attrib) != 1
                or not re.fullmatch(r"[1-9][0-9]{0,6}", number) or int(number) <= previous_row):
            return None
        previous_row = int(number)
        previous_column = 0
        for cell in row:
            address = cell.get("r", "")
            y, x = cell_position(address)
            if (cell.tag != SHEET_NS + "c" or y != previous_row or x <= previous_column
                    or set(cell.attrib) - {"r", "t"} or len(cell) != 1):
                return None
            previous_column = x
            value = cell[0]
            if cell.get("t", "n") == "n":
                if value.tag != SHEET_NS + "v" or value.attrib or len(value):
                    return None
                verify_cell_value("number", value.text or "")
            elif cell.get("t") == "inlineStr":
                if (value.tag != SHEET_NS + "is" or value.attrib or len(value) != 1
                        or value[0].tag != SHEET_NS + "t" or len(value[0])
                        or dict(value[0].attrib) not in ({}, {XML_SPACE: "preserve"})):
                    return None
            else:
                return None
            addresses.add(address)
    return sheet.get("name"), addresses


def rust_sheet_scope(extension, data):
    if extension != "xlsx" or os.environ.get(XLSX_RUST_ENV) != "1" or len(data) > 512 * 1024:
        return None
    try:
        with open_package(data) as archive:
            scope = plain_worksheet(archive)
        return scope if scope and scope[1] else None
    except (BadZipFile, KeyError, ValueError, OSError, RuntimeError, etree.LxmlError):
        return None


def rust_sheet_edits(scope, sheets):
    if scope is None or sheets.keys() != {scope[0]}:
        return None
    edits = sheets[scope[0]]
    if len(edits) > 128 or any(address not in scope[1] or kind not in ("number", "text")
                              for address, kind, _, _, _ in edits):
        return None
    rows, columns = zip(*((row, col) for _, _, _, row, col in edits))
    if (max(rows) - min(rows) + 1) * (max(columns) - min(columns) + 1) != len(edits):
        return None
    return edits


def rust_worksheet_result(data, reference, edits, metrics):
    started = perf_counter() if metrics is not None else None
    try:
        candidate = worksheet_package(data, edits, opener=EditableDocument.from_bytes)
        if metrics is not None:
            metrics["oxide_ms"] = (perf_counter() - started) * 1000
        with open_package(candidate) as archive:
            root = parse_part(archive, PLAIN_SHEET)
        edited = {address for address, kind, _, _, _ in edits if kind == "text"}
        # Keep the existing writer's whitespace policy on changed inline text.
        for cell in root.findall(f"./{SHEET_NS}sheetData/{SHEET_NS}row/{SHEET_NS}c"):
            if cell.get("r") in edited:
                node = cell.find(f"{SHEET_NS}is/{SHEET_NS}t")
                if node is not None:
                    node.set(XML_SPACE, "preserve")
        if etree.tostring(root, method="c14n") == etree.tostring(reference, method="c14n"):
            return root
        if metrics is not None:
            metrics["fallback"] = "result-mismatch"
    except (OfficeOxideError, BadZipFile, KeyError, TypeError, ValueError, OSError, RuntimeError, etree.LxmlError):
        if metrics is not None:
            metrics["fallback"] = "engine-error"
    return None


VBA_RELATIONSHIP = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
PRESERVATION_ERROR = "변경하지 않은 통합 문서 구조를 보존할 수 없어 저장하지 않았습니다. 원본은 그대로 유지됩니다."


def verify_vba_link(archive):
    """Refuse cell saves when a workbook's VBA relationship points at a missing or untyped part."""
    names = set(archive.namelist())
    if WORKBOOK_RELS not in names:
        return
    links = [node for node in parse_part(archive, WORKBOOK_RELS)
             if node.get("Type") == VBA_RELATIONSHIP and node.get("TargetMode") != "External"]
    if not links:
        return
    types = parse_part(archive, "[Content_Types].xml") if "[Content_Types].xml" in names else None
    for link in links:
        target = link.get("Target") or ""
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        typed = types is not None and any(
            (node.tag == OPC_TYPE + "Override" and node.get("PartName") == "/" + path)
            or (node.tag == OPC_TYPE + "Default"
                and (node.get("Extension") or "").lower() == posixpath.splitext(path)[1][1:].lower())
            for node in types)
        if path not in names or not typed:
            raise ValueError("VBA 프로젝트 관계가 손상된 통합 문서는 셀을 저장하지 않습니다. 원본은 그대로 유지됩니다.")


def verify_workbook_preservation(before, output, changed):
    """Check that a cell save changed only the edited parts and kept sheet states and VBA bytes."""
    with ZipFile(io.BytesIO(output)) as after:
        if before.namelist() != after.namelist():
            raise ValueError(PRESERVATION_ERROR)
        for old, new in zip(before.infolist(), after.infolist()):
            if old.filename in changed:
                continue
            if (old.CRC, old.file_size) != (new.CRC, new.file_size) or (
                    old.filename.lower().endswith(".bin") and before.read(old) != after.read(new)):
                raise ValueError(PRESERVATION_ERROR)
        workbook = ZIP_MARKERS["xlsx"]
        if workbook in changed:
            old_book, new_book = parse_part(before, workbook), parse_part(after, workbook)
            for path in ("{*}sheets", "{*}bookViews", "{*}definedNames"):
                old_node, new_node = old_book.find(path), new_book.find(path)
                if (None if old_node is None else etree.tostring(old_node, method="c14n")) != (
                        None if new_node is None else etree.tostring(new_node, method="c14n")):
                    raise ValueError(PRESERVATION_ERROR)


def update_cells(data, sheets, *, rust_edits=None, metrics=None):
    with open_package(data) as archive:
        verify_vba_link(archive)
        paths = {name: path for (name,), path in
                 ordered_parts(archive, ZIP_MARKERS["xlsx"], "sheet", ("name",))}
        shared = {}
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = parse_part(archive, "xl/sharedStrings.xml")
            shared = {str(index): "".join(node.text or "" for node in item.findall(".//{*}t"))
                      for index, item in enumerate(strings.findall("{*}si"))}
        changes = {}
        for name, edits in sheets.items():
            if name not in paths:
                raise ValueError("시트를 찾을 수 없습니다.")
            path = paths[name]
            root = update_worksheet(archive, path, edits, shared)
            if root is not None:
                changes[path] = root
        if not changes:
            raise ValueError("셀 값이 바뀌지 않았습니다.")
        if rust_edits is not None:
            candidate = rust_worksheet_result(data, changes[PLAIN_SHEET], rust_edits, metrics)
            if candidate is not None:
                changes[PLAIN_SHEET] = candidate
                if metrics is not None:
                    metrics["backend"] = "office_oxide"
        workbook_path = ZIP_MARKERS["xlsx"]
        workbook = parse_part(archive, workbook_path)
        calculation = workbook.find("{*}calcPr")
        if calculation is not None:
            calculation.set("fullCalcOnLoad", "1")
            changes[workbook_path] = workbook
        output = rewrite_package(archive, changes)
        verify_workbook_preservation(archive, output, changes.keys())
        return output


def worksheet_edits(extension, fields):
    if fields.get("operation") == "edit_worksheet_cells":
        edits = fields.get("changes")
        if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_PASTE_CELLS:
            raise ValueError("한 번에 최대 1,000개 셀을 저장할 수 있습니다.")
    elif fields.get("operation") == "paste_cells":
        edits = [{"sheet": fields.get("sheet", ""), "cell": address, "value_kind": kind, "value": value}
                 for address, kind, value in paste_cells(fields.get("cell", ""), fields.get("clipboard", ""))]
    else:
        edits = [fields]
    sheets = {}
    seen = set()
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("셀 변경 형식을 확인하세요.")
        sheet, address, value = (edit.get(key, "") for key in ("sheet", "cell", "value"))
        if not all(isinstance(field, str) for field in (sheet, address, value)):
            raise ValueError("시트, 셀 주소 및 입력값을 확인하세요.")
        address = address.strip().upper()
        row, col = cell_position(address)
        if extension in DELIMITED_EXTENSIONS:
            if len(value) > 10000 or DELIMITED_CONTROL.search(value) or any(
                    char in value for char in ("\ufffe", "\uffff")):
                raise ValueError("입력 길이 또는 사용할 수 없는 문자를 확인하세요.")
        else:
            value = valid_text(value, 10000, multiline=True)
        kind = edit.get("value_kind")
        verify_cell_value(kind, value)
        if extension == "xls" and (row > 65536 or col > 256):
            raise ValueError("XLS의 셀 주소는 A1~IV65536 범위로 입력하세요.")
        if (sheet, address) in seen:
            raise ValueError("같은 셀의 변경을 한 번만 보내세요.")
        seen.add((sheet, address))
        sheets.setdefault(sheet, []).append((address, kind, value, row, col))
    return sheets


def add_worksheet(data):
    workbook_path = ZIP_MARKERS["xlsx"]
    relations_path = "xl/_rels/workbook.xml.rels"
    types_path = "[Content_Types].xml"
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with open_package(data) as archive:
        workbook = parse_part(archive, workbook_path)
        sheets = workbook.find(namespace + "sheets")
        if sheets is None or not len(sheets):
            raise ValueError("편집할 수 있는 통합 문서 구조가 아닙니다.")
        protection = workbook.find(namespace + "workbookProtection")
        if protection is not None and protection.get("lockStructure", "0") not in ("0", "false"):
            raise ValueError("통합 문서 구조가 보호되어 있습니다.")
        relations = parse_part(archive, relations_path)
        types = parse_part(archive, types_path)
        names = {sheet.get("name", "").casefold() for sheet in sheets}
        ids = {int(sheet.get("sheetId", "0")) for sheet in sheets}
        relationship_ids = {relationship.get("Id") for relationship in relations}
        occupied_paths = {path.casefold() for path in archive.namelist()}
        occupied_paths.update(unquote(node.get("PartName", "")).lstrip("/").casefold()
                              for node in types.findall(OPC_TYPE + "Override"))
        for relationship in relations:
            if relationship.get("TargetMode") != "External":
                target = unquote(relationship.get("Target", ""))
                path = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
                occupied_paths.add(posixpath.normpath(path).casefold())

        number = next(number for number in range(1, len(names) + 2)
                      if f"sheet{number}" not in names)
        sheet_id = next(number for number in range(1, len(ids) + 2) if number not in ids)
        relationship_id = next(f"rId{number}" for number in range(1, len(relationship_ids) + 2)
                               if f"rId{number}" not in relationship_ids)
        part_number = next(number for number in range(1, len(occupied_paths) + 2)
                           if f"xl/worksheets/sheet{number}.xml" not in occupied_paths
                           and f"xl/worksheets/_rels/sheet{number}.xml.rels" not in occupied_paths)
        target = f"worksheets/sheet{part_number}.xml"
        path = f"xl/{target}"
        etree.SubElement(sheets, namespace + "sheet", {
            "name": f"Sheet{number}", "sheetId": str(sheet_id), f"{{{WORD_REL.rstrip('/')}}}id": relationship_id,
        })
        etree.SubElement(relations, OPC_REL + "Relationship",
                         Id=relationship_id, Type=WORD_REL + "worksheet", Target=target)
        etree.SubElement(types, OPC_TYPE + "Override", PartName="/" + path,
                         ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
        worksheet = etree.Element(namespace + "worksheet", nsmap={None: namespace[1:-1]})
        etree.SubElement(worksheet, namespace + "sheetData")
        return rewrite_package(archive, {workbook_path: workbook, relations_path: relations, types_path: types},
                               additions={path: worksheet})


def edit_office_text(extension, target, data, fields):
    if fields.get("operation") == "edit_blocks":
        return replace_office_blocks(target, data, fields.get("changes"),
                                     include_empty=extension not in ("docx", "pptx"))
    return office_replace(target, data, *replacement_fields(fields))


def edit_word(extension, data, fields, max_file, *, worksheet_pilot, metrics):
    operation = fields.get("operation")
    if operation == LEGACY_WORD_OPERATION:
        return edit_doc(data, fields.get("edits"))
    if operation == "resolve_docx_tracked_change":
        change_id, action = fields.get("change_id"), fields.get("action")
        if extension == "doc":
            updated = resolve_docx_tracked_change(open_doc(data), change_id, action)
            return verified_roundtrip(updated, structure=False, verify_review=True)[0]
        return resolve_docx_tracked_change(data, change_id, action, extension=extension)
    # Legacy DOC has separate canvas commands and no generic replace mode.
    if extension == "doc":
        raise ValueError("이 형식의 내장 편집을 지원하지 않습니다.")
    return edit_office_text(extension, extension, data, fields)


def edit_hangul(extension, data, fields, max_file, *, worksheet_pilot, metrics):
    if fields.get("operation") == "edit_blocks":
        return edit_office_text(extension, extension, data, fields)
    return hancom_replace(extension, data, *replacement_fields(fields), max_file)


def read_ppt_edit_deck(data):
    try:
        return legacy_ppt.read_deck(data)
    except legacy_ppt.OutOfScope as error:
        raise ValueError("이 PPT는 직접 텍스트 편집을 지원하지 않습니다. 원본은 그대로 유지됩니다.") from error


def edit_ppt_blocks(data, changes, metrics):
    deck = read_ppt_edit_deck(data)
    try:
        updated = legacy_ppt.edit_blocks(data, changes, deck)
    except legacy_ppt.OutOfScope as reason:
        if metrics is not None:
            metrics.update(backend="fallback", fallback=str(reason))
        converted = convert_for_edit("ppt", "pptx", data)
        with open_package(converted) as archive:
            blocks = [(number, section, "".join(map(office_run_text, runs)))
                      for number, section, *_, runs in office_blocks(archive, "pptx", include_empty=True)]
        remapped = legacy_ppt.remap_changes(deck, changes, blocks)
        updated = replace_office_blocks("pptx", converted, remapped, include_empty=True)
        saved = convert_for_edit("pptx", "ppt", updated)
        legacy_ppt.verify_fallback_save(saved, deck, changes)
        return saved
    if metrics is not None:
        metrics.update(backend="ppt-native", scope=legacy_ppt.SCOPE, converter_calls=0)
    return updated


def edit_presentation(extension, data, fields, max_file, *, worksheet_pilot, metrics):
    target = OFFICE_EDIT_FORMATS.get(extension, extension)
    if target == extension:
        return edit_office_text(extension, target, data, fields)

    if extension == "ppt" and fields.get("operation") == "edit_blocks":
        changes = fields.get("changes")
        if legacy_ppt.enabled():
            return edit_ppt_blocks(data, changes, metrics)
        if isinstance(changes, list) and any(
            isinstance(change, dict) and type(change.get("id")) is int and change["id"] > legacy_ppt.BLOCK_BASE
            for change in changes
        ):
            raise ValueError("PPT 문서를 다시 열어 편집할 단락을 선택하세요.")

    if extension == "odp" and fields.get("operation") in (None, "replace_text") and "occurrence" not in fields:
        find, replacement = replacement_fields(fields)
        native = replace_odp_text(data, find, replacement, open_package, parse_part, rewrite_package,
                                  max_file, metrics)
        if native is not None:
            return native
        if metrics is not None:
            metrics.update({"odp_backend": "converter", "converter_called": True})

    changes = fields.get("changes")
    native_blocks = (extension == "odp" and fields.get("operation") == "edit_blocks" and isinstance(changes, list)
                     and all(isinstance(change, dict) for change in changes) and any(
                         type(change.get("id")) is int and change["id"] > ODP_NATIVE_BLOCK for change in changes))
    if native_blocks:
        try:
            blocks = odp_native_blocks(data)
        except UnsupportedOdp as error:
            raise ValueError("ODP 문서를 다시 열어 편집할 단락을 선택하세요.") from error
    data = convert_for_edit(extension, target, data)
    if native_blocks:
        fields = dict(fields, changes=odp_converted_changes(blocks, data, changes))
    updated = edit_office_text(extension, target, data, fields)
    return convert_for_edit(target, extension, updated)


def edit_spreadsheet(extension, data, fields, max_file, *, worksheet_pilot, metrics):
    if fields.get("operation") == "add_sheet":
        return add_worksheet(data)
    target = OFFICE_EDIT_FORMATS.get(extension, extension)
    if target != extension:
        data = convert_for_edit(extension, target, data)
    sheets = worksheet_edits(extension, fields)
    if extension in DELIMITED_EXTENSIONS:
        if set(sheets) != {TABLE_NAME} or any(
            kind not in ("text", "clear") for _, kind, _, _, _ in sheets[TABLE_NAME]
        ):
            raise ValueError("CSV·TSV의 데이터 시트에서는 텍스트 입력과 값 지우기를 사용할 수 있습니다.")
        return update_fields(extension, data, (
            (row - 1, col - 1, "" if kind == "clear" else value)
            for _, kind, value, row, col in sheets[TABLE_NAME]
        ))
    edits = rust_sheet_edits(rust_sheet_scope(extension, data), sheets) if worksheet_pilot else None
    if edits is None and metrics is not None:
        metrics["fallback"] = "out-of-scope"
    updated = update_cells(data, sheets, rust_edits=edits, metrics=metrics)
    return convert_for_edit(target, extension, updated) if target != extension else updated


def edit_odf(extension, data, fields, max_file, *, worksheet_pilot, metrics):
    if extension == "odt":
        return edit_odt(data, fields, open_package, parse_part, rewrite_package, max_file)
    adapter = edit_presentation if extension == "odp" else edit_spreadsheet
    return adapter(extension, data, fields, max_file, worksheet_pilot=worksheet_pilot, metrics=metrics)


def edit_pdf_file(extension, data, fields, max_file, *, worksheet_pilot, metrics, source):
    return edit_pdf(data, fields, source)


def _content_editor(editor):
    def edit_content(extension, data, fields, max_file, *, worksheet_pilot, metrics, source):
        return editor(extension, data, fields, max_file, worksheet_pilot=worksheet_pilot, metrics=metrics), None

    return edit_content


FORMAT_EDITORS = {
    "word": _content_editor(edit_word),
    "hangul": _content_editor(edit_hangul),
    "presentation": _content_editor(edit_presentation),
    "spreadsheet": _content_editor(edit_spreadsheet),
    "pdf": edit_pdf_file,
    "odf": _content_editor(edit_odf),
}


def modify_document(extension, data, fields, max_file, *, worksheet_pilot=False, metrics=None):
    try:
        operation = fields.get("operation")
        if operation == "add_sheet" and extension not in ("xlsx", "xlsm"):
            raise ValueError("시트 추가는 XLSX·XLSM에서 지원합니다.")
        if extension != "odt":
            if operation in ("edit_odt", NATIVE_TEXT_EDIT):
                raise ValueError("ODT 문서를 선택하세요.")
            if operation == LEGACY_WORD_OPERATION and extension != "doc":
                raise ValueError("Word 97–2003 DOC 문서를 선택하세요.")
            if operation == "resolve_docx_tracked_change" and extension not in ("doc", *WORD_OOXML_EXTENSIONS):
                raise ValueError("변경 추적을 처리하려면 DOCX 또는 DOCM 문서를 선택하세요.")
        updated, _ = edit(FORMAT_EDITORS, extension, data, fields, max_file,
                          worksheet_pilot=worksheet_pilot, metrics=metrics)
        return updated
    except (BadZipFile, KeyError, etree.XMLSyntaxError, PyPdfError, OSError, RecursionError, NotImplementedError) as error:
        raise ValueError("문서 구조를 읽을 수 없습니다. 원본을 확인하세요.") from error
