# XLSX 편집 경로와 네이티브 엔진 비교

작업 2 입력. GitDoc 기준은 `22c0dd0c6d088c8279ccea9350ec04df16d86287`이다. 조사 범위는 기존 XLSX의 한 시트에서 일반 셀 범위의 값을 바꾸고 저장한 뒤 다시 여는 흐름이다. macOS에서 GitDoc과 기존 office_oxide 휠의 결과를 비교했다. 셀 값과 수식은 같았지만 기존 `calcPr@fullCalcOnLoad`가 GitDoc에서는 `1`, office_oxide에서는 원래 값 `0`으로 저장됐다. BetterOffice는 고정 배포본의 API와 조건을 확인했고 실행 증거는 없다.

## 제품 진입점과 백엔드

| 단계 | 제품 파일과 함수 | 백엔드 및 분기 조건 |
| --- | --- | --- |
| 원본 열기·등록 | [desktop/bridge.py](../desktop/bridge.py) `register` → [uploads.py](../uploads.py) `load_local_file → prepare_upload` → [store.py](../store.py) `create_document`. 등록한 버전을 [screen.rs](../desktop/native/src/screen.rs) `open_doc → open_view`에서 선택한다. | 원본 형식 검사는 [extract.py](../extract.py) `matches_format`, XLSX 검색용 텍스트 추출은 `extract → office_lines`가 ZIP/XML로 처리한다. |
| 셀 데이터 읽기 | 데스크톱 `screen.rs::edit_form` → `sheet_open` → `desktop/bridge.py::open_worksheet` → [workbook.py](../workbook.py) `read_workbook(for_edit=True) → xlsx_sheets`. 웹 시트 조회는 [app.py](../app.py) `workbook`에서 같은 리더를 호출한다. | XLSX와 XLSM은 ZIP 및 defusedxml을 사용한다. `extract.ordered_parts`가 시트 관계를 풀고, `xlsx_sheets`가 값·수식·서식·병합을 반환한다. 편집 읽기는 패키지 검사와 보호·수식 범위 정보를 추가한다. |
| 셀 범위 변경 | [worksheet.rs](../desktop/native/src/worksheet.rs) `Editor::commit / paste / stage / save` → `screen.rs`의 `sheet_paste / sheet_save` → `desktop/bridge.py::save_worksheet`. 웹의 범위 붙여넣기는 `app.py::paste_workbook`에서 공유 저장 경로에 합류한다. | 편집 도중에는 Rust UI가 변경을 쌓는다. 저장 시 [workflow.py](../workflow.py) `save_document_edit` → [editing.py](../editing.py) `modify_document → worksheet_edits → update_cells → update_worksheet → write_sheet_cell`. lxml로 대상 셀을 수정하고 `rewrite_package`가 ZIP을 조립한다. 한 배치는 최대 1,000개로 주소와 값 종류를 확인하고 중복 셀을 거부한다. |
| 셀 시트 렌더 | 편집기는 `worksheet.rs::Editor::grid`, 읽기·비교 화면은 `desktop/bridge.py::view(mode="auto") → screen.rs::sheets`. 웹은 `GET …/workbook →` [static/workbook.js](../static/workbook.js) `mountWorkbook / grid`. | egui 또는 DOM이 희소 셀 데이터로 그린다. 편집기에는 저장 전 변경 값도 표시된다. 수식 캐시가 있으면 기존 계산값을 쓴다. 셀 읽기 오류 시 인쇄 레이아웃을 안내한다. |
| 인쇄 레이아웃 | `screen.rs::open_view`의 페이지 모드 → `desktop/bridge.py::view → inspect_preview → page_path`. 웹의 페이지 미리보기도 [preview.py](../preview.py) `preview_path → convert → convert_once`에 합류한다. | LibreOffice headless `calc_pdf_Export`와 `SinglePageSheets=true`로 PDF를 만든다. PDF 표시는 데스크톱의 네이티브 PDF 뷰와 `preview.py::preview_png`의 PDFium/Poppler 경로를 사용한다. |
| 버전 저장 | `workflow.py::save_document_edit → save_proposal → store.py::append_version`. | 대상 브랜치 기준 버전을 검증하고, 새 바이트를 검증해 SQLite 버전과 콘텐츠 객체에 기록한다. 데스크톱 검토 정책에 따라 승인본 또는 수정안 상태를 반환한다. |
| 재열기·파일 저장 | `screen.rs::receive`의 저장 성공 분기에서 `open_doc`로 기준·결과를 다시 조회한다. `desktop/bridge.py::save_file → desktop/exporting.py::write_export`로 내보낸 파일은 `register → open_worksheet`로 다시 읽을 수 있다. 웹 원본은 `app.py::download`가 응답한다. | 같은 확장자 저장은 버전에 기록된 바이트를 복사한다. PDF 내보내기는 미리보기 PDF, 다른 Office 형식은 `convert_format`을 사용한다. |

