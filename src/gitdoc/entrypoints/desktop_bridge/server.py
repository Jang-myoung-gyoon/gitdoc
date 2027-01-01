"""Local JSON-lines interface for the native GitDoc window: OPERATIONS handlers and the stdio loop."""

import json
import os
import signal
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache, wraps
from pathlib import Path
from time import perf_counter

from office_oxide import OfficeOxideError
import pypdfium2_raw
from pypdf.errors import PyPdfError
from pypdfium2 import PdfiumError

from browser_viewer import viewer_url, workspace_info
from delimited import aligned_rows, key_columns, lines as table_lines, sheet as table_sheet, table_rows
from blank_documents import create_blank, create_from_template
from desktop_link import document_path
from document_render import comparison_marks, use_pdfium, visual_difference
from desktop.agent_setup import agent_setup
from desktop.bug_report import reporter
from desktop.exporting import export_formats, write_export
from desktop.legacy_word import open_doc, read_structure
from desktop.pdf_exports import annotation_summary, embedded_image_png, image_targets
from editing import (
    docx_tracked_changes, editable_office_blocks, modify_document, odt_edit_targets, office_macro_status, open_package,
    paste_cells, read_pdf_notes, rust_sheet_scope,
)
from extract import (
    UnsupportedOdp, comparison_text, extract_odt_comparison, odp_lines, odp_slides, odt_body_paragraphs,
)
from formats import DELIMITED_EXTENSIONS, WORD_OOXML_EXTENSIONS, WORKBOOK_EXTENSIONS
from gitdoc.adapters.documents import native_doc_body
from gitdoc.adapters.documents.hangul_worker import native_editing_required
from gitdoc.adapters.documents.oxide import doc_body_lines
from gitdoc.bootstrap import (
    compare_branch_heads, compare_text, create_branch as create_document_branch, merge_revision,
    read_comparison_version, read_first_parents, read_full_history, read_original, register_document,
    reset_branch, resolve_view_branch, restore_revision, review_revision, save_document_edit, save_proposal,
    split_branch,
)
from gitdoc.adapters.documents.odt_preview import FOLDER as ODT_READER_FOLDER, bookmark_links, odt_reader_preview
from gitdoc.adapters.storage.version_objects import CorruptVersion
from gitdoc.domain.comparison import paragraph_diff
from gitdoc.domain.formats import REFLOW_COMPARE_EXTENSIONS
from gitdoc.domain.layout import NATIVE_ENGINE
from gitdoc.domain.revisions import MissingEntity, require
from gitdoc.entrypoints.formats import export_version, preview_version, preview_version_with_layout
from legacy_slides import read_slides, slide_view
from page_alignment import comparison_pages, footer_regions, reused_pages
from page_text import page_text
from preview import CACHE, PreviewError, page_dimensions, page_sizes, poppler_available, preview_png, unembedded_fonts
import render_trace
from store import (
    VERSION_FIELDS, branch_list, database, desktop_review_enabled, find_branch,
    detached_branch_document, find_document, find_version, initialize,
    search_documents, set_desktop_review, split_origin,
)
from uploads import MAX_FILE, load_local_file, prepare_upload
from workbook import active_sheet, read_workbook
from pdf_edit import extract_pdf_pages, extract_separate_pdf_pages
from pdf_text_edit import pdf_text_targets
from pdf_objects import edit_objects, open_objects


def item(db, doc, version, fields=VERSION_FIELDS):
    return require(find_version(db, doc, version, fields), "버전")


def library(query=""):
    with database() as db:
        return [dict(row) for row in search_documents(db, query[:150])]


def detail(doc, branch=None, version=None):
    with database() as db:
        document = require(find_document(db, doc), "문서")
        opened = item(db, doc, version) if version is not None else None
        active = resolve_view_branch(db, doc, branch, opened)
        if active is None and branch and (detached := detached_branch_document(db, doc, branch)):
            raise ValueError(f"분리된 브랜치입니다. 새 문서 ID: {detached['document_id']}")
        active = require(active, "브랜치")
        history = read_full_history(db, active)
        if opened and opened["split_document_id"] is not None and all(row["id"] != version for row in history):
            history.append(dict(opened))
        origin = split_origin(db, doc)
        return {
            "title": document["title"], "branch": dict(active),
            "branches": [dict(row) for row in branch_list(db, doc)],
            "versions": history, "split_origin": dict(origin) if origin else None,
            "first_parents": read_first_parents(db, active["head_id"]),
        }


def branch_comparison(doc, target, source):
    with database() as db:
        left = require(find_branch(db, doc, target), "대상 브랜치")
        right = require(find_branch(db, doc, source), "가져올 브랜치")
        ancestor, status = compare_branch_heads(db, left, right)
        return {"base": left["head_id"], "target": right["head_id"], "state": status,
                "ancestor": ancestor["version_label"], "source": source}


