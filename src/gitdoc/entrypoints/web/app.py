"""Flask routes for the loopback browser interface; serves this package's templates/ and static/."""

import hmac
import io
import os
import secrets
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, url_for
from pypdf import PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import (
    ArrayObject, BooleanObject, DecodedStreamObject, DictionaryObject, NameObject, RectangleObject, TextStringObject,
)
from werkzeug.exceptions import SecurityError

from browser_viewer import HOST, STORE_ID, WORKSPACE_PREFIX, browser_port, workspace_info
from delimited import aligned_rows, key_columns, lines as table_lines, sheet as table_sheet, table_rows
from document_render import comparison_marks, use_pdfium, visual_difference
from editing import read_pdf_notes
from extract import comparison_text
from formats import DELIMITED_EXTENSIONS, FORMAT_FAMILY, REFLOW_COMPARE_EXTENSIONS, WORKBOOK_EXTENSIONS
from page_alignment import comparison_pages, footer_regions
from page_text import page_text
from preview import (
    PreviewError, page_dimensions, preview_png, requires_poppler, workbook_print_blank_insets, workbook_print_path,
)
from workbook import read_workbook
from store import (
    VERSION_FIELDS, branch_list, database, desktop_review_enabled,
    detached_branch_document, find_branch, find_document, find_version, initialize,
    search_documents, set_desktop_review,
)
from gitdoc.bootstrap import (
    compare_branch_heads, compare_text, comparison_history, read_comparison_version, read_full_history,
    read_original, render_saved_hangul_page, resolve_view_branch, review_revision, save_document_edit,
)
from gitdoc.domain.layout import NATIVE_ENGINE, LayoutFallback, fallback, uses_hangul_layout
from gitdoc.domain.revisions import MissingEntity
from gitdoc.entrypoints.formats import preview_version, preview_version_with_layout
from version_objects import CorruptVersion

WEB = Path(__file__).resolve().parent
app = Flask(__name__, root_path=str(WEB), template_folder=str(WEB / "templates"),
            static_folder=str(WEB / "static"))
app.jinja_env.globals.update(workbook_extensions=WORKBOOK_EXTENSIONS,
                             reflow_compare_extensions=REFLOW_COMPARE_EXTENSIONS, workspace=workspace_info())
app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1"]
REVIEW_KEY = secrets.token_bytes(32)
CALC_PRINT_EXTENSIONS = frozenset(WORKBOOK_EXTENSIONS).difference(DELIMITED_EXTENSIONS)

flask_app = app.wsgi_app


def workspace_routes(environ, start_response):
    path = environ["PATH_INFO"]
    if path.startswith("/workspace/"):
        if path != WORKSPACE_PREFIX and not path.startswith(WORKSPACE_PREFIX + "/"):
            return Response("이 주소의 GitDoc 작업 공간을 찾을 수 없습니다.", status=404,
                            mimetype="text/plain", headers={"Cache-Control": "no-store"})(environ, start_response)
        environ["SCRIPT_NAME"] += WORKSPACE_PREFIX
        environ["PATH_INFO"] = path[len(WORKSPACE_PREFIX):] or "/"
    return flask_app(environ, start_response)


app.wsgi_app = workspace_routes


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    if request.endpoint == "print_dialog_pdf" and response.mimetype == "application/pdf":
        # Safari wraps the framed PDF in its own document, which embeds the same
        # URL as a plugin and styles it inline. This policy also governs that wrapper.
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; object-src 'self'; style-src 'unsafe-inline'; "
            "frame-ancestors 'self'; form-action 'none'; base-uri 'none'"
        )
        return response
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob:; style-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
    )
    return response


def require(row):
    if row is None:
        abort(404)
    return row


def document(db, document_id):
    return require(find_document(db, document_id))


def version(db, document_id, version_id, fields=VERSION_FIELDS):
    return require(find_version(db, document_id, version_id, fields))


def branch(db, document_id, name):
    return require(find_branch(db, document_id, name))


@app.template_filter("without_view")
def without_view(params):
    params.pop("view", None)
    return params


