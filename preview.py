import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from functools import lru_cache
from hashlib import md5
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore, Lock
from xml.etree import ElementTree as ET

from pypdf import PdfReader
from pypdf.errors import PdfReadError
from pypdfium2 import PdfDocument, PdfiumError, raw

import render_trace
from delimited import SEPARATORS, normalized_table
from font_policy import font_directories, font_environment, generic_fallback, office_replacements, policy_key
from formats import DELIMITED_EXTENSIONS, WORKBOOK_EXTENSIONS
from store import DATA, DATABASE, PACKAGED, packaged_tool, user_data

CACHE = DATABASE.parent / "previews-v2"
BUNDLED_BIN = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/bin/override"
OFFICE_FILTERS = {
    **dict.fromkeys(("doc", "docx", "docm", "odt"), "writer_pdf_Export"),
    **dict.fromkeys(("ppt", "pptx", "pptm", "odp"), "impress_pdf_Export"),
    **dict.fromkeys(WORKBOOK_EXTENSIONS, "calc_pdf_Export"),
}
WORKERS = BoundedSemaphore(2)
PDFIUM_LOCK = Lock()
MAX_PREVIEW = 100 * 1024 * 1024
RHWP_CURRENT = (0, 9, 0)
MACOS_CONVERTER_SANDBOX = "(version 1) (allow default) (deny network*)"
MACOS_OFFICE_BIND = ' (allow network-bind (local unix-socket (path-literal (param "OFFICE_SOCKET"))))'


class PreviewError(Exception):
    pass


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


def executable(name, env_name, alternative):
    path = os.environ.get(env_name) or shutil.which(name)
    if not path:
        bundled = alternative.with_suffix(".exe") if os.name == "nt" else alternative
        if bundled.is_file():
            path = str(bundled)
    if not path:
        options = [Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name]
        if name == "soffice":
            options.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
            if os.name == "nt":
                for key in ("ProgramFiles", "ProgramFiles(x86)"):
                    if os.environ.get(key):
                        program = Path(os.environ[key]) / "LibreOffice/program"
                        options.extend([program / "soffice.com", program / "soffice.exe"])
        path = next((str(option) for option in options if os.access(option, os.X_OK)), None)
    if not path:
        raise PreviewError(f"미리보기 도구 {name}을 찾을 수 없습니다.")
    return path


def run_converter(args, cwd, env=None, *, timeout=45, macos_socket=None):
    if sys.platform == "darwin":
        sandbox = MACOS_CONVERTER_SANDBOX
        parameters = []
        if macos_socket is not None:
            sandbox += MACOS_OFFICE_BIND
            parameters = ["-D", f"OFFICE_SOCKET={macos_socket}"]
        args = ["/usr/bin/sandbox-exec", *parameters, "-p", sandbox, *args]
    try:
        return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
    except subprocess.TimeoutExpired as error:
        raise PreviewError("미리보기 변환 시간이 초과되었습니다.") from error
    except (OSError, subprocess.CalledProcessError) as error:
        raise PreviewError("문서 미리보기를 생성할 수 없습니다. 원본 파일을 확인하세요.") from error


def macos_office_socket(profile_url):
    # LibreOffice's generateOfficePipeId hashes the canonical profile URL
    # as native UTF-16 and formats each digest byte without zero padding.
    digest = md5(profile_url.encode("utf-16-le"), usedforsecurity=False).digest()
    pipe_id = "".join(format(byte, "x") for byte in digest)
    return f"/private/tmp/OSL_PIPE_{os.getuid()}_SingleOfficeIPC_{pipe_id}"


def run_office_converter(command, args, profile, cwd, env=None, *, timeout=45):
    if sys.platform == "darwin":
        profile_url = profile.resolve().as_uri()
        macos_socket = macos_office_socket(profile_url)
    else:
        profile_url = profile.as_uri()
        macos_socket = None
    return run_converter([command, f"-env:UserInstallation={profile_url}", *args],
                         cwd, env, timeout=timeout, macos_socket=macos_socket)


