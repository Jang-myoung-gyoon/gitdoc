# GitDoc 클린 아키텍처 이관

## 기준과 후보

그래프 실행 `d32edf45-6cc7-46e8-bb62-cac93438e9d2`의 로직 작업 트리에서 1단계를 수행했다. 등록 SHA, 시작 HEAD, 로컬 `origin/main`은 모두 `22418db5b61443afb0024cd0fee9f87c0deb1d54`였다. 이 커밋은 PR #173에 포함된 `40ceab042818a49660df336da42db479c327bb46`의 저장 규칙, 트랜잭션, Rust 스냅샷과 Python 폴백을 포함한다. 공개 PR 목록에는 확인 시점에 열린 PR이 0건이었다. 로컬 원격 추적 ref `f21777b`, `9abe84b`, `c8ce0ca`는 모두 동일한 Hangul 입력·렌더링 변경 6개 파일을 담고 있었다. 데스크톱 편집기와 Hangul 워커 쪽 변경이라 이번 저장 경계와 직접 겹치지 않는다. [공개 PR 목록](https://github.com/Jang-myoung-gyoon/gitdoc/pulls)

| 카드 | 고정 후보 | 대조와 재사용 |
| --- | --- | --- |
| 2049 `597de64b-d3f4-5b17-983d-2a9dcfa9249c` | `719ad59dda6ae5a2732336ecce1e2742f87d71fa` | 시작 main과 비교해 구조 검사, 저장 벤치마크, CI 저장 회귀 등 6개 파일을 추가하거나 확장한다. 이 작업에서 해당 구현은 이관하지 않았다. 후보의 검사기에 새 Python 경로를 주입해 검사했고 Rust 검사 경로는 그대로 사용했다. 통합 시 Python 정책에서 호환 모듈 대신 실제 패키지와 각 초기화 모듈을 검사한다. |
| 2050 `dde57049-e91c-54c5-9496-abc328b779ce` | `e765ac62d93d26c4437219dddeeec152fc07dba3` | 시작 main과 비교해 기존 회귀 4개 모듈과 검증 문서를 바꾼다. 기존 단위·트랜잭션 테스트 파일을 이번 변경에서 수정하지 않았다. 후보의 단위 규칙 10건을 이 변경 위에서 실행했다. |

2049 검토 자료의 40ceab0 기본 Python 저장 흐름에서 DOCX p50/p95/최대는 38.40/48.07/129.38ms, HWPX는 17.38/25.81/79.60ms였다. 2050의 `docs/revision-regression-verification.ko.md`에는 동일한 선택자로 전 30건과 후 34건을 각각 11회 실행한 명령과 결과가 있다. 두 결과의 기준 SHA와 합성 자료는 각 후보가 기록한 그대로 사용한다. 이번 검증은 호환성 대조를 수행했으며 저장 시간을 다시 측정하지 않았다. 2049가 main에 반영되면 `tests/benchmark_revision_workflow.py`의 기존 DOCX/HWPX 입력과 집계 규칙을 새 경로의 비교에 사용한다.

## 구현과 이어지는 작업