@app.template_filter("local_time")
def local_time(value):
    utc = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    return utc.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M KST")


@app.get("/healthz")
def health():
    return jsonify(store=STORE_ID, web_approval=True, web_workbook_edit=True, web_review_policy=True, **workspace_info())


@app.get("/")
def index():
    query = request.args.get("q", "").strip()[:150]
    with database(readonly=True) as db:
        documents = search_documents(db, query)
        review_enabled = desktop_review_enabled(db)
    return render_template("index.html", documents=documents, query=query,
                           review_enabled=review_enabled, review_token=review_setting_token())


def review_setting_token():
    return hmac.digest(REVIEW_KEY, f"{STORE_ID}:review-setting".encode(), "sha256").hex()


@app.post("/settings/review")
def review_setting():
    token = request.form.get("token", "")
    enabled = request.form.get("enabled")
    if (enabled not in ("on", "off") or not token.isascii()
            or not hmac.compare_digest(token, review_setting_token())
            or request.headers.get("Origin") != request.host_url.rstrip("/")):
        abort(400, description="문서함을 새로고침한 뒤 검토 설정을 변경하세요.")
    set_desktop_review(enabled == "on")
    return redirect(url_for("index"), code=303)


def viewing_branch(db, document_id, opened):
    name = request.args.get("branch")
    active = resolve_view_branch(db, document_id, name, opened)
    if active is None and name and (detached := detached_branch_document(db, document_id, name)):
        abort(400, description=f"분리된 브랜치입니다. 새 문서 ID: {detached['document_id']}")
    return require(active)


@app.get("/documents/<int:document_id>")
def detail(document_id):
    with database(readonly=True) as db:
        doc = document(db, document_id)
        open_id = request.args.get("version", type=int)
        if open_id is None and "version" in request.args:
            abort(400, description="문서 버전 ID를 확인하세요.")
        opened = version(db, document_id, open_id) if open_id is not None else None
        active = viewing_branch(db, document_id, opened)
        branches = branch_list(db, document_id)
        versions = read_full_history(db, active)
        current = version(db, document_id, active["head_id"])
        review_enabled = desktop_review_enabled(db)
    return render_template("detail.html", doc=doc, versions=versions, current=current,
                           opened=opened or current, active=active, branches=branches,
                           review_enabled=review_enabled)


@app.get("/documents/<int:document_id>/branches/compare")
def compare_branches(document_id):
    with database(readonly=True) as db:
        doc = document(db, document_id)
        target = branch(db, document_id, request.args.get("target", "main"))
        source = branch(db, document_id, request.args.get("source"))
        common, _ = compare_branch_heads(db, target, source)
        a = require(read_comparison_version(db, document_id, target["head_id"]))
        b = require(read_comparison_version(db, document_id, source["head_id"]))
        ancestor = require(read_comparison_version(db, document_id, common["id"]))
        branches = branch_list(db, document_id)
        versions = comparison_history(db, target, a, b)
    changes = [
        (f"{target['name']} → {source['name']}", a, b),
        (f"공통 조상 → {target['name']}", ancestor, a),
        (f"공통 조상 → {source['name']}", ancestor, b),
    ]
    panels = [(title, before, after, *compare_text(comparison_text(before), comparison_text(after)))
              for title, before, after in changes]
    return render_template("branches.html", doc=doc, target=target, source=source,
                           ancestor=ancestor, a=a, b=b, panels=panels,
                           current=a, branches=branches, versions=versions)


