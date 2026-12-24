"""Synthetic inputs and guest actions for the DOCX insert-reflow GUI cases."""

from io import BytesIO
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

from fixture_seed import seed_versions, stage_fixture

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


def fixture_insertion(original):
    from desktop.docx_commands import insert_text_break
    from editing import XML_SPACE, open_package, parse_part, rewrite_package

    split = insert_text_break(original, 0, [len(ANCHOR)] * 2, soft=False)
    with open_package(split) as archive:
        root = parse_part(archive, WORD_PART)
        word = f"{{{WORD_NS}}}"
        text = root.find(f"{word}body/{word}p[2]/{word}r/{word}t")
        text.set(XML_SPACE, "preserve")
        text.text = ADDITION
        return rewrite_package(archive, {WORD_PART: root})


def check_reflow(original, updated):
    from desktop.paged_editor import PagedEditor

    editor = PagedEditor("docx", original)
    try:
        before = editor.page(1)
    finally:
        editor.close()
    editor = PagedEditor("docx", updated)
    try:
        reopened = editor.page(1)
        before_objects = {item["text"]: item for item in before["objects"]}
        after_objects = {item["text"]: item for item in reopened["objects"]}
        require(PROTECTED in before_objects and ADDITION in after_objects,
                "Expected the original protected text and reopened PARAADD on page 1")
        require(before["count"] == reopened["count"] == 2, "Expected the short DOCX to stay at two pages")
        page_two = {item["text"] for item in editor.page(2)["objects"]}
        require(PROTECTED not in after_objects and {PROTECTED, TAIL} <= page_two,
                "Expected protected DOCX paragraphs to move to page 2")
    finally:
        editor.close()


def check_browser_seed(job, revision):
    from desktop import bridge

    check_reflow(*[(job / fixture["path"]).read_bytes() for fixture in revision["fixtures"]])
    doc = revision["document_id"]
    base, revised = revision["base_version_id"], revision["target_version_id"]
    view = bridge.view(doc, [base, revised])
    pairs = [[1, 1], [2, 2]]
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
    return page_changes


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


def comparison_fixture(job, job_path, *, same_page=False):
    from uploads import prepare_upload

    base, target = [
        job_path(job, f"inputs/docx-insert-reflow/{name}")
        for name in ((LINE_FILE, LINE_TARGET_FILE) if same_page else (BASE_FILE, TARGET_FILE))
    ]
    title = "Synthetic DOCX line insert reflow" if same_page else "Synthetic DOCX browser insert reflow"
    original = base_fixture(same_page=same_page)
    revised = target.read_bytes() if target.exists() else fixture_insertion(original)
    original_body, target_body = body_elements(original), body_elements(revised)
    require(target_body[:1] + target_body[2:] == original_body
            and "".join(ET.fromstring(target_body[1]).itertext()) == ADDITION,
            "The synthetic DOCX revision changed content outside the inserted paragraph")
    original_fixture = stage_fixture(job, base, original)
    revised_fixture = stage_fixture(job, target, revised)
    doc, (base_id, target_id), (base_label, target_label) = seed_versions(title, (
        prepare_upload(base.name, original), prepare_upload(base.name, revised),
    ))
    return {
        "document_id": doc, "title": title, "branch": "main",
        "base_version_id": base_id, "base_version_label": base_label,
        "target_version_id": target_id, "target_version_label": target_label,
        "fixtures": [
            dict(original_fixture, version_id=base_id,
                 protected_text=WRAPPED if same_page else PROTECTED, protected_pages=[1, 1 if same_page else 2]),
            dict(revised_fixture, version_id=target_id),
        ],
    }


def prepare_cases(job, job_path, selected):
    page = comparison_fixture(job, job_path)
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
        line = comparison_fixture(job, job_path, same_page=True)
        cases[NATIVE] = {
            "fixtures": page["fixtures"] + line["fixtures"],
            "comparisons": {"page_reflow": page, "line_reflow": line},
            "edit": {"anchor": ANCHOR, "offset_utf16": len(ANCHOR), "key": "Return", "text": ADDITION},
            "expected": dict(expected, copied_link_query={"page": "1", "change": "1"},
                             line_reflow_zoom_percent=[100, 50, 100]),
            "actions": [
                "Launch the candidate desktop with launch_environment. Match the label in 문서함 to workspace.desktop_label.",
                "Open each seeded comparison by its exact title. Select the target in version history, select the base in 기준 버전, and click 두 버전 비교.",
                "For page_reflow verify one target-only highlight on page 1. Go to page 2 and verify Protected below and Protected tail have no marks. Use 이전 변경 to focus PARAADD on page 1 and verify 다음 변경 finds no further stop.",
                "Use 웹 링크 복사 while the page_reflow change is focused. Check page=1, change=1 and the two recorded version IDs in the guest clipboard.",
                "For line_reflow compare at 100%, 50%, then 100%. At each zoom verify both rendered bodies are visible, PARAADD is the only highlight, and the wrapped protected rows and tail moved down. Check 전체 변경 shows one location in both comparisons.",
                "For each native save and reopen, register its base fixture under a new scratch title so the original is the editable head.",
                "Open the original with 본문 편집. Place the caret after Target 123 and press Return. Capture the empty paragraph and caret, including any warning, before typing PARAADD. Verify the text is visible before saving.",
                "Save a DOCX revision and approve it if workspace review is enabled. Close and reopen the saved version. Under 저장 choose 원본 (DOCX), write a new scratch file, and reopen that export in the scratch workspace.",
                "Verify the original and latest versions, including the unchanged original SHA-256. Compare the GUI-saved revision to its original. For the narrow layout repeat the 100%, 50%, 100% sequence and verify both rendered bodies and the sole highlight.",
                "Capture the before, reopened and comparison screenshots, copied URL and location, version IDs and original and exported DOCX hashes. Keep evidence/render.jsonl with the Return frame backend and include the two preview cache directories from the synthetic comparison's view response.",
            ],
        }
    if BROWSER in selected:
        route = check_browser(page, check_browser_seed(job, page))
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
