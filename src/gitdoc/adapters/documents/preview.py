import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict, deque
from contextlib import closing, suppress
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock

from pypdf import PdfReader
from pypdf.errors import PdfReadError
from pypdf.generic import RectangleObject
from pypdfium2 import PdfDocument, PdfiumError, raw

import render_trace
from delimited import SEPARATORS, normalized_table
from font_policy import font_directories, font_environment, generic_fallback, office_replacements, policy_key
from gitdoc.adapters.documents.docx_worker import docx_layout_worker, render_docx_layout, render_sheet_layout
from gitdoc.adapters.documents.external_tools import (
    BUNDLED_BIN, CONVERTER_TIMEOUT, MACOS_CONVERTER_SANDBOX, MACOS_OFFICE_BIND, MAX_PREVIEW, WORKERS,
    PreviewError, converter_args, executable, macos_office_socket, office_profile, run_converter, run_office_converter,
)
from gitdoc.adapters.documents.rhwp import RHWP_CURRENT, rhwp_command, rhwp_version
from gitdoc.application.use_cases.formats import render_preview
from gitdoc.domain.formats import DELIMITED_EXTENSIONS, WORKBOOK_EXTENSIONS
from gitdoc.domain.layout import PAGE_SIZE_TOLERANCE_PT
from store import DATABASE

CACHE = DATABASE.parent / "previews-v2"
OFFICE_FILTERS = {
    **dict.fromkeys(("doc", "docx", "docm", "odt"), "writer_pdf_Export"),
    **dict.fromkeys(("ppt", "pptx", "pptm", "odp"), "impress_pdf_Export"),
    **dict.fromkeys(WORKBOOK_EXTENSIONS, "calc_pdf_Export"),
}
PDFIUM_LOCK = Lock()


# Recent converter calls for local performance evidence. Entries hold only the
# format, requested range, wall time and success flag, never paths or content.
CONVERSIONS = deque(maxlen=512)
CONVERSIONS_LOCK = Lock()


def conversion_log(clear=False):
    with CONVERSIONS_LOCK:
        entries = list(CONVERSIONS)
        if clear:
            CONVERSIONS.clear()
    return entries


class WriterPreviewSession:
    """One headless LibreOffice process and private profile per DOCX editor."""

    def __init__(self, folder):
        self.folder = folder
        self.process = None
        self.session_directory = None
        self.font_config = None
        self.disabled = False

    def close(self):
        process, self.process = self.process, None
        try:
            if process is not None:
                try:
                    with suppress(BrokenPipeError):
                        process.stdin.close()
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                finally:
                    process.stdout.close()
        finally:
            if self.session_directory is not None:
                self.session_directory.cleanup()
                self.session_directory = None

    def convert(self, source, output):
        if self.disabled:
            return False
        try:
            self.export(source, output)
            return True
        except (OSError, PreviewError) as error:
            self.disabled = True
            self.close()
            output.unlink(missing_ok=True)
            render_trace.record("office_session_fallback", 0, extension="docx", error=type(error).__name__)
            return False

    def receive(self, timeout):
        stdout = self.process.stdout
        with selectors.DefaultSelector() as ready:
            ready.register(stdout, selectors.EVENT_READ)
            if not ready.select(timeout) or stdout.read(1) != b"1":
                raise PreviewError("LibreOffice 편집 세션이 응답하지 않았습니다.")

    def export(self, source, output):
        replacements = office_replacements(source)
        font_config = policy_key(), replacements
        if self.process is None:
            command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
            install = Path(shutil.which(command) or command).resolve().parent
            libraries = (install / "libmergedlo.so", install / "libsofficeapp.so",
                         install.parent / "Frameworks/libmergedlo.dylib",
                         install.parent / "Frameworks/libsofficeapp.dylib")
            library = next((item for item in libraries if item.is_file()), None)
            if library is None:
                raise PreviewError("LibreOfficeKit을 찾을 수 없습니다.")
            if sys.platform == "darwin":
                install = install.parent / "Resources"
            self.session_directory = tempfile.TemporaryDirectory(prefix="writer-", dir=self.folder)
            profile = office_profile(Path(self.session_directory.name), replacements)
            profile_url = profile.resolve().as_uri()
            socket = macos_office_socket(profile_url) if sys.platform == "darwin" else None
            self.font_config = font_config
            worker = Path(__file__).resolve().parents[4] / "desktop/writer_preview_worker.py"
            args = [sys.executable, "-I", str(worker), str(library), str(install), profile_url]
            # LibreOfficeKit may leave native scratch files after a forced exit.
            env = dict(font_environment(CACHE), TMPDIR=self.session_directory.name)
            with render_trace.span("office_session_start", extension="docx"):
                self.process = subprocess.Popen(converter_args(args, socket), cwd=self.folder, env=env,
                                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, bufsize=0)
                self.receive(CONVERTER_TIMEOUT)
        if font_config != self.font_config or self.process.poll() is not None:
            raise PreviewError("LibreOffice 편집 세션을 재사용할 수 없습니다.")
        # Every request loads a fresh, complete DOCX and disposes its document
        # handle before replying. Only the engine and the private profile persist.
        started = time.perf_counter()
        ok = False
        try:
            request = json.dumps([source.as_uri(), output.as_uri()]).encode() + b"\n"
            self.process.stdin.write(request)
            self.receive(15)
            if not 0 < output.stat().st_size <= MAX_PREVIEW:
                raise PreviewError("LibreOffice 편집 세션이 유효한 PDF를 생성하지 못했습니다.")
            read_page_dimensions(output)
            ok = True
        finally:
            record_conversion("docx", None, started, ok, reused=True)