@app.get("/documents/<int:document_id>/compare")
def compare(document_id):
    with database(readonly=True) as db:
        doc = document(db, document_id)
        target = request.args.get("target", type=int)
        if target is None:
            abort(400, description="비교할 버전을 선택하세요.")
        updated = require(read_comparison_version(db, document_id, target))
        active = viewing_branch(db, document_id, updated)
        base = request.args.get("base", type=int) or updated["base_id"] or active["head_id"]
        original = require(read_comparison_version(db, document_id, base))
        current = original if base == active["head_id"] else (
            updated if target == active["head_id"] else version(db, document_id, active["head_id"])
        )
        branches = branch_list(db, document_id)
        versions = comparison_history(db, active, original, updated)
        left, right = comparison_text(original), comparison_text(updated)
        row_key = request.args.get("row_key")
        if row_key is not None:
            try:
                left, right = ("\n".join(table_lines(table)) for table in
                               aligned_tables(db, document_id, base, target, row_key))
            except ValueError as error:
                abort(400, description=str(error))
    changes, truncated = compare_text(left, right)
    can_approve = (updated["status"] == "pending" and updated["branch_name"] == active["name"] and
                   original["id"] == updated["base_id"] == active["head_id"])
    token = approval_token(document_id, target, base) if can_approve else None
    return render_template("compare.html", doc=doc, original=original, updated=updated,
                           active=active, changes=changes, truncated=truncated,
                           current=current, branches=branches, versions=versions, approval=token)


def approval_token(document_id, version_id, base):
    scope = f"{STORE_ID}:{document_id}:{version_id}:{base}".encode()
    return hmac.digest(REVIEW_KEY, scope, "sha256").hex()


@app.post("/documents/<int:document_id>/versions/<int:version_id>/approve")
def approve(document_id, version_id):
    base = request.form.get("base", type=int)
    token = request.form.get("token", "")
    origin = request.headers.get("Origin")
    if (base is None or len(token) != 64 or not token.isascii() or
            (origin is not None and origin != request.host_url.rstrip("/")) or
            not hmac.compare_digest(token, approval_token(document_id, version_id, base))):
        abort(400, description="비교 화면에서 다시 확정하세요.")
    with database(readonly=True) as db:
        name = version(db, document_id, version_id)["branch_name"]
    try:
        review_revision(document_id, version_id, "approve", base, request.form.get("note", ""))
    except MissingEntity:
        abort(404)
    except ValueError as error:
        return render_template("error.html", message=str(error)), 409
    return redirect(url_for("compare", document_id=document_id, branch=name, base=base, target=version_id), code=303)


@app.template_global()
def workbook_token(document_id, base, name):
    scope = f"{STORE_ID}:workbook:{document_id}:{base}:{name}".encode()
    return hmac.digest(REVIEW_KEY, scope, "sha256").hex()


@app.post("/documents/<int:document_id>/versions/<int:version_id>/workbook/paste")
def paste_workbook(document_id, version_id):
    request.max_content_length = 2 * 1024 * 1024
    fields = request.get_json(silent=True)
    keys = ("branch", "token", "sheet", "cell", "clipboard")
    if not isinstance(fields, dict) or any(not isinstance(fields.get(key), str) for key in keys):
        return jsonify(error="붙여넣기 요청을 확인하세요."), 400
    name, token = fields["branch"], fields["token"]
    if (len(token) != 64 or not token.isascii() or
            request.headers.get("Origin") != request.host_url.rstrip("/") or
            not hmac.compare_digest(token, workbook_token(document_id, version_id, name))):
        return jsonify(error="최신 확정본을 다시 열고 붙여넣으세요."), 403
    try:
        saved = save_document_edit(
            document_id, name, version_id,
            {**{key: fields[key] for key in ("sheet", "cell", "clipboard")}, "operation": "paste_cells"},
            "셀 범위 편집", expected_mode="cell", use_workspace_policy=True,
        )
    except MissingEntity:
        abort(404)
    except ValueError as error:
        return jsonify(error=str(error)), 409
    with database(readonly=True) as db:
        pending = version(db, document_id, saved)["status"] == "pending"
    location = {"document_id": document_id, "branch": name, "sheet": fields["sheet"],
                "cell": fields["cell"].strip().upper()}
    return jsonify(url=url_for("compare", base=version_id, target=saved, **location) if pending
                   else url_for("detail", version=saved, **location))