| 순서 | 제품 코드와 검증 |
| --- | --- |
| 1 | 제품 패키지를 `src/gitdoc/`에 두었다. `domain/`(`formats`, `versioning`, `revisions`)에 형식 분류·버전 라벨·등록·검토·CLI 커밋 규칙, `application/ports/revisions.py`에 저장소·트랜잭션·편집기·시계·업로드 포트, `application/use_cases/revisions.py`에 등록·저장·버전 생성·검토 사용 사례를 배치했다. `adapters/storage/`(`sqlite_repository`, `version_objects`)가 SQLite 스키마·트랜잭션·버전 객체를, `adapters/documents/editor.py`가 기존 편집 엔진을 포트로 제공한다. `bootstrap.py`만 사용 사례와 구체 어댑터를 조립하며 CLI(`docvers.py`), 데스크톱 JSONL(`desktop/bridge.py`), Flask(`app.py`), MCP(`mcp_server.py`), 빈 문서 등록(`blank_documents.py`)과 `workflow.py`가 이를 호출한다. `entrypoints/`는 4단계에서 핸들러를 옮길 경계다. 루트 `gitdoc_src.py`가 `src/`를 import 경로에 추가하고 기존 루트 모듈(`store`, `formats`, `versioning`, `version_objects`, `revision_domain`, `revision_ports`, `revision_use_cases`)은 같은 모듈 객체를 가리키는 호환 import만 남긴다. |
| 2 | 1이 main에 반영된 후 브랜치·비교·복원·읽기의 포트와 사용 사례를 구성한다. SQLite의 읽기 쿼리와 복원·병합이 사용하는 버전 생성 규칙의 경계를 대조한다. `workflow.py`의 분리·복원·되감기 쿼리와 `version_reader.py`의 읽기 정책이 이 단계에 해당한다. |
| 3 | 2가 main에 반영된 후 편집·렌더링·내보내기 엔진을 형식별 포트로 연결한다. 문서 처리 로직과 OS·외부 도구 호출을 분리하고 Python/Rust/Swift 간 입출력 계약을 확인한다. |
| 4 | 3이 main에 반영된 후 CLI·웹·MCP·데스크톱 진입점과 구성, 앱 및 리소스 패키징을 이관한다. 현재 진입 파일과 프로토콜의 등록 내용을 QA 카탈로그와 대조한다. |
| 5 | 4가 main에 반영된 후 제품 경로와 모든 테스트 수집 목록을 아래 기준선과 대조한다. 설치본의 교차 진입점과 전체 의존성 검사를 CI에 연결하고 2049·2050의 근거를 통합한다. |

각 후속 단계는 새로 갱신한 공식 main의 별도 작업 트리에서 시작한다. 2049 또는 2050이 착지하면 후보 diff를 다시 비교하고 테스트와 측정 근거를 이어받는다. 첫 단계의 어댑터에는 기존 DB 초기화, 버전 객체, 저장 트랜잭션에 결합된 조회 SQL이 포함된다. 조회·브랜치 호출자를 사용하는 포트의 전환 시점은 2단계다. `docvers.py`는 그래프가 찾는 기존 실행 파일이며 현재 등록과 커밋 핸들러에서 조립 코드로 위임한다. CLI 파서, 옵션, 파일 추적·출력과 남은 명령은 같은 실행 경로에 있다.

## 4단계 진입점과 패키지 검증

| 경로 | 소유권과 실행 경로 |
| --- | --- |
| `src/gitdoc/entrypoints/desktop_bridge/` | `desktop/bridge.py`가 위임하는 Python 데스크톱 JSONL 루프와 작업 핸들러 |
| `src/gitdoc/entrypoints/web/` | `app.py`가 위임하는 Flask 라우트와 템플릿·정적 자산. `apps/local-web/`의 Axum 런타임은 같은 Flask 앱을 로컬 백엔드로 사용한다. |
| `src/gitdoc/entrypoints/cli/`, `src/gitdoc/entrypoints/mcp/` | CLI 파서와 명령, MCP 도구 스키마와 표준 입출력. 기존 `docvers.py`와 `mcp_server.py`가 각각 위임한다. |
| `apps/desktop/macos/`, `apps/desktop/native/` | macOS Swift 시작·업데이트·OCR, Rust 데스크톱 화면·입력·앱 조립 |
| `engines/` | Hangul JSONL 워커, PDF 편집·DOCX 레이아웃 도구, SQLite 버전 도구. PDF/DOCX 도구와 데스크톱 빌드는 같은 Cargo 잠금 파일을 사용한다. |

기준 `c048458b3c13f4083c3dfade98193c08dd93ba2e`와 후보에 합성 CSV 두 개정이 든 같은 SQLite 스냅샷을 사용했다. CLI 6개 호출의 종료값과 출력, 데스크톱 JSONL의 응답과 문서 diff, Flask 8개 URL의 상태와 본문, MCP 초기화·도구 스키마·비교 결과, 실행 후 SQLite 덤프가 일치했다. Flask HTML에서 세션별 검토·붙여넣기 토큰을 정규화했고, 표준 Flask 회귀 재생도 기준과 후보에서 각각 통과했다. Python 진입점 QA와 계층 의존성 검사, 데스크톱 Rust 테스트 129개, SQLite 버전 도구의 Rust 테스트 3개 및 Python 대조 8개, PDF 14개와 DOCX 11개가 통과했다.

배포 그래프 테스트에서는 패키지 캐시·릴리스 검사 등 22개가 통과했다. 원격 `origin/main` 갱신이 필요한 그래프 시나리오 2개는 샌드박스에서 실행이 중단됐다.

