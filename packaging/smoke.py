"""Check an installed GitDoc package with its own Python runtime.

Run as: <bundled python> packaging/smoke.py <engine folder> <install folder> [--skip-native]
"""

import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.parsers.expat import ExpatError

WINDOWS = os.name == "nt"


def check(condition, message):
    if not condition:
        raise SystemExit(f"smoke: {message}")


def check_macos_metadata(install):
    import tomllib

    contents = install / "Contents"
    plist = contents / "Info.plist"
    try:
        with plist.open("rb") as stream:
            metadata = plistlib.load(stream)
    except FileNotFoundError:
        raise SystemExit(f"smoke: missing {plist}") from None
    except OSError as error:
        raise SystemExit(f"smoke: cannot read {plist}: {error.strerror}") from None
    except (ValueError, ExpatError, TypeError, AttributeError, OverflowError) as error:
        raise SystemExit(f"smoke: invalid {plist}: {error}") from None
    check(isinstance(metadata, dict), f"invalid {plist}: expected a dictionary")

    manifest = Path(__file__).resolve().parents[1] / "desktop/native/Cargo.toml"
    try:
        with manifest.open("rb") as stream:
            version = tomllib.load(stream)["package"]["version"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"smoke: cannot read [package].version from {manifest}: {error}") from None
    check(isinstance(version, str) and version, f"invalid [package].version in {manifest}: {version!r}")

    for key, expected in (
        ("CFBundleVersion", version),
        ("CFBundleShortVersionString", version),
        ("CFBundleExecutable", "GitDoc"),
        ("CFBundleIconFile", "GitDoc.icns"),
    ):
        actual = metadata.get(key)
        check(actual == expected, f"Info.plist {key} is {actual!r}, expected {expected!r}")

    for resource in (contents / "MacOS/GitDoc", contents / "Resources/GitDoc.icns"):
        check(resource.is_file(), f"Info.plist resource is missing: {resource}")

    url_types = metadata.get("CFBundleURLTypes")
    check(isinstance(url_types, list) and any(
        isinstance(url_type, dict)
        and isinstance(schemes := url_type.get("CFBundleURLSchemes"), list)
        and "gitdoc" in schemes
        for url_type in url_types
    ), "Info.plist CFBundleURLTypes is missing the gitdoc URL scheme")


def listing(folder):
    return {str(path.relative_to(folder)) for path in folder.rglob("*")}