@app.get("/documents/<int:document_id>/versions/<int:version_id>/file")
def download(document_id, version_id):
    with database(readonly=True) as db:
        item = version(db, document_id, version_id, "filename, extension")
    data = require(read_original(document_id, version_id))
    pdf = item["extension"] == "pdf" and request.args.get("preview") == "1"
    return send_file(io.BytesIO(data),
                     mimetype="application/pdf" if pdf else "application/octet-stream",
                     as_attachment=not pdf, download_name=item["filename"])


@app.get("/documents/<int:document_id>/versions/<int:version_id>/notes/<int:page>")
def pdf_notes(document_id, version_id, page):
    with database(readonly=True) as db:
        item = version(db, document_id, version_id, "extension, content")
    if item["extension"] != "pdf":
        abort(404)
    try:
        return jsonify(notes=read_pdf_notes(item["content"], page))
    except (PyPdfError, ValueError, OSError, RecursionError):
        return jsonify(notes=[])


def aligned_tables(db, document_id, base, target, row_key, *, include_source=False):
    records = [version(db, document_id, item, "extension, content") for item in (base, target)]
    if any(item["extension"] not in DELIMITED_EXTENSIONS for item in records):
        raise ValueError("행 기준 열은 CSV/TSV에서만 사용할 수 있습니다.")
    tables = [table_rows(item["extension"], item["content"]) for item in records]
    column = key_columns(*tables).get(row_key)
    if column is None:
        raise ValueError("두 파일에서 중복과 빈 값이 없는 공통 열 제목을 선택하세요.")
    aligned = aligned_rows(*tables, column)
    if not include_source:
        return aligned
    source_rows = []
    for table, rows in zip(tables, aligned):
        by_key = {row[column]: index for index, row in enumerate(table[1:], 2) if any(row)}
        source_rows.append([1, *(by_key.get(row[column]) if row else None for row in rows[1:])])
    return aligned, source_rows


@app.get("/documents/<int:document_id>/versions/<int:version_id>/workbook")
def workbook(document_id, version_id):
    row_key = request.args.get("row_key")
    if row_key is not None:
        base, target = (request.args.get(name, type=int) for name in ("base", "target"))
        if base is None or target is None or version_id not in (base, target):
            abort(400, description="두 비교 버전을 지정하세요.")
        try:
            with database(readonly=True) as db:
                tables, source_rows = aligned_tables(db, document_id, base, target, row_key, include_source=True)
        except ValueError as error:
            return jsonify(error=str(error)), 422
        side = 0 if version_id == base else 1
        return jsonify(sheets=[{**table_sheet(tables[side]), "source_rows": source_rows[side]}])
    with database(readonly=True) as db:
        item = version(db, document_id, version_id, "extension, content")
    if item["extension"] not in WORKBOOK_EXTENSIONS:
        abort(404)
    try:
        sheets = read_workbook(item["extension"], item["content"], visible_only=True)
    except ValueError as error:
        return jsonify(error=str(error)), 422
    except Exception:
        return jsonify(error="시트를 읽을 수 없습니다. PDF 페이지 대조나 원본을 확인하세요."), 422
    return jsonify(sheets=sheets)


def document_preview(document_id, version_id, *, with_layout=False, print_pages=False):
    with database(readonly=True) as db:
        item = version(db, document_id, version_id, "filename, extension, sha256")
    if item["extension"] not in FORMAT_FAMILY:
        raise PreviewError("이 파일 형식은 페이지 렌더링을 지원하지 않습니다.")

    def original_content():
        with database(readonly=True) as db:
            return version(db, document_id, version_id, "content")["content"]

    if print_pages and item["extension"] in CALC_PRINT_EXTENSIONS:
        path, layout = workbook_print_path(item["extension"], item["sha256"], original_content), None
    elif with_layout and uses_hangul_layout(item["extension"]):
        path, layout = preview_version_with_layout(item["extension"], item["sha256"], original_content)
    else:
        path, layout = preview_version(item["extension"], item["sha256"], original_content), None
    return (item, path, layout) if with_layout else (item, path)


