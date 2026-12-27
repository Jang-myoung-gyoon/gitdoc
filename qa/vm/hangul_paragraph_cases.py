"""Synthetic mixed-style inputs for native Hangul editing and HWP CLI extraction QA."""

from hashlib import sha256
from pathlib import Path

from fixture_seed import stage_fixture


HWP_CLI_EXTRACTION = "editor.hangul.paragraph-break.hwp.cli-extraction"
CASES = {
    "editor.hangul.paragraph-break.hwpx.native": "hwpx",
    "editor.hangul.paragraph-break.hwp.native": "hwp",
    HWP_CLI_EXTRACTION: "hwp",
}
REVIEWED_RECIPE = "88092a2c74d4ec4bdca73ca78e82a1b198d6cd1d:qa/vm/hangul_paragraph_cases.py"
SECTION = "Contents/section0.xml"
BODY = "가A12 mixed 한글 Z89"
ORIGINAL = ("Upper guard 012", BODY, "Lower guard 890", BODY)
SPLIT = BODY.index("mixed")
SOFT_BREAK = BODY.index("Z89")
LEFT, RIGHT = BODY[:SOFT_BREAK], BODY[SOFT_BREAK:]
SAVED_PARAGRAPHS = (ORIGINAL[0], f"{LEFT}\n{RIGHT}", *ORIGINAL[2:])
SAVED_EXTRACTED_LINES = (ORIGINAL[0], LEFT.rstrip(), RIGHT, *ORIGINAL[2:])
COMMITTED = "한"
CONTINUATION = "Q"


def mixed_hwpx(blank, *, soft_break=False):
    from lxml import etree

    from desktop.hangul_format import HANGUL, format_paragraph, set_text_with_breaks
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
        for operation, value, start, end in (
            ("bold", True, 0, SPLIT - 1),
            ("color", "A020A0", SPLIT, len(BODY)),
            ("size", 14, SOFT_BREAK, len(BODY)),
        ):
            data = format_paragraph(data, 0, index, operation, value, selection=(start, end), original=BODY)
    if not soft_break:
        return data
    with open_package(data) as archive:
        root = parse_part(archive, SECTION)
        target = root.findall(HANGUL + "p")[1]
        suffix, = (node for node in target.iter(HANGUL + "t") if node.text == RIGHT)
        # Start the last styled run on the next line within the same paragraph.
        set_text_with_breaks(suffix, "\n" + RIGHT)
        return rewrite_package(archive, {SECTION: root})


def reconstruct_original(extension, rhwp, *, soft_break=False):
    if not rhwp:
        raise ValueError("Generating the synthetic Hangul originals requires the guest rhwp helper")

    from blank_documents import blank_hangul
    from desktop.exporting import convert_format

    data = mixed_hwpx(blank_hangul("hwpx"), soft_break=soft_break)
    if extension == "hwp":
        data = convert_format("hwpx", "hwp", data)
    return data


def prepare_original(store, job, path, title, extension, configure_rhwp, *, soft_break=False):
    from desktop.hangul_paragraphs import has_plain_soft_breaks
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
                if extension == "hwp":
                    configure_rhwp()
            else:
                rhwp = configure_rhwp()
                data = reconstruct_original(extension, rhwp, soft_break=soft_break)
                provenance = {"kind": "reconstructed", "recipe": REVIEWED_RECIPE,
                              "rhwp_sha256": sha256(Path(rhwp).read_bytes()).hexdigest()}
            upload = prepare_upload(path.name, data)
            document, initial = register_initial(repo, title, upload)
            base = repo.comparison_version(document, initial, content=True)

        expected_lines = SAVED_EXTRACTED_LINES if soft_break else ORIGINAL
        if (base is None or base["extension"] != extension or base["base_id"] is not None
                or base["branch_name"] != "main" or base["status"] != "approved" or base["extraction_note"]
                or tuple(base["extracted"].splitlines()) != expected_lines):
            raise ValueError(f"Unexpected synthetic Hangul original: {title}")
        data = base["content"]
        digest = sha256(data).hexdigest()
        if digest != base["sha256"] or len(data) != base["size"]:
            raise ValueError(f"Synthetic Hangul original does not match its version metadata: {title}")
        if soft_break and not has_plain_soft_breaks(data, 0, 1, SAVED_PARAGRAPHS[1]):
            raise ValueError(f"Expected one in-paragraph line break in the synthetic conversion input: {title}")
        staged = stage_fixture(job, path, data)

    return {
        **staged, "provenance": provenance,
        "title": title, "document_id": document, "branch": "main",
        "initial_version_id": base["id"], "initial_version_label": base["version_label"],
    }


