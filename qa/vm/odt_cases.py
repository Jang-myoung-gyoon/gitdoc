"""Inputs and actions for the installed ODT native text-save cases."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZipInfo


CASE = "editor.odt.native-text-save"
SUITES = (CASE, f"{CASE}.macos-gui", f"{CASE}.windows-gui")
BEFORE, AFTER = "수량 12개", "수량 18개"
COLOR = "#1e59b5"
SCENARIOS = {
    "body-edit": {"mode": "본문 편집", "before": BEFORE, "text": AFTER},
    "find-replace": {"mode": "찾기·바꾸기", "find": "12", "replacement": "18"},
    "cross-style": {"mode": "찾기·바꾸기", "find": "12개", "replacement": "18건"},
    "cross-paragraph": {"mode": "찾기·바꾸기", "find": "개끝", "replacement": "건"},
    "unqualified": {"mode": "찾기·바꾸기", "find": "12", "replacement": "18"},
}


def requested_cases(request):
    entries = request.get("case_ids", request.get("cases", [CASE]))
    if not isinstance(entries, list):
        raise ValueError("The product QA request must list its case IDs")
    ids = [entry.get("id", entry.get("case_id")) if isinstance(entry, dict) else entry for entry in entries]
    if any(not isinstance(case, str) or not case for case in ids):
        raise ValueError("Expected a case ID for each requested case")
    supported = {suite: tuple(SCENARIOS) for suite in SUITES}
    supported.update({f"{suite}/{name}": (name,) for suite in SUITES for name in SCENARIOS})
    selected = {case: supported[case] for case in ids if case in supported}
    if not selected:
        raise ValueError("The product QA request contains no ODT native text-save VM cases")
    return selected


def fixture_data():
    from lxml import etree

    from odt_edit import NS, STYLES, q
    from editing import parse_part
    from tests.test_odt_native_text import styled_linked_image

    output = BytesIO()
    with ZipFile(BytesIO(styled_linked_image())) as source, ZipFile(output, "w") as stable:
        styles = parse_part(source, STYLES)
        number = styles.find(".//style:style[@style:name='NumberStyle']/style:text-properties", NS)
        number.set(q("fo:color"), COLOR)
        for name in source.namelist():
            # ZIP dates and deflate output can differ between guests. Store members
            # under fixed metadata so the source qualification hash is reproducible.
            entry = ZipInfo(name)
            entry.create_system = 3
            part = (etree.tostring(styles, encoding="UTF-8", xml_declaration=True)
                    if name == STYLES else source.read(name))
            stable.writestr(entry, part)
    return output.getvalue()


def scenario(job, name, fixture, bridge):
    from odt_edit import NATIVE_TEXT_QA_FIXTURE

    title = f"ODT QA · {name}"
    doc = bridge.register(str(job / fixture["path"]), title)
    detail = bridge.detail(doc, "main")
    base = detail["branch"]["head_id"]
    version, = detail["versions"]
    blocks = bridge.edit_contents(doc, base)
    if version["sha256"] != fixture["sha256"] or blocks[1]["text"] != BEFORE:
        raise ValueError("The ODT baseline must reopen with the original digest and quantity")

    allowed = name in ("body-edit", "find-replace")
    unqualified = name == "unqualified"
    edit = SCENARIOS[name]
    if edit["mode"] == "본문 편집":
        input_action = f'본문 편집에서 “{BEFORE}” 입력란을 “{AFTER}”로 바꾼다.'
    else:
        input_action = f'본문 편집 → 찾기·바꾸기에서 찾을 문구 “{edit["find"]}”, 바꿀 문구 “{edit["replacement"]}”를 입력한다.'

    actions = [
        "설치 앱을 launch_environment로 실행하고 작업 공간 표시를 확인한다.",
        "후보 SHA와 설치 앱 빌드, 이 케이스의 문서 제목과 시작 버전 ID를 기록한다. 앱 조작 전에 변환 진입점, 자식 프로세스, 변환 서비스 추적을 시작한다.",
    ]
    if unqualified:
        actions[0] = f"launch_environment에서 {NATIVE_TEXT_QA_FIXTURE}를 제거하고 설치 앱을 새로 실행한다. 작업 공간 표시로 같은 DB를 확인한다."
    actions.extend([input_action, "수정안 저장을 눌러 화면의 결과와 버전 목록을 기록한다."])
    outcome = {"version_count": 2 if allowed else 1, "external_converter_calls": 0}
    if allowed:
        actions.insert(2, "내장 ODT 읽기 화면에서 제목과 끝 문단, 숫자 서식, PNG와 책갈피 링크 이동을 기록한다.")
        actions.extend([
            "두 버전을 버전 목록에서 각각 다시 열고 같은 화면 요소를 확인한다.",
            "두 버전에서 저장 → 원본 (ODT)으로 내보내 SHA-256을 기록한다. 이전 버전은 픽스처와 바이트 단위로 대조한다.",
            "새 버전의 ZIP 항목 순서, mimetype, PNG·manifest·책갈피 참조를 확인한다. content.xml의 숫자 18만 12로 되돌려 기준 XML과 대조하고 다른 ZIP 항목은 바이트 단위로 대조한다.",
        ])
        outcome.update(saved_extension="odt", saved_quantity=AFTER)
    else:
        outcome["error_contains"] = "검증된 ODT" if unqualified else "서식 구간"
        actions.append("새 버전이 생기지 않았는지 확인하고 시작 버전의 ODT 해시를 대조한다.")
    actions.append(
        "작업 화면과 버전 ID, 내보낸 ODT 및 추적을 기록한다. 내장 ODT 화면 또는 변환 호출 추적을 확인할 수 없으면 설치본 합격 판정을 보류한다."
    )
    return {
        "fixtures": [fixture],
        "document_id": doc,
        "title": title,
        "branch": "main",
        "base_version_id": base,
        "base_version_label": version["version_label"],
        "initial_blocks": blocks,
        "edit": edit,
        "unset_environment": [NATIVE_TEXT_QA_FIXTURE] if unqualified else [],
        "render_trace": "evidence/render.jsonl",
        "expected": outcome,
        "actions": actions,
    }


def prepare_cases(job, path, selected, bridge):
    from odt_edit import CONTENT
    from tests.test_odt_native_text import BOOKMARK, IMAGE

    data = fixture_data()
    path.write_bytes(data)
    digest = sha256(data).hexdigest()
    with ZipFile(BytesIO(data)) as package:
        fixture = {
            "path": path.relative_to(job).as_posix(),
            "sha256": digest,
            "zip_members": package.namelist(),
            "unchanged_members_sha256": {
                name: sha256(package.read(name)).hexdigest() for name in package.namelist() if name != CONTENT
            },
            "number_style": {"name": "NumberStyle", "color": COLOR, "font_weight": "bold"},
            "image_path": IMAGE,
            "bookmark_href": f"#{BOOKMARK}",
        }
    names = dict.fromkeys(name for names in selected.values() for name in names)
    seeded = {name: scenario(job, name, fixture, bridge) for name in names}
    return digest, {case: {name: seeded[name] for name in names} for case, names in selected.items()}
