# GitDoc 출시 QA

[기능 목록](catalog.json)은 `origin/main`의 `e7a0b531187f42df0ee5d3e9835b5f84856f7948`을 기준으로 작성했다. 보조 소스 인벤토리를 읽고 한국어 README, 실제 조작 지침, 편집기 동등성 문서, Python의 실제 등록 목록과 Rust의 메뉴·형식 분기를 대조했다. DOC 검토와 호환 저장 케이스에는 PR #77의 병합 커밋 `f090f00473442ddb608347e18466b67b59f1c225`을 반영했다. Flask의 정적 파일 경로와 자동 HEAD·OPTIONS는 웹 기능 경로 집계에서 제외했다. 총 59개 케이스의 설치본 실행 상태는 `unverified`로 기록했다. 외부 Hub는 별도 저장소·권한을 사용하는 `external.hub.collaboration`에 기록했다. [한국어 README](../../README.ko.md) · [실제 조작 지침](../../docs/desktop-interaction-qa.md) · [편집기 동등성 문서](../../docs/editor-feature-parity.md)

## 기능 목록 읽기

- `cases`에는 안정적인 기능 ID, 진입점·플랫폼·형식, 합성 픽스처, 절차, 변경 대상의 기대값, 보존할 인접 데이터와 원본, 증거, 자동화 상태가 있다. 여러 단계가 있는 케이스는 지원 형식과 조건을 바꿔 반복한다.
- `format_profiles`는 등록 확장자 17개별 빈 문서 생성, 빈 문서 직후 캔버스 진입, 직접 편집 서비스 및 내보내기 형식을 기록한다. DOC는 등록과 캔버스 편집을 지원하며 빈 문서 생성은 제공하지 않는다. ODT는 본문 편집 폼을 사용한다. `requires_edit_converter`는 해당 형식 편집에 사용하는 변환기를 뜻한다. 예를 들어 ODT 편집은 원래 형식에서 처리하며 페이지 미리보기와 PDF 내보내기에 LibreOffice가 필요하다.
- `coverage`는 실제 Flask 경로, MCP 도구, 데스크톱 브리지 작업, CLI 하위 명령을 해당 케이스에 연결한다. `ui_mappings`는 형식에 따라 노출되는 대표 Rust 리본 명령과 소스 위치를 기록한다.
- `release_required`는 현재 공통 게이트의 필수 케이스다. `source_regression`은 연결된 소스 회귀가 있으나 설치본 절차는 미확인인 케이스다. `manual`은 목록에 명시한 절차를 실행해야 하는 케이스다. 두 상태 모두 케이스별 담당 역할과 자동화 후속 작업을 `backlog`에 기록했다.

빠른 검사에서는 Flask의 문서 목록 조회를 더블로 교체한 상태에서 Flask와 MCP의 등록 집합, 브리지 작업, CLI 명령, 실행 코드의 확장자 및 대표 Rust 매핑을 대조한다. 출시 게이트의 실패 조건도 합성 픽스처로 검증한다.

```sh
python -B -m qa.engine_contracts.product_tests -- discover -s qa/release -p 'test_*.py'
```

기능을 바꾸는 PR에서는 같은 변경에 해당 케이스와 테스트를 갱신한다. 신규 기능에는 안정적인 ID를 부여하고, 기존 동작을 확장하는 경우 포맷·조건·실패 케이스를 함께 기록한다.

## Word 변경 추적과 DOC 호환 저장

