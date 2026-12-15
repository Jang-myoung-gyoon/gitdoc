"""Inputs and actions for the installed ODT native text-save cases."""

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZipInfo


CASE = "editor.odt.native-text-save"
SUITES = (CASE, f"{CASE}.macos-gui", f"{CASE}.windows-gui", "editor.odt.styled-roundtrip")
BEFORE, AFTER = "수량 12개", "수량 18개"
COLOR = "#1e59b5"
BOOKMARK = "title"
IMAGE = "Pictures/synthetic.png"
# The regression fixture's solid green 12 × 10 PNG, fixed across PNG encoders.
IMAGE_DATA = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAwAAAAKCAIAAAAPTiitAAAAGElEQVR4nGNkaGAgCJgIK2EYVcRAXBAAAMfmAJQhJiipAAAAAElFTkSuQmCC"
)
SCENARIOS = {
    "body-edit": {"mode": "본문 편집", "before": BEFORE, "text": AFTER},
    "find-replace": {"mode": "찾기·바꾸기", "find": "12", "replacement": "18"},
    "cross-style": {"mode": "찾기·바꾸기", "find": "12개", "replacement": "18건"},
    "cross-paragraph": {"mode": "찾기·바꾸기", "find": "개끝", "replacement": "건"},
    "unqualified": {"mode": "찾기·바꾸기", "find": "12", "replacement": "18"},
}


def requested_cases(request):
    entries = request.get("case_ids", request.get("cases", request.get("missing_cases", [CASE])))
    if not isinstance(entries, list):
        raise ValueError("The product QA request must list its case IDs")
    ids = [entry.get("id", entry.get("case_id")) if isinstance(entry, dict) else entry for entry in entries]
    if any(not isinstance(case, str) or not case.strip() for case in ids):
        raise ValueError("Expected a case ID for each requested case")
    # Verification resume entries can append a description to the case ID.
    ids = [case.partition(":")[0].strip() for case in ids]
    supported = {suite: tuple(SCENARIOS) for suite in SUITES}
    supported.update({f"{suite}/{name}": (name,) for suite in SUITES for name in SCENARIOS})
    # Bookmark navigation is checked in both versions of the saved body edit.
    supported.update({f"{suite}/bookmark-navigation": ("body-edit",) for suite in SUITES})
    selected = {case: supported[case] for case in ids if case in supported}
    if not selected:
        raise ValueError("The product QA request contains no ODT native text-save VM cases")
    return selected


