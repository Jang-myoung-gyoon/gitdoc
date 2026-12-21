"""Inputs and actions for the installed ODT native text-save cases."""

from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import os
from zipfile import ZipFile, ZipInfo


CASE = "editor.odt.native-text-save"
STYLED_ROUNDTRIP = "editor.odt.styled-roundtrip"
CONVERTER_AUDIT = "external-converter-audit"
AUDIT_CASE = f"{STYLED_ROUNDTRIP}/{CONVERTER_AUDIT}"
DOCX_CONTROL = "docx-positive-control"
SERVICE_CONTROL = "service-positive-control"
AUDIT_CONTROLS = (DOCX_CONTROL, SERVICE_CONTROL)
AUDIT_CASE_IDS = (AUDIT_CASE, *(f"{AUDIT_CASE}/{name}" for name in AUDIT_CONTROLS))
BOOKMARK_NAVIGATION = "bookmark-navigation"
SUITES = (CASE, f"{CASE}.macos-gui", f"{CASE}.windows-gui", STYLED_ROUNDTRIP)
BEFORE, AFTER = "수량 12개", "수량 18개"
# Installed-app save/reopen and DOCX positive-control evidence used these exact bytes.
AUDIT_ORIGINAL_SHA256 = "52c980f450f26b12078b6a84dca4aab2a51475f076e8e5ca9499f84cf627bc87"
AUDIT_SAVED_SHA256 = "880b7aba15a19c9b4c36c3e7fe26a9838ca231c50c59d991bcc9991a8ff749ba"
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


def select_cases(ids):
    supported = {suite: (*SCENARIOS, BOOKMARK_NAVIGATION) for suite in SUITES}
    supported.update({f"{suite}/{name}": (name,) for suite in SUITES for name in SCENARIOS})
    supported.update({f"{suite}/{BOOKMARK_NAVIGATION}": (BOOKMARK_NAVIGATION,) for suite in SUITES})
    supported[AUDIT_CASE] = (CONVERTER_AUDIT,)
    supported.update({f"{AUDIT_CASE}/{name}": (name,) for name in AUDIT_CONTROLS})
    return {case: supported[case] for case in supported if case in ids}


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


def seed_baseline(job, name, fixture, bridge):
    title = f"ODT QA · {name}"
    doc = bridge.register(str(job / fixture["path"]), title)
    detail = bridge.detail(doc, "main")
    base = detail["branch"]["head_id"]
    version, = detail["versions"]
    blocks = bridge.edit_contents(doc, base)
    if version["sha256"] != fixture["sha256"] or blocks[1]["text"] != BEFORE:
        raise ValueError("The ODT baseline must reopen with the original digest and quantity")
    return {
        "fixtures": [fixture],
        "document_id": doc,
        "title": title,
        "branch": "main",
        "base_version_id": base,
        "base_version_label": version["version_label"],
        "initial_blocks": blocks,
        "render_trace": "evidence/render.jsonl",
    }


def seed_saved_revision(case, bridge):
    from odt_edit import NATIVE_TEXT_EDIT, NATIVE_TEXT_QA_FIXTURE

    fixture, = case["fixtures"]
    doc, branch, base = case["document_id"], case["branch"], case["base_version_id"]
    blocks = case["initial_blocks"]
    fields = {"operation": NATIVE_TEXT_EDIT, "changes": [{"id": blocks[1]["id"], "text": AFTER}]}
    previous = os.environ.get(NATIVE_TEXT_QA_FIXTURE)
    os.environ[NATIVE_TEXT_QA_FIXTURE] = fixture["sha256"]
    try:
        saved = bridge.edit(doc, branch, base, fields, "Prepare saved ODT for installed-app QA")
    finally:
        if previous is None:
            os.environ.pop(NATIVE_TEXT_QA_FIXTURE, None)
        else:
            os.environ[NATIVE_TEXT_QA_FIXTURE] = previous

    current = saved["id"]
    if saved["status"] == "pending":
        bridge.review(doc, current, "approve", base, "Prepare the synthetic ODT revision")
    detail = bridge.detail(doc, branch)
    versions = {version["id"]: version for version in detail["versions"]}
    revised = versions[current]
    if (set(versions) != {base, current} or detail["branch"]["head_id"] != current or revised["base_id"] != base or
            revised["extension"] != "odt" or revised["status"] != "approved" or
            versions[base]["sha256"] != fixture["sha256"] or
            bridge.edit_contents(doc, current) != [blocks[0], dict(blocks[1], text=AFTER), *blocks[2:]]):
        raise ValueError("The ODT QA case requires the unchanged original and one saved ODT revision")

    return {
        **case,
        "saved_version_id": current,
        "saved_version_label": revised["version_label"],
        "saved_version_sha256": revised["sha256"],
    }