@app.get("/documents/<int:document_id>/page-alignment")
def page_alignment(document_id):
    ids = [request.args.get(key, type=int) for key in ("base", "target")]
    if not all(ids):
        abort(400)
    try:
        paths = [document_preview(document_id, number)[1] for number in ids]
        counts = [len(page_dimensions(path)) for path in paths]
    except PreviewError as error:
        return jsonify(error=str(error)), 422
    pairs, sources = comparison_pages(document_id, ids, paths, counts)
    return jsonify(pairs=pairs, sources=sources, footers=footer_regions(paths, pairs))


@app.get("/documents/<int:document_id>/pdf-page-changes")
def pdf_page_changes(document_id):
    ids = [request.args.get(key, type=int) for key in ("base", "target")]
    requested = tuple(request.args.get(key, type=int) for key in ("left", "right"))
    if not all(ids) or None in requested or not any(requested):
        abort(400)
    pages = tuple(number or None for number in requested)
    try:
        records, paths = zip(*(document_preview(document_id, number) for number in ids))
        if any(record["extension"] not in REFLOW_COMPARE_EXTENSIONS for record in records):
            abort(404)
        if any(number is not None and not 1 <= number <= len(page_dimensions(path))
               for path, number in zip(paths, pages)):
            abort(404)
        if (result := comparison_marks(paths, pages)) is not None:
            return jsonify(result)
        regions, _ = visual_difference(paths, pages, None, use_pdfium(paths), pdf_text=True)
    except (PreviewError, OSError) as error:
        return jsonify(error=str(error)), 422
    return jsonify(regions=regions)


def preserve_hangul_print_text(writer):
    # The Hangul renderer may paint each glyph separately. On sparse pages,
    # PDFium's page-level orientation heuristic can split horizontal words
    # and numbers into separate lines. Keep the existing vector page together
    # as an isolated form so Quartz also keeps it grouped when saving a PDF.
    group = DictionaryObject({
        NameObject("/S"): NameObject("/Transparency"),
        NameObject("/I"): BooleanObject(True),
    })
    for page in writer.pages:
        contents = page.get_contents()
        if contents is None:
            continue
        form = DecodedStreamObject()
        form.set_data(contents.get_data())
        form.update({
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/BBox"): page.mediabox,
            NameObject("/Resources"): page.get("/Resources", DictionaryObject()),
            NameObject("/Group"): group,
        })
        form_name = NameObject("/HangulPrintPage")
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/XObject"): DictionaryObject({form_name: writer._add_object(form.flate_encode())}),
        })
        invocation = DecodedStreamObject()
        invocation.set_data(b"/HangulPrintPage Do\n")
        page.replace_contents(invocation)


def pdf_response_file(writer):
    output = io.BytesIO()
    writer.write(output)
    output.seek(0)
    return output