| 환경 | 확인 결과 |
| --- | --- |
| macOS arm64 | Swift 개발·Sparkle 런처와 OCR, Rust 데스크톱·PDF 워커를 빌드했다. 개발 번들의 코드 서명과 엔진 경로 확인이 통과했다. 별도로 조립한 설치 경로에서 Python 모듈 95개, 정적 자산, JSONL 등록·렌더링, CLI 재조회, MCP 표준 입출력, PDF 워커 호출이 통과했다. 공식 DMG 조립은 Sparkle 캐시로 재시도한 뒤 고정 rhwp 소스 다운로드의 DNS 단계에서 중단돼 설치·업데이트 검증이 남았다. |
| Windows x64 | 설치 및 업그레이드 CI에 새 경로를 연결했다. 로컬 macOS 작업 트리에서 Windows 설치·업데이트는 미실행이다. |
| Axum | CI에서 같은 합성 DB로 Flask/Axum HTTP 계약을 재생한다. 로컬에서는 Cargo의 crates.io DNS 조회와 루프백 바인딩이 제한돼 Axum 실행이 남았다. |

## 5~7단계 공통 조판·Rust 의존 경계·종합 검사

기준판은 3·4단계 통합 후보 `a15e7f6c48972346d32d75ad6cbd652fb7a40c68`(architecture 기준 `9db837e2bf891d77a3b62b91499185556117f094` 포함)이고, 공식 main은 `4590885c07986fc3ad46ffa26ee42e36169151ba`이다. 4단계는 취소되지 않았으므로 보존 커밋 이관은 없다.

### 5단계 저장본 공통 조판

| 경로 | 내용 |
| --- | --- |
| `src/gitdoc/domain/layout.py` | 저장본 키(콘텐츠 SHA-256·형식·엔진 정책), 쪽 결과(`RenderedPage`), 폴백 사유(`LayoutFallback`)와 쪽 수·규격 일치 규칙 |
| `src/gitdoc/application/ports/layout.py` | `LayoutEngine`(정책·허용 검사·열기)과 문서 메모리 세션 `LayoutSession`(쪽 렌더·닫기) 포트 |
| `src/gitdoc/application/use_cases/layout.py` | `SavedPageLayouts`: SHA+정책 키의 쪽 캐시, 버전별 메모리 세션 재사용(LRU 2개), 원본 SHA 확인 후에만 엔진을 열고 실패·한도 초과·불일치는 사유와 함께 변환기 경로로 돌린다. 원본 바이트는 읽기만 한다. |
| `src/gitdoc/adapters/documents/hangul_layout.py` | `engines/hangul-native` 워커(`render` passive)를 포트로 감싼 어댑터. 정책은 워커 바이너리와 글꼴 디렉터리의 크기·수정 시각 해시다. |
| `src/gitdoc/bootstrap.py` | 워커 경로가 바뀌면 캐시를 새로 만드는 프로세스 단일 `SavedPageLayouts`와 잠금 |

웹 `GET …/preview/<page>.png`, MCP `render_document_page`와 `get_preview_info`는 단일 HWP·HWPX 버전에서 이 유스케이스를 거친다. 공통 조판의 쪽 수와 쪽 규격(허용 오차 1pt)이 이미 공개한 쪽 목록과 같을 때만 워커 픽셀을 쓰고, 그렇지 않으면 기존 래스터를 쓰며 사유를 남긴다. 웹 PNG는 `X-GitDoc-Layout` 헤더, 웹 미리보기 JSON과 MCP 결과는 `layout`(`engine`, `page_count`, `fallback_reason`, `fallback_detail`)으로 보고한다. 두 버전 정렬 비교는 내보낸 쪽 쌍을 유지하므로 `aligned_comparison` 사유를 쓴다. 다른 형식의 응답은 바뀌지 않는다. 워커가 없는 환경(Windows·Linux CI)은 `engine_unavailable`로 기존 경로를 그대로 쓴다.

남은 범위: PDF 내보내기는 아직 rhwp `export-pdf` 변환기를 쓴다(워커가 PDF를 내지 않음). 데스크톱 저장본 보기는 Rust PDFium 경로, 데스크톱 편집은 기존 상주 워커·초안 경로(`engines/hangul-native/README.md`)를 그대로 쓰며 이번 변경에서 편집 리비전·IME·선택 상태를 새 도메인 객체로 옮기지 않았다. 픽셀·좌표 비교와 입력→렌더 p50/p95 측정은 실행 환경의 검증 단계에서 수행한다.