def fixture_data():
    from lxml import etree

    from editing import open_package, parse_part
    from odt_edit import CONTENT, MANIFEST, NS, STYLES, blank_odt, element, q

    output = BytesIO()
    with open_package(blank_odt()) as source:
        content, styles, manifest = (parse_part(source, part) for part in (CONTENT, STYLES, MANIFEST))
        mimetype = source.read("mimetype")

    named = styles.find(q("office:styles"))
    for name, size in (("TitleStyle", "18pt"), ("QuantityStyle", "12pt"), ("EndStyle", "10pt")):
        style = element("style:style", named, style_name=name, style_family="paragraph")
        element("style:text-properties", style, fo_font_size=size)
    style = element("style:style", named, style_name="NumberStyle", style_family="text")
    element("style:text-properties", style, fo_font_weight="bold", fo_color=COLOR)

    body = content.find("office:body/office:text", NS)
    body.remove(body[0])
    title = element("text:h", body, text_style_name="TitleStyle", text_outline_level="1")
    element("text:bookmark", title, text_name=BOOKMARK).tail = "합성 문서 제목"
    quantity = element("text:p", body, text_style_name="QuantityStyle")
    quantity.text = "수량 "
    number = element("text:span", quantity, text_style_name="NumberStyle")
    number.text, number.tail = "12", "개"
    end = element("text:p", body, text_style_name="EndStyle")
    end.text = "끝 문단 "
    element("text:a", end, xlink_href=f"#{BOOKMARK}", xlink_type="simple").text = "제목으로 이동"
    frame = element("draw:frame", end, text_anchor_type="as-char", svg_width="12mm", svg_height="10mm")
    element("draw:image", frame, xlink_href=IMAGE, xlink_type="simple")
    element("manifest:file-entry", manifest, manifest_full_path=IMAGE, manifest_media_type="image/png")
    content.addprevious(etree.Comment("Keep this package comment"))

    members = (
        ("mimetype", mimetype),
        (CONTENT, etree.tostring(content.getroottree())),
        (STYLES, etree.tostring(styles, encoding="UTF-8", xml_declaration=True)),
        (MANIFEST, etree.tostring(manifest, encoding="UTF-8", xml_declaration=True)),
        (IMAGE, IMAGE_DATA),
    )
    with ZipFile(output, "w") as stable:
        # A fixed date, origin system, and stored members yield a stable QA hash.
        for name, data in members:
            entry = ZipInfo(name)
            entry.create_system = 3
            stable.writestr(entry, data)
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
        input_action = f'본문 편집에서 “{BEFORE}” 문단을 선택하고 편집란의 숫자 12를 18로 바꾼다.'
    else:
        input_action = f'본문 편집 → 찾기·바꾸기에서 찾을 문구 “{edit["find"]}”, 바꿀 문구 “{edit["replacement"]}”를 입력한다.'

    qualification = (
        f"launch_env에서 {NATIVE_TEXT_QA_FIXTURE}를 제거한 환경으로 설치 앱을 새로 실행한다."
        if unqualified else "launch_env를 적용해 설치 앱을 실행한다."
    )
    actions = [
        "앱 실행 전에 변환 진입점, 자식 프로세스, 변환 서비스 추적을 시작한다.",
        "작업 디렉터리 기준 database와 render_trace 경로를 각각 DOCVERS_DB와 GITDOC_RENDER_TRACE에 지정한다. "
        f"{qualification}",
        "후보 SHA, 설치 앱 빌드, 작업 공간 표시를 기록한다.",
        f"문서함에서 “{title}”을 열고 시작 버전 ID {base}와 버전 표시를 확인한다.",
    ]
    if allowed:
        actions.append(
            "내장 ODT 읽기 화면에서 제목과 끝 문단, 파란색 굵은 숫자, PNG와 책갈피 이동을 기록한다. "
            "render_trace에 이 버전의 odt_native_preview(ok, converter none) 이벤트가 있고 convert 이벤트가 없는지 확인한다."
        )
    actions.extend([input_action, "수정안 저장을 눌러 화면의 결과와 버전 목록을 기록한다."])
    outcome = {"version_count": 2 if allowed else 1, "external_converter_calls": 0,
               "reader_preview": "odt_native_preview"}
    if allowed:
        actions.extend([
            "문서함으로 돌아간 뒤 버전 목록에서 새 버전과 시작 버전을 각각 다시 연다. "
            f"새 버전의 본문 편집에서 “{AFTER}”를 확인하고, 내장 읽기 화면에서 두 버전의 같은 요소를 대조한다.",
            "두 버전의 읽기 화면을 각각 200%로 확대하고 제목을 화면 밖으로 스크롤한 뒤 ‘제목으로 이동’을 클릭한다. "
            "제목이 화면에 나타나는지 클릭 전후 화면으로 확인한다.",
            "두 버전에서 저장 → 원본 (ODT)으로 내보내 SHA-256을 기록한다. 이전 버전은 픽스처와 바이트 단위로 대조한다.",
            "새 버전의 ZIP 항목 순서, mimetype, PNG·manifest·책갈피 참조를 확인한다. content.xml의 숫자 18만 12로 되돌려 기준 XML과 대조하고 다른 ZIP 항목은 바이트 단위로 대조한다.",
        ])
        outcome.update(saved_extension="odt", saved_quantity=AFTER)
    else:
        outcome["error_contains"] = "검증된 ODT" if unqualified else "서식 구간"
        actions.append(
            "오류를 기록하고 편집 창을 닫는다. 버전 목록에 시작 버전만 있는지 확인하고 "
            "저장 → 원본 (ODT)으로 내보내 픽스처와 SHA-256을 대조한다."
        )
    actions.append(
        "작업 화면과 버전 ID, 내보낸 ODT 및 추적을 기록한다. 감시한 외부 변환 호출이 있으면 미호출 검증은 실패다. "
        "필요한 화면이나 변환 호출 추적을 확인할 수 없으면 설치본 합격 판정을 보류한다."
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