def versions(doc, values, text=False):
    with database() as db:
        if text:
            return [dict(require(read_comparison_version(db, doc, value), "버전")) for value in values]
        return [dict(item(db, doc, value)) for value in values]


def content(doc, version):
    return require(read_original(doc, version), "버전")


def macro_status(doc, version):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    return office_macro_status(record["extension"], record["content"])


def page_path(record):
    return preview_version(record["extension"], record["sha256"],
                           lambda: content(record["document_id"], record["id"]))


def native_decks(doc, records):
    """Slides of simple ODP versions read without a converter, or None for the existing path."""
    if not all(row["extension"] == "odp" for row in records):
        return None
    try:
        return [odp_slides(content(doc, row["id"])) for row in records]
    except UnsupportedOdp:
        return None


def deck_text(slides):
    return comparison_text({"extension": "odp", "extracted": "\n".join(
        line.strip() for line in odp_lines(slides) if line.strip())})


def doc_body_view(doc, version_id):
    """Show one Word 97–2003 version's main text, read in-process from its stored original."""
    data = content(doc, version_id)
    result = {"pages": 0, "body_format": "DOC", "doc_body": ""}
    qa = native_doc_body.qa_enabled()
    if qa:
        # Only the installed-app QA gate reports editability and offers the native editor.
        # Other runs keep the body read-only and leave the existing edit canvas available.
        result["doc_body_editable"] = False
    try:
        body = native_doc_body.read_body(data)
    except ValueError as error:
        return dict(result, doc_body_note=str(error))
    if len(body) > 500_000:
        return dict(result, doc_body_note="DOC 본문이 텍스트 표시 한도를 초과했습니다.")
    render_trace.record("doc_body_opened", 0, version_id=version_id)
    if qa:
        result["doc_body_editable"] = native_doc_body.eligible(data, body)
    return dict(result, doc_body=body)


def compare_doc_bodies(doc, records):
    """Compare Word 97–2003 main text read from both stored originals, without a converter."""
    bodies, faults = [], []
    for side, record in zip(("기준본", "비교본"), records):
        try:
            body = doc_body_lines(content(doc, record["id"]))
        except (CorruptVersion, MissingEntity, OfficeOxideError):
            message = "이 바이너리 DOC의 본문을 읽을 수 없습니다."
        else:
            if len(body) <= 2500 and sum(map(len, body)) + len(body) <= 500000:
                bodies.append(body)
                continue
            message = "DOC 본문이 텍스트 비교 한도를 초과했습니다."
        faults.append(f"{side} · {record['version_label']} · {message}")
    return dict(text_only=True, pages=0, diff_faults=faults,
                diff="" if faults else format_paragraph_diff(*paragraph_diff(*bodies, limit=450)))


def odt_comparison(doc, records):
    paragraphs, faults = [], []
    for record in records:
        try:
            data = read_original(doc, record["id"])
        except CorruptVersion:
            data = None
        if data is None:
            lines, note = [], "저장된 원본 파일을 읽을 수 없습니다."
        else:
            lines, note = extract_odt_comparison(data)
        paragraphs.append(lines)
        if note:
            faults.append(f"{record['version_label']} · 본문 비교 불가: {note}")
    return dict(text_only=True, pages=0, diff_faults=faults,
                diff="" if faults else format_paragraph_diff(*paragraph_diff(*paragraphs, limit=450)))


def format_paragraph_diff(diff, truncated):
    if truncated:
        diff.append("… 일부 변경만 표시합니다.")
    # Indent line breaks inside a paragraph so diff markers only label whole paragraphs.
    return "\n".join(row.replace("\n", "\n  ") for row in diff)