def converter_audit(case):
    base, current = case["base_version_id"], case["saved_version_id"]
    return {
        **case,
        "positive_control_cases": [f"{AUDIT_CASE}/{name}" for name in AUDIT_CONTROLS],
        "service_positive_control_required": f"{AUDIT_CASE}/{SERVICE_CONTROL}",
        "expected": {
            "version_count": 2,
            "reader_preview": "odt_native_preview",
            "external_converter_calls": 0,
            "converter_execs": 0,
            "conversion_service_requests": 0,
        },
        "actions": [
            "영수증의 후보 SHA, 작업 공간, 두 버전 ID와 SHA-256을 기록한다. 작업 디렉터리 기준 database와 render_trace를 "
            "DOCVERS_DB와 GITDOC_RENDER_TRACE에 지정하고 launch_env를 적용한다. 두 버전의 미리보기 캐시가 비어 있는지 확인한다.",
            "이번 임대의 게스트 Terminal에서 service_recipe.argv를 실행하고 ready가 표시될 때까지 기다린다. "
            "앱과 기록기의 DOCVERS_PORT 설정을 일치시키고 기록기를 실행 상태로 유지한다. "
            "시작에 실패하면 ODT를 열기 전에 오류를 기록한다.",
            f"ready 확인 후 문서함에서 ‘{case['title']}’을 처음 선택한다. "
            f"버전 이력에서 기준본 {case['base_version_label']} (ID {base})과 저장본 {case['saved_version_label']} (ID {current})을 "
            "각각 열고 저장본을 다시 연다. 문서 선택 시 자동으로 생성되는 미리보기도 측정에 포함한다. "
            "마지막 읽기 화면이 표시되면 테스트 앱을 종료하고, 기록기를 실행한 Terminal에서 Enter를 한 번 누른다. "
            "기록기가 종료되고 셸 프롬프트가 돌아오면 같은 게스트에서 service_recipe.verify_argv를 실행한다.",
            "결과를 보고하기 전에 이번 작업의 service_recipe.receipt와 render_trace가 수집 가능한지 확인한다. "
            "확인에 실패하면 실패한 단계와 오류를 검증 복구로 보낸다. 이전 임대의 음성 감사 결과는 참고 증거로 남긴다.",
            "두 버전의 캐시 미적중 odt_native_preview(ok, converter none)를 조작 시각과 "
            "previews-v2/odt-native의 해시별 파일로 대조한다. 측정 구간의 convert 이벤트, 외부 변환기 실행과 "
            "변환 서비스 요청이 각각 0건인지 확인한다. 편집·저장·패키지 증거는 같은 후보와 설치본의 별도 왕복 케이스에서 확보한다.",
            "이 VM에서는 두 버전의 열기·재열기만 실행한다. 테스트 앱과 보조 프로세스를 종료해 이 VM의 OS 감사 영수증을 수집한다. "
            "DOCX와 서비스 양성 대조는 같은 후보·설치본·감사 구성의 별도 VM 작업에서 각각 실행한다. "
            "서비스는 별도 작업에서 같은 기록기 해시, "
            "원본·저장본 해시, 정상 종료와 positive_control.status=observed를 확인해야 0건으로 판정할 수 있다. "
            "other 요청은 렌더러 추적과 대조하고 변환 요청인지 확인할 수 없으면 서비스 판정을 보류한다. "
            "서비스 영수증은 worker/os-exec-audit.json과 별도로 판정한다.",
        ],
    }


def positive_control(case, name):
    doc, version = case["document_id"], case["saved_version_id"]
    if name == DOCX_CONTROL:
        output = "evidence/audit-docx-positive.docx"
        inputs = {"bridge_request": {
            "op": "save",
            "params": {"doc": doc, "version": version, "path": output, "format": "docx", "overwrite": False},
        }}
        actions = [
            "설치본의 Contents/Resources/app에서 번들 Python으로 -m desktop.bridge를 실행한다. "
            "DOCVERS_DB와 GITDOC_RENDER_TRACE를 작업 경로로 지정하고 launch_env를 적용한다. "
            "bridge_request.params.path를 작업 디렉터리 안의 절대 경로로 바꿔 JSON 한 줄을 보내고 입력을 닫는다.",
            "브리지의 docx 응답을 evidence/audit-docx-response.jsonl에 기록한다. "
            "생성 파일의 크기와 SHA-256, 게스트 UTC 시각과 OS 감사 영수증을 남긴다.",
        ]
    else:
        output = "evidence/audit-service-positive.pdf"
        inputs = {"http_request": {
            "method": "GET", "path": f"/documents/{doc}/versions/{version}/preview/export.pdf",
        }}
        actions = [
            "service_recipe.argv를 실행한다. 기록기가 127.0.0.1에서 설치본의 변환 서비스 경로로 "
            "저장본 PDF를 한 번 요청하고 응답을 output에 저장한다.",
            "service_recipe.receipt에서 기록기가 관측한 HTTP 200, PDF 해시와 쪽 수, 같은 요청의 변환 이벤트를 확인한다.",
        ]
    return {
        **case,
        "output": output,
        **inputs,
        "expected": {"min_converter_execs": 1} if name == DOCX_CONTROL else {
            "conversion_service_requests": 1, "http_status": 200, "pages": 1,
        },
        "actions": [
            "이 VM에서는 지정된 양성 대조 한 건만 실행한다. 후보 SHA와 픽스처 SHA-256을 기록한다.",
            *actions,
            "테스트 앱과 보조 프로세스를 종료한다. 이 VM의 OS 감사 영수증과 대조 출력은 제품 열기 작업의 증거와 별도로 제출한다.",
        ],
    }