def convert(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False,
            paginated_sheet=False):
    started, ok = time.perf_counter(), False
    try:
        convert_once(source, destination, extension, page_range=page_range,
                     hidden_slides=hidden_slides, hangul_editor=hangul_editor, paginated_sheet=paginated_sheet)
        ok = True
    finally:
        record_conversion(extension, page_range, started, ok)


def record_conversion(extension, page_range, started, ok, *, reused=False):
    seconds = time.perf_counter() - started
    with CONVERSIONS_LOCK:
        CONVERSIONS.append({"extension": extension, "page_range": page_range, "ok": ok,
                            "seconds": seconds})
    office = extension not in ("hwp", "hwpx")
    render_trace.record("convert", seconds * 1000, ok=ok, extension=extension,
                        converter="soffice" if office else "rhwp", page_range=bool(page_range),
                        reused=reused, covers="document_load+layout+pdf_export" if reused
                        else "process_start+document_load+layout+pdf_export")


def convert_once(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False,
                 paginated_sheet=False):
    env = font_environment(CACHE)
    if extension in ("hwp", "hwpx"):
        convert_hangul(source, destination, env, hangul_editor=hangul_editor)
    else:
        convert_office(source, extension, env, page_range=page_range, hidden_slides=hidden_slides,
                       paginated_sheet=paginated_sheet)


def convert_hangul(source, destination, env, *, hangul_editor):
    command = rhwp_command()
    args = [command, "export-pdf", str(source), "-o", str(destination), "--profile", "screen"]
    if hangul_editor:
        args.extend(["--backend", "direct"])
    for directory in font_directories():
        args.extend(["--font-path", str(directory)])
    if not hangul_editor:
        for kind in ("serif", "sans", "mono"):
            if family := generic_fallback(kind, east_asian=True):
                args.extend([f"--fallback-{kind}", family])
    run_converter(args, source.parent, env)


def convert_office(source, extension, env, *, page_range, hidden_slides, paginated_sheet=False):
    folder = source.parent
    command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    profile = office_profile(folder, office_replacements(source))
    options = OFFICE_FILTERS[extension]
    properties = {}
    if extension in WORKBOOK_EXTENSIONS and extension not in DELIMITED_EXTENSIONS and not paginated_sheet:
        properties["SinglePageSheets"] = {"type": "boolean", "value": "true"}
    if page_range:
        properties["PageRange"] = {"type": "string", "value": page_range}
    if hidden_slides:
        properties["ExportHiddenSlides"] = {"type": "boolean", "value": "true"}
    if properties:
        options += ":" + json.dumps(properties, separators=(",", ":"))
    args = ["--headless"]
    if extension in DELIMITED_EXTENSIONS:
        separator = ord(SEPARATORS[extension])
        args.append(f"--infilter=Text - txt - csv (StarCalc):{separator},34,76,1,,0,true,false,false,false,false,0,false")
    args.extend(["--convert-to", f"pdf:{options}", "--outdir", str(folder), str(source)])
    run_office_converter(command, args, profile, folder, env)