def view(doc, ids, mode="auto", row_key=None):
    with database(readonly=True) as db:
        records = [dict(item(db, doc, value)) for value in ids]
        before, selected = records[0], records[-1]
        pair = {row["extension"] for row in records} if len(records) == 2 else set()
        doc_comparison = pair == {"doc"}
        odt_pair = pair == {"odt"}
        single_doc = mode == "auto" and len(records) == 1 and selected["extension"] == "doc"
        if not (single_doc or doc_comparison or (odt_pair and mode == "auto")):
            left, right = (comparison_text(require(read_comparison_version(db, doc, row["id"]), "버전"))
                           for row in (before, selected))
    result = {"versions": [row["version_label"] for row in records], "filename": selected["filename"],
              "save_as": export_formats(selected["extension"]),
              "workbook": selected["extension"] in WORKBOOK_EXTENSIONS}
    if single_doc:
        return result | doc_body_view(doc, selected["id"])
    if doc_comparison:
        result.update(doc_comparison=True, diff="")
        if mode == "auto":
            return dict(result, **compare_doc_bodies(doc, records))
    if mode == "auto" and len(records) == 1 and selected["extension"] == "odt":
        with render_trace.request("odt_body_open", extension="odt") as trace:
            paragraphs = odt_body_paragraphs(content(doc, selected["id"]))
            trace["supported"] = paragraphs is not None
        if paragraphs is not None:
            return dict(result, pages=0, odt_body=paragraphs)
    if odt_pair:
        result["odt_comparison"] = True
        if mode == "auto":
            return dict(result, **odt_comparison(doc, records))
    odp_decks = native_decks(doc, records) if mode == "auto" else None
    if odp_decks is not None:
        # The view and the comparison read the same stored slide order and hidden state.
        left, right = deck_text(odp_decks[0]), deck_text(odp_decks[-1])
    if mode == "auto" and selected["extension"] in DELIMITED_EXTENSIONS:
        try:
            tables = [table_rows(row["extension"], content(doc, row["id"])) for row in records]
        except ValueError as error:
            return dict(result, pages=0, faults=[str(error)])
        columns = key_columns(*tables) if len(tables) == 2 else {}
        if row_key in columns:
            tables = aligned_rows(*tables, columns[row_key])
            left, right = ("\n".join(table_lines(table)) for table in tables)
        result.update(books=[[table_sheet(table)] for table in tables], pages=0, delimited=True,
                      row_keys=list(columns), row_key=row_key if row_key in columns else None)
    if not doc_comparison:
        diff, truncated = compare_text(left, right, limit=450)
        if truncated:
            diff.append("… 일부 변경만 표시합니다.")
        result["diff"] = "\n".join(diff)
    if result.get("delimited"):
        return result
    if odp_decks is not None:
        # Supported ODPs open without page previews, so no converter is discovered or started.
        slides = [[{"number": slide["number"], "name": slide["name"], "hidden": slide["hidden"],
                    "text": "\n".join(slide["paragraphs"])} for slide in deck] for deck in odp_decks]
        return dict(result, slides=slides, pages=0)
    ppt_decks = legacy_slide_decks(doc, records) if mode == "auto" else None
    if ppt_decks is not None:
        # Supported binary PPT opens from its slide records without a converter.
        slides, pairs = slide_view(ppt_decks)
        return dict(result, pages=0, slides=slides, slide_pairs=pairs, counts=[len(deck) for deck in ppt_decks],
                    faults=[])
    if mode == "auto" and all(row["extension"] in WORKBOOK_EXTENSIONS for row in records):
        try:
            sources = [(row["extension"], content(doc, row["id"])) for row in records]
            books = [read_workbook(extension, data, visible_only=True) for extension, data in sources]
        except Exception as error:
            raise ValueError("시트를 읽을 수 없습니다. 인쇄 레이아웃을 확인하세요.") from error
        return dict(result, books=books, pages=0, active_sheet=active_sheet(*sources[-1]))
    if len(records) == 2 and records[0]["sha256"] != records[1]["sha256"]:
        with ThreadPoolExecutor(max_workers=2) as workers:
            previews = list(workers.map(inspect_preview, records))
    else:
        previews = [inspect_preview(record) for record in records]
    counts, faults, paths, ratios, layouts = map(list, zip(*previews))
    pairs, sources = comparison_pages(doc, ids, paths, counts)
    return dict(result, pages=len(pairs), pairs=pairs, sources=sources, counts=counts, faults=faults, paths=paths, ratios=ratios,
                native_hangul=len(layouts) == 1 and (layouts[0] or {}).get("engine") == NATIVE_ENGINE,
                layouts=layouts,
                links=[bookmark_links(Path(path)) if path and Path(path).parent.name == ODT_READER_FOLDER else []
                       for path in paths],
                footers=footer_regions(paths, pairs), reused=reused_pages(paths, pairs),
                substitute_fonts=poppler_available() and any(path and unembedded_fonts(Path(path)) for path in paths),
                delimited_pages=all(row["extension"] in DELIMITED_EXTENSIONS for row in records),
                pdfium_directory=str(Path(pypdfium2_raw.__file__).resolve().parent),
                text_comparison=len(records) == 2 and all(
                    row["extension"] in REFLOW_COMPARE_EXTENSIONS for row in records),
                pdf_notes=len(records) == 1 and records[0]["extension"] == "pdf")


def legacy_slide_decks(doc, records):
    if not records or any(row["extension"] != "ppt" for row in records):
        return None
    decks = []
    for row in records:
        slides = read_slides(content(doc, row["id"]))
        if slides is None:
            return None
        decks.append(slides)
    return decks