- XLSX/XLSM 편집은 직접 OOXML을 수정한다. `open_package`는 서명, 중복 ZIP 항목 및 압축 해제 크기 초과를 거부한다. `update_worksheet`는 보호 시트, 병합의 왼쪽 위 이외 셀, 배열·공유·데이터 테이블 수식 범위를 거부한다. 기존 `calcPr`이 있으면 `fullCalcOnLoad=1`로 설정하며 수식 결과를 계산하는 단계는 없다.
- XLS 읽기 전용 보기는 `workbook.py::xls_sheets`의 xlrd를 사용한다. XLS·ODS 편집은 `read_workbook(for_edit=True)`와 `editing.modify_document`에서 [desktop/exporting.py](../desktop/exporting.py) `convert_for_edit`를 선택한다. LibreOffice로 XLSX에 정규화하고 저장 시 원래 형식으로 되돌리며, 역변환 프로필에서 XLSX 재계산을 요청한다. 매크로·서명 검사를 먼저 한다. ODS 읽기 전용 시트도 `convert_format("ods", "xlsx", …)`를 거친다. CSV·TSV는 `delimited.table_rows / update_fields`로 직접 처리한다.
- 제품에서 office_oxide가 맡는 XLSX 단계는 [blank_documents.py](../blank_documents.py) `blank_builtin_bytes`의 새 `Sheet1` 생성이다. `XlsxWriter → add_sheet → to_bytes`를 사용한다. 빈 XLSM 생성에도 이 기본 바이트가 쓰인다. 기존 XLSX의 읽기·편집·렌더·저장·재열기는 위 경로에서 처리한다.

### 작업 2 연결 지점

기존 셀 요청 형식 `{sheet, cell, value_kind, value}`와 `worksheet_edits`를 재사용한다. 후보가 기존 워크북을 여는 지점은 `modify_document`의 XLSX 셀 분기에서 정규화된 변경이 `update_cells(data, sheets)`로 들어가는 곳이다. 후보 출력과 기존 결과를 비교하려면 `update_cells`의 패키지·시트 보호 및 변경 없음 검사를 통과한 원본과 동일 배치를 사용하고, 후보 바이트는 `save_document_edit`의 `prepare_upload / save_proposal` 앞에서 비교한다. 시트 이름을 후보의 인덱스로 옮길 때 워크북의 실제 `<sheets>` 순서와 관계를 사용한다. 보기 쪽 후보 렌더는 `bridge.view`와 웹 워크북 조회의 기존 셀 모델을 기준으로 비교하며 인쇄 PDF는 별도 출력이다.

첫 실험 범위는 기존 일반 셀의 텍스트·숫자다. 숫자 토큰을 `f64`로 보내는 office_oxide에서는 기존 문자열 직렬화와 정밀도를, 입력 문자열을 해석하는 BetterOffice에서는 숫자처럼 보이는 텍스트와 `=`로 시작하는 리터럴을 비교한다. 일반 수식 쓰기·지우기, 병합·보호·매크로는 각각 검증이 필요한 범위다. 이 표본의 `calcPr`, 매니페스트, 편집 시트 바깥의 파트 보존을 셀 값 확인에 함께 사용한다.

## 고정 후보와 배포 조건