def audit_scenario(case, name, bridge):
    case = seed_saved_revision(case, bridge)
    if name != DOCX_CONTROL and (case["fixtures"][0]["sha256"], case["saved_version_sha256"]) != (
        AUDIT_ORIGINAL_SHA256, AUDIT_SAVED_SHA256,
    ):
        raise ValueError("ODT service audit versions differ from the installed-app save/reopen evidence")
    result = converter_audit(case) if name == CONVERTER_AUDIT else positive_control(case, name)
    case_id = AUDIT_CASE if name == CONVERTER_AUDIT else f"{AUDIT_CASE}/{name}"
    return {
        **result,
        "audit_scope": {
            "case_id": case_id,
            "collection": "one_case_per_lease",
            "os_exec_report": "worker/os-exec-audit.json",
            "limitation": "A lease-wide total cannot attribute an execution to an individual action. "
            "If audit coverage or separate receipts cannot be verified, record the affected check as unavailable.",
        },
        "actions": [
            f"이 케이스({case_id})는 이 ID만 요청한 새 전용 임대에서 실행한다. "
            "준비 영수증에 dedicated_lease_requests가 있으면 이 작업에서는 준비까지만 진행하고 해당 요청을 검증에 인계한다.",
            "앱 실행 전에 기존 승인된 게스트 OS 실행 감사와 변환 서비스 요청 기록을 확인한다. "
            "구간별 집계가 없는 수집기는 한 VM 임대에 한 케이스만 배정해 사용한다.",
            *result["actions"],
            "수집된 OS 감사 영수증의 후보·작업 ID, complete 상태, 시작·종료 프로브, 시퀀스 누락 및 파싱 오류를 확인한다. "
            "임대 합계에 다른 동작이 섞였거나 감사 범위가 불완전하면 해당 OS 실행 건수를 미확정으로 기록한다. "
            "제품 구간에서 외부 변환이 확인되면 해당 버전, 조작과 호출 기록을 남긴다.",
        ],
    }


def dedicated_audit_case(prepared, *allowed):
    """Load a case tool's input from a single-audit preparation receipt."""
    if (prepared["status"] != "prepared" or len(prepared["cases"]) != 1
            or prepared.get("dedicated_lease_requests")):
        raise ValueError("Run each ODT converter audit in a prepared, dedicated VM lease")
    (case_id, scenarios), = prepared["cases"].items()
    if len(scenarios) != 1:
        raise ValueError("The dedicated ODT audit requires exactly one scenario")
    (name, case), = scenarios.items()
    if (case_id, name) not in allowed:
        raise ValueError("The prepared ODT audit does not match this case tool")
    return case_id, name, case


def bookmark_navigation(case, bridge):
    case = seed_saved_revision(case, bridge)
    return {
        **case,
        "expected": {"version_count": 2, "zoom_percent": 200, "visible_title": "합성 문서 제목"},
        "actions": [
            f"설치 앱을 작업 공간에 연결한 뒤 ‘{case['title']}’을 연다. 버전 이력에서 "
            f"시작본 {case['base_version_label']} (ID {case['base_version_id']})과 "
            f"저장본 {case['saved_version_label']} (ID {case['saved_version_id']})을 각각 다시 연다.",
            "각 버전에서 200%로 확대하고 제목이 화면 밖이고 링크가 보일 때까지 스크롤한다. "
            "‘제목으로 이동’을 클릭하고 스크롤이 멈춘 뒤에도 ‘합성 문서 제목’이 보이는지 확인한다.",
            "버전 ID와 확대율, 클릭 직전·직후와 스크롤이 멈춘 뒤의 화면을 기록한다.",
        ],
    }