def inspect_preview(record):
    try:
        def load():
            return content(record["document_id"], record["id"])

        extension, digest = record["extension"], record["sha256"]
        layout = None
        # The desktop ODT reader also handles print-layout views. PDF export
        # and other formats keep using the shared format entry point.
        path = odt_reader_preview(digest, load) if extension == "odt" else None
        if path is None:
            path, layout = preview_version_with_layout(extension, digest, load)
        dimensions = page_dimensions(path)
        ratios = [height / width if width > 0 and 0 < height / width < 100 else 1.4
                  for width, height in dimensions]
        return len(dimensions), "", str(path), ratios, None if layout is None else layout.describe()
    except Exception as error:
        return 0, str(error), None, [], None


def page_notes(doc, version, number):
    try:
        return read_pdf_notes(content(doc, version), number)
    except Exception:
        return []


@lru_cache(maxsize=1)
def font_raster_folder():
    return tempfile.TemporaryDirectory(prefix="gitdoc-font-raster-")


def cached_preview_pdf(path):
    cache = CACHE.resolve()
    return path.suffix == ".pdf" and path.parent in (cache, cache / "docx-rust", cache / "hangul-native",
                                                     cache / ODT_READER_FOLDER)


def font_raster(path, number, doc=None, version=None, prefer_pdfium=False):
    source = Path(path).resolve()
    if not cached_preview_pdf(source):
        raise ValueError("미리보기 파일 경로를 확인하세요.")
    png = None
    if doc is not None and version is not None and source.parent == CACHE.resolve() / "hangul-native":
        from gitdoc.bootstrap import render_saved_hangul_page

        record, = versions(doc, [version])
        if not source.name.startswith(f"{record['extension']}-{record['sha256']}-"):
            raise ValueError("한글 미리보기 버전이 변경되었습니다.")
        layout = render_saved_hangul_page(record, number, page_dimensions(source))
        if layout.page is not None:
            png = layout.page.png
    if png is None:
        png = preview_png(source, number, prefer_pdfium=prefer_pdfium or source.parent != CACHE.resolve())
    output = Path(font_raster_folder().name) / "page.png"
    output.write_bytes(png)
    return str(output)


def pdf_changes(paths, pages, footer=None, recorded=False):
    sources = tuple(Path(path).resolve() for path in paths)
    if len(sources) != 2 or not all(map(cached_preview_pdf, sources)):
        raise ValueError("미리보기 파일 경로를 확인하세요.")
    valid = len(pages) == 2 and any(pages) and all(
        page is None or type(page) is int and page >= 1 for page in pages)
    if not valid:
        raise ValueError("비교 페이지 번호를 확인하세요.")
    hint = tuple(footer) if footer else None
    if not recorded and (result := comparison_marks(sources, tuple(pages), hint)) is not None:
        return result
    # Match the native viewer's PDFium rendering when the optional Poppler tools are absent.
    native = not poppler_available()
    regions, footer_only = visual_difference(sources, tuple(pages), hint, native or use_pdfium(sources),
                                             pdf_text=True, native_raster=native)
    return {"regions": regions, "footer_only": footer_only}


def preview_text(paths, pages, number):
    return [page_text(Path(path), page) if path and page else [] for path, page in zip(paths, pages)]


def register(file, title):
    upload = load_local_file(file)
    document, _ = register_document(title.strip(), upload)
    return document


def create_branch(doc, name, start):
    name = name.strip().lower()
    create_document_branch(doc, name, start)
    return name


def review(doc, version, action, base, note=""):
    review_revision(doc, version, action, base, note)
    return version


def print_preview(doc, version):
    record = versions(doc, [version])[0]
    path = page_path(record)
    page_sizes(path)
    return {"path": str(path), "title": record["filename"],
            "pdfium_directory": str(Path(pypdfium2_raw.__file__).resolve().parent)}


def open_browser_view(doc=None, ids=(), branch=None, page=None, change=None, sheet=None,
                      cell=None, row_key=None, pages=False, open_tab=True):
    selection = {"base": ids[0], "target": ids[1], "row_key": row_key} if len(ids) == 2 else {
        "version": next(iter(ids), None)}
    path = document_path(doc, branch=branch, page=page, change=change, sheet=sheet, cell=cell,
                         view="pages" if pages else None, **selection)
    return {"browser_url": viewer_url(path, open_tab=open_tab), "opened": open_tab}


def save_file(doc, version, path, format, overwrite=True):
    record = versions(doc, [version])[0]
    return export_version(record["extension"], format, path, lambda: content(doc, version),
                          lambda: page_path(record), overwrite=overwrite)


def save_pdf_pages(doc, version, pages, path):
    if Path(path).suffix.lower() != ".pdf":
        raise ValueError(".pdf 확장자로 저장하세요.")
    data, count = extract_pdf_pages(pdf_content(doc, version), pages)
    write_pdf_export(path, data)
    return count


