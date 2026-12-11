"""Synthetic inputs and guest actions for the DOCX insert-reflow GUI cases."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

NATIVE = "docx.compare.insert-reflow.native-gui"
BROWSER = "docx.compare.insert-reflow.browser-gui"
BASE_FILE = "paragraph-insertion.docx"
LINE_FILE = "line-reflow-base.docx"
TARGET_FILE = "paragraph-reopened.docx"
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


def insert_and_export(source, target, *, same_page=False):
    from desktop import bridge
    from desktop.paged_editor import PagedEditor

    title = "Synthetic DOCX browser insert reflow"
    doc = bridge.register(str(source), title)
    base = bridge.detail(doc, "main")["branch"]["head_id"]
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
        saved = canvas.save("Synthetic DOCX paragraph insertion", 1)
        require(saved["status"] == "approved", "Expected the saved DOCX to be the approved branch head")
        revised = saved["id"]
    finally:
        canvas.shutdown()

    bridge.save_file(doc, revised, str(target), "docx", overwrite=False)
    original_data, target_data = source.read_bytes(), target.read_bytes()
    require(bridge.content(doc, base) == original_data and bridge.content(doc, revised) == target_data,
            "Expected the original and exported DOCX bytes to match their stored versions")
    original_body, target_body = body_elements(original_data), body_elements(target_data)
    require(target_body[:1] + target_body[2:] == original_body and ADDITION.encode() in target_body[1],
            "The saved DOCX changed content outside the inserted paragraph")

    editor = PagedEditor("docx", target_data)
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
            page_two = {item["text"] for item in editor.page(2)["objects"]}
            require(protected not in after_objects and {protected, TAIL} <= page_two,
                    "Expected protected DOCX paragraphs to move to page 2")
    finally:
        editor.close()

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
                "base_version_id": base, "target_version_id": revised}
    return revision, page_changes


def browser_fixture(job, base, base_record):
    from browser_viewer import WORKSPACE_PREFIX
    from desktop_link import document_path
    from gitdoc.entrypoints.web.app import app

    target = base.with_name(TARGET_FILE)
    revision, changes = insert_and_export(base, target)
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
    return [base_record, fixture_record(job, target)], revision, route


def prepare_cases(job, fixtures, selected):
    base = fixtures / BASE_FILE
    base.write_bytes(base_fixture())
    base_record = fixture_record(job, base)
    expected = {"highlight_count": 1, "navigation_stop_count": 1, "page_2_highlight_count": 0}
    cases = {}
    if NATIVE in selected:
        line_base = fixtures / LINE_FILE
        line_base.write_bytes(base_fixture(same_page=True))
        cases[NATIVE] = {
            "fixtures": [
                dict(base_record, protected_text=PROTECTED, protected_pages=[1, 2]),
                dict(fixture_record(job, line_base), protected_text=WRAPPED, protected_pages=[1, 1]),
            ],
            "edit": {"anchor": ANCHOR, "offset_utf16": len(ANCHOR), "key": "Return", "text": ADDITION},
            "expected": dict(expected, copied_link_query={"page": "1", "change": "1"}),
            "actions": [
                "Use the candidate desktop with the receipt's launch_environment. Register each base DOCX with the native file picker.",
                "Open the original with 본문 편집. Place the caret after Target 123, press Return, and type PARAADD.",
                "Save the DOCX revision, close it, and reopen the saved revision. Export it as DOCX and reopen the exported file in the scratch workspace.",
                "Compare the original and saved revision from version history. On the short fixture verify page 2 has Protected below and Protected tail with no marks. Use 이전 변경 to focus PARAADD on page 1, then verify 다음 변경 finds no further stop.",
                "Use 웹 링크 복사 while the change is focused. Record the copied URL and its query as JSON. Check page and change plus the selected original and saved version IDs.",
                "On the narrow fixture compare on page 1. Verify PARAADD is the only highlight and the wrapped protected rows and tail moved down and remain unmarked.",
                "Capture before, reopened and comparison screenshots, copied location, version IDs and original and exported DOCX hashes.",
            ],
        }
    if BROWSER in selected:
        inputs, revision, route = browser_fixture(job, base, base_record)
        cases[BROWSER] = {
            "fixtures": inputs,
            **revision,
            "compare_path": route,
            "web_argv": [sys.executable, "-B", str(Path(__file__).resolve().parents[2] / "app.py")],
            "expected": dict(expected, change_list_row_count=1, clipboard={
                "kind": "page_text", "comparison_side": "target", "page": 1, "comparison_position": 1,
                "selected_text": ADDITION, "version_id": revision["target_version_id"],
                "start": {"offset_utf16": 0}, "end": {"offset_utf16": len(ADDITION)},
            }),
            "actions": [
                "Launch web_argv with launch_environment and the recipe's isolated loopback port. Wait for /healthz to report the receipt's workspace_id, then open compare_path in the registered sandbox-enabled browser recipe.",
                "Wait for the change scan and open the change list. Verify one row and one target-side highlight on page 1.",
                "Use Next Page to go to page 2 and verify no highlight. Use Previous Change to return to the only location and verify Next Change has no further stop.",
                "With PARAADD still focused, open 더보기 and click 수정 위치 복사. Wait for 위치 복사됨, then read the isolated clipboard and check the expected JSON fields.",
                "Capture both comparison pages, the change list, clipboard JSON, browser version and shutdown evidence.",
            ],
        }
    return cases
