"""Synthetic Writer body and guest desktop actions for ODT preview QA."""

from hashlib import sha256


PARAGRAPHS = ("첫 문단", "둘째 문단")
READ_ONLY_LABEL = "ODT 본문 · 읽기 전용"
INPUT_TEXT = "QA-READONLY-431"
INPUT_CASE = "desktop.odt.body-preview.input"
OPEN_FILE = (
    "Click 파일 선택 on the empty screen or ＋ 문서 등록 in 문서함. "
    "In the native picker, use Command-Shift-G with the absolute job path for source.path, "
    "select body.odt, and click 확인 in the GitDoc registration dialog."
)
OPEN_IF_NEEDED = f"Skip this step if body.odt is already displayed. {OPEN_FILE}"
CHECK_BODY = f"Check that {READ_ONLY_LABEL} appears and expected_paragraphs occur once each, in order."
CHECK_TRACE = (
    "In render.jsonl, find a new odt_body_open event with ok and supported both true for this open. "
    "Check that the open produced zero convert events for ODT."
)
CLOSE_JOB = (
    "After the last requested case, close the QA window, verify that the candidate and its bridge exited, "
    "and record their exit in process-closure.json."
)

CASES = {
    "desktop.odt.body-preview.open": ("open.png", (
        "Before opening, compare body.odt byte-for-byte with source.baseline_path. "
        "Record the SHA-256 in hashes.json and compare it with source.sha256.",
        OPEN_FILE,
        CHECK_BODY,
        CHECK_TRACE,
    )),
    INPUT_CASE: ("after-input.png", (
        OPEN_IF_NEEDED,
        f"Click the visible body text and type {INPUT_TEXT} using keyboard input. "
        "Verify that the marker never appears in the body.",
        CHECK_BODY,
        "Compare body.odt byte-for-byte with source.baseline_path, record its SHA-256 after input in hashes.json, "
        "and confirm it equals source.sha256.",
    )),
    "desktop.odt.body-preview.reopen": ("reopen.png", (
        OPEN_IF_NEEDED,
        "Close the QA window and wait for the candidate and its bridge to exit. "
        "Relaunch the same candidate with the same job workspace and trace path, and record the new process IDs.",
        OPEN_FILE,
        CHECK_BODY,
        CHECK_TRACE,
        "Compare body.odt byte-for-byte with source.baseline_path, record its SHA-256 after reopening in hashes.json, "
        "and confirm it equals source.sha256.",
    )),
}


def synthetic_body():
    from editing import open_package, parse_part, rewrite_package
    from odt_edit import CONTENT, NS, blank_odt, element

    with open_package(blank_odt()) as package:
        content = parse_part(package, CONTENT)
        body = content.find("./office:body/office:text", NS)
        body[0].text = PARAGRAPHS[0]
        element("text:p", body).text = PARAGRAPHS[1]
        # Keep the fixture hash stable across preparation retries.
        for entry in package.infolist():
            entry.date_time = (1980, 1, 1, 0, 0, 0)
        return rewrite_package(package, {CONTENT: content})


def prepare_cases(job, job_path, selected):
    from gitdoc.adapters.documents.conversion import write_export

    data = synthetic_body()
    path = job_path(job, "inputs/odt-body-preview/body.odt")
    baseline = job_path(job, "artifacts/odt-body-preview/body-before.odt")
    for fixture in (path, baseline):
        fixture.parent.mkdir(parents=True, exist_ok=True)
        try:
            write_export(fixture, data, overwrite=False)
        except FileExistsError:
            if fixture.read_bytes() != data:
                raise ValueError(f"Existing synthetic ODT differs: {fixture.relative_to(job)}")

    source = {
        "path": path.relative_to(job).as_posix(),
        "baseline_path": baseline.relative_to(job).as_posix(),
        "sha256": sha256(data).hexdigest(),
        "size": len(data),
    }
    prepared = {}
    for case in selected:
        screenshot, actions = CASES[case]
        prepared[case] = {
            "case_id": case,
            "status": "prepared",
            "source": source,
            "expected_paragraphs": list(PARAGRAPHS),
            "expected_read_only_label": READ_ONLY_LABEL,
            "expected_converter_calls": 0,
            "screenshot": screenshot,
            "actions": [
                "Confirm workspace.desktop_label and record the guest candidate and bridge process IDs.",
                *actions,
                f"Capture the GitDoc body view as {screenshot}.",
                CLOSE_JOB,
            ],
        }
    if INPUT_CASE in prepared:
        prepared[INPUT_CASE]["input_text"] = INPUT_TEXT
    return prepared