def pdf_reflow_fixture(path, lines):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(600, 800)
    font = DictionaryObject({NameObject(key): NameObject(value) for key, value in (
        ("/Type", "/Font"), ("/Subtype", "/Type1"), ("/BaseFont", "/Helvetica"),
    )})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data("\n".join(f"BT /F1 14 Tf 72 {y} Td ({text}) Tj ET" for text, y in lines).encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.write(path)


def check_pdf_reflow(call, folder):
    fixture = Path(folder) / "reflow.pdf"
    anchor = [("Reference list", 690)]
    tail = [(f"Unchanged reference {number}", 656 - number * 34) for number in range(3)]
    pdf_reflow_fixture(fixture, anchor + tail)
    doc = call("register", file=str(fixture), title="PDF reflow")
    base = call("detail", doc=doc)["versions"][0]["id"]
    moved = [(text, y - 34) for text, y in tail]
    pdf_reflow_fixture(fixture, anchor + [("A genuinely new reference", 656)] + moved)
    target = call("submit", doc=doc, branch="main", base=base, file=str(fixture), reason="Insert a reference")["id"]
    shown = call("view", doc=doc, ids=[base, target])
    check(shown["pdf_comparison"] and shown["pairs"] == [[1, 1]], "PDF pages are not paired")
    delta = call("pdf_changes", paths=shown["paths"], pages=[1, 1])
    regions = delta["regions"]
    check(regions and all(0.14 < box[1] < box[3] < 0.21 for box in regions),
          f"PDF reflow marked unchanged lines or missed new text: {regions}")
    print("Installed PDF comparison highlights the insertion and ignores unchanged reflowed text")


# The package must ignore the user's own Python settings, as the app starts it.
ISOLATED = ["-E", "-s", "-B"]


def main():
    sys.stdout.reconfigure(errors="backslashreplace")
    app, install = (Path(value).resolve() for value in sys.argv[1:3])
    native = "--skip-native" not in sys.argv
    python = Path(sys.executable).resolve()
    check(install in python.parents, f"{python} is not the bundled Python")
    if sys.platform == "darwin":
        check_macos_metadata(install)
    check((app / "PACKAGED").is_file() and (app / "desktop/bridge.py").is_file(), "engine folder is incomplete")
    binaries = install if WINDOWS else install / "Contents/MacOS"
    suffix = ".exe" if WINDOWS else ""
    for name in ("gitdoc-desktop", "gitdoc-pdf") + (() if WINDOWS else ("GitDoc", "gitdoc-ocr")):
        check((binaries / (name + suffix)).is_file(), f"{name} is missing")

    # Keep the synthetic profile and its sample files together, even if a check fails.
    with tempfile.TemporaryDirectory(prefix="gitdoc-smoke-") as directory:
        home = Path(directory).resolve()
        print(f"Smoke workspace: {home}", flush=True)
        check_engine(app, install, binaries / ("gitdoc-desktop" + suffix), python, native, home)


def check_engine(app, install, launcher, python, native, home):
    # Only system folders stay on PATH so no other Python can stand in for the bundled one.
    system = [str(Path(os.environ["SystemRoot"]) / "System32"), os.environ["SystemRoot"]] if WINDOWS else [
        "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("PYTHON", "DOCVERS_", "CARGO", "VIRTUAL_ENV"))}
    env["PATH"] = os.pathsep.join(system)
    # A throwaway profile keeps the check away from real documents; the broken Python settings must be ignored.
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData/Roaming"),
               PYTHONHOME=str(home / "missing"), PYTHONPATH=str(home / "missing"))
    data = home / "AppData/Roaming/GitDoc" if WINDOWS else home / "Library/Application Support/GitDoc"
    before = listing(install)
    database = data / "documents.sqlite3"

    if native:
        output = subprocess.run([launcher, "--print-paths"], cwd=home, env=env,
                                check=True, stdout=subprocess.PIPE, timeout=60).stdout
        paths = json.loads(output)
        check(Path(paths["root"]).resolve() == app, f"the app would start the engine in {paths['root']}")
        check(Path(paths["python"]).resolve() == python, f"the app would start {paths['python']}")
        print("gitdoc-desktop resolves the bundled engine and Python")

    source = app / "src"
    product = sorted(".".join(path.relative_to(source).with_suffix("").parts).removesuffix(".__init__")
                     for path in (source / "gitdoc").rglob("*.py"))
    check("gitdoc.bootstrap" in product, "the src/gitdoc product package is missing")
    modules = sorted(path.stem for path in app.glob("*.py")) + sorted(
        f"desktop.{path.stem}" for path in (app / "desktop").glob("*.py")) + product
    script = ("import importlib, json, sys\n"
              "import gitdoc_src\n"
              "files = [importlib.import_module(name).__file__ for name in sys.argv[1:]]\n"
              "import store\n"
              "print(json.dumps([files, str(store.DATABASE), store.PACKAGED]))\n")
    output = subprocess.run([python, *ISOLATED, "-c", script, *modules], cwd=app, env=env, check=True,
                            stdout=subprocess.PIPE).stdout
    files, resolved, packaged = json.loads(output)
    check(all(app in Path(file).resolve().parents for file in files), "a module was imported from outside the package")
    check(packaged and Path(resolved) == database.resolve(), f"database resolved to {resolved}")
    print(f"imported {len(modules)} engine modules")

    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(300, 420)
    writer.add_blank_page(300, 420)
    pdf = io.BytesIO()
    writer.write(pdf)

    with tempfile.TemporaryDirectory(prefix="samples-", dir=home) as folder:
        sample = Path(folder) / "smoke.pdf"
        sample.write_bytes(pdf.getvalue())
        bridge = subprocess.Popen([python, *ISOLATED, "-m", "desktop.bridge"], cwd=app, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)

        def call(op, **params):
            bridge.stdin.write((json.dumps({"op": op, "params": params}) + "\n").encode("utf-8"))
            bridge.stdin.flush()
            line = bridge.stdout.readline()
            check(line, f"the engine stopped during {op}")
            reply = json.loads(line)
            check("result" in reply, f"{op} failed: {reply.get('error')}")
            return reply["result"]

        try:
            check(call("workspace")["workspace_name"] == "기본 문서함", "the default workspace is not in use")
            doc = call("register", file=str(sample), title="smoke")
            check(any(row["id"] == doc for row in call("library")), "the registered document is not listed")
            version = call("detail", doc=doc)["versions"][0]["id"]
            shown = call("view", doc=doc, ids=[version])
            check(shown["pages"] == 2 and not any(shown["faults"]), f"preview failed: {shown.get('faults')}")
            check(data in Path(shown["paths"][0]).resolve().parents, "preview cache left the user folder")
            pdfium = Path(shown["pdfium_directory"])
            check(install in pdfium.resolve().parents and any(
                "pdfium" in path.name and path.suffix in (".dylib", ".dll") for path in pdfium.iterdir()),
                "bundled PDFium is missing")
            check_pdf_reflow(call, folder)
        finally:
            bridge.stdin.close()
            bridge.wait(timeout=30)
        print("bridge requests passed")

        listed = subprocess.run([python, *ISOLATED, str(app / "docvers.py"), "list"], cwd=folder, env=env, check=True,
                                stdout=subprocess.PIPE).stdout.decode("utf-8", errors="replace")
        check("smoke" in listed, "the CLI reads a different database")
        if native:
            rotate = ("import sys\nfrom pdf_edit import edit_pdf_bytes\n"
                      "original = open(sys.argv[1], 'rb').read()\n"
                      "edited, _ = edit_pdf_bytes(original, 1, 'right', None)\n"
                      "assert edited.startswith(b'%PDF') and edited != original\n")
            subprocess.run([python, *ISOLATED, "-c", rotate, str(sample)], cwd=app, env=env, check=True)
            print("gitdoc-pdf edited a page")

    check(database.is_file(), f"{database} was not created")
    changed = sorted(listing(install) ^ before)
    check(not changed, f"the install folder changed: {changed[:10]}")
    print(f"database: {database}")


if __name__ == "__main__":
    main()