def save_separate_pdf_pages(doc, version, pages, path):
    folder = Path(path).resolve()
    data = pdf_content(doc, version)
    with tempfile.TemporaryDirectory(prefix=".gitdoc-pdf-", dir=folder) as directory:
        staged = extract_separate_pdf_pages(data, pages, Path(directory))
        published = []
        try:
            for source in staged:
                target = folder / source.name
                os.link(source, target)
                published.append((source, target))
        except OSError as error:
            for source, target in published:
                if target.exists() and source.samefile(target):
                    target.unlink(missing_ok=True)
            if isinstance(error, FileExistsError):
                raise ValueError("같은 이름의 파일이 있습니다. 다른 폴더를 선택하세요.") from error
            raise
    return len(staged)


def pdf_content(doc, version):
    with database() as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] != "pdf":
        raise ValueError("PDF 버전을 선택하세요.")
    return record["content"]


def write_pdf_export(path, data):
    try:
        write_export(path, data, overwrite=False)
    except FileExistsError as error:
        raise ValueError("같은 이름의 파일이 있습니다. 새 파일 이름을 선택하세요.") from error


def pdf_image_targets(doc, version, page):
    return image_targets(pdf_content(doc, version), page)


def save_pdf_image(doc, version, page, index, path):
    if Path(path).suffix.lower() != ".png":
        raise ValueError(".png 확장자로 저장하세요.")
    write_pdf_export(path, embedded_image_png(pdf_content(doc, version), page, index))
    return "png"


def save_pdf_annotations(doc, version, path):
    format = Path(path).suffix.lower().removeprefix(".")
    if format not in ("txt", "html", "md"):
        raise ValueError(".txt, .html 또는 .md 확장자로 저장하세요.")
    write_pdf_export(path, annotation_summary(pdf_content(doc, version), format))
    return format


def merge(doc, target, source, base, head, reason, file=None):
    return merge_revision(doc, target, source, base, head, reason, load_local_file(file) if file else None)


def submit(doc, branch, base, file, reason):
    version = save_proposal(doc, branch, base, load_local_file(file), reason, use_workspace_policy=True)
    return saved_version(doc, version)


def edit(doc, branch, base, fields, reason, file=None):
    version = save_document_edit(doc, branch, base, fields, reason,
                                 source=load_local_file(file) if file else None, use_workspace_policy=True)
    return saved_version(doc, version)


def open_worksheet(doc, version, pilot=False):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    extension, data = record["extension"], record["content"]
    if extension not in WORKBOOK_EXTENSIONS:
        raise ValueError("셀을 편집할 수 있는 문서를 선택하세요.")
    if extension in ("xlsx", "xlsm"):
        # Check the package guard before offering edits to a signed workbook.
        with open_package(data):
            pass
    sheets = read_workbook(extension, data, for_edit=True, visible_only=True)
    if not pilot:
        return sheets
    scope = rust_sheet_scope(extension, data)
    return {"sheets": sheets, "pilot_cells": sorted(scope[1]) if scope else []}


def preview_worksheet(doc, base, changes, generation):
    started = perf_counter()
    with database(readonly=True) as db:
        record = item(db, doc, base, "extension, content")
    extension = record["extension"]
    metrics = {"backend": "fallback"}
    updated = modify_document(extension, record["content"],
                             {"operation": "edit_worksheet_cells", "changes": changes}, MAX_FILE,
                             worksheet_pilot=True, metrics=metrics)
    written = perf_counter()
    sheets = {sheet["name"]: sheet["cells"] for sheet in read_workbook(extension, updated, for_edit=True)}
    values = {edit["cell"]: sheets[edit["sheet"]].get(edit["cell"], [None])[0] for edit in changes}
    return {"generation": generation, "values": values, **metrics,
            "write_ms": (written - started) * 1000, "read_ms": (perf_counter() - written) * 1000}


def save_worksheet(doc, branch, base, changes):
    fields = {"operation": "edit_worksheet_cells", "changes": changes}
    version = save_document_edit(doc, branch, base, fields, "셀 편집",
                                 expected_mode="cell", use_workspace_policy=True, worksheet_pilot=True)
    return saved_version(doc, version)


def saved_version(doc, version):
    with database(readonly=True) as db:
        return dict(item(db, doc, version, "id, status"))


