# office_oxide 사용 범위와 BetterOffice 채택 가능성

GitDoc 기준은 `aa62bb63ead95070152c7dd6da65b693f8604c4d`다. **office_oxide 0.1.17을 기존 경로에 유지하고 BetterOffice는 제품 연결 대상에서 제외한다.** BetterOffice의 Python 패키지에서 입력 파일 없이 빈 DOCX와 한 시트짜리 XLSX를 만드는 공개 API를 확인하지 못했다. 배포에 포함될 Rust 의존성과 폰트 고지도 고정 배포물 전체에 대해 확인되지 않았다.

## 비교 기준과 배포 방식

- GitDoc은 `requirements.txt:12`에서 `office-oxide==0.1.17`을 버전 고정한다. 휠 해시는 고정하지 않는다. `desktop/native/Cargo.lock`에 이 크레이트는 없다. macOS ARM64와 Windows x64 설치본은 각각 `packaging/macos.sh:90`과 `packaging/windows.ps1:68`에서 번들 CPython 3.12.16에 Python 의존성을 설치한다. GitDoc의 MIT 조건에 더해 동봉된 바이너리와 데이터의 개별 재배포 조건이 적용된다. [GitDoc 라이선스](../LICENSE)
- office_oxide는 PyPI **0.1.17**과 상류 `v0.1.17`을 비교 기준으로 잡았다. PyPI 파일 해시는 공개되어 있고 이 릴리스의 빌드 출처 증명은 게시되지 않았다. [PyPI 0.1.17](https://pypi.org/project/office-oxide/0.1.17/) · [v0.1.17 릴리스](https://github.com/yfedoseev/office_oxide/releases/tag/v0.1.17)
- BetterOffice는 현재 GitDoc 서비스와 같은 Python 연결 경로를 기준으로 잡았다. DOCX는 확인 가능한 배포본 **betteroffice-docx 0.2.2**의 PyPI attestation 커밋 `d74cc5d05b43791f960bf1868d57094a6926db19`, XLSX·PPTX는 **betteroffice-xlsx 0.3.0 / betteroffice-pptx 0.3.0**의 커밋 `950880f454df9df20246e394ae5f0b70eb17b2f1`로 고정했다. 포맷별로 출처가 확인된 휠을 선택했다. 문서의 최신 API가 이전 배포본에 있다는 가정은 하지 않았다. [공식 저장소](https://github.com/openooxml/betteroffice) · [DOCX 0.2.2](https://pypi.org/project/betteroffice-docx/0.2.2/) · [XLSX 0.3.0](https://pypi.org/project/betteroffice-xlsx/0.3.0/) · [PPTX 0.3.0](https://pypi.org/project/betteroffice-pptx/0.3.0/)

## 기능별 비교

**문서상 지원**은 고정 버전의 문서나 소스에서 확인한 기능이다. **실행 확인**은 이 작업에서 해당 OS로 API를 호출하고 산출물을 검사한 결과다. **미검증**은 증거가 부족하거나 실행하지 않은 경우다.

| 기능 | GitDoc 호출 위치와 담당 코드 | office_oxide 0.1.17 | BetterOffice 고정 배포본 |
| --- | --- | --- | --- |
| 읽기 | `extract.py:98`에서 OOXML 텍스트를 읽고 `editing.py:582`에서 편집 블록을 읽는다. | `Document.open/plain_text`는 제품 경로에서 미사용. 합성 DOCX 읽기 실행 확인. | `Document.open/paragraphs`, `Workbook.open/read_cells`, `Presentation.open/slide` 문서상 지원. |
| DOCX 새 문서 생성 | `blank_documents.py:94–110`에서 빈 Markdown으로 생성한 뒤 GitDoc이 `w:p`와, 없는 경우 A4 `w:sectPr`를 보충한다. | `create_from_markdown(markdown, "docx", path)` 실행 확인. | 고정 Python 배포 문서는 기존 바이트 또는 경로를 여는 `Document.open/open_path`와 저장을 설명한다. 빈 문서 생성 API 미검증. |
| XLSX 새 문서 생성 | `blank_documents.py:111–114`에서 빈 `Sheet1`을 만든다. `blank_documents.py:74–87`의 파생 포맷도 기본 포맷 생성을 재사용한다. | `XlsxWriter()`, `add_sheet`, `to_bytes` 실행 확인. | `Workbook.open/open_path` 후 편집·저장은 문서상 지원. 입력 없이 워크북과 첫 시트를 생성하는 API 미검증. |
| DOCX·PPTX 찾기·바꾸기 | `editing.py:1312 → 558–579 → 197–216`. 원본 형식이 변환 대상인 경우 `editing.py:1294–1300`에서 편집 대상 포맷으로 정규화한다. GitDoc이 먼저 XML을 편집하고 치환 개수와 변경 파트의 C14N 결과가 모두 같을 때만 후보 XML을 채택한다. | `EditableDocument.from_bytes/replace_text/to_bytes/close` 실행 확인. 처리 예외는 `OfficeOxideError` 등을 통해 기존 XML 결과로 복귀한다. | DOCX `Document.replace_text(para_id, text)`는 단일 런 단락 전체 교체를 지원한다. PPTX `Presentation.find_text/apply_edits`는 스토리 범위 치환을 지원한다. 문서 전체 치환 개수와 기존 서식 보존을 포함한 호출 계약의 동등성 미검증. |
| 단락·서식·셀 편집 | `editing.py:1303`의 `replace_office_blocks`, `editing.py:1324`의 `update_cells`가 처리한다. | 제품 미사용. | XLSX `Workbook.apply_edits`의 값·서식 편집, PPTX `Presentation.format_text` 문서상 지원. GitDoc의 블록 편집과의 동등성 미검증. |
| 조판 | `preview.py:211–245`의 Office→PDF 변환과 별도 데스크톱 편집 경로가 사용된다. | 제품 호출 없음. `Document.to_html`은 HTML 내보내기이며 페이지 조판 API 미검증. | DOCX `Document.layout`은 측정된 입력을 받아 페이지와 display list를 생성한다. PPTX `Presentation.render_slide`는 display list를 생성한다. XLSX PNG API는 내부 그리드 배치를 사용한다. 문서상 지원. |
| 렌더 | `document_render.py:143`, `preview.py:355–412`에서 PDFium 또는 Poppler로 이미지를 만든다. | 제품 호출 없음. 페이지 래스터 API 미검증. | `Document.render_png`, `Workbook.render_png`, `Presentation.render_png` 문서상 지원. DOCX 0.2.2는 레이아웃과 필요한 폰트 등록을 요구한다. |
| 저장과 다시 열기 | `editing.py:78`과 `editing.py:579`에서 최종 ZIP을 재작성하고 `workflow.py:41`과 `store.py:371`에서 버전을 저장한다. | `to_bytes`는 임시 후보 ZIP 직렬화에 쓰인다. macOS에서 DOCX·PPTX 후보 ZIP의 CRC와 수정 XML을 확인했다. 최종 버전 저장은 GitDoc이 담당한다. | `Document.save/save_path`, `Workbook.save/save_path`, `Presentation.save/save_path` 문서상 지원. 실제 GitDoc 보존 조건은 미검증. |
| 빌드 요건 | 두 패키징 스크립트 모두 번들 CPython으로 `pip install`을 호출한다. | 공개 휠은 CPython 3.10+ abi3, macOS ARM64/x86-64와 Windows x64를 제공한다. 소스 빌드는 Rust 1.88 이상과 PyO3/Maturin 경로다. [PyPI 파일](https://pypi.org/project/office-oxide/0.1.17/#files) · [Cargo.toml](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/Cargo.toml) | 공개 휠은 CPython 3.9+ abi3, macOS ARM64/x86-64와 Windows x64를 제공한다. 고정 XLSX 소스는 Maturin `>=1.7,<2.0`과 PyO3 extension을 사용한다. 고정 배포본 각각의 소스 빌드 툴체인과 결과는 미검증. [XLSX 빌드 설정](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/bindings/python-xlsx/pyproject.toml) |
| 유지보수 | 제품은 버전을 명시적으로 올려 배포한다. | 2026-11-11 릴리스는 파서 자원 한도 수정과 합성 회귀 테스트를 기록했다. 직전 0.1.16은 2026-10-30에 배포됐다. [릴리스 노트](https://github.com/yfedoseev/office_oxide/releases/tag/v0.1.17) · [배포 이력](https://pypi.org/project/office-oxide/0.1.17/#history) | DOCX 0.2.2는 2026-10-27, XLSX·PPTX 0.3.0은 2026-11-25에 배포됐다. PyPI attestation이 각 산출물을 커밋과 발행 워크플로에 연결한다. PPTX는 마이너 변경 시 API 변경 가능성을 밝힌다. [GitHub 릴리스](https://github.com/openooxml/betteroffice/releases) · [PPTX 변경 이력](https://pypi.org/project/betteroffice-pptx/0.3.0/#history) |
| 라이선스 | MIT 앱과 후보 휠을 같은 데스크톱 설치본에 포함하는 조건으로 평가했다. | MIT 또는 Apache-2.0. 기존 macOS ARM64 아티팩트의 내부 SBOM과 고지를 확인했다. Windows 휠 자체의 SBOM은 미검증. | 고정 패키지의 Apache-2.0은 고지 보존 조건으로 동봉할 수 있다. Rust 의존성 및 고정 폰트 휠 전체의 고지는 미검증. |

## 라이선스 확인과 판단

- **office_oxide macOS ARM64**. 기존 로컬 캐시에서 `cp310-abi3-macosx_11_0_arm64`의 `METADATA`, `licenses/{LICENSE-MIT,LICENSE-APACHE,NOTICE}`, `sboms/office_oxide.cyclonedx.json`을 import 전에 확인했다. `Requires-Dist`는 없으며 SBOM은 Rust 구성요소 52개를 열거한다. `atoi_simd`, `flate2`, `serde`, `serde_json`, `thiserror`, `log`, `fast-float2` 및 PyO3 계열은 MIT/Apache-2.0 선택형이다. `quick-xml`과 `zip`은 MIT, `memchr`는 Unlicense 또는 MIT, `zlib-rs`는 Zlib, `zopfli`는 Apache-2.0이다. 별도 조건은 `encoding_rs`의 BSD-3-Clause, `unicode-ident`의 Unicode-3.0, `target-lexicon`의 LLVM 예외가 붙은 Apache-2.0, `constant_time_eq`의 CC0-1.0/MIT-0/Apache-2.0 선택권이다. SBOM에 표시된 조건은 해당 휠을 MIT 앱과 함께 배포하는 방식과 양립한다. MIT 저작권·허가문, BSD 바이너리 재배포 고지, Unicode·Zlib 조건과 적용되는 Apache 라이선스·NOTICE를 패키지에서 확인할 수 있어야 한다. 설치본 전체의 의존성별 고지 보존은 이번 범위에서 확인하지 않았다. GitHub 태그의 Cargo 잠금은 빌드 참고 자료이며 PyPI 휠의 의존성 출처는 휠 SBOM을 기준으로 판단했다. [상류 MIT](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/LICENSE-MIT) · [상류 Apache](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/LICENSE-APACHE) · [상류 NOTICE](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/NOTICE) · [상류 Cargo.lock](https://raw.githubusercontent.com/yfedoseev/office_oxide/v0.1.17/Cargo.lock)
- **BetterOffice**. Apache-2.0 §4에 따라 라이선스를 동봉하고 적용되는 NOTICE를 유지하며, 소스를 수정해 배포하면 변경 표시를 남겨야 한다. 고정 XLSX 설정은 `betteroffice-fonts-latin`, `-intl`, `-cjk` 각 **0.4.2**를 필수 의존성으로 지정하며 Carlito(OFL), Zstandard(BSD-3-Clause), wuff(MIT) 고지 파일도 명시한다. OFL 폰트는 저작권·라이선스를 유지해 앱과 함께 묶을 수 있고, 폰트만 판매하거나 수정 폰트에 예약 이름을 쓸 때는 별도 제한이 적용된다. 폰트 휠 3종의 파일별 원문, 고정 DOCX·PPTX의 의존성 잠금과 Rust 전이 구성요소별 라이선스를 대조할 근거가 부족해 호환성 판정을 보류했다. 후보 코드나 휠을 가져오거나 실행하지 않았다. [XLSX 배포 설정](https://raw.githubusercontent.com/openooxml/betteroffice/950880f454df9df20246e394ae5f0b70eb17b2f1/bindings/python-xlsx/pyproject.toml) · [폰트 구성](https://docs.betteroffice.dev/docs/fonts) · [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) · [OFL 1.1](https://openfontlicense.org/open-font-license-official-text/)

## OS별 검증 증거

| 후보 · 환경 | 빌드 또는 설치 증거 | 읽기 · 생성 · 편집 · 저장 | 조판 · 렌더 |
| --- | --- | --- | --- |
| office_oxide · macOS ARM64 | macOS 27.2.1 / CPython 3.12.14. 캐시된 휠의 `RECORD` SHA-256과 크기를 검증한 후 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="<wheel-cache>" <python3.12> -`로 로드. 소스 빌드와 설치 패키지 빌드는 미검증. | **실행 확인**. DOCX 빈 문서·문단 생성 및 읽기, XLSX 한 시트 생성 및 셀 기록, DOCX·PPTX 치환 후 OOXML 검사. | 미검증. |
| office_oxide · Windows x64 | PyPI에 `cp310-abi3-win_amd64` 게시. Windows 러너와 휠 SBOM에 접근할 수 없어 빌드·설치는 미검증. | 모든 API 실행 미검증. 위 비교표의 동일 버전 문서 근거만 확인했다. | 미검증. |
| BetterOffice · macOS ARM64 / Windows x64 | 두 OS 공개 휠 확인. 고정 배포물의 라이선스 확인이 완료되지 않아 로컬 빌드·설치 미검증. | 두 OS 모두 실행 미검증. 문서상 지원 기능은 위 비교표에 기록했다. | 두 OS 모두 실행 미검증. |

합성 입력은 `GitDoc ALPHA 한 문단` 한 줄을 사용했다. DOCX 생성 후 해당 문단을 읽었고, DOCX·PPTX에서 `ALPHA → BETA` 교체 건수가 각각 1인지 확인한 뒤 결과를 저장 바이트로 다시 열었다. 모든 표본에서 ZIP CRC를 검사했다.

| 산출물 | macOS 출력 |
| --- | --- |
| 빈 DOCX / 문단 DOCX | 2,597 / 2,649 bytes. `word/document.xml` 텍스트 없음 / `GitDoc ALPHA 한 문단`. `Document.open().plain_text()`도 원문 반환. |
| 수정 DOCX | 2,649 bytes. `word/document.xml`에 `GitDoc BETA 한 문단`. |
| 빈 XLSX / 문구 XLSX | 2,331 / 2,408 bytes. 워크북에 `Sheet1` 하나. `xl/worksheets/sheet1.xml`에서 셀 없음 / `A1`에 원문 확인. |
| 수정 PPTX | 5,314 bytes. `ppt/slides/slide1.xml`에 `GitDoc BETA 한 문단`. |

아래 검사는 검토를 마친 휠이 있는 환경에서 Python 3.12로 재현할 수 있다.

```python
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

from office_oxide import Document, EditableDocument, PptxWriter, XlsxWriter, create_from_markdown, version

text = "GitDoc ALPHA 한 문단"
edited_text = "GitDoc BETA 한 문단"
word_part = "word/document.xml"
sheet_part = "xl/worksheets/sheet1.xml"

def xml(data, part):
    with ZipFile(BytesIO(data)) as package:
        assert package.testzip() is None
        return ElementTree.fromstring(package.read(part))

def texts(root):
    return [node.text for node in root.findall(".//{*}t")]

def replace(data, extension):
    document = EditableDocument.from_bytes(data, extension)
    try:
        assert document.replace_text("ALPHA", "BETA") == 1
        return document.to_bytes()
    finally:
        document.close()

assert version() == "0.1.17"
with TemporaryDirectory() as directory:
    path = Path(directory) / "sample.docx"
    create_from_markdown("", "docx", str(path))
    assert texts(xml(path.read_bytes(), word_part)) == []
    create_from_markdown(text, "docx", str(path))
    data = path.read_bytes()
    assert texts(xml(data, word_part)) == [text]
    with Document.open(path) as document:
        assert document.plain_text().strip() == text
    assert texts(xml(replace(data, "docx"), word_part)) == [edited_text]

book = XlsxWriter()
sheet = book.add_sheet("Sheet1")
data = book.to_bytes()
assert [node.get("name") for node in xml(data, "xl/workbook.xml").findall(".//{*}sheet")] == ["Sheet1"]
assert xml(data, sheet_part).find(".//{*}c") is None
book.set_cell(sheet, 0, 0, text)
data = book.to_bytes()
assert xml(data, sheet_part).find(".//{*}c[@r='A1']") is not None
with ZipFile(BytesIO(data)) as package:
    text_part = "xl/sharedStrings.xml" if "xl/sharedStrings.xml" in package.namelist() else sheet_part
assert texts(xml(data, text_part)) == [text]

slides = PptxWriter()
slide = slides.add_slide()
slides.add_slide_text(slide, text)
assert texts(xml(replace(slides.to_bytes(), "pptx"), "ppt/slides/slide1.xml")) == [edited_text]
print("office_oxide 0.1.17 synthetic DOCX, XLSX, PPTX: PASS")
```

같은 macOS에서 작업 트리의 임시 SQLite를 사용하는 GitDoc 테스트 3개도 통과했다. 빈 DOCX·XLSX 생성 및 저장 후 조회, 빈 XLSX 첫 편집의 버전 저장, DOCX·PPTX 및 매크로 파생 포맷의 혼합 서식 블록 편집 후 내보내기·재등록을 확인했다.

```sh
# 저장소 테스트. 각 테스트는 임시 SQLite DB를 사용한다.
python -m unittest discover -s tests -p test_blank_documents.py -k test_both_entry_points_create_real_empty_documents
python -m unittest discover -s tests -p test_blank_documents.py -k test_first_content_edit_uses_the_normal_version_workflow
python -m unittest discover -s tests -p test_office_text_edit_data_preservation.py -k test_documents_and_slides_keep_the_other_block_and_run_styles
```

Windows에서는 해당 휠의 SBOM과 고지를 먼저 대조한 후 CPython 3.12 x64 격리 환경에서 `python -m pip install --only-binary=:all: office-oxide==0.1.17`로 설치하고 같은 합성 검사를 실행할 수 있다. 설치본 조립 경로는 macOS `sh packaging/macos.sh --assemble-only`, Windows `.\packaging\windows.ps1`이다. 이 명령들의 성공 기록은 이번 작업의 실행 증거에 포함되지 않는다.

## DOCX 편집·렌더 활성화 판정

작업 기준은 `2720737`이다. 1번 계측과 4번 대조군의 1쪽 합성 DOCX에서 단일 런 본문 문단을 첫 후보로 선택했다. 4번 실험 기록(`01de780:docs/docx-writer-preview-experiment.ko.md`)에서 단일 런 문단 6개가 있는 이 문서의 기존 변환은 2표본 합계 8건, 입력에서 확정 PNG 디코드까지 p50 26,702.5ms, p95 35,969.1ms였다. LibreOffice 세션 재사용과 미리보기 병합을 함께 적용하면 6건, p50 824.7ms, p95 862.2ms였다. 이 수치는 별도 빌드의 헤드리스 대조군 기록이다.

| 문서·환경 | 판정 근거 | 편집·렌더 경로 |
| --- | --- | --- |
| 1쪽 단일 런 DOCX · macOS 27.2.1 ARM64 / CPython 3.12.14 | 검사 환경에 BetterOffice DOCX 0.2.2 휠이 없었다. 단일 런 교체, 동일 글꼴 등록, 조판·PNG와 페이지 넘침 판정은 미검증이다. | 기존 DOCX 캔버스와 LibreOffice |
| 같은 유형 · Windows x64 및 기타 환경 | 실행 검증과 실측 기록이 없다. | 기존 DOCX 캔버스와 LibreOffice |
| 페이지 나눔, 표·그림·머리글, 스타일·주석, 변경 추적 등 복합 DOCX 및 다른 형식 | 기능별 지원과 폴백 시 편집 상태 보존은 미검증이다. | 형식별 기존 경로 |

검증을 충족한 유형·환경이 없어 제품 연결과 활성화를 보류했다. 2번에서 실행으로 확인한 `office_oxide` 치환 API에는 이 작업에 필요한 페이지 조판·래스터 계약이 확인되지 않았다. 현재 DOCX 진입점인 `CanvasSession.open/page`는 `PagedEditor`에서 PDF의 페이지 크기와 텍스트 위치를 이용해 편집 대상을 매핑한다. Rust 경로 연결에는 같은 편집 대상 좌표를 제공하고, 경계에서 현재 문서 바이트·커서·선택·Undo/Redo를 이어받는 동작의 검증이 필요하다. 기존 저장 경로는 `CanvasSession.save`다.

합성 SQLite로 3번의 회귀(`cdd9c57:tests/test_office_word_fidelity.py`)와 작업 트리의 DOCX 선택·DOCM 편집·Office 내용 보존 검사를 실행했다. 기본 설정에서 구조·저장 관련 테스트 14개가 통과했고 렌더 테스트 4개는 건너뛰었다. 같은 진입점에서 3번의 단순 문단 문서를 실제로 열었을 때 중첩 `sandbox-exec`가 종료 코드 71을 반환했다. 첫 변환 시도 1건이 실패해 확정 프레임 표본을 얻지 못했다.

3번의 문서화된 합성 테스트 설정(`GITDOC_WORD_QA_RENDER=1 GITDOC_DOCX_TEST_DIRECT_RENDER=1 SAL_USE_VCLPLUGIN=svp`)에서는 회귀 테스트 4개가 모두 통과했다. 기존 LibreOffice와 PDFium으로 DOCX 7개 사례 및 DOCM의 보호 영역·편집 대상·원문 구조, Undo/Redo와 저장 후 재열기를 검사했다. Rust 선택, 경계 폴백, 동일 조건의 변환 횟수 차이와 확정 프레임 p50·p95는 미측정이다.

같은 유형·환경을 다시 판정하려면 고정 휠의 SHA-256, OS·아키텍처, 입력 DOCX, 글꼴, 실행 명령, 편집 전후 DOCX·PNG 및 페이지 수를 남긴다. 실제 캔버스에서 Rust 경로 선택과 페이지 경계 폴백을 관측하고 보호 영역, 편집 대상, 원문 구조, 저장 후 재열기, Undo/Redo를 검사한다. 같은 빌드·문서·폰트에서 1번 계측과 3번 회귀를 반복하고 4번 대조군의 변환 횟수와 확정 프레임 지연을 비교한다. 회귀 통과와 화면 확정 프레임 p50 ≤ 300ms, p95 ≤ 500ms를 모두 확인한 조합이 활성화 대상이다.