def scenario(job, name, fixture, bridge):
    from odt_edit import NATIVE_TEXT_QA_FIXTURE

    case = seed_baseline(job, name, fixture, bridge)
    if name == CONVERTER_AUDIT or name in AUDIT_CONTROLS:
        return audit_scenario(case, name, bridge)
    if name == BOOKMARK_NAVIGATION:
        return bookmark_navigation(case, bridge)

    allowed = name in ("body-edit", "find-replace")
    unqualified = name == "unqualified"
    edit = SCENARIOS[name]
    if edit["mode"] == "본문 편집":
        input_action = f'본문 편집에서 “{BEFORE}” 문단을 선택하고 편집란의 숫자 12를 18로 바꾼다.'
    else:
        input_action = f'본문 편집 → 찾기·바꾸기에서 찾을 문구 “{edit["find"]}”, 바꿀 문구 “{edit["replacement"]}”를 입력한다.'

    qualification = (
        f"테스트 앱과 브리지를 종료한 뒤 launch_environment와 launch_env를 적용하고, "
        f"unset_environment의 {NATIVE_TEXT_QA_FIXTURE}를 시작 환경에서 제거해 설치 앱을 새로 실행한다."
        if unqualified else "launch_env를 적용해 설치 앱을 실행한다."
    )
    actions = [
        "앱 실행 전에 변환 진입점, 자식 프로세스, 변환 서비스 추적을 시작한다.",
        "작업 디렉터리 기준 database와 render_trace 경로를 각각 DOCVERS_DB와 GITDOC_RENDER_TRACE에 지정한다. "
        f"{qualification}",
        "후보 SHA, 설치 앱 빌드, 작업 공간 표시를 기록한다.",
        f"문서함에서 “{case['title']}”을 열고 시작 버전 ID {case['base_version_id']}와 버전 표시를 확인한다.",
    ]
    if allowed:
        actions.append(
            "내장 ODT 읽기 화면에서 제목과 끝 문단, 파란색 굵은 숫자, PNG와 책갈피 링크를 기록한다. "
            "render_trace에 이 버전의 odt_native_preview(ok, converter none) 이벤트가 있고 convert 이벤트가 없는지 확인한다."
        )
    actions.append(input_action)
    if name == "body-edit":
        actions.append(
            "‘수정안 저장’ 위에서 마우스 버튼을 누른 채 8을 한 번 더 입력하고 버튼을 뗀다. "
            "누름·입력·뗌 순서를 기록하고 저장본에는 추가 8 없이 ‘수량 18개’만 있는지 확인한다."
        )
    else:
        actions.append("수정안 저장을 눌러 화면의 결과와 버전 목록을 기록한다.")
    outcome = {"version_count": 2 if allowed else 1, "external_converter_calls": 0,
               "reader_preview": "odt_native_preview"}
    if allowed:
        actions.extend([
            "작업 공간에서 검토가 켜져 있으면 이 합성 문서의 수정안을 승인하고 새 버전 ID를 기록한다.",
            "문서함으로 돌아간 뒤 버전 목록에서 새 버전과 시작 버전을 각각 다시 연다. "
            f"새 버전의 본문 편집에서 “{AFTER}”를 확인하고, 내장 읽기 화면에서 두 버전의 같은 요소를 대조한다.",
            "두 버전에서 저장 → 원본 (ODT)으로 내보내 SHA-256을 기록한다. 이전 버전은 픽스처와 바이트 단위로 대조한다.",
            "새 버전의 ZIP 항목 순서와 첫 항목인 무압축 mimetype, PNG·manifest·책갈피 참조를 확인한다. "
            "content.xml에서 NumberStyle의 숫자 18만 12로 되돌려 기준 XML과 대조하고 "
            "나머지 ZIP 항목은 바이트 단위로 대조한다.",
        ])
        outcome.update(saved_extension="odt", saved_quantity=AFTER)
    else:
        outcome["error_contains"] = "검증된 ODT" if unqualified else "서식 구간"
        outcome["branch_head_id"] = case["base_version_id"]
        actions.append(
            "오류를 기록하고 편집 창을 닫는다. 버전 목록에 시작 버전만 있고 브랜치 HEAD가 시작 버전 ID인지 확인한다. "
            "저장 → 원본 (ODT)으로 내보내 픽스처와 SHA-256을 대조한다."
        )
    actions.append(
        "작업 화면과 버전 ID, 내보낸 ODT 및 추적을 기록한다. 감시한 외부 변환 호출이 있으면 미호출 검증은 실패다. "
        "필요한 화면이나 변환 호출 추적을 확인할 수 없으면 설치본 합격 판정을 보류한다."
    )
    return {
        **case,
        "edit": edit,
        "unset_environment": [NATIVE_TEXT_QA_FIXTURE] if unqualified else [],
        "expected": outcome,
        "actions": actions,
    }


def prepare_cases(job, path, selected, bridge):
    from odt_edit import CONTENT

    data = fixture_data()
    try:
        with path.open("xb") as fixture_file:
            fixture_file.write(data)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"Existing synthetic ODT differs: {path.relative_to(job)}")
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