# Outcome per stored DOCX or DOCM, so each page request does not parse the body again.
# None records a document that needs the existing converter.
DOCX_READERS = OrderedDict()
DOCX_READERS_LOCK = Lock()


def docx_reader_preview(extension, digest, load_content):
    """PDF from the body compositor for saved DOCX or DOCM previews, printing and export, or None."""
    worker = docx_layout_worker()
    if worker is None:
        return None
    try:
        info = worker.stat()
    except OSError:
        return None
    key = extension, digest, str(CACHE), str(worker), info.st_size, info.st_mtime_ns, policy_key()
    with DOCX_READERS_LOCK:
        if key in DOCX_READERS:
            path = DOCX_READERS[key]
            if path is None or (path.is_file() and path.with_suffix(".text.json").is_file()):
                DOCX_READERS.move_to_end(key)
                return path
    path, settled = compose_docx_reader(worker, extension, digest, load_content)
    if settled:
        with DOCX_READERS_LOCK:
            DOCX_READERS[key] = path
            DOCX_READERS.move_to_end(key)
            while len(DOCX_READERS) > 256:
                DOCX_READERS.popitem(last=False)
    return path


def compose_docx_reader(worker, extension, digest, load_content):
    """Return the PDF, or None, and whether a later request would get the same answer."""
    from desktop import docx_layout
    try:
        model, _ = docx_layout.model(load_content(), extension)
        inputs = [worker, *(Path(font["path"]) for font in model["fonts"])]
        fingerprints = []
        for path in inputs:
            info = path.stat()
            fingerprints.append((str(path), info.st_size, info.st_mtime_ns))
        policy = sha256(json.dumps(["text-v2", fingerprints]).encode()).hexdigest()
        cache = CACHE / "docx-rust"
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"{digest}-{policy}.pdf"
        if path.is_file() and path.with_suffix(".text.json").is_file():
            return path, True
        with tempfile.TemporaryDirectory(dir=cache) as folder:
            staged = Path(folder) / "reader.pdf"
            render_docx_layout(worker, dict(model, number=1), staged)
            read_page_dimensions(staged)
            # Save the effective styles and explicit breaks from the model for comparison.
            paragraphs = []
            for paragraph in model["paragraphs"]:
                style = {key: value for key, value in paragraph.items() if key not in ("id", "runs")}
                runs = [[run["text"], model["fonts"][run["font"]], run["size"],
                         run["color"], run["underline"], run["spacing"]] for run in paragraph["runs"]]
                paragraphs.append([style, runs])
            metadata = staged.with_suffix(".text.json")
            metadata.write_text(json.dumps(paragraphs, ensure_ascii=False), encoding="utf-8")
            metadata.replace(path.with_suffix(".text.json"))
            staged.replace(path)
        return path, True
    except (docx_layout.UnsupportedDocx, PreviewError) as error:
        render_trace.record("docx_reader_fallback", 0, extension=extension, error=type(error).__name__)
        return None, True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        render_trace.record("docx_reader_fallback", 0, extension=extension, error=type(error).__name__)
        return None, False


def print_page_geometry(page, number):
    """Return the visible page box and the number of PDF points per user unit."""
    media, crop = page.mediabox, page.cropbox
    visible = RectangleObject((max(media.left, crop.left), max(media.bottom, crop.bottom),
                               min(media.right, crop.right), min(media.top, crop.top)))
    try:
        unit = float(page.user_unit)
    except (TypeError, ValueError, OverflowError) as error:
        raise PreviewError(f"{number}쪽의 용지 크기를 읽을 수 없습니다.") from error
    sizes = (float(visible.width) * unit, float(visible.height) * unit)
    if unit <= 0 or not all(isfinite(size) and size > 0 for size in sizes):
        raise PreviewError(f"{number}쪽의 용지 크기를 읽을 수 없습니다.")
    return visible, unit


