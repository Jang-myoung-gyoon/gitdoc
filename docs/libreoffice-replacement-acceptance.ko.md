# LibreOffice 대체 수용 목록

기존 조사는 상위 그래프 `dbe7c8b767474f3a877486b4d7369f2e`의 logic 작업에서 `781fbc1dbc78bca95991c4c5f723a3e7a390d0de`를 기준으로 수행했다. 이번 검증의 초기 HEAD, 작업 데이터의 `main_sha`, 로컬 `origin/main`은 모두 `416a77412806c81b7b00d975ef2aad47cbd8c004`다. 이 SHA는 제출 당시 `d81ef1c1b92e51b68c652570c020bc498019d84b`를 포함하며, 아래 코드 위치는 실제 대조한 `416a774` 기준이다. 원격 확인은 GitHub DNS 오류로 차단됐다.

고정 복구 참조 `refs/gitdoc/recovery/c56e8dc7-28c7-5aec-8382-b21506a6c441`는 문서 한 파일을 추가한 `cef0e63178c9091992144d68deeaa4c9738bcc6d`를 가리킨다. `git merge-tree`에서 충돌 없이 그 파일만 추가되는 것을 확인했다. Git 메타데이터 쓰기가 차단되어 `git apply`로 후보를 적용하고 `cmp`로 후보 원문과 바이트가 같음을 확인한 뒤 증거와 수용 조건을 갱신했다. 초기 HEAD와 고정 후보는 각 참조에서 추적하며 확정 커밋은 그래프가 생성한다. 현재 LibreOffice 런타임 제거 판정은 **보류**다.

## 버전과 근거