def office_profile(folder, replacements=None, *, recalculate_xlsx=False):
    profile = folder / "profile"
    user = profile / "user"
    user.mkdir(parents=True)
    items = ET.Element("oor:items", {"xmlns:oor": "http://openoffice.org/2001/registry"})

    def prop(parent, name, value):
        entry = ET.SubElement(parent, "prop", {"oor:name": name, "oor:op": "fuse"})
        ET.SubElement(entry, "value").text = value

    security = ET.SubElement(items, "item", {"oor:path": "/org.openoffice.Office.Common/Security/Scripting"})
    prop(security, "MacroSecurityLevel", "3")
    prop(security, "DisableMacrosExecution", "true")
    prop(security, "DisableActiveContent", "true")
    for module, never in (("Writer", "2"), ("Calc", "1")):
        update = ET.SubElement(items, "item", {"oor:path": f"/org.openoffice.Office.{module}/Content/Update"})
        prop(update, "Link", never)
    if recalculate_xlsx:
        load = ET.SubElement(items, "item", {"oor:path": "/org.openoffice.Office.Calc/Formula/Load"})
        prop(load, "OOXMLRecalcMode", "0")
    if replacements:
        section = "/org.openoffice.Office.Common/Font/Substitution"
        prop(ET.SubElement(items, "item", {"oor:path": section}), "Replacement", "true")
        table = ET.SubElement(items, "item", {"oor:path": section + "/FontPairs"})
        for index, (name, replacement) in enumerate(replacements.items()):
            pair = ET.SubElement(table, "node", {"oor:name": f"GitDoc{index}", "oor:op": "replace"})
            prop(pair, "ReplaceFont", name)
            prop(pair, "SubstituteFont", replacement)
            prop(pair, "Always", "true")
            prop(pair, "OnScreenOnly", "false")
    ET.ElementTree(items).write(user / "registrymodifications.xcu", encoding="utf-8")
    return profile