@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview")
@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview/<int:page>.png", endpoint="preview_page")
@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview/export.pdf", endpoint="preview_pdf", defaults={"export_pdf": True})
def visual_preview(document_id, version_id, page=None, export_pdf=False):
    print_pages = request.args.get("print") == "1"
    try:
        item, path, pdf_layout = document_preview(document_id, version_id, with_layout=True, print_pages=print_pages)
        dimensions = page_dimensions(path)
        count = len(dimensions)
        if export_pdf:
            filename = f"{Path(item['filename']).stem}.pdf"
            download = print_pages and request.args.get("download") == "1"
            source = path
            if print_pages and pdf_layout is not None and pdf_layout.engine == NATIVE_ENGINE:
                try:
                    writer = PdfWriter(clone_from=path)
                    preserve_hangul_print_text(writer)
                    source = pdf_response_file(writer)
                except (PyPdfError, OSError, TypeError, ValueError, RecursionError) as error:
                    raise PreviewError("인쇄용 PDF를 준비할 수 없습니다.") from error
            response = send_file(source, mimetype="application/pdf", download_name=filename, as_attachment=download)
            if pdf_layout is not None:
                response.headers["X-GitDoc-Layout"] = layout_header(pdf_layout)
            return response
        hangul = uses_hangul_layout(item["extension"])
        record = {"document_id": document_id, "id": version_id,
                  "extension": item["extension"], "sha256": item["sha256"]}
        if page is not None:
            if not 1 <= page <= count:
                abort(404)
            use_pdfium = request.args.get("renderer") != "poppler"
            if hangul:
                layout = (render_saved_hangul_page(record, page, dimensions) if use_pdfium
                          else fallback(LayoutFallback.RENDERER_REQUESTED))
                headers = {"X-GitDoc-Layout": layout_header(layout)}
                if layout.page is not None:
                    return Response(layout.page.png, mimetype="image/png", headers=headers)
                return Response(preview_png(path, page, prefer_pdfium=use_pdfium), mimetype="image/png",
                                headers=headers)
            return Response(preview_png(path, page, prefer_pdfium=use_pdfium), mimetype="image/png")
        layout = render_saved_hangul_page(record, 1, dimensions).describe() if hangul else None
    except PreviewError as error:
        if export_pdf:
            return render_template("error.html", message=str(error)), 422
        return jsonify(error=str(error)), 422
    extra = {"layout": layout} if layout is not None else {}
    if print_pages:
        extra["print_dialog_pdf"] = url_for("print_dialog_pdf", document_id=document_id, version_id=version_id)
    return jsonify(
        pages=count,
        dimensions=dimensions,
        requires_poppler=requires_poppler(path),
        sheet_widths=[width for width, _ in dimensions] if item["extension"] in WORKBOOK_EXTENSIONS else [],
        pdf=url_for("preview_pdf", document_id=document_id, version_id=version_id, print="1" if print_pages else None),
        **extra,
    )


@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview/print-dialog.pdf")
def print_dialog_pdf(document_id, version_id):
    """Prepare pages for Safari's system preview without changing the original-size export."""
    try:
        item, path, layout = document_preview(document_id, version_id, with_layout=True, print_pages=True)
        page_dimensions(path)
        writer = PdfWriter(clone_from=path)
        if layout is not None and layout.engine == NATIVE_ENGINE:
            preserve_hangul_print_text(writer)
        blank_x, blank_y = (workbook_print_blank_insets(path) if item["extension"] in CALC_PRINT_EXTENSIONS else (0, 0))
        # Safari centers and rotates PDF pages for the selected paper, but does
        # not shrink them. Fit either orientation inside a 7 × 9.5 inch area,
        # leaving room for typical A4 and Letter printer margins at 100%.
        for number, page in enumerate(writer.pages, 1):
            media, crop = page.mediabox, page.cropbox
            # The visible bounds are limited by both boxes, even if the crop box
            # extends outside the media box. Fit only that visible area.
            visible = RectangleObject((max(media.left, crop.left), max(media.bottom, crop.bottom),
                                       min(media.right, crop.right), min(media.top, crop.top)))
            width, height = float(visible.width), float(visible.height)
            unit = float(page["/UserUnit"]) if "/UserUnit" in page else 1
            if not all(isfinite(value) and value > 0 for value in (width, height, unit)):
                raise PreviewError(f"{number}쪽의 용지 크기를 읽을 수 없습니다.")
            fit_width, fit_height = (684, 504) if width > height else (504, 684)
            # Use any shared blank margins before shrinking the laid-out sheet.
            # Symmetric insets keep the printed body aligned across page breaks.
            inset_x = min(blank_x, max(0, (width - fit_width / unit) / 2))
            inset_y = min(blank_y, max(0, (height - fit_height / unit) / 2))
            if inset_x or inset_y:
                visible = RectangleObject((float(visible.left) + inset_x, float(visible.bottom) + inset_y,
                                           float(visible.right) - inset_x, float(visible.top) - inset_y))
            scale = min(unit, fit_width / float(visible.width), fit_height / float(visible.height))
            # Safari may use either box when laying out the sheet.
            page.mediabox = visible
            page.cropbox = RectangleObject(visible)
            if scale != 1:
                page.scale_by(scale)
            # Express the fitted page in PDF points, keeping its rotation, text
            # and fonts. The native dialog still controls the final scale.
            page.pop("/UserUnit", None)
        root = writer.root_object
        # The system dialog chooses the page range, paper and scaling for this copy.
        root.pop("/ViewerPreferences", None)
        # Keep the laid-out pages, fonts and destinations, and replace the
        # document-level actions that could run on opening the print copy.
        root.pop("/AA", None)
        root.pop("/OpenAction", None)
        names = root["/Names"] if "/Names" in root else None
        if not isinstance(names, DictionaryObject):
            names = root[NameObject("/Names")] = DictionaryObject()
        # Safari runs the document-level scripts in this name tree after the PDF
        # finishes loading. It ignores a script in the catalog's OpenAction.
        names[NameObject("/JavaScript")] = DictionaryObject({
            NameObject("/Names"): ArrayObject([
                TextStringObject("GitDocPrint"),
                DictionaryObject({
                    NameObject("/S"): NameObject("/JavaScript"),
                    NameObject("/JS"): TextStringObject("this.print();"),
                }),
            ]),
        })
        output = pdf_response_file(writer)
    except (PreviewError, PyPdfError, OSError, TypeError, ValueError, RecursionError) as error:
        message = str(error) if isinstance(error, PreviewError) else "인쇄용 PDF를 준비할 수 없습니다."
        return render_template("error.html", message=message), 422
    filename = f"{Path(item['filename']).stem}.pdf"
    return send_file(output, mimetype="application/pdf", download_name=filename)