- 데스크톱 검토 탭에서 DOC와 DOCX의 본문 및 본문 표 일반 텍스트 삽입·삭제를 기록한다. DOC는 추적 설정을 바이너리에 저장하고, DOCX의 켜기·끄기는 편집 세션 설정이다. DOC에서 추적 중 기존 변경 표시나 필드를 가로지르는 입력과 서식·구조 편집은 제한된다.
- DOC·DOCX·DOCM의 **변경 추적 검토**는 브랜치 확정본의 지원 텍스트 삽입·삭제만 한 항목씩 수락하거나 거절한다. 캔버스에 저장할 변경이 있으면 먼저 저장하고, 작업 공간 정책상 필요한 경우 수정안을 승인한다. 다음 변경 번호는 새 확정본에서 다시 조회한다. DOCM은 기존 변경 검토를 제공하며 재열기에서 VBA 파트를 대조한다.
- MCP의 `list_docx_tracked_changes`는 DOC·DOCX·DOCM의 지정 버전에서 지원 변경을 읽는다. `edit_revision`의 `resolve_docx_tracked_change`는 DOCX·DOCM에 제공되며 DOC 요청은 형식 검사에서 거부된다. DOC의 수락·거절은 데스크톱 경로로 검증한다.
- DOC 호환 저장은 Word 97–2003 바이너리와 대응 OLE 테이블 스트림을 확인한다. 추적을 끈 상태에서 보호되지 않은 `FORMTEXT`의 표시값을 편집하고, 재열어 가져오기에서 인식된 양식 값과 필드 메타데이터, 지원 변경 표시, 인접 본문과 참조를 비교한다. 체크박스·드롭다운은 변환기가 인식한 필드의 보존 범위에 해당하며, UI 값 조작 검증은 `FORMTEXT`에 한정한다. 활성 편집·쓰기 보호는 편집을 차단하고, 인식된 복합 변경 표시나 재열기 불일치는 저장을 중단한다. [DOC 검토·호환 저장 근거](../../docs/doc-review-compatibility.ko.md)

## 데스크톱 스프레드시트 셀 편집

