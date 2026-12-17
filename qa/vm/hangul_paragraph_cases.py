"""Synthetic mixed-style HWP and HWPX originals and native paragraph-break actions."""

from hashlib import sha256

from fixture_seed import seed_versions, stage_fixture


CASES = {f"editor.hangul.paragraph-break.{extension}.native": extension for extension in ("hwpx", "hwp")}
SECTION = "Contents/section0.xml"
BODY = "가A12 mixed 한글 Z89"
ORIGINAL = ("Upper guard 012", BODY, "Lower guard 890", BODY)
SPLIT = BODY.index("mixed")
SOFT = BODY.index("Z89")
COMMITTED = "한"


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
    for index in (1, 3):
        for operation, value, first, last in (
            ("bold", True, 0, SPLIT - 1),
            ("color", "A020A0", SPLIT, len(BODY)),
            ("size", 14, SOFT, len(BODY)),
        ):
            data = format_paragraph(data, 0, index, operation, value, selection=(first, last), original=BODY)
    return data


def guest_original(store, title, extension):
    with store.database(readonly=True) as db:
        matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
        if not matches:
            return None
        if len(matches) != 1:
            raise ValueError(f"Duplicate synthetic Hangul document: {title}")
        doc = matches[0]["id"]
        initial = db.execute("SELECT id FROM versions WHERE document_id = ? AND number = 1", (doc,)).fetchone()
        if initial is None:
            raise ValueError(f"Missing synthetic Hangul original: {title}")
        base = store.SQLiteRevisions(db).comparison_version(doc, initial["id"], content=True)

    if (base["extension"] != extension or base["base_id"] is not None or base["branch_name"] != "main"
            or base["status"] != "approved" or tuple(base["extracted"].splitlines()) != ORIGINAL
            or sha256(base["content"]).hexdigest() != base["sha256"]):
        raise ValueError(f"Unexpected synthetic Hangul original: {title}")
    return doc, base["id"], base["version_label"], base["content"]


def prepare_case(store, job, job_path, case_id, configure_rhwp):
    extension = CASES[case_id]
    title = f"VM IME {extension.upper()}"
    path = job_path(job, f"inputs/hangul-paragraph-break/paragraph-break.{extension}")
    existing = guest_original(store, title, extension)
    if existing:
        doc, initial, label, data = existing
        source = stage_fixture(job, path, data)
    else:
        from blank_documents import blank_hangul
        from desktop.exporting import convert_format
        from uploads import prepare_upload

        if path.exists():
            data = path.read_bytes()
        else:
            configure_rhwp()
            data = mixed_hwpx(blank_hangul("hwpx"))
            if extension == "hwp":
                data = convert_format("hwpx", "hwp", data)
        upload = prepare_upload(path.name, data)
        if tuple(upload[5].splitlines()) != ORIGINAL:
            raise ValueError(f"Unexpected extract from synthetic Hangul original: {title}")
        # Keep the converted bytes stable if the job stops before writing its receipt.
        source = stage_fixture(job, path, data)
        doc, (initial,), (label,) = seed_versions(title, (upload,))
    source = dict(source, title=title, document_id=doc, branch="main",
                  initial_version_id=initial, initial_version_label=label)
    right = COMMITTED + BODY[SPLIT:SOFT] + "\n" + BODY[SOFT:]
    paragraphs = [ORIGINAL[0], BODY[:SPLIT], right, *ORIGINAL[2:]]
    return {
        "case_id": case_id, "status": "prepared", "source": source,
        "expected": {
            "original_paragraphs": list(ORIGINAL),
            "saved_paragraphs": paragraphs,
            "saved_extracted_lines": [line.strip() for paragraph in paragraphs for line in paragraph.splitlines()],
            "saved_body_paragraph_count": 5, "saved_in_paragraph_break_count": 1,
            "committed_text": COMMITTED, "original_format": extension,
        },
        "actions": [
            "Confirm workspace.desktop_label in 문서함. Open the recorded original in 본문 편집. "
            "Capture the original two pages and their mixed styles. If earlier edits exist, register source.path "
            "under a new scratch title so editing starts from the original.",
            f"On page 1 click in {BODY!r}, immediately before mixed. Confirm the caret is visible before pressing Return. "
            "Verify that a fifth body paragraph appears and the caret moves to the start of the suffix. "
            "Undo back to four paragraphs and the original caret, then redo and verify the fifth paragraph and suffix caret again.",
            "Use the guest 두벌식 input source. Press the physical G, K, S keys without Shift to compose 한. "
            "Capture the preedit, then press Right to commit. Confirm 한 appears once before mixed.",
            "Place the caret immediately before Z89 in the new paragraph. Press Shift+Return. "
            "Verify Z89 starts on the next visual line inside the same paragraph, its style remains, "
            "and the caret moves to the start of that line. Capture the resulting page.",
            f"Save a revision in {extension.upper()} and approve it if review is enabled. Reopen the saved revision "
            "and verify the expected paragraphs, one soft break, the original mixed styles and the unchanged second page.",
            "Compare the exact saved revision to the original in 추출 텍스트 차이. Verify the first-page addition "
            "한mixed and that Z89 survives on both pages. Record version IDs and the stored extraction as separate evidence from the canvas. Compare its lines to expected.saved_extracted_lines. "
            "Compare the source file and stored original SHA-256 to source.sha256.",
        ],
    }