- **G** — [Getting Started Guide 26.2 서문](https://books.libreoffice.org/en/GS262/GS26200-Preface.html), 2026년 6월판. 제품군과 공통 기능 범위의 기준이다.
- **CLI** — [공식 시작 옵션](https://help.libreoffice.org/latest/en-GB/text/shared/guide/start_parameters.html)의 조사 시점 표기는 26.8 Help였다. 2026-12-05에 확인한 옵션은 헤드리스 실행, 입력 필터·옵션 지정, 출력 형식·필터·옵션 지정, 출력 디렉터리, 사용자 프로필 지정이다. 버전 번호를 붙인 Help URL은 접근이 실패했다. 고정 비교 기준은 [26.2.0.3 명령 파서](https://raw.githubusercontent.com/LibreOffice/core/libreoffice-26.2.0.3/desktop/source/app/cmdlineargs.cxx)다. `--headless`, `--infilter`, `--convert-to`, `--outdir`와 [변환 디스패치](https://raw.githubusercontent.com/LibreOffice/core/libreoffice-26.2.0.3/desktop/source/app/dispatchwatcher.cxx)의 출력 필터 이름·옵션 분리 및 필터 생략 시 선택 동작을 대조했다. [26.8 공식 필터 이름 표](https://help.libreoffice.org/latest/en-US/text/shared/guide/convertfilters.html)도 비교 자료로 사용했다. 필터는 같은 [소스 태그](https://github.com/LibreOffice/core/tree/libreoffice-26.2.0.3)의 `filter/source/config/fragments`에서, 회귀 테스트는 `sw/qa`, `sc/qa`, `sd/qa`, `dbaccess/qa`, `starmath/qa`에서 행별 작업이 확인한다. 고정 태그 하위 테스트는 접근에 실패했다. [Writer 시험 구조 설명](https://github.com/LibreOffice/core/blob/master/sw/qa/extras/README)에서 모델·레이아웃·재열기 시험의 구조를 확인했다. 각 행의 고정 태그 테스트 실행은 남아 있다.
- **L** — [공식 라이선스 안내](https://www.libreoffice.org/licenses/)는 릴리스에 따라 포함 구성 요소가 달라진다고 명시한다. 안내는 조사일에 확인했고 코드 기준을 [26.2.0.3 COPYING](https://github.com/LibreOffice/core/blob/libreoffice-26.2.0.3/COPYING)과 위 명령 파서의 헤더로 고정한다. 배포 검증 스크립트의 설치 버전은 26.8.3이며 설치본별 LICENSE와 자산 목록은 확인 대기다.
- **F** — [OASIS ODF 1.3](https://docs.oasis-open.org/office/OpenDocument/v1.3/os/)의 패키지·스키마·OpenFormula, [ECMA-376](https://ecma-international.org/publications-and-standards/standards/ecma-376/)의 문서·패키지·전환 규격, [Microsoft 공개 바이너리 형식 색인](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-offdi/24ed256c-eb5b-494e-b4f6-fb696ad2b4dc) 개정 9.0의 MS-DOC/MS-XLS/MS-PPT 및 관련 CFB/VBA 규격. 각 합성 파일은 실제 사용한 규격 파트와 개정, LibreOffice 비교 빌드 ID를 증거에 기록한다.

### 재사용 및 배포

| 대상 | 확인된 조건과 채택 기준 |
| --- | --- |
| LibreOffice 소스·테스트 코드 | 공식 안내는 MPL-2.0을 명시하고 기여 허락에는 MPL-2.0 및 LGPL-3.0-or-later를 요구한다. 파일 헤더와 저작권을 개별 확인한다. MPL 적용 소스 파일이나 그 부분을 가져와 실행본을 배포할 경우 적용 파일의 소스 제공 방법과 고지를 포함한다. 기존 Apache 기원 부분은 LICENSE, 해당 NOTICE 및 수정 표시를 확인한다. LGPL 적용 의존성은 배포 형태별 소스·교체 또는 재링크 의무를 별도로 확인한다. |
| 문서·샘플·그림·템플릿·글꼴 | G의 문서는 GPL-3.0-or-later 또는 CC BY 4.0 이상이다. CC 재사용 시 출처·저작자·라이선스·변경 표시가 필요하다. 테스트 파일·아이콘·템플릿과 실제 폰트 파일의 재배포·임베딩·수정 요건은 개별 자산에서 확인한다. OFL인 경우 고지와 Reserved Font Name 조건을 확인한다. |
| GitDoc 구현과 의존성 | 공개 규격과 관측 결과에 맞춰 독립 구현하고 합성 파일을 자체 제작한다. 기존 [office_oxide 후보 검토](office-engine-candidates.ko.md)의 0.1.17 라이선스 근거를 재사용한다. 추가 의존성 도입 시 핀, 실제 바이너리의 전이 의존성, SPDX, 소스와 고지, 두 OS의 배포 형식을 대조한다. 이 목록에는 외부 코드나 자산을 도입하지 않았다. |

## 현재 호출 및 실패 계약

재현 검색은 `git grep -niE 'soffice|libreoffice|run_office_converter|convert_for_edit|convert_format|preview_path'`와 `git grep -nE 'from preview import|OFFICE_EDIT_FORMATS|extract_for_version|print_preview'`를 사용한다. 제품의 LibreOffice 프로세스 진입점은 아래 R1·R2·R3이다. 세 진입점은 [run_office_converter](../preview.py#L106)를 공유한다. 각 경로는 임시 파일과 분리 프로필의 `-env:UserInstallation`을 사용한다. 기본 45초 제한과 프로필 매크로 보안 수준 3을 공유한다. 미리보기 캐시 생성과 형식 내보내기는 2개 동시 작업 제한을 사용한다. R3의 텍스트 추출은 이 세마포어를 사용하지 않는다. R1의 DOCM PDF 변환은 매크로 실행과 활성 콘텐츠를 추가로 금지한다. macOS에서는 네트워크를 금지하고 해당 임시 프로필의 로컬 소켓 바인드만 허용한다. 실행 파일 탐색은 `DOCVERS_SOFFICE`/PATH, 번들 대체 경로, 시스템 설치 후보 순이다.

| ID / 용도 | 진입점과 실제 변환 | 성공 / 실패 계약 |
| --- | --- | --- |
| R1 / 런타임 미리보기 | [convert_once](../preview.py#L219), `--headless --convert-to pdf:<filter> --outdir …`. DOC/DOCX/DOCM/ODT는 `writer_pdf_Export`, PPT/PPTX/PPTM/ODP는 `impress_pdf_Export`, XLS/XLSX/XLSM/ODS/CSV/TSV는 `calc_pdf_Export`. 비구분자 통합문서는 `SinglePageSheets=true`. CSV/TSV는 정규화 후 `--infilter=Text - txt - csv (StarCalc):<44 또는 9>,34,76,1,,0,true,false,false,false,false,0,false`. 요청에 따라 `PageRange`, `ExportHiddenSlides=true`를 JSON으로 전달하고 글꼴 대체를 프로필에 적용한다. | PDF가 존재하고 0 < 크기 ≤ 100 MiB이며 페이지를 읽을 수 있으면 캐시에 게시한다. 기존 캐시가 있으면 실행하지 않는다. 도구 부재, 시간 초과, 비정상 종료, 출력 없음·초과·손상은 `PreviewError`. 캐시 키는 형식·내용 해시·글꼴 정책을 포함한다. W1·W2·C1·I1·S1·S2·S4에서 필터별 PDF와 오류 계약을 검증한다. |
| R1 / 런타임 편집 프레임 | [PagedEditor.render](../desktop/paged_editor.py#L982)와 [render_page](../desktop/paged_editor.py#L1023)는 Word 작업용 PDF와 비교 원본을 준비한다. DOCX 표 셀 위치 보정은 [probe_boxes](../desktop/docx_table_cells.py#L83), 개체 이동·크기 조정 위치 확인은 [render_markers](../desktop/paged_editor.py#L1217)를 통해 진단용 DOCX를 PDF로 변환한다. [find_text](../desktop/paged_editor.py#L1777)는 변경된 비한글 문서의 위치를 다시 렌더한다. [Deck.source_page](../desktop/presentation.py#L486)는 재사용 가능한 원본 페이지를 먼저 확인하고, 단일 슬라이드가 부적격이거나 실패하면 전체 덱을 불러 지정한 한 페이지만 내보낸다. [convert_slide](../desktop/presentation.py#L538)는 숨김 슬라이드도 출력한다. | W1·W2·I1·S2에서 편집 확정 프레임, 표 셀·개체 좌표, 검색 이동과 슬라이드 캐시·폴백을 검증한다. 표·개체 진단만 실패하면 해당 위치 자료를 비우는 동작을 보존한다. PPTX 저장 파일럿과 PDF 렌더는 별도 수용 대상이다. |
| R1 / 런타임 API·출력 | 웹 [document_preview](../app.py#L343)는 PDF·페이지 이미지·텍스트·정렬·시각 비교에 사용된다. 데스크톱 [view](../desktop/bridge.py#L103), [print_preview](../desktop/bridge.py#L215), PDF용 [save_file](../desktop/bridge.py#L232), MCP 미리보기·비교의 [preview_layout](../document_render.py#L14)은 브리지 [page_path](../desktop/bridge.py#L98)를 통해 변환한다. [CLI print_document](../docvers.py#L306)도 `print_preview`를 공유한다. [axum LegacyEngine](../desktop/local_web/src/main.rs#L35)은 읽기 요청을 Flask로 전달하므로 미리보기와 ODS 셀 보기 의존성은 각각 R1과 R2에 남아 있다. | S2에서 PDF/PNG·페이지 메타데이터와 진입점별 오류를 보존한다. 이미지는 PDFium 또는 Poppler, 인쇄는 OS/스풀러가 담당한다. Windows CLI는 기본 프린터를 쓰며 macOS/Unix는 `lp`가 필요하다. |
| R2 / 런타임 형식 변환 | [convert_format](../desktop/exporting.py#L39)의 `--headless --convert-to <target>:<filter> --outdir …`. DOC→DOCX와 ODT→DOCX `Office Open XML Text`, DOC/DOCX→ODT `writer8`, DOCX→DOC `MS Word 97`, XLS/ODS→XLSX `Calc MS Excel 2007 XML`, XLSX→XLS `MS Excel 97`, XLS/XLSX→ODS `calc8`, PPT/ODP→PPTX `Impress MS PowerPoint 2007 XML`, PPTX→PPT `MS PowerPoint 97`, PPT/PPTX→ODP `impress8`. 데스크톱과 MCP의 파일 내보내기가 브리지 `save_file`을 공유한다. PDF는 R1, 같은 형식은 원본 바이트다. | 결과 존재·크기(100 MiB)·형식 서명/패키지 검사 후 바이트를 반환한다. 미지원 조합은 `ValueError`, 변환 실패나 잘못된 결과는 `PreviewError`. 파일 쓰기는 최종 데이터 확정 뒤 임시 파일을 거쳐 게시한다. W1·W2·C1·I1·S1에서 형식과 방향별로 확인한다. |
| R2 / 런타임 편집·생성 | DOC은 [open_doc](../desktop/legacy_word.py#L846), [read_structure](../desktop/legacy_word.py#L940), [verified_roundtrip](../desktop/legacy_word.py#L958)에서 DOC→DOCX, DOCX→DOC 및 결과 재변환을 수행한다. 개체 변경 뒤 [verify_saved_objects](../desktop/paged_editor.py#L892)도 저장 후보 DOC의 표·그림·도형을 DOCX로 재검증한다. [editable_office_blocks](../editing.py#L655)와 [modify_document](../editing.py#L1427)는 PPT/ODP↔PPTX, XLS/ODS↔XLSX 편집에 사용된다. [blank_bytes](../blank_documents.py#L71)는 PPT·ODP·XLS·ODS 빈 문서에 변환을 사용하고 ODT는 직접 만든다. DOC 빈 문서는 현재 생성 대상에 없다. | W1·C1·C2·I1·S1·S3에서 구조와 원래 형식 재열기를 검증한다. [convert_for_edit](../desktop/exporting.py#L65)는 ODF의 Basic/Scripts/서명과 PPT/XLS의 VBA·서명 저장소를 거부하며, XLSX→XLS/ODS 편집 저장에 `OOXMLRecalcMode=0`을 적용한다. 변환 실패는 `ValueError`이며 새 리비전을 게시하지 않는다. |
| R2 / 런타임 표 읽기 | [read_workbook](../workbook.py)의 편집용 XLS/ODS→XLSX는 `convert_for_edit`. 읽기 전용 ODS는 먼저 `ods_sheets`가 LibreOffice 없이 `content.xml`을 읽는다(문자열·숫자·논리값, 반복 행·열, 병합과 덮인 셀, 행 그룹). 수식·셀 서식·날짜 등 다른 값 형식·반복 병합·덮인 셀의 값·하위 표·범위 초과·패키지 오류는 `UnsupportedSpreadsheet`로 기존 `convert_format` ODS→XLSX 경로를 쓴다. 읽기 전용 XLS는 xlrd, CSV/TSV와 OOXML 셀 보기는 별도 파서 경로다. ODS 읽기는 웹·데스크톱·[MCP inspect_workbook](../mcp_server.py#L238)에 공통이다. | C1에서 시트·셀·병합 목록과 기존 셀 한도를 유지한다. 대체 경로의 변환 실패는 시트 보기 및 설치 확인 안내의 `ValueError`. 직접 읽기는 [tests/test_ods_direct_read.py](../tests/test_ods_direct_read.py)에서 세 진입점, 실행 파일 탐색·`subprocess` 미호출, 같은 형식 저장 바이트 보존을 소스·모의로 확인한다. macOS·Windows 설치본 열기→보기는 미검증이므로 직접 읽기는 `GITDOC_ODS_DIRECT_READ=1`일 때만 켜지고 기본 앱은 기존 변환기 경로를 유지한다. ODS 편집 저장·렌더·수식은 후속 작업이다. |
| R3 / 런타임 텍스트 비교 | [extract](../extract.py#L188)에서 DOC→DOCX 및 PPT→PPTX를 `--headless --convert-to <target> --outdir …`로 호출한다. 이 두 경로는 기본 출력 필터 자동 선택을 사용한다. [prepare_upload](../uploads.py#L17)에서 업로드·버전 생성 때 비교 텍스트를 만들며 웹·MCP·CLI의 비교는 저장된 결과를 소비한다. | W1·I1·S2에서 생성된 OOXML의 비교 텍스트를 검증한다. 현행 구현은 생성된 OOXML에서 텍스트를 읽는다. 추출 예외, 빈 텍스트, 한도 초과는 빈 비교 텍스트와 서로 다른 안내를 반환하며 원본을 유지한다. |

PDF 자체, HWP/HWPX의 rhwp/pyhwp, 원본 파일 내보내기는 LibreOffice 런타임 대체 대상 집계에서 뺀다. PDF 래스터용 Poppler와 Windows 인쇄 연결은 별도 외부 프로세스로 기록한다.

| ID / 검사·설치 용도 | 검증 및 실패 |
| --- | --- |
| Q1 / 설치 준비 | [release.yml](../.github/workflows/release.yml)의 [macOS](../qa/release/install-libreoffice-macos.sh)·[Windows](../qa/release/install-libreoffice-windows.ps1) 26.8.3 설치 후 `QA_SOFFICE` 및 성공 상태를 설치본 QA에 전달한다. [installed.py](../qa/release/installed.py), [desktop/run.py](../qa/release/desktop/run.py), [web/release_driver.py](../qa/release/web/release_driver.py)는 테스트 앱/웹의 환경에 경로를 전달한다. GitDoc 패키징 스크립트에서 직접 soffice 호출은 발견하지 못했다. |
| Q2 / 설치본 실행 검사 | 데스크톱 QA는 설치 경로·`--version`과 합성 표시 문자열이 들어 있는 1페이지 PDF를 검사한다. 웹 QA [check_preview_host](../qa/release/web/run.py#L787)는 구성 경로와 macOS의 무해한 샌드박스 명령을 검사하며, 실제 변환은 이후 앱의 미리보기 흐름에 있다. 설치·변환 실패는 검사 차단 또는 로그로 남는다. QA가 제공한 LibreOffice로 제품이 R1–R3를 호출하면 런타임 사용이다. |
| Q3 / 자동 비교·기준기 | [.github/ci/office.Dockerfile](../.github/ci/office.Dockerfile)에서 설치·`--version`, [document-objects.yml](../.github/workflows/document-objects.yml)에서 합성 DB·`DOCVERS_SOFFICE`를 주입한다. [qa/perf/office_render_paths.py](../qa/perf/office_render_paths.py)는 DOCX/PPTX 전체와 `PageRange=2`(PPTX 숨김 슬라이드 출력 포함)를 비교한다. [DOCX 확정 프레임 계측](docx-confirmed-frame-baseline.ko.md)의 [startup_probe](../qa/perf/docx_confirmed_frame.py#L263)는 문서 없이 `--headless --terminate_after_init`를 실행한다. `environment`는 `--version`을, 프레임 표본은 R1을 사용한다. |
| Q4 / 직접 테스트와 간접 테스트 | `test_legacy_word_text`, `test_legacy_word_structure`, `test_document_objects`는 직접 프로필·OOXML 변환을 사용해 픽스처를 재열거나 생성한다. `test_legacy_word_tables`도 독립 프로필의 LibreOffice로 DOC를 ODT로 읽는 비교를 포함한다. `test_legacy_word_review`, `test_office_word_fidelity`, `test_blank_documents`, `test_additional_formats`, `test_paged_editor_rendering`, `test_docx_commands`, `test_docx_tracked_changes`, `test_worksheet_desktop`, `test_presentation_edit`는 제품 경로/도구 탐색/건너뛰기 조건을 사용한다. 네이티브 `presentation/workspace.rs`의 DOC 계열 합성 테스트도 Python 변환을 호출한다. 기준기 실행·제품 실행·건너뛴 검사를 별도 집계한다. |

## 제품군 카탈로그와 구현 단위

G는 제품군 기능 범위, F는 파일 구조의 기준이다. 아래 테스트는 앞으로 실행할 합성 검증이며 Q4의 기존 테스트가 입증한 범위는 개별 행에 연결한다. 제품에서 사용이 확인되지 않은 행은 해당 후보를 검증하기 전까지 미지원 상태로 둔다.

| ID / 단계 | 기능과 제품 사용 | 후보 및 선행 조건 | 남은 수용 검증 |
| --- | --- | --- | --- |
| W1 / 3 | Writer DOC 입출력, 문단·문자 서식·탭·페이지·구역·머리말, 표·도형·그림, 변경 추적·주석. R1/R2/R3, F(MS-DOC). | 바이너리 조회와 보존 직렬화를 독립 검증. 기존 DOC 구조·표·개체 테스트 확인. | 합성 문서의 구역, 서식, 표, 도형 위치, 리뷰 항목과 원래 DOC 재열기. 차이가 있으면 해당 조합의 저장 제한 확인. |
| W2 / 3 | ODT 스타일·목록·표·페이지·필드 및 OOXML 텍스트 동등성. R1/R2, ODT 텍스트/일부 편집은 자체 파서, DOCX/DOCM은 기존 담당. G/F. | ODF 패키지 보존과 렌더, 기존 Writer 인벤토리 재사용. | 페이지, 폰트, 각주, 참조 필드, 링크, 추적 정보와 스크립트 부품의 원래 형식 재열기. |
| W3 / 6 | 편지 병합, 주소록, HTML/XHTML/EPUB, 출판·템플릿·목차/색인. G, 해당 LibreOffice 런타임 사용 미발견. | 번호·필드 모델 이후 정적 출력과 연결 데이터 병합을 각각 판정. | 합성 주소록으로 병합 순서와 원본·템플릿 보존, 생성한 HTML/EPUB의 독립 재열기, 목차/색인 링크. |
| C1 / 4 | Calc XLS/ODS 읽기·편집·저장·인쇄 배치. R1/R2, F(MS-XLS/ODF). | 형식별 읽기와 보존 저장을 각각 분할, XLSX 파일럿 재사용. | 병합·숨김·날짜·서식·차트·계산 캐시를 원래 형식에서 독립 확인. |
| C2 / 4 | 수식 계산·재계산, 숫자·날짜·지역 표시, 외부 참조. R2 재계산, F(OpenFormula/OOXML). | 의존 그래프와 순환·오류 표현, 외부 링크 실행 없는 보존이 선행. | 동일 입력 변경 후 표시값/캐시/수식 토큰 비교. 지원하지 않는 함수·연결 데이터에서 폴백 및 저장 안전성 확인. |
| C3 / 6 | 피벗·조건부 서식·통계·시나리오/목표값 찾기·검증 규칙·고급 2D/3D 차트. G/F, 파일 보존과 편집·계산 사용은 행별 미확인. | C1/C2 기반으로 계산, 차트, 규칙 편집을 개별 작업화. | 그룹화·요약값/차트 레이블·규칙 일치, 가정 값 변경의 수치 확인. |
| I1 / 5 | Impress PPT/ODP 편집 및 PPTX 기존 렌더/저장 파일럿. R1/R2/R3, F(MS-PPT/ODF/OOXML). | 원래 형식 직렬화, 공통 텍스트·도형 모델 및 장별 렌더. | 숨김 장·마스터·노트·이미지·표·차트·겹침과 링크, 캐럿·Undo/Redo. |
| I2 / 6 | 전환·애니메이션·발표자 보기·타이밍·멀티미디어·유인물. G, 현재 렌더에서 숨김 장 사용 확인, 나머진 동작 미확인. | I1 이후 타임라인/미디어/노트 출력 개별 작업화. | 합성 타임라인의 순서와 좌표, 노트/유인물 페이지, 재열기 시 타이밍 참조 보존. |
| D1 / 5 | Draw ODG 벡터·그룹·텍스트·도형·연결선·레이어. G/F, 현재 ODG 업로드·PDF 필터 미지원([formats.py](../formats.py)). | Impress와 공유하는 도형 모델 후 ODG 패키지와 Draw 고유 속성. | 편집·저장·독립 재열기 후 연결점, 레이어·그룹·겹침, 텍스트 좌표·휴대 가능한 SVG/이미지 출력 확인. |
| D2 / 6 | Draw 다이어그램·이미지 가져오기, 3D·치수·벡터 출력, PDF 가져오기. G, Draw 경로 미발견. | D1 이후 벡터/이미지 필터와 3D/치수 모델을 분할. | 변환과 역직렬화 후 단위·치수·좌표·시각 충실도 비교. GitDoc 기존 PDF 편집기와 중복 배정 방지. |
| B1 / 6 | Base ODB 임베디드 데이터, 관계·쿼리·폼·보고서, JDBC/ODBC 등 연결. G, 제품 런타임 미발견. | ODB 컨테이너와 임베디드 DB 읽기 후 쿼리/폼/보고서/연결 별도 작업. | 격리 합성 DB의 스키마·관계·쿼리 결과와 보고서 출력, 읽기에서 자동 연결 없음, 연결 부재 실패와 저장 보호. |
| M1 / 6 | Math ODF 수식 문서, 수식 구문·MathML·문서 내 임베딩, 글꼴·접근성. G/F, 독립 Math 및 임베디드 개체의 편집 동작 미확인. | 수식 AST와 공통 조판 이후 임베딩·파일 직렬화. | 분수·행렬·그리스 문자 편집/재열기, 수식 AST·시각 기준·접근 가능한 수식 표현 비교. |
| S1 / 6 | 공통 필터: ODF/OOXML/레거시 R1–R3, CSV/TSV R1. OTT/OTS/OTP/OTG, Flat ODF, RTF, 다른 텍스트·구형 필터는 제품 사용 미확인. CLI/F. | 현재 방향별 필터를 먼저 대체하고 공식 필터 등록부 기준으로 미사용 필터를 개별 후보로 기록. | 형식 및 방향별 확장자·패키지·기능 보존, 인코딩·구분자와 암호·손상·무출력 응답 검증. |
| S2 / 6 | 공통 텍스트·PDF·이미지·인쇄. R1/R3와 GitDoc PDF 도구. PDF/A·PDF/UA·양식·서명, 다중 출력 옵션은 미확인. CLI/F. | 문서별 렌더/텍스트 모델 이후 출력 필터, OS 스풀러, 접근성 PDF/아카이브 출력 각 작업. | 텍스트 순서, 픽셀/페이지/폰트, 링크·태그·글자 매핑, 출력 지정 범위와 인쇄 여백·방향·오류 확인. |
| S3 / 6 | 공통 매크로·스크립트·확장·서명. DOCM/XLSM/PPTM 일부 패키지 보존 및 R2 보호 확인. Basic/VBA/Python 실행·기록기·UNO/OXT 미지원. G/CLI/F. | 먼저 불투명 바이트·관계 보존과 서명 정책, 그 뒤 실행 호환의 별도 범위. | 실행 없이 부품 해시 및 서명 정책을 확인. 호환 대상, 명시적 실행 계약과 격리 검증은 별도 작업에 기록. |
| S4 / 6 | 공통 글꼴·스타일/템플릿·지역화·입력·접근성. R1 글꼴 정책, 도구 패널·화면 낭독기·맞춤법/사전·교정 전체 호환 미확인. G/F. | 공용 조판과 문서 의미 모델, 플랫폼 접근성 어댑터 및 언어 자료. | CJK/RTL/조합 문자·폰트 대체와 접근성 이름/역할/읽기 순서, 키보드 편집 및 내보낸 의미 정보 확인. |
| S5 / 6 | 공통 외부 링크·연결 데이터·삽입 개체·메일/협업·보호. R1/R2에 입력은 가능하나 갱신·연결 기능은 현행 사용 미확인. G/F. | 패키지 관계의 수동 보존 후 링크 갱신, 연결 데이터, 개체, 보내기/협업, 암호·보호 지원을 분할. | 링크가 끊겨도 원본이 안전하며 비활성 읽기에서 통신/실행이 없음을 확인. 선택 동작의 데이터·권한·저장 결과는 각 작업에서 확인. |

## 기존 그래프 연결과 배정 보류

| 이미 등록된 작업 | 확보한 Git 증거 및 현재 사용 | 후속 배정 조건 |
| --- | --- | --- |
| DOCX `2048/3aac1ffa-4604-5550-8e67-0fddf6ea58ae` | #128의 DOCX/DOCM 합성 회귀 `cdd9c57`, #133의 비교·미활성화 기록 `396842e`, #124/#126의 페이지 캐시·텍스처 `1b71a8e`. 현재 LibreOffice 렌더 유지. | 렌더/패키지 공백을 기존 문서 담당과 대조한다. 프레임 계측·세션 실험 후보 `33f6877`, `01de780`의 수용 범위 재사용. |
| PPTX `2046/86c078a0-783d-5079-b16d-663bfa562ac5` | #112 슬라이드 격리 `d6e7c38`과 텍스트 저장 파일럿 `a47ff5c`의 Git 증거. [파일럿 계약](pptx-rust-slide-pilot.ko.md), 기본 비활성. | 단독 슬라이드·텍스트 저장을 재배정하지 않는다. 렌더러 및 레거시 필터 공백을 확인한다. |
| XLSX `2048/3ba558a1-bad5-5737-ae1e-d69f1dbdb853` | #130 [공통 엔진 비교](xlsx-native-engine-baseline.ko.md) `649575b`와 #132 일반 셀 파일럿 `7e7f293`, 기본 비활성. | 일반 셀 편집 파일럿을 재배정하지 않는다. 수식·복합 시트 후속 범위를 확인한다. |
| 제품 공통 Rust 전환 | 페이지 렌더·비교 Rust 워커의 기존 후보 `d60e20a`와 별도로 axum 읽기 경계 `c5682cc`가 #139로 기준 main에 포함됐다. 현재 [LegacyEngine.read](../desktop/local_web/src/main.rs#L35)는 Flask의 응답을 그대로 사용한다. | 공통 요청·오류 매핑과 엔진 수명은 기존 담당과 통합한다. R1 렌더, R2 형식 왕복, R3 레거시 추출의 Rust 대체는 각각 검증이 남아 있다. |

위 표는 상위 작업과 기존 ID·검증된 커밋·후속 참조를 연결한다. 커밋 포함 여부로 그래프 완료/활성 상태나 원래 등록 건의 하위 작업 ID를 추정하지 않는다. 추가 배정 전 그래프에서 기존 ID의 체크포인트와 상태, 후보 SHA, 하위 작업, 다음 담당을 대조한다. 제품 적용 단계에 앞서 진행 중인 프레임 계측과 연결하고 해당 담당이 소유하지 않은 최소 조합만 인계한다.

### 코드 이관 이후 대조

2026-12-10 04:24 UTC의 첫 원격 조회에서 공식 `refs/heads/main`이 `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`이었다. 배정된 작업 트리와 로컬 `origin/main`의 SHA가 일치했다. `main` 이력에 이관 PR #174·#175가 포함됐다. 후속 원격 조회는 DNS 오류였고, 그래프 카드의 활성 여부는 확인하지 못했다. 아래 후보는 로컬 인계 참조와 병합 차이에서 확인했다.

| 병합 | 기존 범위 | 대조한 인계 후보 |
| --- | --- | --- |
| #163 `395cbcd` | XLSX·XLSM 시트 표시 및 셀 편집 보존 게이트 | `501bd5242b0e3d1ea4d61e5af651910a7c92010d` |
| #166 `94e6a1e` | PPTX의 옵트인 활성 슬라이드 픽셀과 캐럿 | `623675c07f4250d7520142a74273d146f25249cd` |
| #167 `fcdd8b9` | 단순 ODP 직접 읽기·텍스트 저장 및 레거시 PPT 텍스트 읽기 | `1bd72aeeeb1ac6288dc8f4b22d05d865348bb873` (ODP 읽기) |
| #170 `e68c4e9` | DOCX Rust의 직접 지정 keepNext 문단 쌍 | `89b14f797480e26774049cbeb0d16300644a0753` |
| #172 `d58184e` | 제한된 ODS 직접 읽기 복구와 XLSM 회귀 픽스처 | `fe8c705a47af17bb9f1840a3fd42c61fa188a295` |

W2의 DOCX 작업은 #170의 조판 모델을 재사용해 제한된 자간 확장을 데스크톱 편집·읽기 미리보기에 연결했다. [자간 근거와 검증](qa/docx-rust-layout.ko.md#본문-자간-확장)

### 진입점별 현재 엔진과 남은 작업

기준은 공식 main `71d5298850ab80f65461e47bedc705ebd9c2e964`이다. 코드 대조 결과이며 설치본 실행 결과가 아니다.

| 용도 | 형식 | 현재 엔진 | LibreOffice로 남는 사유와 다음 단위 |
| --- | --- | --- | --- |
| 저장 버전 미리보기·인쇄·PDF(데스크톱·웹·CLI·MCP) | DOCX·DOCM 일반 본문 | Rust, 이번 변경에서 공통 경로 연결. DOCM은 매크로를 읽지 않고 본문만 조판 | 표·머리글/바닥글·목록·스타일·필드·그림·쪽을 넘는 문단은 [조판 범위](qa/docx-rust-layout.ko.md) 밖 |
| 같은 용도 | DOC·ODT | LibreOffice | 조판 모델 입력 어댑터와 기준기 대조가 필요 |
| 편집 캔버스 | DOC·DOCM | LibreOffice | DOCM은 편집 블록 번호와 빈 문단·줄바꿈 편집 규칙이 DOCX와 달라 좌표 연결이 필요. DOC은 DOCX 왕복 변환에 의존 |
| 같은 용도 | PPT·PPTX·PPTM·ODP | LibreOffice. PPT·ODP의 텍스트 보기는 직접 읽기 | 활성 슬라이드 파일럿(`DOCVERS_PPTX_NATIVE_SLIDE=1`)에 마스터 상속·그림·표와 전체 덱 출력이 없음 |
| 저장 버전 미리보기·인쇄·PDF(데스크톱·웹·CLI·MCP) | CSV·TSV | Rust, 공통 미리보기 경로에 연결. [배치 규칙과 폴백](#csvtsv-인쇄-배치) | 쪽보다 큰 행·열, 한도를 넘는 표, 지원 범위 밖의 문자 |
| 같은 용도 | XLS·XLSX·XLSM·ODS의 인쇄 배치 | LibreOffice. 셀 보기는 ODS를 빼고 직접 읽기 | 저장된 열 너비·병합·숨김·서식·쪽 나눔·차트를 읽는 시트 조판이 없음. CSV·TSV의 쪽 나눔을 재사용할 수 있음 |
| ODS 셀 보기 | ODS | LibreOffice, `GITDOC_ODS_DIRECT_READ=1`이면 단순 시트를 직접 읽기 | 설치본 열기→보기 검증과 서식·수식 |
| 호환 변환과 레거시 편집 저장 | DOC·ODT·PPT·ODP·XLS·ODS와 OOXML 상호 변환 | LibreOffice | 형식·방향별 직렬화기가 없음. 매크로·서명 문서는 [convert_for_edit](../src/gitdoc/adapters/documents/conversion.py)에서 계속 거부 |

Writer 나머지, Impress, Calc는 각각 별도 구현 단위로 남아 있다. 이 문서의 LibreOffice 런타임 제거 판정은 계속 **보류**다.

이관 이후 웹과 데스크톱의 공통 PDF 요청은 [preview_version](../src/gitdoc/entrypoints/formats.py#L12), 호환 내보내기는 [export_version](../src/gitdoc/entrypoints/formats.py#L26), 형식별 변환은 [convert_format](../src/gitdoc/adapters/documents/conversion.py#L57)에서 이어진다. CSV·TSV의 내보내기 선택지는 각 원본과 PDF다. DOCM·PPTM·XLSM 역시 원본과 PDF를 선택할 수 있다. 인쇄·PDF 내보내기의 Writer 공통 변환, Impress 전체 덱 출력과 원래 형식 왕복, Calc 통합문서 인쇄와 원래 형식 왕복은 각각 후속 검증이 필요하다. [형식·방향 표](../src/gitdoc/domain/formats.py#L32)

### CSV·TSV 인쇄 배치

후보 `bb8b32b56d4be1c410849e15459b97b18ff3acd3`의 VM 기준 검사에서 LibreOffice를 찾을 수 없을 때 합성 CSV 미리보기가 첫 요청과 재요청 모두 실패했다. 이제 [표 입력](../desktop/sheet_layout.py)과 [Rust 시트 조판](../engines/pdf-tools/src/docx_layout/sheet.rs)이 PDF를 만든다. 기존 `preview_path` 안에서 선택하므로 데스크톱·웹·CLI·MCP가 같은 결과와 캐시를 쓴다. 이미 저장된 LibreOffice PDF 캐시는 그대로 쓴다.

- 기존 변환은 모든 필드를 텍스트로 가져왔다. Rust 경로도 선행 0과 수식 모양의 문자열을 원문 그대로 왼쪽 정렬한다.
- 용지는 A4, 여백은 2cm, 글자는 10pt다. 머리글·바닥글 자리를 0.75cm씩 비운다. 행 높이는 12.8pt 이상, 열 너비는 가장 긴 줄에 맞추고 빈 열은 64pt다. 아래 방향으로 쪽을 넘긴 뒤 오른쪽 열로 이동하며 글자가 없는 쪽은 건너뛴다.
- 글꼴은 Liberation Sans와 글꼴 대체 규칙, 설치된 산세리프, 한글 산세리프, 번들 나눔명조 순으로 글자마다 고른다.
- 변환용 임시 파일 이름인 `document` 머리글은 넣지 않는다. 바닥글에는 쪽 번호만 표시한다.
- 인용된 탭은 PDF의 유니코드 매핑에서 탭으로 보존하고 셀 안에서 공백 한 칸 너비로 배치한다. 셀의 직전 글꼴에 공백 글리프가 빠져 있으면 공백을 지원하는 글꼴의 너비를 사용한다. 설치된 LibreOfficeDev 26.8.0.0.alpha0(`2c87e51eeaa2b413ff4ae097b2705eea1995d8e5`)의 격리 프로필에서는 같은 합성 TSV를 1쪽으로 출력했고, `Alpha`와 `one`을 이어 붙여 같은 열에 표시했다.
- 25,000셀 또는 500,000자를 넘는 표, 한 쪽보다 큰 행·열, 결합 문자·오른쪽에서 왼쪽으로 쓰는 글자, 글꼴에 없는 글자는 기존 변환기로 넘긴다. 변환기도 없으면 오류를 표시하고 원본은 바꾸지 않는다. 폴백은 `sheet_reader_fallback` 계측에 남는다.

macOS VM의 후보 `3346324db636750f924bb2c51f4ba0d8ba9a41bf`에서 웹 미리보기와 PDF 내보내기를 확인했다. 데스크톱에서는 일반 CSV·TSV 및 4쪽 CSV의 인쇄 레이아웃에 본문이 빠졌고, 인용된 탭이 있는 TSV는 변환기 탐색에서 실패했다. 후속 후보 `e272942c6087dd3145245a1fc609d3c634922e98`에서는 네 입력 모두 PDFium 쪽 래스터를 생성했다. VM 화면에는 쪽 번호만 표시됐다. 인용된 탭이 있는 TSV의 데스크톱 인쇄창과 PDF 내보내기, 웹 PDF 다운로드와 브라우저 인쇄창은 통과했다.

macOS VM의 후보 `8cb86852f8d3d706946b3bd666e3af13b839012d`에서 일반 CSV·TSV, 4쪽 CSV의 1~4쪽과 인용된 탭이 있는 TSV의 총 일곱 쪽 모두 PDFium 래스터를 준비했다. 화면에서는 로딩 문구가 사라진 뒤에도 본문이 비어 있었다. 데스크톱 쪽 보기에서 Word 편집기와 같은 방식으로 보이는 용지 영역과 그에 해당하는 이미지 좌표만 그린다. 변경 표시와 본문 선택의 좌표는 전체 용지를 기준으로 유지한다. [표 출력 회귀 검사](../tests/test_sheet_rust_layout.py)는 PDFium 래스터의 본문을 확인한다. [데스크톱 표시 회귀 검사](../apps/desktop/native/src/screen.rs)는 1배율·2배율에서 페이지 쿼드와 이미지 좌표를 검사하고, macOS에서는 합성 본문 표식이 데스크톱 렌더러로 그려지는지 확인한다. 수정본의 VM 화면 픽셀, 양 플랫폼 설치본, 고정 기준기 전체 배치 비교, 냉간·재실행 시간은 그래프 검증 대상으로 남아 있다.

## 공통 엔진 연결과 제거 판정

1. 목록의 호출과 공개 참조를 버전 고정한다. 기존 그래프 증거를 결합한 다음, 2에서 대상 경로를 하나 선택한다.
2. 편집 확정과 미리보기의 공통 요청 경계를 먼저 검증한다. 기존 Rust 워커/브리지에 작업(렌더·수정·변환·추출), 원본 형식, 용도(뷰·편집 확정·내보내기), 페이지 범위와 실제 발견한 기능을 전달한다. 포맷·기능·복잡도와 플랫폼별 수용 결과로 구현을 선택한다. 우선 순위는 기존 담당이 확인한 단순 문서의 확정 프레임이다. 데스크톱, 웹, MCP, CLI의 기존 진입점은 같은 정책 결과를 사용하고 현재 명령·스키마를 유지한다.
3. 단계 3~6은 각 행의 동일 합성 파일로 지원 여부를 입증하고 별도 구현 단위로 연결한다. 원본 확장자 편집→저장→독립 판독기로 재열기, 변경되지 않아야 하는 바이트와 의미, 미리보기 픽셀·캐럿 및 Undo/Redo를 본다. 포맷 식별, 미지원 기능, 런타임 오류, 변환기 부재는 폴백 원인으로 구분한다. 정확한 폴백도 불가능하면 현재까지 저장된 파일은 읽거나 원본으로 내보낼 수 있게 유지하고 편집 확정을 차단한다. 보존 위험이 있는 결과로 리비전을 게시하지 않는다.
4. 성능은 동일 입력·폰트·출력 크기에서 화면 응답/확정 프레임과 저장 종료를 별도로 측정한다. 콜드(신규 프로세스·캐시)와 웜(재사용 프로세스), 초기/재사용 캐시별로 샘플 수·p50·p95를 보고한다. 포맷×기능×진입점별 요청 수를 분모로 Rust 채택/폴백/실패/캐시 적중을 기록하고 실제 전체·부분 변환 및 외부 프로세스 이름·횟수·종료 여부를 함께 남긴다. 확정 프레임 목표는 p50 ≤ 300 ms, p95 ≤ 500 ms다. 기존 `preview.conversion_log`는 변환 성공·범위·시간만 제공하므로 프레임/저장 완료·다른 엔진·프로세스 측정은 별도 연결한다.
5. 단계 7에서는 양쪽 설치본에서 필수 기능 및 합성 폴백·오류 케이스를 통과시킨 뒤 LibreOffice 없는 깨끗한 macOS/Windows에서 캐시 초기화 후 데스크톱·웹·MCP·CLI 검증을 반복한다. Q1/Q2의 설치/환경 주입 및 Q3/Q4 기준기는 제품 프로세스와 독립시킨다. 모든 대체 대상에 기능·충실도·성능과 외부 호출 부재 증거가 있어야 제거 가능으로 판정한다. 사용자 포커스 없는 테스트와 테스트 앱·보조 프로세스 식별/정상 종료 확인을 증거에 포함한다.

## 기존 후보의 합성 검증

합성 SQLite 경로를 `DOCVERS_DB`에 주입하고 테스트별 임시 파일을 사용했다.

| 검증 | 결과 |
| --- | --- |
| `test_slide_rust_pilot.py`, `test_worksheet_desktop.py -k pilot` | PPTX 5건과 XLSX 3건 통과. 합성 패키지 저장·재열기와 지원 범위 밖 폴백을 확인했다. 실제 앱 화면·프린터·LibreOffice 채택률과는 독립된 증거다. |
| `test_web_preflight.py` | 3건 통과. 사전 검사 호스트의 성공·비정상 종료·시간 초과 처리 검증이다. |
| `test_additional_formats.py` | 8개 테스트 중 7개 통과. 나머지 테스트의 PPT/ODP/XLS/ODS 생성 4건 및 XLS/ODS 재계산 2건은 macOS `sandbox-exec`가 71로 종료해 초기 변환에 도달하지 못했다. 최소 샌드박스 검사도 `sandbox_apply: Operation not permitted`로 같은 코드로 종료했다. 로컬 도구의 버전 출력은 LibreOfficeDev 26.8.0.0.alpha0 빌드 `2c87e51eeaa2b413ff4ae097b2705eea1995d8e5`였고, 26.8.3 설치본의 동작은 미확인이다. |
| 변환기 부재 합성 점검 | 합성 DOCX를 등록한 뒤 실행 파일 탐색 실패를 주입했다. 미리보기와 ODT 내보내기 오류, 내보낸 파일 미생성, ODS 셀 읽기 오류, DOC 텍스트 추출 안내, DOCX 원본 바이트 동일성을 확인했다. |

테스트 앱 창을 시작하지 않았다. 실행한 테스트와 샌드박스 검사 명령은 반환했다. 환경에서 프로세스 목록 조회가 거절되어 자식 프로세스의 전체 목록은 확인하지 못했다. 설치본과 독립 판독기, 성능 수치와 양 플랫폼의 무설치 판정은 각 구현·검증 작업에서 채운다.

## 기준 main 재검증과 그래프 인계

새 임시 SQLite 경로를 `DOCVERS_DB`로 지정하여 해당 작업 트리에서 Python 3.12의 `python -B`로 아래 대상만 실행했다. 이전 후보의 전체 Python 검사 시간 초과가 보고되어 전체 검사는 재실행하지 않았다.

| 실행 대상 | 결과 |
| --- | --- |
| `unittest`: `test_slide_rust_pilot`, `test_worksheet_desktop`의 `test_pilot_*`, `test_web_preflight`, `test_office_word_fidelity.WordFidelityTests.test_docm_converter_disables_active_content`, `test_render_trace`, `test_ci_scope` | 24건 통과. 저장 파일럿·폴백, 사전 검사, DOCM 변환 정책, 렌더 계측과 CI 범위 분류를 검증했다. |
| 같은 `unittest` 실행의 `test_additional_formats` | 8건 중 7건 통과. 나머지 1건의 PPT/ODP/XLS/ODS 생성 및 XLS/ODS 재계산 총 6개 하위 사례가 `sandbox-exec` 종료 코드 71로 변환에 도달하지 못했다. |
| `/usr/bin/sandbox-exec -p '(version 1) (allow default)' /usr/bin/true`, `soffice --version` | 최소 샌드박스도 `sandbox_apply: Operation not permitted`로 종료 코드 71. 로컬 버전 출력은 LibreOfficeDev 26.8.0.0.alpha0, 빌드 `2c87e51eeaa2b413ff4ae097b2705eea1995d8e5`. |
| `python -B` 합성 DB 점검, `unittest.mock.patch`로 실행 파일 탐색 실패 주입 | DOCX 미리보기 오류, ODT 내보내기 오류와 결과 파일 미생성, ODS 읽기 오류, DOC/PPT 텍스트 추출 안내, DOCX 원본 내보내기의 바이트 일치를 확인했다. |
| `git diff --check 416a77412806c81b7b00d975ef2aad47cbd8c004`, `git diff --no-index --check /dev/null docs/libreoffice-replacement-acceptance.ko.md`, `python -B` Markdown 검사 | 기준 대비 공백 검사와 신규 파일 공백 검사, UTF-8·제목·표 열·로컬 링크 및 코드 인용 위치 검사 통과. 초기 HEAD `416a774` 위의 제출 파일은 이 Markdown 한 건이다. |

[필수 회귀 워크플로](../.github/workflows/document-objects.yml)의 기존 범위 분류와 필수 검사 설정을 유지한다. GitHub의 후보 필수 검사 결과, macOS·Windows 26.8.3 설치본, 실제 프레임 성능과 LibreOffice 없이 실행하는 제거 수용 검증은 미확인이다. 그래프의 기존 배포 인계에서 이 문서의 결과를 사용하고, 실제 변환 검증은 해당 설치본 검사에서 확인한다. 공통 Rust 이관과 DOCX·PPTX·XLSX 후속 작업은 위 기존 그래프에 연결한다.