def save_doc_body(doc, branch, base, body):
    if not native_doc_body.qa_enabled():
        raise ValueError("설치본 검증에서만 DOC 내장 저장을 사용할 수 있습니다.")
    with database(readonly=True) as db:
        active = require(find_branch(db, doc, branch), "브랜치")
        if active["head_id"] != base:
            raise ValueError("확정본이 변경되었습니다. 새 확정본에서 다시 편집하세요.")
        original = item(db, doc, base, "filename, extension, content")
    if original["extension"] != "doc":
        raise ValueError("DOC 문서를 선택하세요.")
    updated = native_doc_body.replace(original["content"], body)
    upload = prepare_upload(original["filename"], updated)
    version = save_proposal(doc, branch, base, upload, "DOC 본문 바꾸기", use_workspace_policy=True)
    render_trace.record("doc_body_saved", 0, base_version_id=base, version_id=version)
    return saved_version(doc, version)


def desktop_workspace():
    with database(readonly=True) as db:
        return dict(workspace_info(), desktop_review=desktop_review_enabled(db))


def edit_pdf_contents(doc, version, page):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] != "pdf":
        raise ValueError("PDF 문서를 선택하세요.")
    return pdf_text_targets(record["content"], page)


def pdf_objects(doc, version, page, objects=None):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] != "pdf":
        raise ValueError("PDF 문서를 선택하세요.")
    data = record["content"]
    if objects is not None:
        data = edit_objects(data, page, objects)
    targets, image = open_objects(data, page)
    path = Path(font_raster_folder().name) / "pdf-objects.png"
    image.save(path, format="PNG")
    return {"objects": targets, "image": str(path)}


def edit_contents(doc, version):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    return editable_office_blocks(record["extension"], record["content"])


def odt_targets(doc, version):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] != "odt":
        raise ValueError("ODT 문서를 선택하세요.")
    return odt_edit_targets(record["content"])


def legacy_word_structure(doc, version):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] != "doc":
        raise ValueError("Word 97–2003 DOC 문서를 선택하세요.")
    return read_structure(record["content"])


def docx_revision_targets(doc, version):
    with database(readonly=True) as db:
        record = item(db, doc, version, "extension, content")
    if record["extension"] == "doc":
        return docx_tracked_changes(open_doc(record["content"]))
    if record["extension"] not in WORD_OOXML_EXTENSIONS:
        raise ValueError("DOCX 또는 DOCM 문서를 선택하세요.")
    return docx_tracked_changes(record["content"], extension=record["extension"])


def restore(doc, branch, version, base, reason):
    return restore_revision(doc, branch, version, base, reason)


def rewind(doc, branch, version, base):
    return reset_branch(doc, branch, version, base)


def traced(operation):
    """Give each canvas request one trace ID shared by its conversion and raster spans."""
    def decorate(method):
        @wraps(method)
        def run(self, *args, **params):
            # Saving an inline edit renders its frame through page() in the same request.
            scope = render_trace.span if render_trace.current_request() else render_trace.request
            with scope(operation, text_edit=bool(params.get("text_edit")),
                       edit_operation=params.get("operation")) as trace:
                result = method(self, *args, **params)
                trace["extension"] = getattr(self, "extension", None)
                if isinstance(result, dict):
                    frame = result.get("committed_frame", result)
                    trace.update(version=render_trace.version(frame.get("edit_digest")),
                                 page=frame.get("page"), count=frame.get("count"))
                    if os.environ.get(render_trace.ENVIRONMENT):
                        result = dict(result, trace={"request": render_trace.current_request()})
                return result
        return run
    return decorate


@contextmanager
def named_native_failure(original):
    """Tell the reader which HWP/HWPX file stayed read-only and why."""
    try:
        yield
    except PreviewError as error:
        if not native_editing_required(original["extension"]):
            raise
        raise PreviewError(f"‘{original['filename']}’ 편집을 시작할 수 없습니다. {error}") from error