### 6단계 Rust 의존 방향

`engines/version-reader`를 `domain`(무결성 규칙·코덱·델타), `ports`(`VersionStore`), `application`(내용·객체·이력 읽기), `adapters::sqlite`(rusqlite), `entrypoints::cli`(인자·표준 출력·종료 코드)로 나눴다. CLI 출력, 메시지와 종료 코드는 기존과 같다. 단위 검사는 메모리 더블로 실행하며 rusqlite를 쓰지 않는다. 같은 합성 저장소를 메모리 더블과 인메모리 SQLite 어댑터에 적용하는 공통 계약 `application::contract::check`를 두 구현이 모두 통과해야 한다.

`tests/test_rust_boundaries.py`는 추적·미추적 Rust 파일 전부를 등록 크레이트와 계층에 배정하고 `use`·경로 참조를 해석한다. 안쪽 계층은 안쪽 모듈, I/O 없는 표준 라이브러리, 크레이트가 지정한 순수 계산 크레이트(`flate2`, `sha2`, 포트는 없음)만 쓸 수 있다. `std::{fs, net, process, env, thread, os}`와 표준 입출력은 금지한다. 어댑터는 진입점을 참조할 수 없다. 미등록 크레이트, 계층형 크레이트의 미분류 파일과 크레이트 루트 누락도 실패한다. 주석·문자열 안의 경로는 무시하며 합성 위반 12건이 모두 검출되는지 같은 테스트가 확인한다.

| 크레이트 | 배정 |
| --- | --- |
| `engines/version-reader` | 파일별 5계층(미분류 금지) |
| `apps/desktop/native` | eframe 화면·IPC·인쇄·업데이트는 진입점, `src/paper.rs`(쪽 배치 규칙)는 도메인 |
| `apps/local-web` | Axum 서버는 진입점, `src/routing.rs`(읽기 경로 판정)는 도메인 |
| `engines/hangul-native`, `engines/pdf-tools` | rhwp·Skia·lopdf·셰이핑을 감싼 어댑터 |

데스크톱 크레이트의 업무 규칙 대부분은 아직 화면 모듈 안에 있다. 이후 추출하는 모듈은 이 표에 안쪽 계층으로 등록해 같은 검사를 받는다.

### 7단계 검사 연결

`Document editor regression`의 `release-catalog` 작업이 모든 PR과 main 푸시에서 `test_*_boundaries.py`(Python·Rust 의존 방향)를 실행한다. core 묶음은 `test_layout_*.py`와 `test_rust_boundaries.py`를 추가로 실행하고 기존처럼 `cargo test`로 버전 도구의 단위·계약 검사를 실행한다. 출시 QA 목록의 비교·미리보기 항목과 저장 최적화 항목에 새 소스와 회귀 테스트를 연결했다.

## 네이티브, 외부 도구 및 배포 기준선