def cli_extraction_case(store, job, job_path, configure_rhwp):
    conversion_input = job_path(job, "inputs/hangul-paragraph-break/cli-soft-break.hwpx")
    conversion_source = prepare_original(store, job, conversion_input, "VM HWP CLI soft break", "hwpx",
                                         configure_rhwp, soft_break=True)
    output = job_path(job, "artifacts/cli-soft-break.hwp")
    output.parent.mkdir(parents=True, exist_ok=True)
    trace = job_path(job, "evidence/render.jsonl")
    return {
        "conversion_source": conversion_source,
        "output_path": output.relative_to(job).as_posix(),
        "trace_path": trace.relative_to(job).as_posix(),
        "actions": [
            "Use the staged candidate's Python and docvers.py tool NAME --json OBJECT in the guest. Set DOCVERS_DB "
            "to the absolute receipt database path and GITDOC_RENDER_TRACE to the absolute case trace_path.",
            "Use read_version with source.document_id and source.initial_version_id as version_id. "
            "Record the initial version and the source file's SHA-256 before submitting a revision.",
            "Call export_document with conversion_source.document_id, conversion_source.initial_version_id as "
            "version_id, format=hwp and the absolute case output_path. Record the exported HWP SHA-256.",
            "Use create_document_branch to start an unused scratch branch on source.document_id at "
            "source.initial_version_id. Call submit_revision with those IDs as document_id and base_version_id, "
            "the scratch branch, the absolute output_path as file_path, and reason='Synthetic first Z89 soft break'.",
            "Read the returned version.id using read_version. Call compare_versions with source.document_id, "
            "source.initial_version_id as base_version_id and the returned ID as target_version_id. Verify HWP "
            "format, base_id, the exported SHA-256, empty extraction notes, exact original and saved lines, and "
            "expected.diff_rows as the only diff changes. Reread the initial version and confirm it and the "
            "source file still match source.sha256.",
            "Capture the CLI results and hashes in hwp-cli-evidence.json and retain the hwp_text_converter events "
            "appended during this submit_revision with their backend and outcome.",
        ],
    }


def prepare_case(store, job, job_path, case_id, configure_rhwp):
    extension = CASES[case_id]
    title = f"VM IME {extension.upper()}"
    path = job_path(job, f"inputs/hangul-paragraph-break/paragraph-break.{extension}")
    source = prepare_original(store, job, path, title, extension, configure_rhwp)
    evidence = {
        "case_id": case_id, "status": "prepared", "source": source,
        "expected": {
            "original_format": extension, "original_paragraphs": list(ORIGINAL),
            "saved_extracted_lines": list(SAVED_EXTRACTED_LINES),
            "diff_rows": [f"-{BODY}", f"+{LEFT.rstrip()}", f"+{RIGHT}"],
        },
    }
    if case_id == HWP_CLI_EXTRACTION:
        return dict(evidence, **cli_extraction_case(store, job, job_path, configure_rhwp))

    evidence["expected"].update(
        page_count=2, saved_paragraphs=list(SAVED_PARAGRAPHS), saved_body_paragraph_count=len(ORIGINAL),
        saved_in_paragraph_break_count=1, continuation_text=CONTINUATION, continued_line=f"{RIGHT}{CONTINUATION}",
    )
    ime_suffix = f"{COMMITTED}{BODY[SPLIT:SOFT_BREAK]}\n{RIGHT}"
    ime_paragraphs = [ORIGINAL[0], BODY[:SPLIT], ime_suffix, *ORIGINAL[2:]]
    evidence["ime_roundtrip"] = {
        "saved_paragraphs": ime_paragraphs,
        "saved_extracted_lines": [line.strip() for paragraph in ime_paragraphs for line in paragraph.splitlines()],
        "saved_body_paragraph_count": len(ime_paragraphs),
        "saved_in_paragraph_break_count": 1,
        "committed_text": COMMITTED,
    }
    evidence["actions"] = [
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
        "both match source.sha256.",
        "Start the Enter and IME round trip from source.initial_version_id on a fresh scratch branch. "
        f"Place the caret in {BODY!r} immediately before mixed, confirm it is visible and press Return. "
        "Check that a fifth paragraph appears and the caret moves to the suffix. Undo to four paragraphs and "
        "the original caret, then redo and check the fifth paragraph and suffix caret again.",
        "Switch to the guest 두벌식 input source. Use the physical G, K, S keys without Shift to compose 한. "
        "Capture the preedit, press Right to commit and verify 한 appears once immediately before mixed.",
        "Place the caret immediately before Z89 in the new paragraph and press Shift+Return. "
        "Check the caret is now at the start of the same paragraph's next visual line, before the styled Z89.",
        f"Save as {extension.upper()}, approve if needed, and reopen that exact revision. "
        "Check ime_roundtrip.saved_paragraphs, the mixed styles and the unchanged second page. "
        "Compare the saved revision with the original in 추출 텍스트 차이 and check the ordered "
        "ime_roundtrip.saved_extracted_lines, including 한mixed and both Z89 occurrences. "
        f"Record these version IDs, hashes, canvas and extraction results separately as {extension}-ime evidence.",
        "After the last case, close the QA app and confirm its bridge exits.",
    ]
    return evidence