def read_page_dimensions(path, *, for_print=False):
    try:
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            if pdf.is_encrypted:
                raise PreviewError("암호가 걸린 PDF입니다. 원본을 열어 확인하세요.")
            sizes = []
            for number, page in enumerate(pdf.pages, 1):
                box, unit = print_page_geometry(page, number) if for_print else (page.cropbox, 1)
                width, height = float(box.width) * unit, float(box.height) * unit
                sizes.append((height, width) if page.rotation % 180 else (width, height))
    except (OSError, PdfReadError, ValueError, RecursionError) as error:
        raise PreviewError("PDF 페이지를 읽을 수 없습니다.") from error
    if not sizes:
        raise PreviewError("표시할 페이지가 없습니다.")
    return tuple(sizes)


page_dimensions = lru_cache(maxsize=128)(read_page_dimensions)


@lru_cache(maxsize=128)
def page_sizes(path):
    return tuple(width for width, _ in page_dimensions(path))


def preview_cache_path(extension, digest, *, cache=None):
    return (CACHE if cache is None else cache) / f"{extension}-{digest}-{policy_key()}.pdf"


def native_hangul_pdf_path(extension, digest, policy):
    return CACHE / "hangul-native" / f"{extension}-{digest}-{policy}.pdf"


def publish_native_hangul_pdf(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / "preview.pdf"
        staged.write_bytes(data)
        read_page_dimensions(staged)
        staged.replace(path)


def publish_preview(extension, digest, staged):
    destination = preview_cache_path(extension, digest)
    if not destination.is_file() and 0 < staged.stat().st_size <= MAX_PREVIEW:
        read_page_dimensions(staged)
        staged.replace(destination)
        return True
    return False


def preview_path(extension, digest, load_content, *, hangul_editor=False, writer=None, cache=None):
    return preview_with_cache_state(extension, digest, load_content, hangul_editor=hangul_editor,
                                    writer=writer, cache=cache)[0]


def hangul_print_path(extension, digest, load_content, preview):
    """Return rhwp's direct PDF for printing, or `preview` if the direct pages differ or fail.

    PDFium drops characters next to spaces when it extracts text from rhwp's default PDF.
    The direct backend keeps them, but it can leave out pages.
    """
    try:
        path = preview_path(extension, digest, load_content, hangul_editor=True)
        pages, expected = page_dimensions(path), page_dimensions(preview)
    except PreviewError as error:
        render_trace.record("hangul_print_fallback", 0, extension=extension, error=type(error).__name__)
        return preview
    same = len(pages) == len(expected) and all(
        abs(actual - size) <= PAGE_SIZE_TOLERANCE_PT
        for page, other in zip(pages, expected) for actual, size in zip(page, other))
    if not same:
        render_trace.record("hangul_print_fallback", 0, extension=extension, error="page_geometry_mismatch")
    return path if same else preview


def workbook_print_path(extension, digest, load_content):
    """Export Calc's printed pages, with their print ranges and page styles."""
    return _cached_preview_path(extension, digest, load_content, paginated_sheet=True)[0]


def workbook_print_blank_insets(path):
    """Find symmetric blank margins shared by the paginated Calc pages."""
    horizontal = vertical = float("inf")
    try:
        with PDFIUM_LOCK, PdfDocument(path) as document:
            for number in range(len(document)):
                with closing(document[number]) as page:
                    if raw.FPDFPage_GetAnnotCount(page) != 0:
                        return 0, 0
                    left, bottom, right, top = page.get_bbox()
                    for obj in page.get_objects(max_depth=1):
                        if obj.type in (raw.FPDF_PAGEOBJ_UNKNOWN, raw.FPDF_PAGEOBJ_SHADING):
                            return 0, 0
                        x0, y0, x1, y1 = obj.get_bounds()
                        if not all(isfinite(value) for value in (left, bottom, right, top, x0, y0, x1, y1)):
                            return 0, 0
                        horizontal = min(horizontal, x0 - left, right - x1)
                        vertical = min(vertical, y0 - bottom, top - y1)
    except (OSError, PdfiumError, ValueError):
        return 0, 0
    if not isfinite(horizontal):
        return 0, 0
    # Keep clearance for rendered edges and PDF coordinate rounding.
    return max(0, horizontal - 2), max(0, vertical - 2)


def preview_with_cache_state(extension, digest, load_content, *, hangul_editor=False, writer=None, cache=None):
    """Return the preview path and whether it existed before the request."""
    with render_trace.span("pdf_ready", extension=extension, version=render_trace.version(digest)) as trace:
        path, hit = _cached_preview_path(extension, digest, load_content, hangul_editor=hangul_editor,
                                        writer=writer, cache=cache)
        trace["cache_hit"] = hit
        return path, hit


def render_pdf_source(extension, content, destination, *, hangul_editor, writer):
    destination.write_bytes(content)


def render_converted_source(extension, content, destination, *, hangul_editor, writer, paginated_sheet=False):
    source = destination.with_suffix(f".{extension}")
    if extension in DELIMITED_EXTENSIONS:
        content = normalized_table(extension, content)
    source.write_bytes(content)
    if writer is None or not writer.convert(source, destination):
        convert(source, destination, extension, hangul_editor=hangul_editor, paginated_sheet=paginated_sheet)


def compose_delimited(extension, content, destination):
    """Lay out a CSV or TSV table in Rust. False leaves the file to the existing converter."""
    worker = docx_layout_worker()
    if worker is None:
        return False
    from desktop import sheet_layout
    try:
        render_sheet_layout(worker, sheet_layout.model(extension, content), destination, extension)
        read_page_dimensions(destination)
        return True
    except (ValueError, PreviewError, OSError, subprocess.SubprocessError) as error:
        destination.unlink(missing_ok=True)
        render_trace.record("sheet_reader_fallback", 0, extension=extension, error=type(error).__name__)
        return False


def render_spreadsheet_source(extension, content, destination, *, hangul_editor, writer):
    if extension not in DELIMITED_EXTENSIONS or not compose_delimited(extension, content, destination):
        render_converted_source(extension, content, destination, hangul_editor=hangul_editor, writer=writer)


PREVIEW_RENDERERS = {
    "word": render_converted_source,
    "hangul": render_converted_source,
    "presentation": render_converted_source,
    "spreadsheet": render_spreadsheet_source,
    "pdf": render_pdf_source,
    "odf": render_converted_source,
}


def _cached_preview_path(extension, digest, load_content, *, hangul_editor=False, writer=None, cache=None,
                         paginated_sheet=False):
    cache_digest = f"{digest}-hangul-editor" if hangul_editor else digest
    if paginated_sheet:
        cache_digest += "-print-pages"
    path = preview_cache_path(extension, cache_digest, cache=cache)
    if path.is_file():
        return path, True
    with WORKERS:
        if path.is_file():
            return path, False
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            folder = Path(directory)
            output = folder / "document.pdf"
            if paginated_sheet:
                render_converted_source(extension, load_content(), output, hangul_editor=False, writer=None,
                                        paginated_sheet=True)
            else:
                render_preview(PREVIEW_RENDERERS, extension, load_content(), output,
                               hangul_editor=hangul_editor, writer=writer)
            if not output.is_file() or not 0 < output.stat().st_size <= MAX_PREVIEW:
                raise PreviewError("미리보기를 생성할 수 없거나 변환 결과가 너무 큽니다.")
            read_page_dimensions(output)
            output.replace(path)
    return path, False


@lru_cache(maxsize=64)
def unembedded_fonts(path):
    fonts, visited = {}, set()
    try:
        with path.open("rb") as stream:
            reader = PdfReader(stream)
            for page in reader.pages:
                resources = [page.get("/Resources")]
                while resources:
                    ref = resources.pop()
                    if ref is None:
                        continue
                    item = ref.get_object()
                    if id(item) in visited:
                        continue
                    visited.add(id(item))
                    for font in item.get("/Font", {}).get_object().values() if item.get("/Font") else ():
                        face = font.get_object()
                        if face.get("/Subtype") == "/Type3":
                            continue
                        descendant = face.get("/DescendantFonts")
                        detail = descendant[0].get_object() if descendant else face
                        descriptor = detail.get("/FontDescriptor")
                        if descriptor and any(name in descriptor.get_object()
                                              for name in ("/FontFile", "/FontFile2", "/FontFile3")):
                            continue
                        name = str(face.get("/BaseFont", "")).lstrip("/")
                        name = re.sub(r"^[A-Z]{6}\+", "", name)
                        system = detail.get("/CIDSystemInfo")
                        korean = system and str(system.get_object().get("/Ordering", "")) == "Korea1"
                        if name:
                            fonts[name] = fonts.get(name, False) or bool(korean)
                    objects = item.get("/XObject")
                    if objects:
                        resources.extend(obj.get_object().get("/Resources") for obj in objects.get_object().values())
    except (OSError, PdfReadError, AttributeError, KeyError, ValueError, RecursionError):
        pass
    return fonts


def preview_png(path, number, *, prefer_pdfium=False):
    return preview_raster(path, number, prefer_pdfium=prefer_pdfium)[0]


def preview_raster(path, number, *, prefer_pdfium=False):
    """Return PNG bytes and whether PDFium produced them."""
    with render_trace.span("raster_ready", prefer_pdfium=prefer_pdfium) as trace:
        misses = cached_png.cache_info().misses
        result = cached_png(path, number, policy_key(), prefer_pdfium)
        # Concurrent callers can blur this flag; the per-backend ``raster`` event is exact.
        trace["cache_hit"] = cached_png.cache_info().misses == misses
        return result


def _raster_backend(path, number, prefer_pdfium):
    """Return the PNG and the raster backend that produced it, without caching."""
    preferred = prefer_pdfium and not requires_poppler(path)
    # Poppler is optional. Without it, keep pages viewable and printable with the bundled PDFium.
    missing = None if preferred or poppler_available() else "poppler-unavailable"
    with WORKERS:
        if preferred or missing:
            try:
                if data := pdfium_png(path, number):
                    return data, "pdfium", missing
            except (PdfiumError, ImportError, OSError, ValueError, OverflowError, ZeroDivisionError) as error:
                failure = type(error).__name__
            else:
                failure = "empty"
        else:
            failure = "poppler-required" if prefer_pdfium else None
        bin_path = executable("pdftoppm", "DOCVERS_PDFTOPPM", BUNDLED_BIN / "pdftoppm")
        data = run_converter([bin_path, "-f", str(number), "-l", str(number), "-cropbox", "-png",
                              "-scale-to", "1650", "-singlefile", str(path)], path.parent,
                             font_environment(CACHE, unembedded_fonts(path)))
    return data, "pdftoppm", failure


def poppler_available():
    try:
        executable("pdftoppm", "DOCVERS_PDFTOPPM", BUNDLED_BIN / "pdftoppm")
    except PreviewError:
        return False
    return True


@lru_cache(maxsize=64)
def requires_poppler(path):
    if unembedded_fonts(path):
        return True
    try:
        with PDFIUM_LOCK, PdfDocument(path) as document:
            return document.get_formtype() != raw.FORMTYPE_NONE
    except (PdfiumError, OSError, ValueError):
        return True


def pdfium_png(path, number):
    with PDFIUM_LOCK, PdfDocument(path) as document:
        # PDFium leaves form fields out of the annotation pass. Initialize forms before
        # loading the page so saved field values are drawn. This does nothing without a form.
        document.init_forms()
        page = document[number - 1]
        bitmap = page.render(scale=1650 / max(page.get_size()), rev_byteorder=True,
                             may_draw_forms=True, draw_annots=True)
        # Copy the pixels so encoding can run after PDFium releases the document.
        image = bitmap.to_pil().convert("RGB")
    buffer = BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


@lru_cache(maxsize=24)
def cached_png(path, number, _font_policy, prefer_pdfium):
    started = time.perf_counter()
    data, backend, fallback = _raster_backend(path, number, prefer_pdfium)
    render_trace.record("raster", (time.perf_counter() - started) * 1000, backend=backend,
                        fallback=fallback, page=number)
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise PreviewError("페이지 이미지를 읽을 수 없습니다.")
    return data, backend == "pdfium"