| 기준 경로 | 현재 의존 방향 | 이관 |
| --- | --- | --- |
| `desktop/native/src/main.rs`, `screen.rs`, `office_editor.rs`, `pages.rs`, `paper*.rs`, `presentation.rs`, `presentation/*.rs`, `worksheet*.rs` | eframe 화면과 문서 작업 상태 → JSON 요청 → `bridge.rs` → `python -m desktop.bridge`. `presentation.rs` 계열이 편집 상태와 캔버스·글꼴·페이지를 함께 사용하고 `screen.rs`가 시트 모듈을 포함한다. 문서 편집 계약은 브리지의 `OPERATIONS`로 고정된다. | 3 편집 엔진/화면 경계, 4 시작·브리지 구성 |
| `desktop/native/src/bin/gitdoc-pdf.rs`, `docx_layout.rs`, `pdf_objects.rs`, `pdf_text_tools.rs`, `editor_fonts.rs`, `text_pixel_qa.rs` | PDF 및 DOCX 레이아웃 처리 → lopdf, 글꼴 셰이핑 및 래스터 라이브러리. `gitdoc-pdf.rs`에서 `docx_layout.rs`를 포함하며 Python의 PDF·DOCX 모듈에서 기존 바이너리를 호출한다. QA는 브리지와 렌더러 결과를 확인한다. | 3 |
| `desktop/hangul-native/src/*.rs`, `editor-geometry.rs`, `build.sh` | Python `desktop/hangul_native.py` → JSONL 워커 → rhwp의 문서 구조, 레이아웃 및 편집 엔진. 워커에는 `body_insert`, `draft`, `font_catalog`가 있고 빌드가 고정 rhwp 소스에 워커와 geometry를 구성한다. | 3 |
| `desktop/version_reader/src/main.rs`, `Cargo.toml`, `Cargo.lock` | `version_reader.py`의 읽기 선택기와 SQLite 어댑터의 압축 선택기 → 서브프로세스. Rust CLI가 rusqlite, flate2, sha2, serde_json을 사용하며 Python과 동일한 저장 표현을 읽는다. | 1 쓰기 호출 보존, 2 읽기 포트, 5 2049 정책 통합 |
| `desktop/local_web/src/{main,routing}.rs`, `local_web.py`, `app.py`, `browser_viewer.py` | 선택적 Axum/Hyper/Tokio 프런트 → Flask WSGI. 상세·비교·미리보기·다운로드 및 검토·붙여넣기 HTTP 계약은 Flask 라우트가 소유한다. | 2 조회, 3 렌더링, 4 서버 조립 |
| `desktop/GitDoc.swift`, `OCR.swift`, `native/src/{agent_setup,bridge,bug_report,printing,updates}.rs`, `native/build.rs` | macOS 시작과 앱 업데이트, Vision OCR, 운영체제 통합, CLI/MCP 등록과 프로세스 연결. Swift, Python, Cargo 빌드를 출시 스크립트에서 연결한다. | 3 OCR, 4 시작·서비스·패키징 |
| `preview.py`, `extract.py`, `editing.py`, `desktop/exporting.py`, `pdf_edit.py`, `pdf_ocr.py`, `docvers.py` | 미리보기 및 추출 → LibreOffice, rhwp, Poppler 등. PDF 편집 → 네이티브 도구, OCR → 로컬 도구, CLI 인쇄 → `lp`. 프로세스 시작은 브라우저 런처, Axum, 네이티브 앱/브리지에도 있다. | 3 도구 포트, 4 시작과 설치 경로 |
| `packaging/{macos.sh,windows.ps1,gitdoc.iss,smoke.py,smoke-hangul.py,desktop-migration.py}`, `desktop/build.sh` | macOS Resources/Windows app에 엔진 소스와 리소스를 복사하고 번들 Python과 네이티브 바이너리를 사용한다. 추적된 빌드 경로에는 PyInstaller 설정이 없다. 1에서 두 패키징 스크립트가 `src/`를 엔진 폴더의 같은 상대 경로로 복사하고, `smoke.py`가 설치본의 `gitdoc.*` 모듈도 엔진 폴더 안에서 import되는지 확인한다. | 1 패키지 포함, 4 설치 검증 |
| `.github/workflows/{document-objects,release,desktop-updates,macos-hangul-worker-cache}.yml`, `.github/scripts/ci_scope.py`, `qa/release/` | 기능별 회귀와 필수 게이트, macOS·Windows 설치 및 업그레이드 QA. `qa/release/catalog.json`이 실제 CLI, MCP, 브리지와 HTTP 라우트를 대조한다. | 1 저장 회귀 포함, 4 패키징, 5 최종 수집 및 의존성 검사 |
| `hub/src/{client,core,crdt,worker}.js`, `hub/drizzle/`, `hub/test/` | 협업 Hub의 클라이언트·서버·데이터 계층. npm 및 PGlite/Drizzle을 사용하며 데스크톱 Python import 그래프와 독립적이다. | 5 제품 범위 대조 및 기존 npm 계약 검증 |

## 기준 Python 모듈과 테스트 이관표

다음 표의 직접 의존은 시작 SHA에서 확인한 Python 소스 간 정적 import다. 실행 중 선택되는 외부 프로세스와 네이티브 모듈 경계는 위 표에 기록했다. 번호는 해당 모듈의 주 이관 단계이며 여러 경로에 걸친 계약은 각 단계에서 유지한다.

