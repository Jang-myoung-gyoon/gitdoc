"""Synthetic files and guest actions for the native binary DOC read path.

Binary DOC is the newly connected single-version body. The combined route case also opens an ODT so
each format is shown by its own reader; ODT body preview itself is covered by odt_body_cases.
"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import pack, pack_into
import sys
from zipfile import ZipFile, ZipInfo

ORDER = "test_readonly_view_preserves_paragraph_order.macos_native"
REOPEN = "test_reopen_preserves_source_without_conversion.macos_native"
UNSUPPORTED = "test_unsupported_open.macos_native"
ROUTES = "test_open_routes_doc_and_odt.combined"
CASE_IDS = (ORDER, REOPEN, UNSUPPORTED, ROUTES)

DOC_BODY = "첫 문단\n둘째 문단\n마지막 문단"
ODT_PARAGRAPHS = ["첫 문단", "둘째  문단", "", "마지막 문단"]
DOC_LABEL = "DOC 본문 · 읽기 전용"
ODT_LABEL = "ODT 본문 · 읽기 전용"
REOPEN_TITLE = "QA DOC reopen"
FORMAT_ERROR = "파일 내용이 확장자와 일치하지 않거나 파일이 손상되었습니다."
BODY_ERROR = "이 바이너리 DOC의 본문을 읽을 수 없습니다."
INVALID_NAMES = ("invalid.odt", "invalid.doc", "renamed.doc", "renamed.odt")


def synthetic_doc(paragraphs=None, *, damaged=False):
    # Word 97 FIB and a single UTF-16 piece, as in tests/test_doc_body_reader.py.
    lines = DOC_BODY.splitlines() if paragraphs is None else paragraphs
    body = ("\r".join(lines) + "\r").encode("utf-16le")
    word = bytearray(4096)
    text_offset, ccp_text = 1024, len(body) // 2
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    pack_into("<H", word, 12, 0x00BF)
    pack_into("<II", word, 24, text_offset, text_offset + len(body))
    pack_into("<H", word, 32, 14)   # FibRgW length
    pack_into("<H", word, 62, 22)   # FibRgLw length
    pack_into("<I", word, 64, len(word))
    pack_into("<I", word, 76, ccp_text)
    pack_into("<H", word, 152, 93)  # FibRgFcLcb length
    # A damaged fixture keeps its OLE container and Word signature but breaks the piece table marker.
    piece_table = pack("<BIIIHIH", 0xFF if damaged else 2, 16, 0, ccp_text, 0, text_offset, 0)
    pack_into("<II", word, 154 + 33 * 8, 0, len(piece_table))  # fcClx/lcbClx
    word[text_offset:text_offset + len(body)] = body

    # OLE v3 layout: FAT, directory, WordDocument (8 sectors), 0Table (8 sectors).
    free, end, fat_sector = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    pack_into("<5H", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    pack_into("<9I", header, 40, 0, 1, 1, 0, 4096, end, 0, end, 0)
    pack_into("<109I", header, 76, 0, *([free] * 108))
    directory = bytearray(512)
    for index, (name, kind, left, child, start, size) in enumerate((
        ("Root Entry", 5, free, 1, end, 0),
        ("WordDocument", 2, 2, free, 2, 4096),
        ("0Table", 2, free, free, 10, 4096),
    )):
        offset = index * 128
        encoded = (name + "\0").encode("utf-16le")
        directory[offset:offset + len(encoded)] = encoded
        pack_into("<HBB3I", directory, offset + 64, len(encoded), kind, 1, left, free, child)
        pack_into("<IQ", directory, offset + 116, start, size)
    allocation = [fat_sector, end, *range(3, 10), end, *range(11, 18), end]
    fat = pack("<128I", *allocation, *([free] * (128 - len(allocation))))
    return bytes(header) + fat + directory + word + piece_table.ljust(4096, b"\0")


def fixed_zip(parts):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in parts.items():
            archive.writestr(ZipInfo(name), data)
    return output.getvalue()


def synthetic_odt():
    """Plain Writer paragraphs that the existing ODT single-version reader shows without conversion."""
    from odt_edit import NS, blank_odt

    with ZipFile(BytesIO(blank_odt())) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["content.xml"] = f"""<office:document-content xmlns:office="{NS['office']}"
        xmlns:text="{NS['text']}" office:version="1.3"><office:body><office:text>
        <text:p>첫 문단</text:p><text:p>둘째<text:s text:c="2"/>문단</text:p>
        <text:p/><text:p>마지막 문단</text:p></office:text></office:body></office:document-content>"""
    return fixed_zip(parts)


def write_fixture(job, path, data):
    if path.is_symlink():
        raise ValueError(f"The synthetic reader fixture must be a local file: {path.name}")
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Existing synthetic reader fixture differs: {path.name}")
    else:
        with path.open("xb") as output:
            output.write(data)
    return {"path": path.relative_to(job).as_posix(), "sha256": sha256(data).hexdigest(), "size": len(data)}


def prepare_cases(job, fixtures, selected):
    doc = synthetic_doc()
    if selected & {ROUTES, UNSUPPORTED}:
        odt = synthetic_odt()
    inputs = {}
    if selected & {ORDER, REOPEN, ROUTES}:
        inputs["synthetic.doc"] = doc
    if ROUTES in selected:
        inputs["synthetic.odt"] = odt
    if UNSUPPORTED in selected:
        inputs.update({
            "invalid.odt": fixed_zip({"other.txt": "a generic ZIP"}),
            "invalid.doc": b"arbitrary non-Word bytes",
            "renamed.doc": odt,
            "renamed.odt": doc,
            "damaged.doc": synthetic_doc(damaged=True),
            "valid.doc": doc,
        })
    files = {name: write_fixture(job, fixtures / name, data) for name, data in inputs.items()}

    launch = "Launch the staged app and confirm the scratch workspace label in workspace.desktop_label."
    register = "Use 문서함 → ＋ 문서 등록 → 파일 선택, select the fixture path, enter its title, and click 확인."
    monitor = ("Start approved guest child-process capture for the app and its bridge before registration. "
               "Keep the trace through the body opens and record all attempted Office converter launches, including soffice and soffice.bin.")
    stop = "Quit the test app and verify its bridge and any helpers from this case have exited."
    cases = {}
    if ORDER in selected:
        cases[ORDER] = {
            "fixtures": [dict(files["synthetic.doc"], title="QA DOC paragraph order")],
            "expected": {"body": DOC_BODY, "label": DOC_LABEL},
            "actions": [launch, register,
                        "Wait for the registered version's body. Capture the read-only label and the three Korean paragraphs in order, and confirm the body accepts no typing.",
                        stop],
        }
    if REOPEN in selected:
        cases[REOPEN] = {
            "fixtures": [dict(files["synthetic.doc"], title=REOPEN_TITLE)],
            "expected": {"body": DOC_BODY, "label": DOC_LABEL, "external_converter_calls": 0},
            "original_check_argv": [sys.executable, "-B", str(Path(__file__).resolve()), str(job)],
            "actions": [launch, monitor, register,
                        "Capture the first single-version body and run original_check_argv. Save its JSON output as evidence/doc-original-before.json.",
                        "Close the test window, quit the test app, and confirm its bridge exited. Relaunch in the same scratch workspace and continue child-process capture for the new app and bridge.",
                        "Select the same title and version in 문서함. Capture the reopened body and run original_check_argv again. Save its JSON output as evidence/doc-original-after.json.",
                        "Verify identical body text and snapshot JSON, matching file and SQLite bytes, and zero Office converter attempts across registration and both views. Attach both screenshots and the process trace.",
                        stop],
        }
    if UNSUPPORTED in selected:
        cases[UNSUPPORTED] = {
            "fixtures": [dict(files[name], title=f"QA reader input {name}")
                         for name in (*INVALID_NAMES, "damaged.doc", "valid.doc")],
            "expected": {"rejected_files": list(INVALID_NAMES), "registration_error": FORMAT_ERROR,
                         "broken_body_error": BODY_ERROR, "valid_body": DOC_BODY, "label": DOC_LABEL},
            "actions": [launch, register,
                        "Try the four rejected_files in order. Capture the registration error each time, cancel the dialog, and confirm each attempted title is absent from the library.",
                        "Register damaged.doc. Capture the DOC read-only label, the body read error and the absence of body text after successful registration.",
                        "Register valid.doc last and capture its rendered Korean body to show the reader recovers.", stop],
        }
    if ROUTES in selected:
        cases[ROUTES] = {
            "fixtures": [dict(files[f"synthetic.{fmt}"], title=f"QA {fmt.upper()} reader route")
                         for fmt in ("doc", "odt")],
            "expected": {"doc": {"body": DOC_BODY, "label": DOC_LABEL},
                         "odt": {"paragraphs": ODT_PARAGRAPHS, "label": ODT_LABEL}, "external_converter_calls": 0},
            "original_check_argv": [sys.executable, "-B", str(Path(__file__).resolve()), str(job), "--combined"],
            "actions": [
                launch, monitor, register,
                "Register synthetic.doc and synthetic.odt in order. Capture each initial version and its auto-selected single-version body, including its format-specific label and text.",
                "Run original_check_argv and save its JSON as evidence/reader-originals-before.json. Quit the test app and confirm its bridge exited. Relaunch in the same workspace and continue tracing the new app and bridge.",
                "Open both registered versions again from 문서함 and capture their bodies. Run original_check_argv again and save its JSON as evidence/reader-originals-after.json.",
                "Verify the labels and paragraph order, matching snapshots with original_matches true for both formats, and zero Office converter attempts during registration, initial view, and reopen.",
                stop,
            ],
        }
    return cases


def original_snapshots(job, case_id):
    """Read the GUI-created versions from the scratch SQLite store."""
    import json
    import os

    from prepare import ROOT, job_path

    receipt = json.loads(job_path(job, "evidence/prepared-fixtures.json").read_text(encoding="utf-8"))
    database = job_path(job, receipt["database"])
    os.environ["DOCVERS_DB"] = str(database)
    sys.path.insert(0, str(ROOT))
    import store

    if store.DATABASE != database:
        raise ValueError("The reader check requires the disposable QA database")
    snapshots = []
    with store.database(readonly=True) as db:
        for fixture in receipt["cases"][case_id]["fixtures"]:
            path = job_path(job, fixture["path"])
            source = path.read_bytes()
            title = fixture["title"]
            matches = [row for row in store.search_documents(db, title) if row["title"] == title]
            if len(matches) != 1:
                raise ValueError(f"Expected one GUI registration titled {title}")
            document = matches[0]
            version = store.find_version(db, document["id"], document["current_id"],
                                         "number, filename, extension, content")
            stored = version["content"]
            source_hash = sha256(source).hexdigest()
            snapshots.append({
                "candidate": receipt["candidate"], "case_id": case_id,
                "document_id": document["id"], "version_id": document["current_id"],
                "version_number": version["number"], "extension": version["extension"],
                "prepared_sha256": fixture["sha256"], "disk_sha256": source_hash,
                "sqlite_sha256": sha256(stored).hexdigest(),
                "original_matches": (source_hash == fixture["sha256"] and source == stored
                                     and (version["number"], version["extension"], version["filename"])
                                     == (1, path.suffix[1:], path.name)),
            })
    return snapshots


def original_snapshot(job):
    snapshot, = original_snapshots(job, REOPEN)
    return snapshot


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Capture the reader fixtures' original bytes checks.")
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--combined", action="store_true")
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    if args.combined:
        snapshots = original_snapshots(job, ROUTES)
        print(json.dumps(snapshots, ensure_ascii=False, indent=2))
    else:
        snapshot = original_snapshot(job)
        snapshots = [snapshot]
        print(json.dumps(snapshot, ensure_ascii=False, indent=2))
    sys.exit(0 if all(snapshot["original_matches"] for snapshot in snapshots) else 1)