@lru_cache(maxsize=16)
def rhwp_version(command, _fingerprint):
    with tempfile.TemporaryDirectory(prefix="gitdoc-rhwp-version-") as directory:
        output = run_converter([command, "--version"], Path(directory),
                               env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
    match = re.fullmatch(rb"rhwp v(\d+)\.(\d+)\.(\d+)(?:\+[\w.-]+)?", output.strip())
    if not match:
        raise PreviewError("rhwp 버전을 확인할 수 없습니다.")
    return tuple(map(int, match.groups()))


def rhwp_command(*, require_current=False):
    override = os.environ.get("DOCVERS_RHWP")
    if override:
        if not require_current:
            return override
        candidates = [override]
    else:
        # Resolve from the installed engine, independent of the launcher, cwd, and PATH.
        bundled = packaged_tool("rhwp")
        if bundled and not require_current:
            return str(bundled)
        if bundled:
            # Installed apps trust only their own engine; DOCVERS_RHWP stays the explicit escape hatch.
            try:
                stat = bundled.stat()
                version = rhwp_version(str(bundled), (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size))
            except OSError as error:
                raise PreviewError("설치본에 포함된 rhwp를 실행할 수 없습니다.") from error
            if version < RHWP_CURRENT:
                raise PreviewError("설치본에 포함된 rhwp가 지원 버전보다 오래되었습니다.")
            return str(bundled)
        candidates = []
        try:
            candidates.append(executable("rhwp", "DOCVERS_RHWP", DATA / "tools/rhwp/rhwp"))
        except PreviewError:
            pass
        name = "rhwp.exe" if os.name == "nt" else "rhwp"
        roots = [DATA, user_data()]
        if not PACKAGED and (shared := os.environ.get("DOCVERS_SHARED_CHECKOUT")):
            roots.append(Path(shared) / "data")
        for root in roots:
            path = root / "tools" / "rhwp" / name
            if path.is_file():
                candidates.append(str(path))
    candidates = list(dict.fromkeys(candidates))
    if len(candidates) == 1 and not require_current:
        return candidates[0]
    for command in candidates:
        path = Path(shutil.which(command) or command).absolute()
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        try:
            if rhwp_version(str(path), stamp) >= RHWP_CURRENT:
                return str(path)
        except PreviewError:
            continue
    if candidates and not require_current:
        return candidates[0]
    raise PreviewError("지원되는 rhwp를 찾을 수 없습니다.")


def convert(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False):
    started, ok = time.perf_counter(), False
    try:
        convert_once(source, destination, extension, page_range=page_range,
                     hidden_slides=hidden_slides, hangul_editor=hangul_editor)
        ok = True
    finally:
        seconds = time.perf_counter() - started
        with CONVERSIONS_LOCK:
            CONVERSIONS.append({"extension": extension, "page_range": page_range, "ok": ok,
                                "seconds": seconds})
        # One converter run is a single process: start, load, layout and PDF
        # export cannot be told apart from outside, so the span covers them all.
        office = extension not in ("hwp", "hwpx")
        render_trace.record("convert", seconds * 1000, ok=ok, extension=extension,
                            converter="soffice" if office else "rhwp", page_range=bool(page_range),
                            covers="process_start+document_load+layout+pdf_export")


def convert_once(source, destination, extension, *, page_range=None, hidden_slides=False, hangul_editor=False):
    folder = source.parent
    env = font_environment(CACHE)
    if extension in ("hwp", "hwpx"):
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
    else:
        command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        profile = office_profile(folder, office_replacements(source))
        options = OFFICE_FILTERS[extension]
        properties = {}
        if extension in WORKBOOK_EXTENSIONS and extension not in DELIMITED_EXTENSIONS:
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
        return
    run_converter(args, folder, env)


def read_page_dimensions(path):
    try:
        with path.open("rb") as stream:
            pdf = PdfReader(stream)
            if pdf.is_encrypted:
                raise PreviewError("암호가 걸린 PDF입니다. 원본을 열어 확인하세요.")
            sizes = []
            for page in pdf.pages:
                box = page.cropbox
                width, height = float(box.width), float(box.height)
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


def preview_cache_path(extension, digest):
    return CACHE / f"{extension}-{digest}-{policy_key()}.pdf"


def publish_preview(extension, digest, staged):
    destination = preview_cache_path(extension, digest)
    if not destination.is_file() and 0 < staged.stat().st_size <= MAX_PREVIEW:
        read_page_dimensions(staged)
        staged.replace(destination)
        return True
    return False


def preview_path(extension, digest, load_content, *, hangul_editor=False):
    return preview_with_cache_state(extension, digest, load_content, hangul_editor=hangul_editor)[0]


def preview_with_cache_state(extension, digest, load_content, *, hangul_editor=False):
    """Return the preview path and whether it existed before the request."""
    with render_trace.span("pdf_ready", extension=extension, version=render_trace.version(digest)) as trace:
        path, cache_hit = _cached_preview_path(extension, digest, load_content, hangul_editor=hangul_editor)
        trace["cache_hit"] = cache_hit
        return path, cache_hit


def _cached_preview_path(extension, digest, load_content, *, hangul_editor=False):
    cache_digest = f"{digest}-hangul-editor" if hangul_editor else digest
    path = preview_cache_path(extension, cache_digest)
    if path.is_file():
        return path, True
    with WORKERS:
        if path.is_file():
            return path, False
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as directory:
            folder = Path(directory)
            output = folder / "document.pdf"
            data = load_content()
            if extension == "pdf":
                output.write_bytes(data)
            else:
                source = folder / f"document.{extension}"
                if extension in DELIMITED_EXTENSIONS:
                    data = normalized_table(extension, data)
                source.write_bytes(data)
                convert(source, output, extension, hangul_editor=hangul_editor)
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
    use_pdfium = prefer_pdfium and not requires_poppler(path)
    with WORKERS:
        if use_pdfium:
            try:
                if data := pdfium_png(path, number):
                    return data, "pdfium", None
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
        page = document[number - 1]
        bitmap = page.render(scale=1650 / max(page.get_size()), rev_byteorder=True,
                             may_draw_forms=False, draw_annots=True)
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