그래프 배정 워크트리의 HEAD와 로컬 `origin/main`은 `8d2f6e267c71d3a17c3660fc1269ce219aeccc87`로 일치했다. 원격 조회는 GitHub DNS 오류로 차단됐다. Microsoft가 문서화한 이름 상자 위치, 머리글·Shift 범위 선택, 편집 중 방향키, Enter·Tab·Esc 동작을 참조했다. GitDoc의 테마, 선택 색과 버튼을 적용했다. [셀 편집](https://support.microsoft.com/en-gb/excel/edit-cell-contents) · [셀·행·열 선택](https://support.microsoft.com/en-us/excel/get-started/select-cell-contents-in-excel) · [이름 상자](https://support.microsoft.com/en-us/excel/select-specific-cells-or-ranges-in-excel) · [키보드 단축키](https://support.microsoft.com/en-us/accessibility/excel/keyboard-shortcuts-in-excel)

| 기능 | XLSX·XLSM | XLS·ODS | CSV·TSV |
| --- | --- | --- | --- |
| 하단 시트 탭, 행·열 머리글, 이름 상자 | 구현. 셀·연속 주소 범위 이동, 행·열 전체 선택 | 동일. XLS는 A1~IV65536 | 동일한 조작. 데이터 시트 하나 |
| 수식 입력줄, 더블클릭·F2, Enter·Tab·방향키·Shift 범위 | 구현. 텍스트·숫자·수식과 지우기 | 변환된 수식·값 사용 | 수식 입력줄에서 텍스트 필드 편집. 입력·붙여넣기의 등호도 텍스트 |
| 선택에 따른 홈, 복사·붙여넣기·지우기·실행 취소·다시 실행 | 붙여넣기는 텍스트. 붙여넣기 또는 지우기를 한 단계로 취소하거나 다시 실행 | 동일 | 동일. 원본 인코딩과 행 순서 유지 |
| 같은 확장자로 수정안 저장 및 재열기 | 변경 셀만 반영. 인접 수식·시트 및 XLSM VBA ZIP 파트 유지 | LibreOffice 왕복 변환. XLS VBA 및 ODS 스크립트·서명이 감지되면 편집 제한. 고급 서식·변환 호환성 별도 검증 | CSV·TSV 구분자와 기존 필드의 텍스트를 보존. 편집 후 레코드 인용·개행은 다시 직렬화 |
| 제한 및 후속 | 서식 편집, 정의된 이름, 수식 상대 참조 붙여넣기와 자체 수식 재계산은 후속. 보호 시트, 병합 내부, 공유·배열 수식 범위는 편집 제한 | 동일. 복합 수식 및 워크북 구조 변환 회귀 검증 추가 | 셀 수 제한 적용. 다른 시트 및 수식 형식은 해당 없음 |

복사·붙여넣기·비우기는 한 번에 최대 1,000개 셀까지 적용하며 수정안 한 건에도 최대 1,000개 셀을 저장한다. 원본 확정본의 데이터를 유지하고 저장 전에 편집을 취소할 수 있다.

- `tests/test_worksheet_desktop.py`는 격리 SQLite에서 데스크톱 브리지의 저장·내보내기·재열기 절차, 인접 수식과 추가 시트, XLSM의 합성 VBA 바이트, CSV·TSV 필드 및 행 순서를 확인한다.
- `tests/test_additional_formats.py`는 DOCM·XLSM·PPTM의 원래 형식 저장·재등록과 VBA·서명 파트 보존을 대조한다. `macro_status`의 구조 상태와 남은 암호학 검증 범위는 [F373–F381 기능표](../../docs/qa/file-roundtrip-macros.ko.md)에 기록한다.
- Rust의 `worksheet::tests`는 폭 500px의 egui 프레임에 키와 클립보드 이벤트를 보내 조작과 포커스 이동을 검증한다. 설치본의 OS 클립보드·보조 기술·실제 키 이벤트 경로는 별도 확인이 필요하다.
- XLSX·XLSM의 숨김 시트, 보호 영역, VBA 보존과 경로별 판정은 [숨김 시트 및 XLSM 왕복](xlsx-hidden-sheet-roundtrip.ko.md)에 기록한다.
- 이 환경에서 Excel 합성 파일의 새 인스턴스 실행은 macOS Launch Services 오류 `-10827`로 차단됐다. 격리 LibreOffice 변환도 중첩 `sandbox-exec`의 `sandbox_apply: Operation not permitted`로 차단됐다. 별도 번들 ID의 GitDoc QA 빌드는 GUI 도구에서 `Computer Use was not approved to use GitDoc Worksheet QA`로 거절됐다. 직접 실행한 시험 PID 종료를 확인했다. 설치형 앱에서 동작 관찰 및 XLS·ODS 실제 저장·재열기는 설치 QA로 남긴다.

## 후보 빌드와 격리 리허설

태그 빌드에 연결된 `release-assets-ready`는 기존 패키지 스모크와 업데이트 회귀에 추가로 두 플랫폼의 설치 QA 결과를 검사한다. GitHub Actions의 설치본 빌드와 설치 QA는 `v*` 태그를 푸시할 때만 실행된다. 격리된 로컬 설치본은 `installed.py run --mode rehearsal`로 시험할 수 있다. 모드, 서명 정책, 워크플로 참조, 실행·시도 번호, 패키지 아티팩트 ID, 커밋, 버전, 파일명과 SHA-256이 결과와 일치해야 한다. 부분 재실행에서 이전 빌드 시도의 패키지 또는 보고서가 남아 있으면 전체 작업을 새 시도에서 함께 실행해야 한다.

macOS 후보는 Developer ID 서명 및 스테이플 결과를 검증한 DMG에서 앱을 복사한다. Windows 후보는 현재 출시 정책의 unsigned Inno Setup EXE를 격리된 Actions 실행기에서 설치한다. 앱 버전과 내장 Python·엔진 경로를 확인하고 Windows 테스트 설치를 제거한다. 각 플랫폼에 다음 다섯 케이스가 있어야 한다.

| ID | 필요한 관찰 |
| --- | --- |
| `install.identity` | 서명 정책, 실제 설치 버전과 번들 실행 경로 |
| `desktop.docx.selection-save-reopen` | 실제 창 조작, 선택 서식 저장, 재열기, 인접 텍스트와 기준본 보존 |
| `web.docx.compare-saved` | 동일 DB와 동일 문서·버전 ID의 브라우저 비교 화면과 링크 |
| `mcp.stdio.edit-reopen` | 내장 Python의 실제 stdio 도구 열거, 편집·재조회 및 잘못된 요청 거부 |
| `web.viewer.print` | 설치본의 PDF·HWP·XLSX 인쇄, 원본 용지 크기 저장, PDF 비교 버전 선택, `/print-dialog.pdf` 응답의 쪽수·텍스트·용지 범위, HWP 비교 스크롤 |

설치본 작업은 [드라이버·증거 계약](CONTRACT.ko.md)을 사용한다. 드라이버나 대화형 세션이 없으면 환경 차단을 기록한다. 결과 누락·중복·실패·차단·오래된 결과, OS·커밋·해시 불일치, 비어 있거나 바뀐 증거는 게이트를 실패시킨다. [의도적 차단 픽스처](fixtures/blocked-case.json)는 단위 검사 전용이며 결과 아티팩트로 제출하지 않는다.

이 작업 트리에서는 공통 설치·결과 검증 코드와 후보 워크플로를 검증했다. 양쪽 설치본의 실제 GUI·웹·stdio 케이스는 해당 역할의 드라이버와 후보 환경에서 실행해야 한다. 기존 배포 그래프의 설치 편집 보고서 검사도 계속 적용된다.

## 자동화 후속 작업

아래 그룹의 케이스마다 `catalog.json`의 `backlog`에 담당 역할과 구체적인 진입점을 기록했다. 같은 플랫폼에서 변경 대상과 보존 항목을 함께 검사할 수 있을 때 필요한 실행 결과를 게이트에 추가한다.

| 영역 | 다음 자동화 |
| --- | --- |
| 문서함·뷰어·이력 | 확장자별 등록·재열기, 링크·검색·비교 표시를 합성 DB에서 기록하고 서로 다른 문서의 이력을 대조한다. |
| 검토·브랜치·저장소 | 승인, 반려, 충돌 병합, 분리 거부, 복원·복구 경로에 버전 ID와 이전 원본 해시 단언을 추가한다. 압축 배치 중단과 재개 후 재구성 해시도 검사한다. |
| Word·한글·ODT | 실제 리본을 사용해 본문, 구조, 표·도형, 변경 추적을 편집한다. 같은 확장자로 다시 열어 인접 run, 개체와 VBA 파트를 대조한다. |
| 슬라이드·워크북·PDF | 원래 형식의 개체와 셀 주소를 대조한다. PDF는 선택된 페이지·문단·개체와 주변 렌더링을 각각 검사한다. |
| 내보내기·설정·업데이트 | 출력 파일 검증, 가상 프린터 취소, 모의 신고 및 에이전트 연결, 독립 시험 피드에서 설치·취소·복구를 자동화한다. |
| 외부 Hub | 독립 시험 저장소에서만 권한과 공동 편집·재접속을 실행하고 로컬 릴리스 결과와 별도로 기록한다. |

## 설치본 한글 문서 회귀

macOS arm64 DMG와 Windows x64 Inno 설치본 각각에서 `packaging/smoke-hangul.py <엔진 폴더> <설치 경로>`를 내장 Python으로 실행한다. 릴리스 워크플로도 실제 설치한 경로에서 이 스모크를 실행한다. 스모크는 새 테스트 프로필과 DB, 빈 PATH와 `DOCVERS_RHWP` 미설정 상태에서 설치된 도구의 절대 경로와 버전을 기록한다. 데스크톱 브리지를 통해 빈 HWP와 HWPX에 한글을 입력하고 같은 확장자로 저장한다. 저장 파일을 다시 등록해 편집하고 새 브리지 프로세스에서 두 저장본의 본문과 렌더를 확인한다. 웹 미리보기 경로에서 PNG 응답을 확인하고, 설치본의 MCP stdio에서 두 형식을 만든 뒤 새 연결에서 페이지를 렌더링한다.

실제 조작 검증은 깨끗한 테스트 계정이나 VM에서 한다. rhwp와 데이터 폴더의 `tools`가 없는 상태에서 후보를 설치하고 외부 네트워크를 끈다. macOS에서는 Finder에서 복사한 앱과 별도 테스트 피드의 Sparkle 교체 앱을 열어 확인한다. Developer ID 후보는 앱과 rhwp의 서명, DMG 스테이플, Gatekeeper, 현재 변환 샌드박스에서의 동작을 확인한다. Windows에서는 공백과 한글이 들어간 경로에 Inno 설치본을 설치하고 앱 로컬 Visual C++ DLL과 선택된 `rhwp.exe`를 확인한다.

- 두 형식에 **문서함 → ＋ 새 문서**로 들어가 한글을 입력하고 같은 확장자로 저장한다. 프로세스를 재시작해 본문과 렌더를 확인한다. 기존 한글 파일 등록, 편집, 동일 형식 저장과 재열기에도 반복한다.
- 설치본 내장 Python으로 MCP 서버를 stdio에서 실행한다. `create_blank_document`로 두 형식을 생성한 뒤 접속을 끊고 다시 연결해 문서 ID·버전 ID로 렌더링한다.
- 격리 설치 경로에 v0.1.9를 설치하고 `packaging/desktop-migration.py seed <이전 앱 엔진> <격리 작업 폴더> --previous-version 0.1.9`로 DB와 검토 설정을 준비한다. 후보로 덮어쓴 뒤 후보의 내장 Python으로 같은 인자를 쓰되 `verify` 모드와 후보의 엔진 경로를 지정한다.
- 설치 파일 SHA-256, OS와 아키텍처, 선택된 바이너리·버전, 조작 화면, 오류와 재열기 증거를 남긴다. 스모크와 테스트에 사용한 프로세스의 종료를 확인한다. [실제 조작 지침](../../docs/desktop-interaction-qa.md)

### 기준 커밋 a9836164 작업 트리 검증

| 대상 | 결과 |
| --- | --- |
| 공식 rhwp v0.9.0 | macOS와 Windows CLI 자산의 SHA-256을 대조했다. 두 아카이브의 원본 MIT 라이선스와 제3자 고지를 추출했다. 누락 자산, 변조 SHA-256과 잘못된 아키텍처를 거부했다. 도구 선택, 빈 문서 생성 및 설치 QA 검증기 회귀 검사 9개가 통과했다. |
| macOS arm64 | 번들 위치의 CLI가 빈 PATH 및 공백·한글 경로에서 scaffold, HWP 변환, 두 형식에 한글을 입력한 뒤 동일 형식으로 저장·재열기 및 PDF 렌더를 통과했다. ad-hoc 앱 및 CLI 서명을 검증했다. 기존 0.1.9 엔진으로 만든 합성 DB를 새로 스테이징한 엔진에서 열어 이력·검토 설정·기존 PDF 렌더를 확인했다. |
| macOS 설치본 | 복사한 ad-hoc 앱에서 번들 경로를 선택했다. 관리형 작업 환경이 `sandbox-exec`에 `Operation not permitted`를 반환해 스모크가 버전 확인에서 중단됐다. DMG 생성은 `hdiutil` 장치 오류로 중단됐다. 별도 진단용 복사본에서 변환기 래퍼 없이 브리지·웹·MCP 왕복을 확인했다. Finder·Sparkle·Developer ID·공증 및 실제 설치본 검증은 미완료다. |
| Windows x64 | PE32+ AMD64와 Visual C++ 런타임 import를 확인했다. Inno 설치, 실행, 덮어쓰기 및 GUI 검증은 Windows 러너에서 수행해야 한다. |

업스트림 패키지 워크플로는 공식 v0.1.9 설치 자산의 SHA-256을 확인한 뒤 동일 설치 경로에서 교체와 데이터 보존을 검사한다. 후보의 설치 파일 SHA-256, 번들 rhwp의 경로·버전 및 바이너리 확인 결과는 작업 로그에 남는다. 화면 조작과 네트워크를 끈 환경의 결과는 별도로 기록한다. [GitDoc v0.1.9 설치 자산 및 SHA-256](https://github.com/Jang-myoung-gyoon/gitdoc/releases/expanded_assets/v0.1.9)

macOS DMG 재검증에서 빈 빌드 캐시의 GitHub 조회는 DNS 오류로 실패했다. macOS 패키저는 시스템 curl로 다운로드를 재시도하고, 같은 오류가 반복되면 종료 코드와 원인을 패키징 로그에 남긴다. `GITDOC_RHWP_ARCHIVE`로 지정한 공식 아카이브는 동일한 SHA-256 검사와 HWP/HWPX 왕복 검사를 통과했다. 서명된 앱과 rhwp도 검증했다. 합성 텍스트 파일 하나를 담은 DMG도 이 작업 환경에서 기기 구성 오류로 생성되지 않아, 설치본 검증은 디스크 이미지 서비스를 사용할 수 있는 러너에서 계속해야 한다.

후속 검증에서 합성 DB를 사용한 도구 선택·문서 생성·오프라인 HWP 추출 검사 7개와 출시 QA 검사 20개가 통과했다. ad-hoc 앱의 arm64 rhwp 0.9.0으로 두 형식의 한글 저장·재열기와 PDF 내보내기도 확인했다. 공백·한글 경로의 복사 앱에서 설치 스모크는 `Contents/MacOS/rhwp`를 선택했고 버전 확인에서 `sandbox_apply: Operation not permitted`를 기록했다. 같은 환경의 빈 명령에서 오류가 재현됐으며 DOCX·PPTX 미리보기 검사에도 영향을 줬다. macOS DMG 설치와 Windows Inno 설치, GUI·업데이터·정식 서명 및 공증 검증은 미완료다.

macOS 패키저는 이미지에 들어갈 복사본에 서명한 뒤 DMG가 생성되면 서명된 앱을 출력 경로에 반영한다. 같은 조립본으로 패키징을 두 번 실행했다. 두 실행 모두 호환성 검사와 서명을 통과한 뒤 DMG 장치 오류가 났으며 조립본 rhwp의 SHA-256은 보존됐다. 이미지 생성 성공을 모의한 검사에서는 이미지에 전달한 rhwp와 출력 앱의 rhwp가 일치했고 출력 앱의 서명이 유효했다.

전체 Python 검사에서 후보 220개와 기준 커밋 218개를 별도 합성 DB로 실행했다. 실패 24개, 오류 31개, 건너뜀 26개로 같았고 실패와 오류의 테스트 이름도 일치했다. 관리형 환경에서 변환기 샌드박스 적용, 루프백 포트 바인딩, Rust PDF 도구 빌드가 차단됐다. arm64 번들 CLI의 추가 호환성 검사에서는 두 형식의 편집기 페이지 배치와 렌더 트리, HWP를 HWPX로 변환하는 텍스트 추출 경로를 확인했다.

공식 CLI 아카이브의 MIT 라이선스와 제3자 공지 파일을 설치본에 그대로 포함한다. [rhwp v0.9.0 릴리스 및 소스](https://github.com/edwardkim/rhwp/releases/tag/v0.9.0), [자산 SHA-256](https://github.com/edwardkim/rhwp/releases/expanded_assets/v0.9.0), [MIT 라이선스](https://github.com/edwardkim/rhwp/blob/v0.9.0/LICENSE), [제3자 라이선스](https://github.com/edwardkim/rhwp/blob/v0.9.0/THIRD_PARTY_LICENSES.md)