| 모듈 | 단계 | 제품 내부에서 직접 가져오는 모듈 |
| --- | --- | --- |
| `blank_documents.py` | 1 | `desktop.exporting`, `desktop_link`, `editing`, `extract`, `formats`, `odt_edit`, `preview`, `store`, `uploads` |
| `formats.py` → `src/gitdoc/domain/formats.py` | 1 | — |
| `revision_domain.py` → `src/gitdoc/domain/revisions.py` | 1 | `versioning` |
| `revision_ports.py` → `src/gitdoc/application/ports/revisions.py` | 1 | `revision_domain` |
| `revision_use_cases.py` → `src/gitdoc/application/use_cases/revisions.py` | 1 | `revision_domain`, `revision_ports` |
| `store.py` → `src/gitdoc/adapters/storage/sqlite_repository.py` | 1 | `revision_use_cases`, `version_objects`, `versioning` |
| `version_objects.py` → `src/gitdoc/adapters/storage/version_objects.py` | 1 | — |
| `versioning.py` → `src/gitdoc/domain/versioning.py` | 1 | `formats` |
| (편집 포트 구현) → `src/gitdoc/adapters/documents/editor.py` | 1 | `editing`, `uploads` |
| (조립) → `src/gitdoc/bootstrap.py` | 1 | 위 사용 사례와 어댑터, `uploads` |
| `page_alignment.py` | 2 | `extract`, `preview`, `store` |
| `pdf_visual_text.py` | 2 | `page_text` |
| `version_reader.py` | 2 | `store`, `version_objects` |
| `workflow.py` | 2 | `editing`, `revision_domain`, `revision_use_cases`, `store`, `uploads`, `versioning` |
| `delimited.py` | 3 | — |
| `desktop/cell_text.py` | 3 | `editing` |
| `desktop/document_objects.py` | 3 | `editing` |
| `desktop/docx_commands.py` | 3 | `desktop.document_objects`, `desktop.shape_editor`, `editing` |
| `desktop/docx_frames.py` | 3 | `desktop.docx_layout`, `font_policy`, `preview` |
| `desktop/docx_layout.py` | 3 | `editing`, `font_policy` |
| `desktop/docx_table_cells.py` | 3 | `desktop.cell_text`, `desktop.document_objects`, `editing`, `preview` |
| `desktop/edit_history.py` | 3 | `editing` |
| `desktop/editor_fonts.py` | 3 | `font_policy`, `page_text` |
| `desktop/exporting.py` | 3 | `extract`, `formats`, `preview` |
| `desktop/find_replace.py` | 3 | `editing`, `uploads` |
| `desktop/hangul_cell_appearance.py` | 3 | `desktop.hangul_cells`, `desktop.hangul_format`, `editing` |
| `desktop/hangul_cells.py` | 3 | `desktop.cell_text`, `desktop.document_objects`, `desktop.hangul_format`, `editing` |
| `desktop/hangul_format.py` | 3 | `desktop.document_objects`, `desktop.hangul_cells`, `editing`, `font_policy` |
| `desktop/hangul_native.py` | 3 | `desktop.editor_fonts`, `font_policy` |
| `desktop/hangul_paragraphs.py` | 3 | `desktop.document_objects`, `desktop.hangul_format`, `editing` |
| `desktop/legacy_word.py` | 3 | `desktop.exporting`, `editing` |
| `desktop/legacy_word_pictures.py` | 3 | `desktop.document_objects`, `editing` |
| `desktop/legacy_word_tables.py` | 3 | `desktop.document_objects`, `editing` |
| `desktop/legacy_word_text.py` | 3 | `editing` |
| `desktop/object_move.py` | 3 | `desktop.document_objects`, `desktop.docx_commands`, `desktop.hangul_cells`, `desktop.hangul_format`, `desktop.shape_editor`, `editing`, `preview` |
| `desktop/paged_editor.py` | 3 | `desktop.cell_text`, `desktop.document_objects`, `desktop.docx_commands`, `desktop.docx_frames`, `desktop.docx_layout`, `desktop.docx_table_cells`, `desktop.edit_history`, `desktop.editor_fonts`, `desktop.exporting`, `desktop.find_replace`, `desktop.hangul_cell_appearance`, `desktop.hangul_cells`, `desktop.hangul_format`, `desktop.hangul_native`, `desktop.hangul_paragraphs`, `desktop.legacy_word`, `desktop.legacy_word_pictures`, `desktop.legacy_word_tables`, `desktop.legacy_word_text`, `desktop.object_move`, `desktop.paged_preview`, `desktop.shape_editor`, `desktop.table_clipboard`, `editing`, `font_policy`, `page_text`, `preview`, `render_trace`, `uploads` |
| `desktop/paged_preview.py` | 3 | `font_policy`, `preview` |
| `desktop/pdf_exports.py` | 3 | `extract`, `preview` |
| `desktop/presentation.py` | 3 | `desktop.edit_history`, `desktop.editor_fonts`, `desktop.find_replace`, `desktop.slide_native`, `desktop.slide_rust`, `editing`, `font_policy`, `page_alignment`, `page_text`, `preview`, `uploads` |
| `desktop/shape_editor.py` | 3 | `desktop.document_objects`, `desktop.hangul_format`, `editing` |
| `desktop/slide_native.py` | 3 | `desktop.editor_fonts`, `font_policy` |
| `desktop/slide_rust.py` | 3 | `editing`, `uploads` |
| `desktop/table_clipboard.py` | 3 | `desktop.document_objects`, `desktop.hangul_cells`, `desktop.hangul_format`, `desktop.object_move`, `desktop.shape_editor`, `editing` |
| `desktop/writer_preview_worker.py` | 3 | — |
| `document_render.py` | 3 | `desktop.bridge`, `page_alignment`, `pdf_visual_text`, `preview` |
| `editing.py` | 3 | `delimited`, `desktop.exporting`, `desktop.legacy_word`, `extract`, `formats`, `odp_edit`, `odt_edit`, `pdf_edit`, `pdf_objects`, `pdf_ocr`, `pdf_text_edit`, `preview` |
| `extract.py` | 3 | `delimited`, `formats`, `legacy_slides`, `preview` |
| `font_policy.py` | 3 | `store` |
| `legacy_slides.py` | 3 | — |
| `odp_edit.py` | 3 | `formats`, `odt_edit` |
| `odt_edit.py` | 3 | `formats` |
| `page_text.py` | 3 | `preview`, `store` |
| `pdf_edit.py` | 3 | `store` |
| `pdf_objects.py` | 3 | `font_policy`, `pdf_text_edit` |
| `pdf_ocr.py` | 3 | `page_text`, `pdf_objects`, `pdf_text_edit`, `preview` |
| `pdf_text_edit.py` | 3 | `preview` |
| `preview.py` | 3 | `delimited`, `desktop.docx_layout`, `font_policy`, `formats`, `render_trace`, `store` |
| `render_trace.py` | 3 | — |
| `uploads.py` | 3 | `extract`, `formats` |
| `workbook.py` | 3 | `delimited`, `desktop.exporting`, `extract`, `formats`, `preview` |
| `app.py` | 4 | `browser_viewer`, `delimited`, `document_render`, `editing`, `extract`, `formats`, `local_web`, `page_alignment`, `page_text`, `preview`, `store`, `version_objects`, `version_reader`, `workbook`, `workflow` |
| `browser_viewer.py` | 4 | `store` |
| `desktop/agent_setup.py` | 4 | `store` |
| `desktop/bridge.py` | 4 | `blank_documents`, `browser_viewer`, `delimited`, `desktop.agent_setup`, `desktop.bug_report`, `desktop.editor_fonts`, `desktop.exporting`, `desktop.legacy_word`, `desktop.paged_editor`, `desktop.pdf_exports`, `desktop.presentation`, `desktop_link`, `document_render`, `editing`, `extract`, `font_policy`, `formats`, `legacy_slides`, `page_alignment`, `page_text`, `pdf_edit`, `pdf_objects`, `pdf_text_edit`, `preview`, `render_trace`, `store`, `uploads`, `version_reader`, `workbook`, `workflow` |
| `desktop/bug_report.py` | 4 | `store` |
| `desktop/update_windows.py` | 4 | `store` |
| `desktop_link.py` | 4 | `store` |
| `docvers.py` | 4 | `browser_viewer`, `desktop.bridge`, `desktop.exporting`, `desktop.legacy_word`, `desktop_link`, `font_policy`, `mcp_server`, `preview`, `store`, `uploads` |
| `local_web.py` | 4 | `browser_viewer` |
| `mcp_server.py` | 4 | `blank_documents`, `browser_viewer`, `delimited`, `desktop.bridge`, `desktop.bug_report`, `desktop.exporting`, `desktop_link`, `document_render`, `editing`, `extract`, `formats`, `preview`, `store`, `uploads`, `workbook`, `workflow` |