class CanvasSession:
    working = None
    saved_preview = None
    saved_docx_frames = None
    frame = None
    native_edit_frame = None
    generation = None
    preview_sequence = 0
    edit_sequence = 0

    def remember_frame(self, result):
        if self.extension in ("docx", "hwp", "hwpx") and ("image" in result or "native_frame" in result):
            self.frame = {key: result[key] for key in ("image", "native_frame", "page", "edit_digest")
                          if key in result}
        if getattr(self.working, "native_required", False):
            self.native_edit_frame = dict(result)
        return result

    @traced("deck_open")
    def open(self, doc, branch, base, number, generation=None):
        destination = doc, branch, base
        working = self.working
        reuse_native = (working is not None and self.native_edit_frame is not None and destination == self.destination
                        and working.native is not None and working.native.alive())
        if not reuse_native:
            self.close()
        with database(readonly=True) as db:
            active = require(find_branch(db, doc, branch), "브랜치")
            if active["head_id"] != base:
                raise ValueError("새 확정본에서 다시 편집하세요.")
            if reuse_native:
                # Open requests are serialized. A repeat can share the active frame without
                # clearing selection, draft state, or the owning editor's request sequence.
                return self.native_edit_frame
            original = item(db, doc, base, "filename, extension, sha256, content")
        extension = original["extension"]
        if extension == "pptx":
            from desktop.presentation import Deck
            working = Deck(original["content"], original["sha256"])
        elif extension in ("doc", *WORD_OOXML_EXTENSIONS, "hwp", "hwpx"):
            from desktop.paged_editor import PagedEditor
            with named_native_failure(original):
                working = PagedEditor(extension, original["content"])
        else:
            raise ValueError("캔버스 편집을 지원하는 문서를 선택하세요.")
        if self.saved_docx_frames is not None:
            saved_doc, digest, frames = self.saved_docx_frames
            self.saved_docx_frames = None
            if extension == "docx" and doc == saved_doc and original["sha256"] == digest:
                working.docx_frames = frames
            else:
                frames.close()
        try:
            with named_native_failure(original):
                result = working.page(number)
        except BaseException:
            working.close()
            raise
        self.working = working
        self.generation = generation
        self.destination = destination
        self.filename = original["filename"]
        self.extension = extension
        return self.remember_frame(result)

    def font_preview(self, family):
        from desktop.editor_fonts import single_face
        from font_policy import editor_font_files

        working = self.active()
        source = editor_font_files({family: self.extension in ("hwp", "hwpx")}).get(family)
        if source:
            return {**single_face(source, Path(working.directory.name) / "fonts"), "family": family}
        return {"family": family}

    @traced("deck_page")
    def page(self, **params):
        sequence = params.pop("sequence", None)
        working = self.active(params.pop("generation", None), sequence)
        result = self.remember_frame(working.page(**params))
        if sequence is not None:
            self.edit_sequence = sequence
            if self.extension in ("hwp", "hwpx"):
                result["request_sequence"] = sequence
        return result

    @traced("deck_hangul_draft")
    def hangul_draft(self, generation=None, **params):
        working = self.active(generation)
        if self.extension not in ("hwp", "hwpx"):
            raise ValueError("한글 본문 편집을 다시 시작하세요.")
        return working.hangul_draft(**params)

    def active(self, generation=None, sequence=None):
        if (self.working is None or generation is not None and generation != self.generation
                or sequence is not None and sequence <= max(self.edit_sequence, self.preview_sequence)):
            raise ValueError("문서 편집을 다시 시작하세요.")
        return self.working

    def hangul_page_preview(self, generation, number, revision):
        working = self.active(generation)
        if self.extension not in ("hwp", "hwpx"):
            raise ValueError("한글 편집 세션이 필요합니다.")
        return working.passive_hangul_page(number, revision)

    @traced("deck_previews")
    def previews(self, generation, requests):
        """Execute queued, speculative snapshots before the next canvas command."""
        mode = os.environ.get("GITDOC_DOCX_PREVIEWS")
        if mode not in ("all", "merge") or self.working is None or generation != self.generation:
            return
        if self.extension != "docx" or self.working.track_changes:
            return
        pending = {}
        for request in requests:
            sequence = request["sequence"]
            if sequence <= max(self.preview_sequence, self.edit_sequence) or request["revision"] != self.working.current_key:
                continue
            self.preview_sequence = sequence
            if mode == "all":
                self.warm_preview(request)
                continue
            target = request["text_edit"]["target"]
            key = request["number"], target["id"], tuple(target.get("cell", ()))
            if pending.pop(key, None) is not None:
                render_trace.record("preview_superseded", 0, extension="docx")
            pending[key] = request
        for request in pending.values():
            self.warm_preview(request)

    @traced("deck_preview")
    def warm_preview(self, request):
        try:
            digest = self.working.warm_preview(request["number"], request["text_edit"])
            return {"edit_digest": digest}
        except (OSError, PreviewError, ValueError):
            # The authoritative page/save call still validates and applies its own snapshot.
            render_trace.record("preview_failed", 0, extension="docx")

    @traced("deck_save")
    def save(self, reason, number, text_edit=None, include_preview=False, generation=None, sequence=None):
        working = self.active(generation, sequence)
        if text_edit is not None:
            # Keep the edit and its frame under the save request's trace ID.
            self.page(number=number, text_edit=text_edit, generation=generation, sequence=sequence)
        if working.position == 0:
            raise ValueError("저장할 변경이 없습니다.")
        if self.extension in ("hwp", "hwpx"):
            working.require_native()
        slide =self.extension == "pptx"
        content = working.data if slide else working.final_data()
        if self.extension == "doc":
            working.verify_saved_objects(content)
        upload = prepare_upload(self.filename, content)
        if slide:
            try:
                working.prime_preview(upload[3])
            except (OSError, PreviewError, PyPdfError, PdfiumError, ValueError):
                # The normal preview path remains available when reuse is impossible.
                pass
        label = "슬라이드 편집" if slide else "본문 편집"
        version = save_proposal(*self.destination, upload, reason.strip() or label, use_workspace_policy=True)
        if self.extension == "docx":
            working.publish_warmed_preview(upload[3])
            if frames := working.take_saved_docx_frames(upload[3]):
                self.saved_docx_frames = self.destination[0], upload[3], frames
        result = saved_version(self.destination[0], version)
        frame_key = self.frame["edit_digest"] if self.frame is not None else None
        # A resident HWP/HWPX frame is keyed by its worker revision, not the package digest.
        resident_save = (self.extension in ("hwp", "hwpx") and frame_key is not None
                         and frame_key == getattr(working, "current_key", None))
        if include_preview and self.frame is not None and (frame_key == upload[3] or resident_save):
            # Keep the frame file alive until the desktop bridge copies it.
            committed_frame = dict(self.frame, edit_digest=upload[3])
            if resident_save and committed_frame.get("native_frame"):
                committed_frame["native_frame"] = dict(committed_frame["native_frame"], revision=upload[3])
            result["committed_frame"] = committed_frame
            if self.extension == "docx":
                working.close_writer()
            self.saved_preview, self.working = working, None
        else:
            self.close()
        return result

    def close(self, generation=None):
        if generation is not None and generation != self.generation:
            return
        self.generation = None
        self.preview_sequence = 0
        self.edit_sequence = 0
        if self.saved_preview is not None:
            self.saved_preview.close()
            self.saved_preview = None
        self.frame = None
        self.native_edit_frame = None
        if self.working is not None:
            self.working.close()
            self.working = None

    def shutdown(self):
        self.close()
        if self.saved_docx_frames is not None:
            _, _, frames = self.saved_docx_frames
            frames.close()
            self.saved_docx_frames = None