| 항목 | office_oxide | BetterOffice |
| --- | --- | --- |
| 비교 기준 | 제품 Python 핀 `office-oxide==0.1.17`. Rust 소스 `v0.1.17`, `5f4ce46a4e66ea5159b0728d06936de287d507c6`. 제품 `desktop/native/Cargo.lock`에는 해당 크레이트가 없다. PyPI 휠은 버전이 일치하며 게시된 provenance는 없다. [제품 핀](../requirements.txt) · [릴리스 커밋](https://github.com/yfedoseev/office_oxide/commit/5f4ce46a4e66ea5159b0728d06936de287d507c6) · [PyPI](https://pypi.org/project/office-oxide/0.1.17/#files) | `betteroffice-xlsx==0.3.0` 휠의 PyPI attestation 커밋 `950880f454df9df20246e394ae5f0b70eb17b2f1`. 이 소스의 Rust workspace 크레이트 버전은 `0.6.0`이다. [PyPI provenance](https://pypi.org/project/betteroffice-xlsx/0.3.0/#files) · [workspace 설정](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/Cargo.toml) |
| 읽기·변경·저장 API | Rust 가이드를 출발점으로 고정 소스의 실제 타입 `xlsx::edit::EditableXlsx`를 확인했다. `from_reader → set_cell(usize, &str, CellValue) → write_to/save`; 값은 `String / Number(f64) / Boolean / Empty`다. 기존 Python 휠은 `EditableDocument.from_bytes(data, "xlsx") → set_cell(0, "A1", 7) → to_bytes()`를 제공한다. 기존 파일 읽기는 `Document.from_bytes`, HTML 표는 `to_html`이다. 이 셀 편집 API에 일반 수식 입력 타입은 없고, `XlsxWriter.set_formula`는 신규 워크북용이다. [Rust 가이드](https://office.oxide.fyi/rust/docs/getting-started) · [고정 XLSX 편집 소스](https://raw.githubusercontent.com/yfedoseev/office_oxide/5f4ce46a4e66ea5159b0728d06936de287d507c6/src/xlsx/edit.rs) | 0.3.0 Python 공개 API는 `Workbook.open(bytes) → read_cells → apply_edits → save()` 또는 `open_path / save_path`다. 범위 편집은 `setCellInputs`와 A1 범위에 행 우선 입력 배열을 전달하고 `expectVersion`으로 버전을 확인한다. 의존 수식을 재계산하며 `render_png({"sheet": 0, "range": "A1:C1"})`로 PNG를 만들 수 있다. Rust 가이드의 대응 API는 `Workbook::edit_cell / apply_edits / render_sheet / save`이며 고정 커밋의 Rust 호출과 빌드는 미실행이다. [0.3.0 API](https://pypi.org/project/betteroffice-xlsx/0.3.0/#description) · [Rust 가이드](https://docs.betteroffice.dev/docs/rust) |
| 소스 빌드 조건 | Rust 1.88+, edition 2024. Rust 코어와 PyO3/Maturin Python 확장 경로가 있다. 태그 소스에서는 `cargo build --locked -p office_oxide`가 코어 검증 대상이다. [Cargo.toml](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/Cargo.toml) | edition 2024, workspace 소스와 잠금 파일 및 `yrs` Git 패치 리비전이 필요하다. Rust 기본 기능은 fonts·raster와 언어별 폰트 팩을 켠다. Python 바인딩은 기본 기능을 끄고 `fonts,raster`만 명시하며 PyO3 0.29와 Maturin `>=1.7,<2.0`을 사용한다. 고정 파일에서 명시적 MSRV를 확인하지 못했다. [코어 Cargo.toml](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/crates/betteroffice-xlsx/Cargo.toml) · [바인딩 Cargo.toml](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/bindings/python-xlsx/Cargo.toml) · [빌드 설정](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/bindings/python-xlsx/pyproject.toml) |
| 유지보수 근거 | 2026-11-11 릴리스에 XLSX 대형 시트의 스트리밍 파싱과 자원 한도 회귀 검사가 기록돼 있다. [릴리스 기록](https://github.com/yfedoseev/office_oxide/releases/tag/v0.1.17) | 2026-10-27에 XLSX 0.2.2, 2026-11-25에 0.3.0이 게시됐고 0.3.0 휠의 GitHub Actions 발행 출처가 공개돼 있다. [PyPI 이력과 provenance](https://pypi.org/project/betteroffice-xlsx/0.3.0/#history) |
| 배포와 호환성 | MIT 또는 Apache-2.0 선택형으로 [GitDoc MIT](../LICENSE)와 동봉 가능하다. 기존 ARM64 휠에 MIT·Apache 라이선스, NOTICE, CycloneDX SBOM이 있다. 설치본에서 저작권·라이선스와 적용되는 의존성 고지를 보존한다. Windows 휠의 내장 고지와 재배포 조립물은 미검증이다. [기존 휠 고지 검토](office-engine-candidates.ko.md#라이선스-확인과-판단) | 표면 라이선스 Apache-2.0은 GitDoc MIT와 동봉 가능하다. 라이선스·적용되는 NOTICE를 동봉하고, 수정 소스를 배포하면 수정 표시를 남긴다. Python 휠은 Latin·Intl·CJK 폰트 휠 3종을 각각 0.4.2로 요구한다. 설정은 Carlito OFL, Zstandard BSD-3-Clause 및 wuff MIT 고지도 명시한다. OFL 폰트는 저작권·라이선스를 유지하고 별도 판매와 수정본의 예약 이름 제한을 따른다. 고정 휠과 폰트 파일 전체의 고지, Rust 전이 의존성, 최종 설치본의 고지 보존은 미확인이므로 **도입 보류**다. [배포 설정](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/bindings/python-xlsx/pyproject.toml) · [Apache-2.0 §4](https://www.apache.org/licenses/LICENSE-2.0) · [OFL 1.1](https://openfontlicense.org/open-font-license-official-text/) |

| 후보 · 플랫폼 | 문서상 가능성 | 이번 작업의 빌드 | 이번 작업의 실행 |
| --- | --- | --- | --- |
| office_oxide · macOS | CPython 3.10+ abi3 ARM64 및 x86-64 휠 게시 | 소스·설치본 빌드 미실행 | macOS 27.2.1 ARM64 / CPython 3.12.14에서 캐시된 ARM64 휠의 0.1.17 로드, 수정, HTML 내보내기, 재열기 확인. x86-64 미실행. |
| office_oxide · Windows | CPython 3.10+ abi3 x64 휠 게시 | 미실행 | 미실행 |
| BetterOffice · macOS | CPython 3.9+ abi3 ARM64 및 x86-64 휠 게시 | 미실행 | 미실행 |
| BetterOffice · Windows | CPython 3.9+ abi3 x64 휠 게시 | 미실행 | 미실행 |

GitDoc 설치본은 [macOS](../packaging/macos.sh) ARM64와 [Windows](../packaging/windows.ps1) x64에서 번들 CPython 3.12.16으로 의존성을 설치한다. 위 표의 휠 게시는 플랫폼 가능성의 근거다. 작업 환경에서 공개 배포 호스트의 DNS 조회가 실패했다. 두 고정 Rust 버전은 `cargo info --offline`으로 로컬 레지스트리에서 찾을 수 없었고, 검토할 BetterOffice 휠과 Windows 러너가 없었다. [office_oxide 배포 파일](https://pypi.org/project/office-oxide/0.1.17/#files) · [BetterOffice 배포 파일](https://pypi.org/project/betteroffice-xlsx/0.3.0/#files)

## 합성 XLSX 재현

`Inputs!A1:B1`을 `3, old`에서 숫자 `7`, 리터럴 `=LITERAL`로 바꾼다. 인접 셀 `C1`의 수식은 `A1*2`, 저장 캐시는 `6`이다. `Notes!A1`에는 `keep`을 넣고 `calcPr@fullCalcOnLoad`의 초기값을 `0`으로 둔다.

| 단계와 기대값 | GitDoc 관측 | office_oxide 0.1.17 관측 |
| --- | --- | --- |
| 입력 열기 / 변경 준비 | `sheet_open`의 핸들러가 `A1=3`을 반환했다. | 같은 원본을 `EditableDocument.from_bytes`에서 열고 같은 두 셀에 대한 `set_cell` 호출을 완료했다. |
| 최초 차이 · 저장 패키지 | `fullCalcOnLoad=1`. `B1`은 `inlineStr`이고 `xml:space="preserve"`가 있다. 변경 파트는 `xl/workbook.xml`, `xl/worksheets/sheet1.xml`이다. | `fullCalcOnLoad=0`. `B1`은 `inlineStr`이고 `xml:space`가 없다. 변경 파트는 `xl/worksheets/sheet1.xml`, `[Content_Types].xml`이다. 매니페스트의 타입 선언 집합은 같고 `styles.xml` 선언 순서가 바뀌었다. |
| 시트 보기 / 재열기 | 저장한 버전의 데스크톱 비교 데이터와 웹 워크북 JSON에서 확인했다. 내보낸 파일을 다시 등록해 `A1=7`, `B1` 리터럴, `C1` 수식과 캐시 `6`, `Notes!A1=keep`을 확인했다. | 출력 ZIP을 GitDoc 리더로 다시 열었을 때 같은 값과 수식이었다. `Document.to_html()`도 `7`, `=LITERAL`, `6`, `keep`을 포함했다. |

두 출력은 ZIP CRC를 통과했고 항목 집합이 같았다. 수식의 새 계산값 `14`는 두 결과의 캐시에 기록되지 않았다. `fullCalcOnLoad`의 차이가 Excel 등 외부 앱에서 어떻게 보이는지는 미실행이다. BetterOffice 0.3.0 문서의 의존 셀 재계산을 따라 `C1=14`를 비교할 수 있으나 실측값은 없다. 라이선스와 고지를 대조한 휠을 사용할 수 있는 환경에서 동일 원본으로 `Workbook.open → read_cells → apply_edits(setCellInputs, A1:B1) → render_png → save → open`을 실행한다. `B1`의 입력 이스케이프를 적용한 후 `read_cells`로 값이 `=LITERAL`이고 수식이 비어 있는지 확인한다. 지원하는 리터럴 입력을 확인할 수 없으면 해당 단계의 결과를 기록하고 단순 문자열을 사용한 보조 실행을 따로 남긴다. PNG 크기, `C1`의 값·수식, ZIP 파트와 `calcPr`를 같은 표에 대조한다. [BetterOffice 0.3.0 API](https://pypi.org/project/betteroffice-xlsx/0.3.0/#description)

macOS에서 기존 합성 DB 테스트의 XLSX 배치 저장·재열기, XLSM 인접 수식·매크로 파트 보존, CSV·TSV, 빈 문서 첫 편집이 통과했다. 웹의 행 키 비교 테스트도 통과했다. 전체 `test_worksheet_desktop.py` 중 LibreOffice를 사용하는 XLS·ODS 항목 두 건은 이 작업 환경의 중첩 `sandbox-exec` 호출이 71로 끝나 변환 전에 실패했다. 최소 명령 `/usr/bin/sandbox-exec -p '(version 1) (allow default)' /usr/bin/true`도 `sandbox_apply: Operation not permitted`를 반환했다. 로컬 검증은 Python 브리지와 Flask 테스트 클라이언트에서 수행했다. 데스크톱 창 조작과 LibreOffice 인쇄 결과는 미검증이다.

### 재현 코드

GitDoc 의존성과 office_oxide 0.1.17이 준비된 CPython에서 저장소 루트에서 실행한다. 임시 SQLite와 합성 파일만 사용한다.

```sh
python - <<'PY'
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from lxml import etree
from office_oxide import Document, EditableDocument, XlsxWriter, version

WORKBOOK = "xl/workbook.xml"
SHEET = "xl/worksheets/sheet1.xml"
MANIFEST = "[Content_Types].xml"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
EXPECTED = [["7", None], ["=LITERAL", None], ["6", "A1*2"]]


def fixture():
    writer = XlsxWriter()
    inputs = writer.add_sheet("Inputs")
    notes = writer.add_sheet("Notes")
    writer.set_cell(inputs, 0, 0, 3)
    writer.set_cell(inputs, 0, 1, "old")
    writer.set_formula(inputs, 0, 2, "A1*2")
    writer.set_cell(notes, 0, 0, "keep")
    output = BytesIO()
    with ZipFile(BytesIO(writer.to_bytes())) as source, ZipFile(output, "w") as target:
        for part in source.namelist():
            data = source.read(part)
            if part in (WORKBOOK, SHEET):
                root = etree.fromstring(data)
                ns = f"{{{etree.QName(root).namespace}}}"
                if part == WORKBOOK:
                    etree.SubElement(root, ns + "calcPr", fullCalcOnLoad="0")
                else:
                    cell = root.find(".//{*}c[@r='C1']")
                    cache = cell.find("{*}v")
                    if cache is None:
                        cache = etree.SubElement(cell, ns + "v")
                    cache.text = "6"
                data = etree.tostring(root)
            target.writestr(part, data)
    return output.getvalue()


def cell_values(sheet):
    return [sheet["cells"][address][:2] for address in ("A1", "B1", "C1")]


def inspect(original, result):
    with ZipFile(BytesIO(original)) as before, ZipFile(BytesIO(result)) as after:
        assert after.testzip() is None
        assert set(before.namelist()) == set(after.namelist())
        changed = {name for name in before.namelist() if before.read(name) != after.read(name)}
        calc = etree.fromstring(after.read(WORKBOOK)).find("{*}calcPr")
        literal = etree.fromstring(after.read(SHEET)).find(".//{*}c[@r='B1']")
        assert literal.get("t") == "inlineStr"
        return changed, calc.get("fullCalcOnLoad"), literal.find(".//{*}t").get(XML_SPACE)


assert version() == "0.1.17"
with TemporaryDirectory() as folder:
    folder = Path(folder)
    os.environ["DOCVERS_DB"] = str(folder / "synthetic.sqlite3")
    import store
    from app import app
    from desktop.bridge import open_worksheet, register, save_file, save_worksheet, view
    from workbook import read_workbook

    def register_version(path):
        doc = register(str(path), "Synthetic workbook")
        with store.database(readonly=True) as db:
            return doc, store.find_document(db, doc)["current_id"]

    store.initialize()
    original = fixture()
    source = folder / "input.xlsx"
    source.write_bytes(original)
    doc, base = register_version(source)
    assert cell_values(open_worksheet(doc, base)[0]) == [
        ["3", None], ["old", None], ["6", "A1*2"]
    ]

    edits = [
        {"sheet": "Inputs", "cell": "A1", "value_kind": "number", "value": "7"},
        {"sheet": "Inputs", "cell": "B1", "value_kind": "text", "value": "=LITERAL"},
    ]
    saved = save_worksheet(doc, "main", base, edits)["id"]
    assert cell_values(view(doc, [base, saved])["books"][1][0]) == EXPECTED
    response = app.test_client().get(f"/documents/{doc}/versions/{saved}/workbook")
    assert response.status_code == 200
    assert cell_values(response.json["sheets"][0]) == EXPECTED

    output = folder / "saved.xlsx"
    assert save_file(doc, saved, output, "xlsx") == "xlsx"
    product = output.read_bytes()
    sheets = open_worksheet(*register_version(output))
    assert cell_values(sheets[0]) == EXPECTED
    assert sheets[1]["cells"]["A1"][:2] == ["keep", None]
    assert inspect(original, product) == ({WORKBOOK, SHEET}, "1", "preserve")

    with EditableDocument.from_bytes(original, "xlsx") as book:
        book.set_cell(0, "A1", 7)
        book.set_cell(0, "B1", "=LITERAL")
        candidate = book.to_bytes()
    sheets = read_workbook("xlsx", candidate, for_edit=True)
    assert cell_values(sheets[0]) == EXPECTED
    assert sheets[1]["cells"]["A1"][:2] == ["keep", None]
    assert inspect(original, candidate) == ({MANIFEST, SHEET}, "0", None)
    with Document.from_bytes(candidate, "xlsx") as book:
        html = book.to_html()
        assert all(f"<p>{value}</p>" in html for value in ("7", "=LITERAL", "6", "keep"))

print("GitDoc and office_oxide 0.1.17 XLSX baseline: PASS")
PY
```