아래 파일은 모두 `tests/` 기준이다. 도우미와 벤치마크는 사용하는 테스트 경로의 검증과 함께 관리한다.

- 1단계 · `benchmark_version_storage.py`, `test_desktop_review.py`, `test_revision_transactions.py`, `test_revision_use_cases.py`, `test_version_storage.py`, `test_revision_boundaries.py`, `test_revision_roundtrip.py`, `test_revision_write_failures.py`

1단계 테스트의 구분은 다음과 같다. 테스트 디렉터리 재배치는 2050 카드가 소유하므로 파일은 현재 수집 경로(`tests/test_revision_*.py`)에 두었다.

| 구분 | 사례 |
| --- | --- |
| unit | `test_revision_use_cases.py` 전체, `test_revision_boundaries.RevisionBoundaryTests.test_business_save_only_calls_its_ports`(SQLite 연결·외부 프로세스 0회), `test_write_dependency_direction`(합성 위반 포함) |
| contract | `test_repository_ports_share_stale_base_and_approval_contract`(테스트 더블과 SQLite 어댑터), `test_editor_ports_share_workbook_paste_contract`(테스트 더블과 편집 엔진 어댑터) |
| integration | `test_revision_transactions.py`(실패 주입 후 버전·객체 수와 이력 보존, 재시도), `test_revision_write_failures.test_write_failure_atomicity`(구성 지점의 편집기·저장·헤드 이동·시계 실패 주입), `test_version_storage.py`, `test_desktop_review.py` |
| e2e | `test_revision_roundtrip.test_write_path_legacy_roundtrip`: 기준 체크아웃(`GITDOC_REVISION_BASELINE`)의 CLI·MCP 도구로 만든 DB를 복사해 새 코드의 CLI·데스크톱 브리지로 편집·검토·커밋·재열기하고 새 DB와 결과를 대조 |
- 2단계 · `test_branch_reset.py`, `test_branch_split.py`, `test_page_alignment.py`, `test_pdf_visual_changes.py`, `test_recorded_insertions.py`, `test_version_reader.py`
- 3단계 · `test_additional_formats.py`, `test_blank_documents.py`, `test_document_objects.py`, `test_docx_commands.py`, `test_docx_editor_selection.py`, `test_docx_preview_experiment.py`, `test_docx_rust_layout.py`, `test_docx_tracked_changes.py`, `test_font_policy.py`, `test_hangul_continuous_pages.py`, `test_hangul_format.py`, `test_hangul_native_draft.py`, `test_hangul_native_edits.py`, `test_hangul_paragraph_break.py`, `test_hangul_table_cells.py`, `test_hangul_table_clipboard.py`, `test_hangul_text_edit_preservation.py`, `test_inline_table_cells.py`, `test_legacy_slides.py`, `test_legacy_word_objects.py`, `test_legacy_word_review.py`, `test_legacy_word_structure.py`, `test_legacy_word_tables.py`, `test_legacy_word_text.py`, `test_odp_native.py`, `test_odp_native_edit.py`, `test_ods_direct_read.py`, `test_office_blocks.py`, `test_office_docm_editing.py`, `test_office_odt.py`, `test_office_text_edit_data_preservation.py`, `test_office_text_edit_style_ranges.py`, `test_office_word_fidelity.py`, `test_page_text.py`, `test_paged_editor_rendering.py`, `test_pdf_edit.py`, `test_pdf_objects.py`, `test_pdf_ocr.py`, `test_pdf_text_edit.py`, `test_pdf_text_edit_preservation.py`, `test_presentation_edit.py`, `test_render_trace.py`, `test_slide_isolation.py`, `test_slide_native.py`, `test_slide_rust_pilot.py`, `test_worksheet_desktop.py`, `text_pixel_checkpoint.py`
- 4단계 · `browser_scroll_fixtures.py`, `test_agent_setup.py`, `test_browser_workspace.py`, `test_bug_report.py`, `test_ci_scope.py`, `test_desktop_updates.py`, `test_engine_contract.py`, `test_installed_text_qa.py`, `test_mcp_document_tools.py`, `test_web_qa_cleanup.py`