@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview/print.css")
def print_stylesheet(document_id, version_id):
    """Serve page sizes from this origin because the CSP blocks inline print styles."""
    try:
        _, path, _ = document_preview(document_id, version_id, with_layout=True, print_pages=True)
        dimensions = page_dimensions(path)
    except PreviewError as error:
        return jsonify(error=str(error)), 422
    names = {}
    rules = []
    for number, (width, height) in enumerate(dimensions, 1):
        size = f"{width}pt {height}pt"
        if size not in names:
            # The unnamed rule sets the sheet for browsers without named pages.
            if not names:
                rules.append(f"@page {{ size: {size}; margin: 0; }}")
            names[size] = f"gitdoc-print-{len(names)}"
            rules.append(f"@page {names[size]} {{ size: {size}; margin: 0; }}")
        # Leave room for sheets rounded down to whole pixels, or the image spills onto an empty page.
        rules.append(f".print-page:nth-child({number}) {{ page: {names[size]}; "
                     f"width: {width}pt; height: calc({height}pt - 2px); }}")
    return Response("\n".join(rules), mimetype="text/css")


def layout_header(layout):
    if layout.fallback is None:
        return layout.engine
    return f"{layout.engine}; fallback={layout.fallback.value}"


@app.get("/documents/<int:document_id>/versions/<int:version_id>/preview/<int:page>/text")
def preview_text(document_id, version_id, page):
    try:
        _, path = document_preview(document_id, version_id)
        if not 1 <= page <= len(page_dimensions(path)):
            abort(404)
        return jsonify(lines=page_text(path, page))
    except PreviewError as error:
        return jsonify(error=str(error)), 422


@app.errorhandler(SecurityError)
def untrusted_host(error):
    return "허용되지 않는 주소입니다.", error.code


@app.errorhandler(CorruptVersion)
def damaged_version(error):
    return render_template("error.html", message=str(error)), 500


@app.errorhandler(400)
@app.errorhandler(404)
def show_error(error):
    message = "문서나 페이지를 찾을 수 없습니다." if error.code == 404 else error.description
    return render_template("error.html", message=message), error.code


def main():
    """Serve the workspace on its loopback port, behind the Axum front end when DOCVERS_AXUM_BIN is set."""
    initialize()
    port = browser_port()
    if executable := os.environ.get("DOCVERS_AXUM_BIN"):
        from gitdoc.entrypoints.web.local_web import run_axum

        raise SystemExit(run_axum(app, executable, port))
    app.run(host=HOST, port=port)


if __name__ == "__main__":
    main()
