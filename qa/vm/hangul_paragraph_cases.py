"""Synthetic mixed-style HWP and HWPX inputs for native Shift+Return QA."""

from hashlib import sha256
from pathlib import Path


CASES = {f"editor.hangul.paragraph-break.{extension}.native": extension for extension in ("hwpx", "hwp")}
REVIEWED_RECIPE = "88092a2c74d4ec4bdca73ca78e82a1b198d6cd1d:qa/vm/hangul_paragraph_cases.py"
SECTION = "Contents/section0.xml"
BODY = "가A12 mixed 한글 Z89"
ORIGINAL = ("Upper guard 012", BODY, "Lower guard 890", BODY)
SOFT_BREAK = BODY.index("Z89")
CONTINUATION = "Q"


def mixed_hwpx(blank):
    from lxml import etree

    from desktop.hangul_format import HANGUL, format_paragraph
    from editing import open_package, parse_part, rewrite_package

    with open_package(blank) as archive:
        root = parse_part(archive, SECTION)
        first = root.find(HANGUL + "p")
        if (segments := first.find(HANGUL + "linesegarray")) is not None:
            first.remove(segments)
        for index, text in enumerate(ORIGINAL):
            paragraph = first if not index else etree.SubElement(root, first.tag, **dict(first.attrib))
            paragraph.set("id", str(index))
            paragraph.set("pageBreak", "1" if index == 2 else "0")
            run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef="0")
            etree.SubElement(run, HANGUL + "t").text = text
        data = rewrite_package(archive, {SECTION: root})
    mixed = BODY.index("mixed")
    for index in (1, 3):
        for operation, value, start, end in (
            ("bold", True, 0, mixed - 1),
            ("color", "A020A0", mixed, len(BODY)),
            ("size", 14, SOFT_BREAK, len(BODY)),
        ):
            data = format_paragraph(data, 0, index, operation, value, selection=(start, end), original=BODY)
    return data


def reconstruct_original(extension, rhwp):
    if not rhwp:
        raise ValueError("Generating the synthetic Hangul originals requires the guest rhwp helper")

    from blank_documents import blank_hangul
    from desktop.exporting import convert_format

    data = mixed_hwpx(blank_hangul("hwpx"))
    if extension == "hwp":
        data = convert_format("hwpx", "hwp", data)
    return data


def prepare_original(store, job, path, title, extension, rhwp):
    from gitdoc.adapters.documents.conversion import write_export
    from gitdoc.application.use_cases.revisions import register_initial
    from uploads import prepare_upload

    with store.database(write=True) as db:
        repo = store.SQLiteRevisions(db)
        matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
        if len(matches) > 1:
            raise ValueError(f"Duplicate synthetic Hangul document: {title}")
        if matches:
            document = matches[0]["id"]
            initial = db.execute("SELECT id FROM versions WHERE document_id = ? AND number = 1",
                                 (document,)).fetchone()
            base = repo.comparison_version(document, initial["id"], content=True) if initial else None
            provenance = {"kind": "scratch-initial-version"}
        else:
            if path.is_file():
                data = path.read_bytes()
                provenance = {"kind": "staged-job-fixture"}
            else:
                data = reconstruct_original(extension, rhwp)
                provenance = {"kind": "reconstructed", "recipe": REVIEWED_RECIPE,
                              "rhwp_sha256": sha256(Path(rhwp).read_bytes()).hexdigest()}
            upload = prepare_upload(path.name, data)
            document, initial = register_initial(repo, title, upload)
            base = repo.comparison_version(document, initial, content=True)

        if (base is None or base["extension"] != extension or base["base_id"] is not None
                or base["branch_name"] != "main" or base["status"] != "approved" or base["extraction_note"]
                or tuple(base["extracted"].splitlines()) != ORIGINAL):
            raise ValueError(f"Unexpected synthetic Hangul original: {title}")
        data = base["content"]
        digest = sha256(data).hexdigest()
        if digest != base["sha256"] or len(data) != base["size"]:
            raise ValueError(f"Synthetic Hangul original does not match its version metadata: {title}")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_export(path, data, overwrite=False)
        except FileExistsError:
            if path.read_bytes() != data:
                raise ValueError(f"Existing synthetic Hangul fixture differs: {path.relative_to(job)}")

    return {
        "path": path.relative_to(job).as_posix(), "sha256": digest, "size": len(data), "provenance": provenance,
        "title": title, "document_id": document, "branch": "main",
        "initial_version_id": base["id"], "initial_version_label": base["version_label"],
    }


def prepare_case(store, job, job_path, case_id, rhwp):
    extension = CASES[case_id]
    title = f"VM IME {extension.upper()}"
    path = job_path(job, f"inputs/hangul-paragraph-break/paragraph-break.{extension}")
    source = prepare_original(store, job, path, title, extension, rhwp)
    left, right = BODY[:SOFT_BREAK], BODY[SOFT_BREAK:]
    return {
        "case_id": case_id, "status": "prepared", "source": source,
        "expected": {
            "original_format": extension, "original_paragraphs": list(ORIGINAL), "page_count": 2,
            "saved_paragraphs": [ORIGINAL[0], f"{left}\n{right}", *ORIGINAL[2:]],
            "saved_extracted_lines": [ORIGINAL[0], left.rstrip(), right, *ORIGINAL[2:]],
            "saved_body_paragraph_count": len(ORIGINAL), "saved_in_paragraph_break_count": 1,
            "diff_rows": [f"-{BODY}", f"+{left.rstrip()}", f"+{right}"],
            "continuation_text": CONTINUATION, "continued_line": f"{right}{CONTINUATION}",
        },
        "actions": [
            "Confirm workspace.desktop_label in 문서함. Open the recorded initial version in 본문 편집. "
            "If a prior run advanced main, start this attempt on a scratch branch from that initial version. "
            f"Confirm each page contains one Z89 and capture both pages as {extension}-before-page-1.png "
            f"and {extension}-before-page-2.png.",
            f"On page 1, place the caret in {BODY!r} immediately before Z89. Press Shift+Return once. "
            "Confirm Z89 moves to the next visual line within the same paragraph and keeps its style.",
            f"Use 수정안 저장 to save in {extension.upper()} and approve if review is enabled. "
            "Record the saved version ID and its base_id. Close the editor, then reopen that exact saved revision "
            f"and capture both pages as {extension}-reopened-page-1.png and {extension}-reopened-page-2.png. "
            "Verify the two Z89 glyph runs, their contexts and styles, and the unchanged second page.",
            "Compare the saved revision with the recorded initial version in 추출 텍스트 차이. "
            "Verify expected.saved_extracted_lines in order and only expected.diff_rows as changes. "
            f"Capture {extension}-diff.png. Record both IDs, the saved base_id, formats, SHA-256 values, "
            "and the stored text and diff in versions-final.json. For HWP, retain the hwp_text_converter "
            "events with the deck_save request ID from GITDOC_RENDER_TRACE, including backend and outcome.",
            "Start a separate edit of the reopened saved revision. Use the Latin input source and type "
            f"{CONTINUATION!r} once immediately after the first Z89. Check expected.continued_line on page 1 "
            f"and the unchanged Z89 on page 2. Capture {extension}-continuation.png and discard the draft.",
            "Verify the original's version ID equals the saved base_id and the source file and stored original "
            "both match source.sha256. After the last case, close the QA app and confirm its bridge exits.",
        ],
    }
