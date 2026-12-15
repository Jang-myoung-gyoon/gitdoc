"""Synthetic inputs and guest actions for the DOCX insert-reflow GUI cases."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

NATIVE = "compare.docx.insert-reflow.native"
BROWSER = "compare.docx.insert-reflow.web"
BASE_FILE = "paragraph-insertion.docx"
LINE_FILE = "line-reflow-base.docx"
TARGET_FILE = "paragraph-reopened.docx"
LINE_TARGET_FILE = "line-reflow-reopened.docx"
ANCHOR = "Target 123"
ADDITION = "PARAADD"
PROTECTED = "Protected below"
TAIL = "Protected tail"
WRAPPED = PROTECTED + " and these words wrap across several rendered lines with the narrow page width"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
WORD_PART = "word/document.xml"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def base_fixture(*, same_page=False):
    from blank_documents import blank_bytes

    # The short page fits two paragraphs. The narrow page wraps the protected
    # paragraph while keeping every paragraph on one page after insertion.
    width, height = (4600, 15840) if same_page else (12240, 3150)
    paragraphs = "".join(
        '<w:p><w:pPr><w:spacing w:line="520" w:lineRule="exact"/><w:jc w:val="left"/></w:pPr>'
        '<w:r><w:rPr><w:rFonts w:ascii="NanumMyeongjo" w:hAnsi="NanumMyeongjo" w:eastAsia="NanumMyeongjo"/>'
        f'</w:rPr><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>'
        for line in (ANCHOR, WRAPPED if same_page else PROTECTED, TAIL)
    )
    document = (
        f'<w:document xmlns:w="{WORD_NS}"><w:body>{paragraphs}<w:sectPr>'
        f'<w:pgSz w:w="{width}" w:h="{height}"/>'
        '<w:pgMar w:top="1000" w:right="1100" w:bottom="900" w:left="1200"/>'
        '</w:sectPr></w:body></w:document>'
    )
    output = BytesIO()
    with ZipFile(BytesIO(blank_bytes("docx"))) as seed, ZipFile(output, "w") as archive:
        for part in seed.namelist():
            archive.writestr(ZipInfo(part), document.encode("utf-8") if part == WORD_PART else seed.read(part))
    return output.getvalue()


def body_elements(data):
    with ZipFile(BytesIO(data)) as package:
        root = ET.fromstring(package.read(WORD_PART))
    return [ET.tostring(element) for element in root.find(f"{{{WORD_NS}}}body")]


def fixture_record(job, path):
    data = path.read_bytes()
    return {"path": path.relative_to(job).as_posix(), "sha256": sha256(data).hexdigest(), "size": len(data)}


def save_insertion(doc, base):
    from desktop import bridge

    canvas = bridge.CanvasSession()
    try:
        before = canvas.open(doc, "main", base, 1)
        anchors = [item["id"] for item in before["objects"] if item["text"] == ANCHOR]
        require(len(anchors) == 1, "Expected one DOCX insertion anchor")
        broken = canvas.page(
            number=1, operation="docx_text_break", target={"id": anchors[0]},
            selection=[len(ANCHOR)] * 2, value={"digest": before["edit_digest"], "soft": False},
        )
        empty = [item["id"] for item in broken["objects"] if item["text"] == ""]
        require(len(empty) == 1, "Expected one new DOCX paragraph")
        canvas.page(number=1, text_edit={"target": {"id": empty[0]}, "text": ADDITION})
        return canvas.save("Synthetic DOCX paragraph insertion", 1)["id"]
    finally:
        canvas.shutdown()


def check_reflow(original, updated, same_page):
    from desktop.paged_editor import PagedEditor

    editor = PagedEditor("docx", original)
    try:
        before = editor.page(1)
    finally:
        editor.close()
    editor = PagedEditor("docx", updated)
    try:
        reopened = editor.page(1)
        protected = WRAPPED if same_page else PROTECTED
        before_objects = {item["text"]: item for item in before["objects"]}
        after_objects = {item["text"]: item for item in reopened["objects"]}
        require(protected in before_objects and ADDITION in after_objects,
                "Expected the original protected text and reopened PARAADD on page 1")
        if same_page:
            require(before["count"] == reopened["count"] == 1, "Expected same-page DOCX line reflow")
            for key in (protected, TAIL):
                old = [row[1] for row in before_objects[key]["word_rows"]]
                new = [row[1] for row in after_objects[key]["word_rows"]]
                require(len(old) == len(new) >= (2 if key == protected else 1)
                        and all(after > prior for prior, after in zip(old, new)),
                        f"Expected every row of {key} to move down")
        else:
            require(before["count"] == reopened["count"] == 2, "Expected the short DOCX to stay at two pages")
            page_two = {item["text"] for item in editor.page(2)["objects"]}
            require(protected not in after_objects and {protected, TAIL} <= page_two,
                    "Expected protected DOCX paragraphs to move to page 2")
    finally:
        editor.close()


def insert_and_export(source, target, title, *, same_page=False):
    from desktop import bridge

    matches = [item["id"] for item in bridge.library(title) if item["title"] == title]
    require(len(matches) <= 1, f"Duplicate synthetic DOCX document: {title}")
    doc = matches[0] if matches else bridge.register(str(source), title)
    history = sorted(bridge.detail(doc, "main")["versions"], key=lambda row: row["number"])
    require(1 <= len(history) <= 2, f"Unexpected synthetic DOCX history: {title}")
    base = history[0]["id"]
    original_data = source.read_bytes()
    require(history[0]["extension"] == "docx" and history[0]["base_id"] is None
            and bridge.content(doc, base) == original_data, f"Unexpected original DOCX: {title}")

    revised = history[1]["id"] if len(history) == 2 else save_insertion(doc, base)
    target_data = bridge.content(doc, revised)
    original_body, target_body = body_elements(original_data), body_elements(target_data)
    require(target_body[:1] + target_body[2:] == original_body
            and "".join(ET.fromstring(target_body[1]).itertext()) == ADDITION,
            "The saved DOCX changed content outside the inserted paragraph")
    saved = bridge.versions(doc, [revised])[0]
    require(saved["base_id"] == base and saved["extension"] == "docx", f"Unexpected saved DOCX: {title}")
    if saved["status"] == "pending":
        bridge.review(doc, revised, "approve", base, "Synthetic DOCX fixture preparation")
    require(bridge.detail(doc, "main")["branch"]["head_id"] == revised,
            "Expected the saved DOCX to be the approved branch head")

    if not target.exists():
        bridge.save_file(doc, revised, str(target), "docx", overwrite=False)
    exported = target.read_bytes()
    require(exported == target_data, "The exported DOCX differs from its stored version")
    check_reflow(original_data, exported, same_page)

    view = bridge.view(doc, [base, revised])
    pairs = [[1, 1]] if same_page else [[1, 1], [2, 2]]
    require(not any(view["faults"]) and view["pairs"] == pairs, "Unexpected DOCX comparison pages")
    page_changes = []
    for left, right in pairs:
        changes = bridge.pdf_changes(view["paths"], [left, right])
        page_changes.append(changes)
        if right == 1:
            marks = changes["marks"]
            require(len(marks) == len(changes["regions"]) == 1 and marks[0][0] is None,
                    "Expected exactly one target-only DOCX highlight")
            mark = marks[0][1]
            require((mark["text"], mark["start"], mark["end"]) == (ADDITION, 0, len(ADDITION)),
                    "The DOCX highlight must cover only PARAADD")
        else:
            require(changes["marks"] == changes["regions"] == [], "Unexpected changes on DOCX page 2")
    revision = {"document_id": doc, "title": title, "branch": "main",
                "base_version_id": base, "base_version_label": history[0]["version_label"],
                "target_version_id": revised, "target_version_label": saved["version_label"]}
    return revision, page_changes


def check_browser(revision, changes):
    from browser_viewer import WORKSPACE_PREFIX
    from desktop_link import document_path
    from gitdoc.entrypoints.web.app import app

    doc = revision["document_id"]
    versions = {"base": revision["base_version_id"], "target": revision["target_version_id"]}
    route = WORKSPACE_PREFIX + document_path(doc, **versions)
    api = f"{WORKSPACE_PREFIX}/documents/{doc}"
    with app.test_client() as client:
        viewer = client.get(route)
        require(viewer.status_code == 200 and b"data-pdf-changes=" in viewer.data,
                "The seeded DOCX comparison must open in the local web page viewer")
        alignment = client.get(f"{api}/page-alignment", query_string=versions)
        require(alignment.status_code == 200 and alignment.json["pairs"] == [[1, 1], [2, 2]],
                "The local web viewer must align the two pages of the seeded DOCX comparison")
        for page, desktop in enumerate(changes, 1):
            response = client.get(f"{api}/pdf-page-changes",
                                  query_string=dict(versions, left=page, right=page))
            expected = app.json.loads(app.json.dumps(desktop))
            require(response.status_code == 200
                    and all(response.json[key] == expected[key] for key in ("marks", "regions")),
                    f"Local web DOCX changes on page {page} must match the desktop bridge")
    return route


def comparison_fixture(job, fixtures, *, same_page=False):
    base = fixtures / (LINE_FILE if same_page else BASE_FILE)
    target = fixtures / (LINE_TARGET_FILE if same_page else TARGET_FILE)
    title = "Synthetic DOCX line insert reflow" if same_page else "Synthetic DOCX browser insert reflow"
    binary = base_fixture(same_page=same_page)
    if base.exists():
        require(base.read_bytes() == binary, f"Existing synthetic DOCX differs: {base.name}")
    else:
        with base.open("xb") as output:
            output.write(binary)
    revision, changes = insert_and_export(base, target, title, same_page=same_page)
    return {
        **revision,
        "fixtures": [
            dict(fixture_record(job, base), version_id=revision["base_version_id"],
                 protected_text=WRAPPED if same_page else PROTECTED, protected_pages=[1, 1 if same_page else 2]),
            dict(fixture_record(job, target), version_id=revision["target_version_id"]),
        ],
    }, changes


def prepare_cases(job, fixtures, selected):
    page, changes = comparison_fixture(job, fixtures)
    expected = {
        "highlight_count": 1, "navigation_stop_count": 1, "page_2_highlight_count": 0,
        "clipboard": {
            "kind": "page_text", "comparison_side": "target", "page": 1, "comparison_position": 1,
            "selected_text": ADDITION, "document_id": page["document_id"], "version_id": page["target_version_id"],
            "start": {"offset_utf16": 0}, "end": {"offset_utf16": len(ADDITION)},
        },
    }
    cases = {}
    if NATIVE in selected:
        line, _ = comparison_fixture(job, fixtures, same_page=True)
        cases[NATIVE] = {
            "fixtures": page["fixtures"] + line["fixtures"],
            "comparisons": {"page_reflow": page, "line_reflow": line},
            "edit": {"anchor": ANCHOR, "offset_utf16": len(ANCHOR), "key": "Return", "text": ADDITION},
            "expected": dict(expected, copied_link_query={"page": "1", "change": "1"}),
            "actions": [
                "Launch the candidate desktop with launch_environment. Match the label in 문서함 to workspace.desktop_label.",
                "Open each seeded comparison by its exact title. Select the target in version history, select the base in 기준 버전, and click 두 버전 비교.",
                "For page_reflow verify one target-only highlight on page 1. Go to page 2 and verify Protected below and Protected tail have no marks. Use 이전 변경 to focus PARAADD on page 1 and verify 다음 변경 finds no further stop.",
                "Use 웹 링크 복사 while the page_reflow change is focused. Check page=1, change=1 and the two recorded version IDs. Open that exact URL in the isolated recipe browser and use 더보기 → 수정 위치 복사 to verify the target version and UTF-16 offsets 0–7 of PARAADD.",
                "For line_reflow verify PARAADD is the only highlight on page 1 and the wrapped protected rows and tail moved down. Check 전체 변경 shows one location in both comparisons.",
                "For each native save and reopen, register its base fixture under a new scratch title so the original is the editable head.",
                "Open the original with 본문 편집. Place the caret after Target 123, press Return, and type PARAADD.",
                "Save a DOCX revision and approve it if workspace review is enabled. Close and reopen the saved version. Under 저장 choose 원본 (DOCX), write a new scratch file, and reopen that export in the scratch workspace.",
                "Verify the original and latest versions, including the unchanged original SHA-256. Compare the GUI-saved revision to its original and confirm the same page or line reflow and sole highlight as in the corresponding seeded comparison.",
                "Capture the before, reopened and comparison screenshots, copied URL and location, version IDs and original and exported DOCX hashes.",
            ],
        }
    if BROWSER in selected:
        route = check_browser(page, changes)
        cases[BROWSER] = {
            **page,
            "compare_path": route,
            "web_argv": [sys.executable, "-B", str(Path(__file__).resolve().parents[2] / "app.py")],
            "expected": dict(expected, change_list_row_count=1),
            "actions": [
                "Launch web_argv with launch_environment and set DOCVERS_PORT to the recipe's isolated loopback port. Wait for /healthz to report workspace.workspace_id, then open compare_path in the registered sandbox-enabled browser recipe.",
                "Use 더보기 → 변경 목록 and wait for the change scan. Verify one row, close the list and verify one target-side highlight on page 1.",
                "Use 다음 페이지 to go to page 2 and verify Protected below and Protected tail have no highlight. Use 이전 변경 to return to the only location and verify 다음 변경 has no further stop.",
                "With PARAADD still focused, open 더보기 and click 수정 위치 복사. Wait for 위치 복사됨, then read the isolated clipboard and check the expected JSON fields.",
                "Capture both comparison pages, the change list, clipboard JSON, browser version and shutdown evidence.",
            ],
        }
    return cases
