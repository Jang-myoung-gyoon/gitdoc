"""Stage the official rhwp CLI and its redistribution notices for a GitDoc package."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

VERSION = "0.9.0"
RELEASE = f"https://github.com/edwardkim/rhwp/releases/download/v{VERSION}"
# https://github.com/edwardkim/rhwp/releases/expanded_assets/v0.9.0
ASSETS = {
    "macos-arm64": (
        f"rhwp-v{VERSION}-macos-aarch64.tar.gz",
        "5993462a26878b1e8c39cd93c2515d9c373d10e617d9e3ff7e8b9336efb11974",
    ),
    "windows-x64": (
        f"rhwp-v{VERSION}-windows-x86_64.zip",
        "72a0c7122a07c46bd67872688057f99ff60c5240333c72ca8b4c5c5b6884ef6f",
    ),
}
WINDOWS_RUNTIME = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def digest(path):
    sha256 = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def verify_hash(path, expected):
    actual = digest(path)
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path}: expected {expected}, got {actual}")


def verified_asset(cache, asset, override, *, download):
    name, expected = asset
    path = Path(override).resolve() if override else cache / name
    if not path.is_file() and download and not override:
        url = f"{RELEASE}/{name}"
        print(f"rhwp: fetching pinned build input {url}", flush=True)
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            temporary = Path(directory) / name
            try:
                if sys.platform == "darwin":
                    # Match the other macOS build inputs and preserve curl's transport
                    # diagnostics for the graph's package retry classification.
                    subprocess.run(["/usr/bin/curl", "-q", "--fail", "--location", "--silent",
                                    "--show-error", "--proto", "=https", "--retry", "3",
                                    "--connect-timeout", "15", "--max-time", "120",
                                    "--output", temporary, url], check=True, timeout=600)
                else:
                    with urlopen(url, timeout=60) as response, temporary.open("wb") as output:
                        shutil.copyfileobj(response, output)
            except (OSError, subprocess.SubprocessError) as error:
                failure = f"curl exit {error.returncode}" if isinstance(error, subprocess.CalledProcessError) else str(error)
                raise ValueError(f"could not download {name}: {failure}. "
                                 f"Supply the official archive at {path} or set GITDOC_RHWP_ARCHIVE.") from error
            verify_hash(temporary, expected)
            temporary.replace(path)
    if not path.is_file():
        raise FileNotFoundError(f"missing pinned rhwp archive: {path} (GITDOC_RHWP_ARCHIVE can point to a local copy)")
    verify_hash(path, expected)
    print(f"rhwp: verified {path} SHA-256 {expected}", flush=True)
    return path


def release_files(path, target, executable):
    # Both upstream archives have rhwp/LICENSE and a dedicated notices tree.
    if target == "macos-arm64":
        with tarfile.open(path, "r:gz") as archive:
            regular = {member.name: member for member in archive if member.isfile()}

            def read(name):
                with archive.extractfile(regular[name]) as stream:
                    return stream.read()

            return read(f"rhwp/{executable}"), release_notices(regular, read)
    with zipfile.ZipFile(path) as archive:
        return archive.read(f"rhwp/{executable}"), release_notices(archive.namelist(), archive.read)


def verify_architecture(payload, target):
    if target == "macos-arm64":
        # Thin little-endian 64-bit Mach-O executable, CPU_TYPE_ARM64, MH_EXECUTE.
        valid = (len(payload) >= 32 and payload[:8] == b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01"
                 and payload[12:16] == b"\x02\x00\x00\x00")
    else:
        offset = struct.unpack_from("<I", payload, 0x3C)[0] if len(payload) >= 64 else len(payload)
        # PE/COFF machine AMD64 and PE32+ optional header.
        valid = (payload[:2] == b"MZ" and offset >= 64 and payload[offset:offset + 6] == b"PE\0\0\x64\x86"
                 and payload[offset + 24:offset + 26] == b"\x0b\x02")
    if not valid:
        raise ValueError(f"the executable does not match {target}")


def release_notices(names, read):
    prefix = "rhwp/notices/"
    files = {"LICENSE": read("rhwp/LICENSE")}
    for name in names:
        if name.startswith(prefix) and not name.endswith("/"):
            relative = name[len(prefix):]
            parts = PurePosixPath(relative).parts
            if not parts or any(part in ("..", "/") or ":" in part or "\\" in part for part in parts):
                raise ValueError(f"invalid rhwp notice path: {name}")
            if relative in files:
                raise ValueError(f"duplicate rhwp notice: {name}")
            files[relative] = read(name)
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.md", "vendor/rhwp-zune-jpeg/README.ijg",
                 "assets/licenses/Unicode-3.0.txt", "data/font-metrics/nimbus-roman/URW-FONT-NOTICE.txt"):
        if not files.get(name):
            raise ValueError(f"missing redistribution notice: {name}")
    return files


def check_compatibility(binary):
    with tempfile.TemporaryDirectory(prefix="GitDoc rhwp 한글 ") as directory:
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("RHWP_")}
        env.update(PATH="", HOME=directory, USERPROFILE=directory, APPDATA=directory,
                   LOCALAPPDATA=directory, XDG_CACHE_HOME=directory, RHWP_WEBFONT_OFFLINE="1")

        def run(*args):
            return subprocess.run([binary, *args], cwd=directory, env=env, check=True,
                                  timeout=60, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout

        output = run("--version").strip()
        if output != f"rhwp v{VERSION}".encode("ascii"):
            raise ValueError(f"expected rhwp v{VERSION}, got {output!r}")
        print(f"rhwp: {binary} reports {output.decode()}", flush=True)
        folder = Path(directory)
        (folder / "blank.json").write_text('{"version":"1","blocks":[]}', encoding="utf-8")
        run("scaffold", "blank.json", "--format", "hwpx", "-o", "새 문서.hwpx")
        run("convert", "새 문서.hwpx", "새 문서.hwp", "--verify", "--verify-pages")
        for extension, expected_format in (("hwp", "hwp5"), ("hwpx", "hwpx")):
            document = f"새 문서.{extension}"
            info = json.loads(run("info", document, "--json"))
            if (info.get("format"), info.get("pageCount"), info.get("paraCount")) != (expected_format, 1, 1):
                raise ValueError(f"{document}: unexpected blank document structure")
            saved = f"편집 문서.{extension}"
            text = "한글 저장 확인"
            run("edit", "insert-text", document, "--section", "0", "--para", "0", "--offset", "0",
                "--text", text, "-o", saved)
            saved_info = json.loads(run("info", saved, "--json"))
            pages = json.loads(run("export-text", saved, "--json")).get("pages", [])
            if saved_info.get("format") != expected_format or [page.get("text") for page in pages] != [text]:
                raise ValueError(f"{saved}: format or Hangul text changed after reopening")
            # Canvas editing locates editable paragraphs using both placement and render-tree output.
            placement = json.loads(run("dump-pages", saved, "-p", "0", "--json"))["pages"][0]
            if placement["section"] != 0 or not placement["columns"]:
                raise ValueError(f"{saved}: unexpected editor page placement")
            tree_dir = folder / f"{extension}-render-tree"
            tree_dir.mkdir()
            run("export-render-tree", saved, "-p", "0", "-o", str(tree_dir))
            tree = json.loads((tree_dir / "render_tree_001.json").read_bytes())
            if not any(child["type"] == "Body" for child in tree["children"]):
                raise ValueError(f"{saved}: missing editor render-tree body")
            if extension == "hwp":
                converted = "추출 문서.hwpx"
                run("export-hwpx", saved, converted)
                pages = json.loads(run("export-text", converted, "--json")).get("pages", [])
                if [page.get("text") for page in pages] != [text]:
                    raise ValueError(f"{converted}: HWP text extraction fallback changed the text")
            for backend in ((), ("--backend", "direct")):
                pdf = folder / "preview.pdf"
                pdf.unlink(missing_ok=True)
                run("export-pdf", saved, "-o", str(pdf), "--profile", "screen", *backend)
                with pdf.open("rb") as stream:
                    if stream.read(5) != b"%PDF-":
                        raise ValueError(f"{saved}: invalid PDF preview")
            print(f"rhwp: {extension} Hangul save, reopen, editor layout and PDF export verified", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=ASSETS)
    parser.add_argument("binary_dir", type=Path)
    parser.add_argument("notice_dir", type=Path)
    parser.add_argument("--verify-stage", action="store_true", help="check the existing stage before signing")
    args = parser.parse_args()
    name = "rhwp" if args.target == "macos-arm64" else "rhwp.exe"
    binary = (args.binary_dir / name).resolve()
    cache = Path("dist/cache").resolve()
    try:
        asset = verified_asset(cache, ASSETS[args.target], os.getenv("GITDOC_RHWP_ARCHIVE"),
                               download=not args.verify_stage)
        payload, files = release_files(asset, args.target, name)
        verify_architecture(payload, args.target)
        if args.target == "windows-x64":
            for name in WINDOWS_RUNTIME:
                dependency = binary.parent / name
                try:
                    verify_architecture(dependency.read_bytes(), args.target)
                except ValueError as error:
                    raise ValueError(f"{dependency}: {error}") from error
        if args.verify_stage:
            if binary.read_bytes() != payload:
                raise ValueError(f"staged executable differs from the verified release: {binary}")
            for relative, content in files.items():
                if (args.notice_dir / relative).read_bytes() != content:
                    raise ValueError(f"staged notice differs from the verified release: {relative}")
        else:
            binary.write_bytes(payload)
            binary.chmod(0o755)
            for relative, content in files.items():
                destination = args.notice_dir / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
        check_compatibility(binary)
    except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        details = getattr(error, "stderr", None)
        raise SystemExit(f"rhwp: {args.target}: {error}" + (f"\n{details.decode(errors='replace')}" if details else ""))


if __name__ == "__main__":
    main()