canvas_editor = CanvasSession()


OPERATIONS = {
    "agent_setup_preview": agent_setup.preview, "agent_setup_apply": agent_setup.apply,
    "bug_report_status": reporter.status, "bug_report_start": reporter.start,
    "bug_report_poll": reporter.poll, "bug_report_cancel": reporter.cancel,
    "bug_report_submit": reporter.submit,
    "workspace": desktop_workspace, "desktop_review": set_desktop_review, "library": library, "detail": detail, "branch_compare": branch_comparison,
    "view": view, "page_notes": page_notes, "page_text": preview_text, "pdf_changes": pdf_changes, "register": register, "create_blank": create_blank,
    "create_from_template": create_from_template,
    "branch": create_branch, "split_branch": split_branch, "submit": submit, "edit": edit, "edit_contents": edit_contents, "review": review,
    "restore": restore, "rewind": rewind, "save": save_file, "print": print_preview, "merge": merge,
    "save_pdf_pages": save_pdf_pages, "save_separate_pdf_pages": save_separate_pdf_pages,
    "pdf_image_targets": pdf_image_targets, "save_pdf_image": save_pdf_image,
    "save_pdf_annotations": save_pdf_annotations,
    "pdf_text_targets": edit_pdf_contents, "pdf_objects": pdf_objects, "docx_revision_targets": docx_revision_targets,
    "odt_targets": odt_targets, "doc_body_save": save_doc_body,
    "legacy_word_structure": legacy_word_structure, "macro_status": macro_status,
    "browser": open_browser_view, "font_raster": font_raster,
    "sheet_open": open_worksheet, "sheet_paste": paste_cells, "sheet_preview": preview_worksheet,
    "sheet_save": save_worksheet,
    "deck_open": canvas_editor.open, "deck_page": canvas_editor.page, "deck_font_preview": canvas_editor.font_preview,
    "deck_previews": canvas_editor.previews, "hangul_page_preview": canvas_editor.hangul_page_preview,
    "deck_hangul_draft": canvas_editor.hangul_draft,
    "deck_save": canvas_editor.save, "deck_close": canvas_editor.close,
}


def stop_on_terminate(_signal, _frame):
    raise SystemExit(0)


def main():
    initialize()
    clean_writer_shutdown = os.name == "posix" and os.environ.get("GITDOC_DOCX_REUSE_WRITER") == "1"
    if clean_writer_shutdown:
        signal.signal(signal.SIGTERM, stop_on_terminate)
    try:
        for line in sys.stdin.buffer:
            try:
                command = json.loads(line)
                result = {"result": OPERATIONS[command["op"]](**command["params"])}
            except Exception as error:
                result = {"error": str(error) or type(error).__name__}
            sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
            sys.stdout.buffer.flush()
    finally:
        if clean_writer_shutdown:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        canvas_editor.shutdown()


if __name__ == "__main__":
    main()
