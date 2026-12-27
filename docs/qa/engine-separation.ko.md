# GitDoc 제품 검사와 외부 엔진 계약

기준 워크트리와 로컬 `origin/main`은 `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`이었다. 이 커밋에는 공식 기준 `d58184e94d56b2a94496186d0012c37b2e8744ad`와 클린 아키텍처 기준 `40ceab042818a49660df336da42db479c327bb46`을 두 부모로 갖는 병합 `455fdefaecc38ac56840ba0538202b0d0bcb2e56`이 포함돼 있다. 이 작업은 미배정 모킹 카드 `e96f79e2-ee4d-5eb5-b637-63a19b93e18a`의 대체 범위다. 카드의 실제 상태는 할당된 그래프에서 관리한다.

## 실행 조건

```sh
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p 'test_revision_*.py' -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p 'test_branch_*.py' -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_entrypoint_integration.py -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_browser_workspace.py -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_mcp_document_tools.py -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_hangul_port_contract.py -v
python -B -m qa.engine_contracts.product_tests -- discover -s tests
python -B -m qa.engine_contracts.product_tests --command -- python -B -m qa.release.web.check_local_contract --wsgi
python -B -m unittest qa.engine_contracts.test_product_guard -v
python -B -m unittest qa.engine_contracts.test_sqlite -v
GITDOC_RHWP_CONTRACT_ARCHIVE=dist/cache/rhwp-v0.9.0-macos-aarch64.tar.gz \
  python -B -m unittest qa.engine_contracts.test_rhwp -v
PYTHONPATH=tests DOCVERS_RHWP=/path/to/pinned/rhwp \
  python -B -m unittest discover -s qa/engine_contracts/hangul_regressions -v
```

- 제품 명령에는 가드 활성 로그가 있어야 하며 차단 시도가 0건이어야 한다. 가드는 Python SQLite 연결, 등록된 엔진 실행 경로와 자식 `PATH`의 심볼릭 링크, SQLite ctypes 심볼, 보호 설정을 잃은 Python 자식 실행을 감지한다. 음성 대조에는 메모리·파일 연결, Python 자식, SQLite CLI, ctypes, Rust 읽기 엔진, rhwp 직접·셸·별칭·네이티브 워커 실행을 포함했다. 인터프리터 밖의 직접 링크나 임의 네이티브 프로세스의 후손은 이 Python 가드로 관찰할 수 없다.
- SQLite 계약은 SQLite 3.53.1의 `sqlite_source_id()`, 초기화된 `sqlite_schema`의 SHA-256과 합성 입력 SHA-256을 확인한다. 파일 DB는 각 사례에서 새로 생성하고 트랜잭션마다 다시 연결한다. 동시에는 같은 기준 head에서 독립 연결 두 개가 경쟁한다. Rust 읽기 호환성은 `Cargo.lock`의 `libsqlite3-sys 0.35.0`에 번들된 SQLite 3.50.2를 사용했다. Rust 경계는 별도 바이너리의 SHA-256과 호환성 결과를 남긴다. [SQLite 계약](../../qa/engine_contracts/sqlite-v1.json)
- rhwp 계약은 공식 0.9.0 아카이브 SHA-256과 출력 버전을 확인한다. 두 형식은 해시가 선언된 스캐폴드에서 생성한다. 산출 포맷, 재열기 텍스트, 페이지 수, 섹션 배치, 열의 존재와 GitDoc 오류를 대조한다. 제품 더블에서 시간 초과를 주입하고 임시 산출물 삭제를 확인했다. 실엔진의 시간 초과 및 네이티브 워커와의 동등성은 미확인이다. 로컬 다운로드는 DNS 오류로 실패했고 작업 트리에서 고정 아카이브를 찾지 못했다. [rhwp 계약](../../qa/engine_contracts/rhwp-v1.json)
- 격리 CI는 선언, 어댑터, 엔진 소스, 패키징 버전 입력 또는 검사 변경에서 실행한다. SQLite와 rhwp 작업을 각각 실행하며 로그를 서로 다른 아티팩트로 올린다. GitHub 실행 결과는 아직 관측하지 않았다. [엔진 계약 워크플로](../../.github/workflows/engine-contracts.yml)

## 사건 대조

| 이관 전 사례 | 제품 확인 | 격리 계약 확인 |
| --- | --- | --- |
| `test_revision_transactions` 저장·재시도, 승인 실패, 같은 기준에서 두 저장, 반려 및 이전 본문 읽기 | 동일 테스트 이름과 메모리 RevisionRepository, `test_revision_write_failures.test_write_failure_atomicity` | `review_commit`, `write_rollback`, `head_race`, 상태·중복·외래 키 제약 사례. `compatibility/test_revision_persistence.py`에서 실제 SQLite 객체 저장 실패와 트리거 롤백 후 재시도, 반려 기록·본문·두 head 재조회 |
| `test_revision_boundaries` 저장소 정상·stale, 쪽 나눈 이력, 누락 기록, 비교와 브랜치 | 가짜 포트와 같은 사용자 오류·이력·비교 단언 | `review_commit`, `head_race`, `history_and_lookup` |
| `test_desktop_review` 자동 확정, 검토 설정 변경, 기존 대기 승인 | `test_desktop_review`의 정책 규칙과 `test_revision_entrypoint_contract`의 실제 브리지 JSON·Flask HTTP·등록 MCP 도구 입력/출력 | `review_commit` |
| `test_branch_reset`, `test_branch_split` 동시 복원, 복구 브랜치, 분리 시 원본 보존·검토 기록·롤백·중복 방지 | 기존 테스트를 업무 유스케이스와 `MemoryBranches`로 실행. `test_revision_entrypoint_contract.SplitEntrypointContractTests`에서 분리 확인, 데스크톱·웹 이전 링크와 등록 MCP 응답 대조 | `compatibility/test_branch_reset.py`, `compatibility/test_branch_split.py`의 기존 파일 DB·트리거·외래 키·MCP stdio 검사 7건 |
| `test_entrypoint_integration`의 게시 런처, CLI 등록, 이력·비교·브랜치, 원본·PDF 내보내기와 잘못된 확장자 | 같은 테스트 ID와 단언을 구성한 합성 응답 및 렌더 포트로 실행. 가드는 런처 검사의 자식 Python에서도 활성화 | SQLite 재열기와 물리 저장은 `test_sqlite`와 `compatibility/` |
| `test_browser_workspace`의 붙여넣기, 정책 전환, 앞선 버전 요청에서 충돌 | 같은 테스트 ID와 Flask 라우트·HTML 단언을 메모리 포트에서 실행. 클립보드, 분기·기준 ID, 정책 적용 인수 검증 | `review_commit`, `head_race` |
| `test_mcp_document_tools` PDF 페이지 이동·삽입, 미리보기 이미지, 내보내기 충돌 | 기존 테스트 ID, 등록된 MCP 도구와 PDF 처리. GitDoc 버전과 조판 이력은 메모리 포트에서 읽는다 | 초안과 부모 유지 조건은 `review_commit`, 실제 PDF 엔진은 제품 검사에서 유지 |
| `test_revision_roundtrip`, `test_engine_contract` 실제 stdio와 DB 파일, 다른 작업 공간, CLI 상태·오류 | 검토 진입점 대표 사례에서 정상·잘못된 입력과 호출 인수 확인 | 같은 원래 테스트를 `compatibility/`에서 실행 |
| `test_version_storage`, `test_version_reader`, 실 Rust 스냅샷·재열기 | 저장 오류를 더블로 주입하고 검토·버전 상태 대조 | `compatibility/`의 원래 단언과 `RustParityTests.test_experimental_rust_snapshots_reopen_in_both_readers` |
| HWP·HWPX 기존 텍스트 편집/재열기 및 조판 | `test_hangul_port_contract`의 대표 편집, 실패 및 정리. `test_layout_use_cases`의 조판 포트와 `test_hangul_native_edits`의 워커 프로토콜 | `hwp_reopen`, `hwpx_reopen` 및 오류 사례는 아직 실엔진 미검증. 설치본 네이티브 소스 테스트를 `hangul_native/`로 이동 |
| 출시 카탈로그 등록 목록 및 웹 사전 검사 | `test_catalog` 목록 더블, `test_web_preflight` 자식 프로세스 결과 더블. 등록 집합, 실제 경로와 종료 코드별 로그 단언 유지 | 후보 앱 조작은 설치본 검증에서 별도로 필요 |

## 최초 이관 후의 점검

| 엔트리 | 엔진 접근 경로 | 상태 |
| --- | --- | --- |
| Python 기본 검색 `unittest discover -s tests` | 문서 객체, Office·PDF·한글 편집 및 MCP 시나리오가 저장소 초기화·실제 어댑터를 호출 | 브랜치·게시 런처·브라우저 작업 공간·저장/검토의 이관 및 개별 가드 검증 완료. 전체 기본 명령 이관 대기 |
| Office·PDF 회귀와 브라우저 Docker | Office·PDF의 일부 편집·저장 경로는 메모리 저장소로 전환했다. 브라우저 스크롤 서버는 합성 미리보기와 메모리 저장소를 사용한다. `qa/release/web/check_axum_contract.py`는 SQLite 파일 복제로 두 서버를 대조한다. | 선택 검사만 통과. 전체 Office 실행, Chromium 및 Axum 대조 미검증 |
| 기존 한글 회귀 | `document-objects.yml`의 Hangul 그룹 → 합성 스캐폴드·렌더·편집·네이티브 워커 | 빈 문서의 제품 등록·저장과 설치본 왕복을 분리했다. 문서 객체·표·레이아웃의 실엔진 CI 경로가 남아 있다. |
| 데스크톱 Rust와 FFI | `apps/desktop/native`의 브리지/네이티브 실행, `engines/version-reader`의 번들 SQLite, Python ctypes. Rust reader 계약만 격리 실행, Python 가드의 알려진 CLI 호출과 ctypes 음성 대조만 확인 | 네이티브 전체 및 직접 링크 검출 미확인 |
| 설치·조작 | `packaging/smoke.py`, `packaging/smoke-hangul.py`, `qa/release/installed.py`의 설치 후보 실제 DB·포맷. macOS native layout은 `qa/engine_contracts/hangul_native`에 연결 | 제품 입력/업무 결과와 후보 엔진 관찰의 나머지 이관 및 실제 설치 검증 대기 |
| Hub | `hub/test/database.mjs`의 Node SQLite 저장소와 `hub/test/hub.test.mjs` 호출 | 별도 서비스 테스트에서 발견. 이관 미확인 |
| 개발 그래프 운영 DB | `dev/langgraph/`의 프로젝트 설정과 그래프 운영 저장소 | 제품 테스트 이관 범위 밖 |

## 로컬 결과

합성 SQLite 계약 사례 7개와 변이 대조를 통과했다. 롤백이 없는 더블은 `write_rollback`에서, 잘못된 기대 head는 실제 SQLite의 `review_commit`에서 실패했다. rhwp 제품 더블이 손상 형식을 성공으로 취급하도록 바꾼 변이도 `unsupported`에서 실패했다.

전후의 동일 사건 네 가지를 같은 macOS arm64와 CPython 3.12.14에서 각 9회 실행했다. 새 바이트코드 캐시 경로와 새 임시 저장소를 사용하고, 인터프리터 시작부터 종료까지 측정했다. 운영체제 파일 캐시는 삭제하지 않았다. 이 표본은 저장·검토 수직 단위이며 전체 제품 검사 백분위와 실제 rhwp 시간은 미측정이다. 기존 전체 revision 패턴 21건은 실행 기록을 보존했고 기존 Rust 빌드 조건에 따른 스킵 1건은 후보의 격리 Python·Rust 호환성 검사 21건에서 확인했다. Rust 단위 검사 10건도 통과했다. [측정 원자료](../../qa/perf/engine-separation/timings.json) · [기존 revision 검사 원자료](../../qa/perf/engine-separation/revision-suite-baseline.json) · [revision 가드](../../qa/perf/engine-separation/revision-audit.json) · [한글 가드](../../qa/perf/engine-separation/hangul-audit.json)


| 같은 저장·검토 사건 4건 | p50(초) | p95(초) |
| --- | ---: | ---: |
| 이관 전 제품 검사 | 1.261 | 1.899 |
| 이관 후 제품 검사 | 1.083 | 1.705 |
| 격리 SQLite 계약 | 1.120 | 1.629 |

게시 런처 시나리오를 같은 기기에서 별도로 9회씩 실행했다. 이관 전 p50은 3.784초, p95는 4.607초였다. 가드 시작 시간을 포함한 이관 후 p50은 3.898초, p95는 4.679초였다. 매번 새 임시 폴더와 바이트코드 경로를 사용했고 운영체제 파일 캐시는 유지했다. [게시 런처 측정 원자료](../../qa/perf/engine-separation/launcher-timings.json)

후보 revision 29건, 브랜치 6건, 게시 런처 3건, 브라우저 작업 공간 12건, MCP 문서 도구 2건, 대표 한글 어댑터 2건에서 SQLite·rhwp 호출 시도 0회를 기록했다. 게시 런처 가드 로그에는 부모·자식 Python의 활성화가 모두 있다. 격리 브랜치 검사 7건, 가드 음성 대조, CI 변경 선택 15건, 출시 QA 검사 21건도 통과했다. [브랜치 가드](../../qa/perf/engine-separation/branch-audit.json) · [게시 런처 가드](../../qa/perf/engine-separation/entrypoint-audit.json) · [브라우저 작업 공간 가드](../../qa/perf/engine-separation/browser-workspace-audit.json) · [MCP 문서 도구 가드](../../qa/perf/engine-separation/mcp-tools-audit.json)

## 추가 이관과 확인

| 이관 전 사건 | 제품 검사 | 격리 엔진 관찰 |
| --- | --- | --- |
| PDF 이동·선별 추출·충돌 롤백·웹과 MCP에서 내보내기 | `test_pdf_edit`의 기존 JSON 메시지와 단언을 같은 메모리 저장소에서 처리. `test_recorded_insertions`는 같은 네 검증 사건에서 조판 계보와 페이지 위치를 확인 | 물리 DB 쓰기·재열기와 head 경합은 SQLite 계약. PDF 바이트와 파일 출력은 제품 테스트에서 그대로 검증 |
| ODT 편집·거절·저장·재등록 | `test_office_odt`의 가드가 적용된 데스크톱 자식 프로세스, 기존 ZIP 구조와 원본 보존 단언 | 메모리 저장소를 사용해 실제 ODT 파일을 처리 |
| ODP·ODS 재열기와 데스크톱·웹·MCP 조회 | `test_odp_native`, `test_ods_direct_read`에서 유스케이스 및 실제 입출력 형식을 메모리 저장소와 함께 실행 | 파일 DB 호환성은 SQLite 계약에서 확인 |
| 설치 스킬 갱신과 읽기 전용 MCP 도구 등록 | `test_agent_setup`의 가드 적용 MCP stdio와 에이전트 CLI 상태 더블 | 설치된 에이전트 자체의 실행은 미검증 |
| 신고 전송 동의·예약·재시도·응답 분실 후 중복 억제 | `test_bug_report`가 합성 HTTP 응답과 예약 기록 더블에 같은 네 사례 적용 | `compatibility/test_report_ledger.py`가 동일 사례를 임시 SQLite 파일에서 실행 |
| 브라우저 HWP 다중 페이지 스크롤과 미리보기 | 메모리 저장소와 합성 HWP 더블의 11쪽 PDF를 브라우저 fixture에 입력. Flask 제목·대조·마지막 페이지 PNG를 확인 | Chromium 스크롤 동작과 실제 다중 페이지 HWP 레이아웃은 각각 검증 대기 |
| 빈 HWP/HWPX 데스크톱·MCP 등록과 반복 저장 | `test_blank_documents.test_hangul_desktop_and_mcp_register_and_save_synthetic_versions`에서 등록 ID·버전·브랜치·원본 보존 확인 | 설치 검사의 `test_blank_hangul_roundtrip.py`에 실제 OLE·ZIP 구조, 캔버스 편집, 미리보기, MCP stdio의 원래 단언을 보존. 설치 후보에서 실행 대기 |
| 여러 문서 형식의 실제 변환·내보내기와 과거 구현 대조 | `test_format_migration`의 형식 포트, 특수 편집 및 워크북 경계 6건 | `python -B -m unittest qa.engine_contracts.format_regressions.test_format_replay -v`로 별도 실행. 이번 환경에서 변환기 전체 실행 미확인 |

제품 선택 검사 124건과 빈 한글 문서 선택 검사 2건이 모두 통과했고, 각 명령에서 SQLite·rhwp 차단 시도는 0건이었다. SQLite 실엔진 사례 7개와 변이, 가드 음성 대조, 신고 예약 실엔진 사례가 포함된 10개 검사도 통과했다. Rust reader는 오프라인 잠금 빌드 뒤 단위 검사 10건과 SQLite 호환 검사 9건이 통과했다. [제품 호출 기록](../../qa/perf/engine-separation/product-audit.json) · [빈 한글 문서 호출 기록](../../qa/perf/engine-separation/blank-hangul-audit.json) · [SQLite 사례 결과](../../qa/perf/engine-separation/sqlite-isolated.json)

전체 기본 검색은 `test_document_objects`의 한글 클래스 설정에서 rhwp 실행 시도 1건을 차단하고 실패했다. [전체 검색의 실패 기록](../../qa/perf/engine-separation/full-discovery-failed-audit.json)

전체 기본 검사의 가드 증명은 미완료다. 네이티브 직접 링크와 임의 자식 프로세스에 대한 검출기, 남은 한글 문서 객체·레이아웃 회귀, Axum 리플레이, Hub 및 출시 후보 검사를 위 표의 부분 결과로 대체할 수 없다. 라이브 브라우저와 설치 후보도 이 샌드박스에서 검증하지 못했다. rhwp 실엔진 명령은 공식 아카이브가 없어 준비 단계에서 중단됐다. 고정된 아카이브를 내려받을 수 있는 격리 실행 환경에서 정상·오류 및 계약 변이 결과를 확인해야 한다.

PDF 페이지 삽입·삭제와 이력 대조 동일 4건을 기준 SHA와 후보에서 번갈아 9회씩 실행했다. 실행마다 새 합성 저장소와 바이트코드 캐시 경로를 사용했고 운영체제 파일 캐시는 유지했다. 프로세스 시작부터 종료까지의 시간에 제품 가드 시작 비용을 포함했다. 기준 p50/p95는 3.540/8.081초, 후보는 7.190/13.779초였다. 전체 제품 검사 성능과 rhwp 계약 검사 시간은 미측정이다. [페이지 이력 측정 원자료](../../qa/perf/engine-separation/insertion-timings.json)

## 후속 이관과 검증 상태

| 이전 경로와 사건 | 제품 검사 | 격리 검사와 확인 상태 |
| --- | --- | --- |
| HWP/HWPX 물리 왕복과 서식, 표, 글리프, 연속 페이지, 조판 워커 | 합성 HWPX의 문자 범위·Undo/Redo·저장과 재등록, 표 복사·잘라내기·붙여넣기와 보호 조건, 문단 나누기, 표·도형 이동과 워커 프로토콜 | 이전 사례 45개를 `hangul_regressions/`에서 수집했다. 로컬 바이너리로 문단 저장·재열기, 입력 Undo/Redo, 빈 셀 과정을 각각 확인했다. 전체 격리 실행 및 네이티브 macOS 워커 검증은 대기 중이다. [이전·이후 사례 목록](../../qa/perf/engine-separation/hangul-physical-case-map.json) |
| PDF 색·본문·텍스트 상자와 보호 픽셀 | 저장소 더블의 컨텍스트를 실제로 시작하도록 고쳐 기존 8건을 실행했다. 호출 시도 0건이었다. | 물리 저장과 재연결은 SQLite 계약에서 확인했다. [가드 기록](../../qa/perf/engine-separation/pdf-preservation-audit.json) |
| 웹 대조의 SQLite 시드와 복제 | 같은 합성 버전·브랜치를 프로세스별 메모리 저장소에 등록한다. Flask WSGI에서 기존 라우트와 정책 변경 응답을 확인했다. | Axum은 오프라인 빌드가 됐다. 루프백 바인딩이 거부돼 Flask와 Axum의 실제 HTTP 재생은 시작하지 못했다. [WSGI 응답 원자료](../../qa/perf/engine-separation/web-wsgi-replay.log) · [WSGI 가드](../../qa/perf/engine-separation/web-wsgi-audit.json) |
| 기본 Python 검색과 자식 프로세스 | 한글 제품 검사 35건과 출시 QA 21건이 각각 통과했다. 제품 기본 검색은 437건을 실행했고 대상 엔진 호출 시도가 0건이었다. LibreOffice·Poppler의 중첩 샌드박스 실행이 종료 코드 71을 반환해 오류 21건, 건너뛴 사례 17건을 기록했다. | 가드 음성 대조가 Python 자식, POSIX 손자 프로세스의 PATH 명령과 최상위 래퍼의 절대 네이티브 경로를 감지했다. 정적 링크와 임의 네이티브 라이브러리 호출에 대한 실행 차단은 미완료다. [전체 검색 결과](../../qa/perf/engine-separation/full-discovery-zero-attempts.json) · [가드 음성 대조](../../qa/perf/engine-separation/sqlite-and-guard.log) |
| 출시 후보 패키지 및 실제 설치 | 등록·편집·저장·재열기와 MCP/웹 응답은 위 제품 검사에서 확인한다. | 설치본의 실제 DB와 네이티브 워커를 함께 쓰는 패키지·브라우저·데스크톱 시나리오가 남아 있다. 출시 후보 전체에서 제품·엔진 관찰을 분리한 검증은 미완료다. |
| Hub의 Node SQLite와 D1 바인딩 | 제품 Python 검색 및 로컬 Flask/Axum과 별도 엔트리다. | `hub/test/database.mjs`의 `node:sqlite` 사용과 해당 업무 검사 이관이 남아 있다. |

로컬에 이미 설치된 rhwp 0.9.0 CLI의 SHA-256은 `5edc3303a56b6e5c9e4c364dccd1ae239cd61f6bb78358e6d00e8b7e803b50e3`였다. 합성 HWP/HWPX 재열기, 검색 불일치, 손상 입력, 미지원 포맷의 공통 사례 5개와 틀린 레이아웃 기대값 변이를 확인했다. 실엔진 시간초과 등가성은 미확인이다. 로컬 진단에는 외부 프로세스 샌드박스를 유지하고 중첩된 `sandbox-exec` 호출을 테스트 프로세스에서 생략했다. 공식 아카이브 해시 검증과 CI 실행 결과는 대기 중이다.

같은 macOS arm64와 CPython 3.12.14에서 각 실엔진 계약을 별도 프로세스로 9회 실행했다. 각 실행에는 새 캐시·DB 경로를 부여하고 운영체제 파일 캐시는 유지했다. 프로세스 시작에서 종료까지의 p50/p95는 SQLite 0.690/0.920초, 로컬 rhwp 진단 1.242/1.383초였다. 전체 제품 검사의 성공한 전후 표본을 확보한 뒤 별도로 비교해야 한다. [격리 검사 시도별 시간과 결과](../../qa/perf/engine-separation/isolated-timings.json)

## 네이티브·Hub·설치본 후속 검증

| 이전 검사 | 기본 제품 검사와 합격 조건 | 격리 검증과 합격 조건 |
| --- | --- | --- |
| Rust 데스크톱 제어 및 픽셀 검사 | `qa.engine_contracts.native_product_tests`가 Cargo 테스트 실행 파일의 정의·미정의 심볼을 확인한 뒤 합성 UI 테스트를 실행한다. 엔진 심볼 또는 PATH·Python 가드의 차단이 있으면 실패한다. | 실제 캔버스·저장·재열기는 `desktop/test-text-pixels.sh engine-canvas` 및 `engine-docx-rust-canvas`에서 각각 검사한다. 기존 픽셀과 재열기 단언을 유지했다. |
| Hub HTTP, 동시 CRDT 편집, 권한, 체크포인트·브랜치 병합과 MCP | `npm test`가 동일 시나리오에서 메모리 D1을 사용한다. Node의 SQLite·자식 프로세스·네이티브 애드온 차단과 SQLite 로딩 시도 계수를 확인한다. | `npm run test:sqlite-contract`가 같은 시나리오와 D1 커밋·롤백 사례를 임시 파일 DB에서 재생한다. Node·SQLite source ID·마이그레이션 해시가 고정값과 같아야 한다. |
| 설치 파일·Python·리소스, CLI 도구 등록, 웹 상태와 정적 경로 | `packaging/smoke.py`의 기본 호출에서 패키지 구조와 웹·CLI 진입점을 확인한다. CLI 초기화만 더블로 교체한다. 격리 옵션을 적용한 Python 자식 셋이 가드를 활성화하고 DB가 생기지 않아야 한다. | 설치본 바이트와 서명은 플랫폼별 패키지 검사에서 확인한다. |
| 설치 브리지·CLI·MCP가 동일 PDF 등록을 조회하는 케이스와 PDF 재흐름 비교 | `test_entrypoint_integration`, `test_pdf_edit`, `test_mcp_document_tools`에서 원래 진입점의 합성 저장소·응답을 확인한다. | `packaging/smoke.py --installed-engine-contract`에서 패키지 런타임이 사용자 경로를 합성 프로필로 지정하고 같은 디스크 DB를 다시 읽으며 앱 설치 디렉터리를 보존해야 한다. |
| 설치 HWP/HWPX와 네이티브 조판 | `test_blank_documents`, `test_hangul_port_contract`, `test_layout_use_cases`가 등록·저장·응답·조판 포트를 확인한다. | `packaging/smoke-hangul.py` 및 설치 네이티브 조판 계약에서 물리 포맷 재열기와 조판 워커 응답을 확인한다. |
| Windows 서명 업데이트와 설치 실패 복구 | `packaging/test-windows-update.ps1`가 합성 저장 파일과 설정의 해시를 업그레이드·복구 뒤 대조한다. DB 파일 경로에는 고정된 합성 바이트를 쓴다. | 설치본의 실제 DB 재열기는 `packaging/smoke.py --installed-engine-contract`에 포함한다. |
| 이전 릴리스에서 생성한 문서·검토 설정을 후보에서 재열기 | 저장·검토·이력 결과는 `test_revision_transactions`와 `test_entrypoint_integration`에서 확인한다. | `packaging/desktop-migration.py seed`와 `verify`가 격리된 이전 앱과 후보에서 DB를 공유하며 기존·변경 버전, 검토 설정, PDF 회전을 확인한다. |
| `desktop.docx.selection-save-reopen`, `web.docx.compare-saved`, `mcp.stdio.edit-reopen` | `test_docx_editor_selection`, `test_browser_workspace`, `test_revision_entrypoint_contract`에서 편집 요청·기준 버전·저장 결과를 확인한다. | `qa/release/installed.py`는 후보 앱·브라우저·MCP의 같은 파일 DB 연동을 별도 설치 어댑터 단계에서 확인한다. 기존 출시 보고서와 합격 조건을 유지했다. |
| 데스크톱 출시 컨트롤러의 중복 생성 방지·저장·재열기와 웹 인계 | `qa/release/desktop/test_desktop_qa.py`가 메모리 저장 포트와 파일 복사 더블을 통해 실제 컨트롤러·인계 검사를 실행한다. 기존 성공·오류·재시도 단언을 유지했다. | `compatibility/test_release_handoff.py`가 같은 합성 DOCX 6개로 원본·저장 버전을 실제 SQLite 파일에서 읽고 웹 복제본을 다시 연다. 손상 사례 5개는 인계 조건을 위반해야 한다. |

macOS에서 Rust 제품 테스트 139건이 통과했다. 기존 무시 24건과 업데이트 검사 3건을 별도로 집계했다. 링크 검사와 알려진 Python·PATH 실행 경계에서 차단 시도는 0건이었다. 별도로 실행한 가드에 합성 직접 링크 프로브와 번들 SQLite Rust reader를 각각 입력했을 때 `sqlite3_open`과 `sqlite3_exec`를 검출해 실행 전에 거부했다. Axum 바이너리도 심볼 검사를 통과했다. 임의 자식의 절대 실행 경로, 임의 라이브러리의 동적 로딩, Windows 네이티브 링크 검출은 이 결과로 검증되지 않았다. [네이티브·Hub·패키지 결과](../../qa/perf/engine-separation/native-hub-package.log)

Hub의 커밋·롤백 두 사례는 메모리 제품 가드와 고정 Node 24.20.0의 SQLite 3.53.4에서 각각 통과했다. SQLite 모듈 동적 import를 시도한 별도 음성 대조는 호출자가 오류를 처리한 뒤에도 종료 코드 1을 반환했다. 골격 검사에 사용한 합성 설치 트리는 SQLite·rhwp 시도 0건으로 통과했다. Hub 전체 Worker·MCP 회귀는 npm 의존성 다운로드의 DNS 오류로 시작하지 못했다. Axum HTTP 재생과 실제 설치 후보는 미검증이다. [Hub·패키지 원자료](../../qa/perf/engine-separation/native-hub-package.log)

최신 Python 기본 검색은 437건, 대상 엔진 차단 시도 0건, 오류 22건, 조건부 스킵 27건이었다. LibreOffice와 Poppler의 중첩 샌드박스 실행에 실패했다. 앞서 실행한 전체 검색과 도구 탐지 조건이 달라 스킵 수가 달랐다. 두 실행의 완료 여부와 검증 범위를 분리해 기록했다. [검색 가드 및 오류 목록](../../qa/perf/engine-separation/product-run-observations.json)

rhwp 공식 릴리스의 macOS arm64와 Linux x86_64 아카이브 게시 해시는 계약의 두 값과 일치했다. 로컬 CLI 진단에서 반복 관측한 HWP/HWPX 생성 입력 해시와 실패 종료 코드 1을 계약에서 확인하도록 했다. 공식 아카이브의 실행은 다운로드 DNS 오류로 준비에서 중단됐고, 위 생성 해시는 공식 빌드에 아직 대조하지 못했다. [rhwp v0.9.0 공식 자산](https://github.com/edwardkim/rhwp/releases/expanded_assets/v0.9.0)

전체 전후 제품 검사의 성공 표본과 p50/p95는 확보되지 않았다. 위 수직 단위와 엔진 계약의 p50/p95는 각 명령 범위에서만 비교할 수 있다.

기준 SHA에서 원본 Python 검색을 새 합성 홈·DB·바이트코드 경로로 한 번 실행했다. 프로세스 종료까지 125.281초였고 476건 중 오류 38건과 스킵 46건이었다. 이 값과 후보 실패 실행 시간은 백분위 비교에 사용하지 않았다. 기준 소스에 정의된 Python 검사 ID 504개의 후보 위치도 대조했다. 소스 대조는 수집과 단언의 통과를 보증하지 않는다. [기준 실행 기록](../../qa/perf/engine-separation/full-baseline-attempt.json) · [Python 검사 ID 대조](../../qa/perf/engine-separation/python-case-inventory.json)

같은 네이티브 가드로 macOS 업데이트 제어 3건도 통과했고 차단 시도는 0건이었다. 출시 QA 21건, CI 변경 선택 15건, revision 29건, 한글 계약 더블 2건도 각각 제품 가드에서 통과했다.

## 가드 재검증과 측정 재현

- Python 가드는 SQLite와 rhwp의 ctypes 라이브러리 로드 및 심볼 조회도 확인한다. 네이티브 가드는 macOS와 Linux에서 바이너리의 심볼과 직접 링크 라이브러리를 검사하고 Windows CI에서 MSVC 링크 맵을 검사한다. Python 가드의 음성 대조 9건이 통과했다. 합성 PE 파일의 실제 링크 맵에서도 `sqlite3_open`이 실행 전에 거부됐다. Windows에서 Rust를 빌드하고 실행하는 CI는 이 워크트리에서 검증하지 못했다.
- macOS Rust 제품 검색은 142건이 통과했고 기존 격리 조건으로 24건을 실행하지 않았다. 링크 검사와 알려진 실행 경계의 차단 시도는 0건이었다. Windows의 임의 자식 프로세스가 절대 경로로 실행하는 파일과 임의 FFI 라이브러리는 링크 맵 검사 범위 밖이다.
- 저장·브랜치·Rust/Python 읽기 및 MCP 격리 호환성 검사 32건이 통과했다. 제품 모드의 revision·한글·CI 선택 검사 47건과 출시 QA 검사 21건, Flask WSGI 재생에서 SQLite와 rhwp 호출 시도는 0건이었다.
- 데스크톱 출시 컨트롤러에서 처음 차단된 SQLite 연결 시도 21건을 메모리 포트와 복사 더블로 이관했다. 다시 실행한 출시 컨트롤러 검사 64건이 차단 시도 없이 통과했고 격리 SQLite에서도 공통 인계 사례 6개를 확인했다.
- Axum의 잘못된 경로 분류와 다운로드 요청·응답 전달 검사 2건을 네이티브 가드로 실행했다. 대상 엔진 호출 시도는 0건이었다. 소켓을 여는 Flask/Axum 대조와 Chromium 조작은 별도 실행이 필요하다.
- Hub의 메모리 D1과 실제 SQLite에서 공통 커밋·롤백 사례가 통과했다. 별도 음성 대조에서 SQLite 모듈, 자식 프로세스, 네이티브 애드온 접근을 시도하고 예외를 처리해도 제품 검사 종료 코드는 1이었다. Hub 전체 Worker·MCP 검사에 필요한 잠금 npm 패키지는 오프라인 캐시에서 찾지 못했고 레지스트리 DNS가 응답하지 않았다.
- 공식 rhwp 아카이브를 가져오는 CI 명령에는 해시 검증이 포함돼 있다. 로컬에서는 같은 버전의 해시가 기록된 CLI로 공통 정상·오류 5개와 레이아웃 변이를 재검증했다. 기존 물리 한글 회귀 45건 중 38건이 통과했고 상주 네이티브 워커가 필요한 7건은 건너뛰었다. 중첩 변환기 샌드박스 시작이 제한돼 이 진단과 로컬 물리 한글 회귀에서는 기존 프로세스 샌드박스 안에서 변환기를 직접 실행했다. 공식 아카이브와의 동등성 및 실엔진 시간초과는 미확인이다.

[가드 재검증과 합성 엔진 실행 원자료](../../qa/perf/engine-separation/recheck-observations.json)

PDF 보조 바이너리를 오프라인 빌드하고 링크를 확인한 뒤 기본 Python 명령 전체를 다시 실행했다. 437건에서 SQLite·rhwp 호출 시도는 0건이었다. 22건은 macOS 중첩 변환기 샌드박스가 종료 코드 71을 반환해 오류가 났고 27건은 각 검사의 실행 조건에 따라 건너뛰었다. 중첩 샌드박스를 뺀 진단에서는 빈 문서 13건과 Word 객체 회귀를 확인했다. 기준 진단은 오류 발생 뒤 중단했고 후보 진단은 선택 검증 뒤 중단했다. 이 시도는 성공한 전체 전후 표본에서 제외했다.

전체 전후 제품 검색은 아래 명령으로 같은 기기에서 재현할 수 있다. 기준 커밋을 임시 폴더에 풀고 두 명령을 차례를 바꿔 실행하며 합성 홈·캐시·DB 경로를 실행마다 새로 만든다. 실패가 포함된 검사에는 백분위를 기록하지 않는다. 정상적으로 변환기를 실행할 수 있는 환경과 격리된 도구 경로를 준비한 뒤 실행한다.

```sh
python -B qa/perf/measure_engine_separation.py --prepare-pdf-helper \
  --output /tmp/gitdoc-engine-separation-timings.json
```

## 작업 트리 최종 재검증

- rhwp 계약의 사례별 CLI 호출 순서를 더블과 실엔진에 공통으로 적용했다. 한글 더블의 정상·오류 사례와 변이, 저장·검토, CLI, MCP, 브라우저 진입점과 CI 선택을 포함한 제품 검사 45건이 통과했다. 출시 QA 21건, 데스크톱 출시 컨트롤러 64건, Flask WSGI 재생과 Axum Rust 라우팅 검사 2건에서도 대상 엔진 호출 시도가 0건이었다.
- SQLite 공통 사례 7개, 기대값 변이 및 Python·네이티브 가드 대조가 통과했다. 동적 링크 음성 대조는 버전과 이름 접미사가 있는 rhwp 라이브러리를 사용했다. macOS 데스크톱 Rust 검사 142건이 링크 검사와 실행 가드에서 통과했고 기존 격리 대상 24건은 기본 실행에서 제외됐다. Hub의 메모리·실제 SQLite 공통 사례 2개가 통과했고, SQLite 호출 오류를 처리한 뒤 명시적으로 성공 종료를 요청하는 Node 대조도 종료 코드 1로 실패했다.
- 전체 Python 제품 검색은 437건을 실행했다. 대상 엔진 시도가 0건이었으며, 변환기 실행 오류 22건과 조건부 스킵 27건을 기록했다. Hub의 전체 검사는 npm 오프라인 캐시에 `yjs@13.6.33`이 없어 재실행하지 못했다. 공식 rhwp 격리 검사는 아카이브가 필요하며 GitHub 호스트 DNS 조회가 실패했다. 전체 제품 검사의 성공한 전후 표본과 출시 후보 실제 설치 검증은 계속 미확인이다.
- 기준선의 Python 검사 ID 504개가 가리키는 후보 메서드와 계약 사례가 소스에 존재함을 확인했다. 검사 수집과 실행 결과는 위 실행별 기록을 따른다.
- 같은 macOS arm64에서 `test_recorded_insertions.py`를 기준과 후보 각각 9회 실행했다. 모든 실행이 통과했으며 후보의 대상 엔진 호출 시도는 0건이었다. 프로세스 기준 p50/p95는 기준 1.121/1.322초, 후보 2.118/2.348초였다. 전체 제품 검사 백분위와 별개로 해석한다. [재검증 실행별 원자료](../../qa/perf/engine-separation/recorded-insertions-recheck.json)

## 자식 프로세스 가드 보완

- Python 가드는 값이 있는 옵션 뒤의 `-I`, `-E`, `-S`도 검사한다. `-X dev -I` 뒤에서 합성 SQLite 파일에 연결하는 시도를 실행 전에 차단했고, 경고 옵션과 인라인 명령을 사용하는 정상 Python 자식은 통과했다. Windows에서는 실행 파일 이름이 생략될 수 있는 감사 이벤트에서 Windows 명령줄을 분해해 같은 검사를 적용한다. Windows CI에 가드 검사를 등록했으며 해당 플랫폼의 실행 결과는 미확인이다.
- 저장·검토, 브랜치, 한글 더블, 브라우저·CLI·MCP와 CI 선택 검사 51건, 출시 QA 21건, 데스크톱 출시 컨트롤러 64건이 통과했다. 각 제품 검사에서 SQLite·rhwp 시도는 0건이었다. 격리 SQLite와 가드 검사 11건, Node 제품 가드의 D1 검사 3건, 격리 Node SQLite와 가드 검사 5건도 통과했다.
- 새 합성 홈·DB·캐시 경로의 전체 Python 검색은 437건을 실행했다. 10개 Python 프로세스에서 가드가 활성화됐고 대상 엔진 시도는 0건이었다. DOCX 렌더링과 PDF 검사 오류 7건, 건너뛴 검사 35건이 있었으며 프로세스 기준 61.429초였다. 실패 실행이라 p50/p95 표본에서 제외했다.
- GitHub와 npm 레지스트리는 다시 조회했으나 DNS가 응답하지 않았다. 공식 rhwp 아카이브, 전체 Hub 검사에 필요한 `yjs@13.6.33`, 설치 후보의 실제 실행, 성공한 전체 전후 시간 표본은 확보하지 못했다.

## 최종 가드와 성능 표본

- 제품 검색이 검사 0건을 보고하면 가드가 활성화된 경우에도 실패한다. 합성 Rust 바이너리의 `rusqlite::connection_open` 심볼을 실행 전에 차단했다. macOS에서 실제 SQLite 공통 사례 7개와 기대값 변이, 가드 음성 대조를 포함한 unittest 12건이 통과했다.
- 표적 제품 검사는 77건 중 76건을 통과했다. Word 변경 이력의 DOCX 렌더 검사 1건은 표적 실행 환경에서 LibreOffice를 찾지 못해 건너뛰었다. 출시 QA 21건과 데스크톱 출시 컨트롤러 64건이 통과했다. 각 실행의 SQLite·rhwp 호출 시도는 0건이었다. Hub 공통 D1 사례는 메모리 제품 검사와 격리 SQLite 양쪽에서 통과했다.
- 네이티브 PDF 도구의 링크를 확인한 뒤 전체 Python 검사를 재실행했다. 437건과 Python 가드 활성화 10건을 기록했고 대상 엔진 시도는 0건이었다. 건너뛴 27건과 별도로 22건 모두 LibreOffice 또는 Poppler를 실행하는 중첩 `sandbox-exec` 종료 코드 71에서 실패했다. 공식 rhwp 아카이브 다운로드는 GitHub DNS 조회에서 다시 막혔다. [검사별 가드 및 오류 원자료](../../qa/perf/engine-separation/final-guard-observations.json)
- `test_recorded_insertions.py`의 기준과 후보를 동일 macOS arm64에서 각각 9회, 매번 새 합성 홈·캐시·DB 경로로 번갈아 실행했다. 전부 통과했고 후보의 대상 엔진 시도는 0건이었다. 프로세스 시작부터 종료까지의 p50/p95는 기준 1.413/1.536초, 후보 2.852/3.023초였다. 전체 제품 검사 전후 백분위는 성공한 표본을 확보한 뒤 산출할 수 있다. [실행별 시간·가드 원자료](../../qa/perf/engine-separation/recorded-insertions-final.json)

## 인계 검증

- 제품 실행기가 검사 전체를 건너뛴 경우에는 실패한다. 같은 검사 메서드에서 하위 사례 하나를 건너뛰고 다른 하위 사례를 실행하는 경우는 통과했다. Windows PATH의 `.cmd` 차단기를 추가해 스크립트에서 이름으로 호출하는 SQLite·rhwp를 기록하고 중단하도록 했다. 이 음성 대조는 macOS에서 통과했고 Windows에서의 실제 실행은 미확인이다.
- 저장·검토·브랜치·한글 어댑터·브라우저·CLI·CI 선택을 포함한 제품 검색은 81건 중 80건을 통과했고 기존 조건부 검사 1건을 건너뛰었다. 출시 카탈로그 21건, 데스크톱 출시 컨트롤러 64건, Flask WSGI 요청 재생에서도 대상 엔진 시도는 0건이었다. Rust는 142건이 통과했고 격리 대상 24건이 제외됐다. SQLite 공통 계약·가드 13건과 Python·Rust 저장 호환성 33건은 격리 실행에서 통과했다. Hub의 D1 제품 검사 3건과 격리 D1·가드 검사 5건도 통과했다. [제품·계약 실행 원자료](../../qa/perf/engine-separation/assignment-verification.json)
- 설치본의 상주 한글 워커 검사 7건을 macOS 설치 엔진 계약에 포함시켰다. 실제 출시 후보와 그 바이너리의 해시 기록은 해당 환경의 검증이 필요하다. 공식 rhwp 아카이브와 전체 Hub에 필요한 npm 패키지는 DNS 오류로 확보하지 못했다.
- 같은 기기에서 전체 검색을 각각 한 번 더 실행했다. 기준은 476건, 오류 53건, 스킵 48건으로 133.473초에 종료했다. 후보는 437건, 오류 22건, 스킵 27건으로 21.783초에 종료했다. 후보에서 Python 10개 프로세스의 가드가 활성화됐고 SQLite·rhwp 호출 시도는 0건이었다. 두 실행 모두 실패해 전체 p50/p95 산출에서 제외했다. [전체 검색 전후 실행 원자료](../../qa/perf/engine-separation/assignment-full-pair.json)

## 독립 검증 실패 수정

- macOS arm64에서 독립 검증의 `/usr/bin/env python -I` 재현을 같은 제품 명령으로 다시 실행했다. 수정 전에는 합성 SQLite 파일을 생성하고 쿼리와 커밋까지 실행하며 종료 코드 0을 반환했다. 수정 후에는 실행 전에 `unguarded-python-child`를 기록했고 종료 코드 1을 반환했으며 DB 파일이 생성되지 않았다. `env`의 환경 변수 삭제, macOS 변환기 샌드박스와 스크립트 경유 경로도 음성 대조에 포함했다. 가드를 상속하는 `env` 경유 Python 실행은 통과했다.
- 제품 가드는 `env`의 유효 환경과 `sandbox-exec`의 하위 명령을 확인한다. 이름을 바꾼 스크립트는 실행 전에 차단한다. 경로가 고정된 QA 스크립트와 제품에서 이미 사용하는 LibreOffice·Poppler 실행 스크립트는 계속 허용한다. 네이티브 검사에는 링크 검사와 PATH 차단기를 적용한다. 임의 네이티브 자식의 내부 실행과 미등록 동적 라이브러리에 대한 관측 범위는 별도 검증이 필요하다.
- Hub D1의 동일 사례를 메모리 더블과 고정 SQLite 3.53.4에서 실행했다. 멤버 역할의 잘못된 값과 NULL에 대한 삽입 및 변경 오류, 기존 행 보존, 실패한 배치의 선행 쓰기 롤백, 초대 역할과 티켓 종류 제약을 확인했다. 수정 전 더블에 같은 계약을 적용하면 새 제약 사례 3개가 실패했다. [공통 D1 사례](../../hub/test/d1-cases.mjs)
- 배정된 작업 기준 `5b9a7ddcce45ded74c3298ca80ac6cf9ad3171d1`에 공식 기준 `d58184e94d56b2a94496186d0012c37b2e8744ad`와 클린 아키텍처 기준 `40ceab042818a49660df336da42db479c327bb46`이 모두 포함된 것을 확인했다.
- 저장·브랜치·한글 더블·브라우저·진입점·CI 선택 69건, 출시 QA 21건, 데스크톱 컨트롤러 64건과 Flask WSGI 요청 재생에서 가드 차단 시도는 0건이었다. Python 가드와 격리 SQLite 검사 15건, Hub D1 제품 검사 6건과 격리 검사 8건이 통과했다. 전체 Hub 검사는 오프라인 캐시에 `yjs@13.6.33`이 없어 빌드를 완료하지 못했다. 공식 rhwp 아카이브는 GitHub DNS 오류로 확보하지 못했다. Windows와 실제 출시 후보는 이번 재검증에서 실행하지 않았다.
- 새 합성 홈·캐시·DB로 실행한 전체 검색에서 후보는 437건, 가드 활성화 10개 프로세스와 대상 엔진 호출 시도 0건을 기록했다. 기존 변환기 오류 22건으로 전체 검색이 실패해 전체 p50/p95 산출 대상에서 제외했다. 같은 기기에서 `test_recorded_insertions.py`를 기준과 후보 각각 9회 실행해 모두 통과했고 후보 엔진 호출 시도는 0건이었다. 프로세스 기준 p50/p95는 기준 0.881/1.009초, 후보 1.920/2.222초였다. [독립 검증 재현 및 실행 원자료](../../qa/perf/engine-separation/independent-recheck.json)

## 네이티브 자식 실행 재검증

- 독립 검증 후보 `cb050192176f89c9d2be3235f217b2a13b8d70f5`는 `xargs -0 /usr/bin/env`의 표준 입력으로 전달한 SQLite와 rhwp 실행을 허용했다. 같은 재현을 새 합성 경로에서 실행하자 두 경우 모두 `xargs`를 시작하기 전에 한 번 차단하고 실행기가 종료 코드 1을 반환했다. 합성 DB 파일과 rhwp 실행 표식은 생성되지 않았다. 절대 경로로 실행한 합성 SQLite 링크 바이너리도 등록되지 않은 경로에서 차단됐다. 같은 바이너리를 등록된 PDF 보조 도구 경로에 둔 대조에서는 링크 검사가 시작 전에 거부했다.
- 제품 Python 실행기는 등록된 네이티브 경로만 허용한다. `env`와 `sandbox-exec`는 하위 명령을 검사하고, 셸은 지정된 QA 스크립트와 워크플로의 세 검증 블록으로 한정한다. PDF와 Axum 디버그 보조 바이너리는 실행 전에 실제 링크를 검사한다. DOCX의 변환기 실패 대조는 합성 셸 대신 프로세스 경계에서 종료 코드 67을 주입한다. ctypes는 설치된 PDFium과 지정된 Windows 시스템 라이브러리를 허용하며 임의 라이브러리 로드와 프로세스 실행 심볼 조회를 차단한다.
- 이 검사의 관측 범위는 Python에서 시작되는 호출, 등록된 도구와 보조 바이너리의 링크, 별도 Rust 검사와 PATH 차단기다. 허용된 네이티브 도구 내부의 모든 시스템 호출을 추적하는 OS 계측은 적용하지 않았다.
- 저장·검토, 한글 더블, CLI·MCP·브라우저, CI 선택, DOCX 조판의 표적 검사 73건 중 72건이 통과하고 1건은 중첩 샌드박스 조건으로 건너뛰었다. 출시 QA 21건, 데스크톱 출시 컨트롤러 64건, Flask WSGI 62개 요청과 합성 설치 트리 검사에서도 차단 시도는 0건이었다. 전체 Python 검색은 437건에서 차단 시도 0건과 가드 활성화 10개 프로세스를 기록했다. LibreOffice·Poppler용 중첩 샌드박스가 21건에서 종료 코드 71을 반환했고 17건은 건너뛰었다. 가드와 격리 SQLite 검사 17건은 통과했다. 공식 rhwp 아카이브를 요구하는 격리 검사는 준비에서 중단됐다. Windows, 전체 Hub 회귀와 실제 출시 후보는 이번 실행에서 확인하지 않았다. [실행 기록](../../qa/perf/engine-separation/native-descendant-recheck.json)
- 저장·검토의 동일 사건 4건을 기준과 후보에서 각각 9회 번갈아 실행했다. 매번 새 합성 홈·DB·캐시 경로를 썼고 운영체제 파일 캐시는 유지했다. 기준 p50/p95는 1.842/2.501초, 후보는 2.541/3.134초였다. 후보 9회 모두 가드 차단 시도는 0건이었다. 같은 기기에서 다른 검증도 실행 중이었다. 전체 제품 검사 전후 백분위는 성공한 전체 표본을 확보한 뒤 산출한다. [실행별 시간과 가드 원자료](../../qa/perf/engine-separation/native-descendant-revision-timings.json)
- 격리 SQLite만 별도로 9회 실행했을 때 p50/p95는 0.138/0.149초였다. 각 명령에서 같은 계약 사례 7개와 계약 변이를 확인했다. macOS Rust 데스크톱 기본 검사 139건과 업데이트 검사 3건도 링크 검사와 함께 통과했고 차단 시도는 0건이었다. [SQLite 시간과 Rust 실행 기록](../../qa/perf/engine-separation/native-descendant-recheck.json)
- 이 검증의 작업 기준은 `d2ec5088f3c9a54f79a941e61147dabe5be8bc63`이다. 로컬에서 확인한 `origin/main`은 `7f7df7726dc4ca6e6af4636beef5c4062f264afb`이고 공통 조상은 `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`이다. 최신 main과의 통합 검증은 그래프에서 이어간다.

## main 8998179 병합과 배포 전 검사 실패 대조

후보 `8a39c4c1e33a59387e2ef1f38456a2d298602026`에 `origin/main` `8998179eebe4675bc79f4dcb56bb919c99cd32e0`을 병합한 `7628dc4`의 소스를 대조했다. 이 절의 내용은 소스 확인 결과이며, 병합 트리의 검사 실행은 그래프 검증에서 확인한다.

| 기록된 실패 | 원인 | 병합 트리의 상태 |
| --- | --- | --- |
| `test_docx_commands.DocxCommandTests.test_bridge_round_trip_with_renderer` | 브리지의 `OPERATIONS`가 import 시점의 `set_desktop_review`를 보관해 저장소 더블을 우회했다. | `document_repository`가 `OPERATIONS` 항목도 교체한다. `RepositoryDoubleEntrypointTests.test_desktop_review_operation_sets_the_policy_and_rejects_other_values`에서 확인한다. |
| `test_legacy_word_structure.LegacyWordTests.test_cli_links_live_fields_and_notes` | CLI 모듈이 직접 import한 `initialize`가 교체 대상에서 빠졌다. | CLI 모듈도 교체한다. `RepositoryDoubleEntrypointTests.test_cli_registers_and_lists_a_document`에서 확인한다. |
| `test_version_reader.RustParityTests`, `test_hangul_native_draft.NativeDraftFrames`, `test_revision_transactions`의 `test_experimental_rust_snapshots_reopen_in_both_readers` | 실제 엔진을 사용하는 검사로, `tests/`에서 격리 계약으로 옮겼다. 첨부된 실행 로그에는 이 세 항목의 실행이나 오류 출력이 없고, 수집된 검사는 모두 `OK`로 끝났다. | [Python 검사 ID 대조](../../qa/perf/engine-separation/python-case-inventory.json)의 새 경로에서 실행해야 한다. Rust 읽기 엔진 또는 rhwp와 네이티브 워커가 없으면 클래스 전체를 건너뛰므로, 건너뜀은 통과 근거가 아니다. |

`test_hangul_paragraph_break.py`의 구조 검사는 제품 검사에 남아 있다. 저장·재열기 검사는 `hangul_regressions/test_hangul_paragraph_roundtrip.py`로 옮겼다. main에서 바뀐 `final_data()` 비교와 실행 취소·다시 실행의 캐럿 하위 검사가 새 파일에 포함된 것을 확인했다. 두 파일의 차이는 import 정리와 저장소 더블 적용이다.

## main a182744 통합

검증 후보 `9365984e31ca51efb35ed882f2d0097501fadc3f`와 대상 `a182744323691655cddb3759b5f87d65c9af1341`의 테스트 계약을 대조했다. 후보는 제품 검사의 SQLite·rhwp 접근을 가드로 차단하고 물리 동작을 별도 계약에서 확인한다. main은 정확한 버전의 문서 구조·변경분·이미지를 읽는 MCP 도구와 바이너리 DOC 비교, ODT 본문 보기, 바이너리 PPT 원본 형식 저장을 추가한다. 두 요구는 함께 유지할 수 있다.

| 동작과 계약 | 이어서 확인할 진입점 |
| --- | --- |
| 저장·브랜치·검토 동작, 빈 한글 문서 등록과 어댑터 응답, PDF와 기존 MCP 도구 | 기존 감사 로그를 남기는 core·hangul·pdf 제품 검사. 실제 SQLite 호환성은 격리 `compatibility/`, HWP/HWPX 개체와 편집·재열기는 격리 `hangul_regressions/`에서 확인한다. |
| MCP 구조·텍스트의 정확한 버전·범위·커서, 델타 재생과 재적용, 이미지 참조·PNG 응답, PDF 배치와 BIFF 읽기 | PDF와 Office 스프레드시트 CI는 메모리 저장소를 붙인 MCP 서버에 실제 SDK 요청을 보낸다. 별도 SQLite 호환성 CI는 공개 stdio 명령에서 읽기 전용 목록 19개, 출력 스키마, 저장 원본 조회, 동일 버전 델타와 잘못된 이미지 참조를 확인한다. |
| 데스크톱 DOC 원본 비교와 추출 실패 응답, ODT 본문·인쇄 보기 전환, PPT 원본 형식 저장·재열기 및 실패 시 상태 보존 | DOC는 브리지 JSON 요청, ODT는 브리지 보기와 Word 형식 그룹, PPT는 브리지 저장과 Office 슬라이드 그룹을 메모리 저장소에서 확인한다. PPT 삽입 후 SQLite 제약 오류와 객체·head 롤백은 격리 호환성 CI에서 확인한다. |
| DOCX 서식 편집 후 대상 페이지 렌더링과 보호 페이지·재열기 유지, 한글 PDF 대체 경로와 4쪽 탐색·저장 | DOCX는 Office 픽셀 그룹과 macOS Rust DOCX 작업에 연결했다. 실제 rhwp가 필요한 한글 페이지 회귀 두 건의 단언은 격리 한글 검사로 옮겼다. [한글 사례 대조](../../qa/perf/engine-separation/hangul-physical-case-map.json) |

합성 DOCX로 MCP 스냅샷·델타·PNG 응답, 버전이 다른 이미지 참조의 거부와 이력·브랜치 조회를 확인했다. 브리지에서 합성 DOC 비교의 변경 문단과 PPT의 삽입 실패 후 롤백·재저장도 확인했다. 두 진단에서 가드는 활성 상태였고 차단 시도는 각각 0건이었다. 전체 제품 회귀와 엔진 계약의 실엔진 결과, 전체 p50/p95는 그래프 검증 대상이다. 이전 macOS VM 후보의 DOCX 100% 비교 화면과 HWP/HWPX 저장 텍스트 불일치 세 건은 이번 테스트 통합에서 재검증하지 않았다.

## 검증 인계 자료

macOS VM이 실행한 후보는 `9365984e31ca51efb35ed882f2d0097501fadc3f`다. Safari의 DOCX 비교는 통과했다. 데스크톱 DOCX는 100%에서 비교 본문이 사라졌고, HWP와 HWPX는 원본 형식으로 재열었을 때 보이는 한글 또는 접미사가 저장 버전의 추출 텍스트에서 누락됐다. 세 건의 재현 결과는 해당 후보에 귀속한다. 제품 가드, SQLite와 rhwp 공통 계약, 전체 전후 시간 측정은 그 VM 실행에서 미실행이다.

| 검증 항목 | 현재 작업 트리에서 실행할 검사와 증거 |
| --- | --- |
| `engine-separation.guard-zero` | 전체 제품 검색과 데스크톱·웹·Hub의 등록된 제품 진입점에서 가드를 실행한다. Python 감사 JSON의 `guard_active=true` 및 `blocked_attempts=0`, Rust 링크 검사·PATH 가드와 Hub 가드 결과를 대조한다. 별도 음성 대조에서는 차단 기록과 실패 종료를 확인한다. |
| `engine-separation.sqlite-parity` | 격리 계약 CI에서 `sqlite-reference.jsonl`과 가드를 적용한 `sqlite-double.jsonl`의 공통 사례 `observed`를 직접 비교하고 `sqlite-parity.json`을 남긴다. 사례 누락·중복·불일치는 실패한다. 롤백을 생략한 더블과 기대 head를 바꾼 계약은 각각 지정한 사례에서 실패해야 한다. 실제 엔진의 버전·source ID, 합성 입력과 스키마의 SHA-256, 실엔진 unittest 시간은 SQLite 아티팩트에서 확인한다. |
| `engine-separation.rhwp-parity` | 격리 계약 CI에서 `rhwp-reference.jsonl`과 가드를 적용한 `rhwp-double.jsonl`의 공통 사례 명령 및 `observed`를 직접 비교하고 `rhwp-parity.json`을 남긴다. 두 원본에는 실제 형식 입력과 더블의 합성 표현에 해당하는 각 해시가 기록된다. 시간초과는 선언에 따라 대조 결과에서 `double_only`로 표시한다. 고정 아카이브 SHA-256, 지원 버전 및 unittest 시간은 rhwp 아티팩트에서 확인하고 상주 네이티브 워커는 설치본 어댑터 계약에서 확인한다. |
| `engine-separation.full-timing` | 동일 기기에서 `qa/perf/measure_engine_separation.py`의 전체 전후 검색을 실행한다. 원자료는 보고서 옆 전용 로그 폴더에 실행별로 남으며 보고서가 각 파일명을 가리킨다. 전체 표본이 통과한 프로필만 p50/p95를 계산한다. 격리 엔진 시간은 각 계약 로그에서 별도로 읽는다. |

이번 인계에서는 변경한 Python과 워크플로 문법을 확인했다. 합성 자식 프로세스 대조에서 실행별 원본 로그 보존과 실패 표본의 백분위 제외를 확인했다. 현재 작업 트리의 전체 제품 검색, 핀으로 고정한 실엔진 계약, 설치본 실행과 전후 p50/p95 측정은 그래프 검증에서 확인한다.

## 후보 e4ca927 macOS VM 결과

VM의 `review.json`은 후보를 `e4ca927661781c5269a5536ef163f73f8bee6e1b`로 식별하며 아래 세 사례를 실패로 기록한다. 같은 워크트리의 로컬 `origin/main`은 `a182744323691655cddb3759b5f87d65c9af1341`이고 후보의 조상이다. 비교·추출·편집의 아래 관련 런타임 소스는 두 트리에서 동일하다.

| VM 사례 | VM 실측 | 합성 입력으로 확인한 범위 |
| --- | --- | --- |
| `compare.docx.insert-reflow.native` | 100% → 50% → 100%에서 양쪽 본문이 표시됐다. 두 비교 모두 `ARAADD`와 기존 `Protected below`의 첫 `P`를 강조해 변경 위치가 두 곳이었다. 저장본 추출 텍스트는 `PARAADD` 한 줄 추가였다. | 두 SHA의 문자 스트림 비교에 합성 문단을 전달하자 바뀐 범위는 `ARAADDP`였다. 문단 단위 비교는 `PARAADD` 전체와 문단 끝 문자만 반환했다. VM에서 어느 비교 경로를 탔는지는 확인하지 않았다. [문자 및 문단 비교](../../pdf_visual_text.py) |
| `editor.hangul.paragraph-break.hwpx.native` | 저장·재열기 화면에 확정한 `한`과 두 페이지의 `Z89`가 보였다. 저장 버전의 추출 텍스트는 첫 페이지 `Z89`를 누락했다. | 합성 HWPX의 `<hp:t>한mixed 한글 <hp:lineBreak/>Z89</hp:t>`를 두 SHA의 추출 함수에 전달했다. 첫 문단은 `한mixed 한글 `만 반환했고, 줄바꿈 요소가 없는 두 번째 문단의 `Z89`는 유지됐다. [HWPX 본문 추출](../../extract.py) |
| `editor.hangul.paragraph-break.hwp.native` | 저장·재열기 화면과 저장 버전의 추출 텍스트가 위 HWPX와 같은 차이를 보였다. | HWP 추출은 `hwp5txt`를 먼저 호출하고 실패하면 rhwp로 HWPX로 변환해 추출한다. VM이 사용한 HWP 추출 경로와 바이너리 저장본의 원인은 확인하지 않았다. [HWP 본문 추출](../../extract.py) |

로컬 진단은 합성 글리프와 메모리 ZIP에 두 트리의 비교·추출 함수를 각각 적용했다. 동일한 국소 동작을 확인했으며 `origin/main` 설치본에서 세 VM 사례를 재실행한 결과는 없다. VM의 실패 판정은 유지한다. 제품 가드의 호출 0건 증명, SQLite·rhwp 계약 동등성 및 변이, 전체 전후 p50/p95와 격리 계약 시간은 이 VM 실행에서 확인하지 않았다. 위 검증 인계 표의 명령과 증거 항목은 그대로 적용한다.

## 후보 d52bf06 및 019252d macOS VM 재검증

검증팀이 전달한 후보 `d52bf0681af1dd0e7db75a1b92847ff48cef46aa`의 VM 결과에서도 위 세 사례가 실패했다. DOCX는 저장 및 재열기에 성공했으나 세 배율에서 강조 위치가 두 곳이었다. HWP와 HWPX는 재열기 화면에서 첫 페이지 `Z89`가 보였으나 저장 버전의 추출과 앱 차이에서 빠졌다. 관련 런타임 소스 여섯 파일은 이 후보와 로컬 `origin/main` `a182744323691655cddb3759b5f87d65c9af1341`에서 동일함을 소스 대조로 확인했다. 해당 main의 설치본 동작과 바이너리 HWP의 실제 추출 경로는 확인이 남아 있다. 세 사례는 제품 동작 실패로 유지하며, 제품 가드·엔진 계약·성능 결과에는 별도의 실행 증거가 필요하다.

새 대조 명령에는 합성 JSONL을 전달했다. SQLite 7건과 rhwp 5건이 일치로 집계됐고 rhwp 시간초과는 `double_only`로 남았다. SQLite 상태 또는 rhwp 명령을 변경하거나 사례를 누락·중복시킨 음성 대조는 실패로 종료했다. 이번 진단은 대조 명령과 CI 연결을 확인했다. 실엔진 계약, 제품 전체 검사, 설치본 재실행과 전체 전후 p50/p95는 그래프 검증에서 확인한다.

검증팀이 전달한 `019252d1485142af349f1d0c518d846f730b4d0d`의 VM에서도 같은 세 사례가 실패했다. 전달된 로그에는 `sips`의 임시 파일 쓰기 오류도 있다. 이 명령은 재실행하지 않았다. 관련 비교·추출 런타임 소스를 `origin/main`과 다시 대조했다. VM에서 기준선 설치본을 실행한 결과는 아직 없다. 두 필수 기준 `d58184e94d56b2a94496186d0012c37b2e8744ad`와 `40ceab042818a49660df336da42db479c327bb46`은 측정 기준 `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`과 VM 후보의 조상이다.

격리 계약 워크플로의 `measure_product` 입력을 켜면 독립된 `measure_product` 작업이 실행된다. 공식 해시를 검증한 rhwp와 LibreOffice를 준비한 같은 Linux 실행기에서 과거 전체 검색과 가드를 적용한 후보 전체 검색을 각각 9회 번갈아 실행한다. 각 실행은 새 합성 홈·DB·캐시 경로를 사용하고 운영체제 파일 캐시는 유지한다. `product-discovery-timing` 아티팩트에는 각 명령의 원본 로그, 후보 가드 이벤트, 성공한 전체 표본의 p50/p95가 남는다. `rhwp` 계약 작업이 실패해도 측정 작업은 자체 준비 조건에 따라 진행한다. 격리 엔진 계약의 소요 시간과 결과는 엔진별 아티팩트에서 읽는다. 새 측정 작업의 실제 실행 결과는 아직 없다. [격리 계약 워크플로](../../.github/workflows/engine-contracts.yml)

## 후보 f8f2ad6 VM 재현과 네이티브 계약 인계

검증팀은 후보 `f8f2ad65e53934d05e6ea8dc269e50fdeeaf2cf0`의 macOS VM에서 세 사례의 실패를 기록했다. 좁은 DOCX 비교에서 `ARAADD`와 보호 문단의 첫 `P`가 두 곳으로 잡혔다. 페이지가 바뀐 보호 문단에도 두 번째 변경 위치가 생겼으며 복사 링크의 쿼리는 기대와 일치했다. 짧은 DOCX의 Return 조작에서는 줄바꿈 뒤 캐럿 확인 경고가 표시됐고, 저장된 첫 조작에 `PARAADD`가 없었다. HWP와 HWPX는 모두 첫 페이지 `Z89`가 재열기 화면에 보였으나 저장 버전의 추출에서 빠졌다.

현재 후보와 로컬 `origin/main` `a182744323691655cddb3759b5f87d65c9af1341`을 대조했다. 비교·추출, DOCX 줄바꿈·조판·캐럿, 상주 한글 워커의 관련 런타임 소스가 동일하다. 공식 기준과 클린 아키텍처 기준을 두 부모로 병합한 `455fdefaecc38ac56840ba0538202b0d0bcb2e56`도 현재 후보에 포함돼 있다. main 빌드의 VM 재현은 미확인이며 위 사례는 VM 실패로 유지한다.

격리 CI의 `native-hangul` 작업은 기존 macOS 워커 빌드와 고정 해시의 rhwp를 사용한다. 단일·복수 페이지 HWP/HWPX의 렌더링, 상주 편집의 줄바꿈 주변 입력·저장·재열기와 실패 복구를 합성 자료에서 확인한다. `native-hangul-engine-contract`에는 후보 SHA, 플랫폼, 바이너리 해시, 워커 빌드 매니페스트, 입력 해시와 실행 로그를 남긴다. 설치본의 서명·실행 및 네이티브 GUI 재현은 각각 기존 출시 계약과 VM 검증에서 확인한다. CI 선택·연결 검사 2건과 YAML·셸·Python 문법, `git diff --check`를 확인했다. 실엔진 계약과 전체 제품 검사 전후 p50/p95 결과는 그래프 검증에서 수집한다. [격리 계약 워크플로](../../.github/workflows/engine-contracts.yml)

## 후보 e43e04f macOS VM 결과와 제품 가드 증거

검증팀은 임대 macOS VM에서 후보 `e43e04f16fd46eec15845081565e13c6a239066d`의 세 사례에서 아래 다섯 건을 재현했다. 이 작업 트리에서 로컬 `origin/main` `a182744323691655cddb3759b5f87d65c9af1341`과 관련 비교·편집·추출 런타임 소스를 대조했다. 같은 코드가 포함된 것을 확인했으며 기준선 설치본에서의 VM 실측은 대기 중이다.

| VM 사례 | 관측된 실패 | 제품 검사와 격리 확인 |
| --- | --- | --- |
| `compare.docx.insert-reflow.native` | 100% → 50% → 100%에서 양쪽 본문은 보였다. `PARAADD`의 첫 `P`가 빠졌고 대신 `Protected below`의 첫 `P`가 표시됐다. 보호 문단이 2쪽으로 이동한 경우 다음 변경이 그 페이지의 잘못된 표시를 선택했다. 짧은 원본에서는 Return 뒤 캐럿 경고와 저장본의 `PARAADD` 누락을 관측했다. | `test_docx_rust_layout.py::test_comparison_marks_only_inserted_paragraph_after_save_and_reopen`이 메모리 저장소를 붙인 브리지와 웹에서 삽입·이동·강조를 확인한다. 실제 입력, 배율 전환, 다음 변경의 기대값은 기존 VM 사례에 유지한다. |
| `editor.hangul.paragraph-break.hwp.native` | 재열기 화면에는 두 `Z89`가 있었고 저장 버전 추출에는 첫 페이지 `Z89`가 빠졌다. | `test_hangul_paragraph_break.py`의 구조 검사, 격리 `test_hangul_paragraph_roundtrip.py`의 원본 형식 저장·재열기, `test_hangul_native_draft.py`의 상주 편집을 구분한다. VM의 버전 추출 실패 판정을 유지한다. |
| `editor.hangul.paragraph-break.hwpx.native` | HWPX에서도 재열기 화면에 있던 첫 페이지 `Z89`가 저장 버전 추출에서 빠졌다. | 같은 구조·격리 검사에서 HWPX를 확인한다. VM의 버전 추출 실패 판정을 유지한다. |

Office 그룹, 데스크톱 네이티브·PDF·MCP·DOCX, 브라우저 WSGI·스크롤, Axum 링크·재생의 기존 제품 명령이 가드 증거를 JSON으로 남긴다. 데스크톱과 Office는 해당 회귀 아티팩트에, 웹은 `browser-engine-audit-<SHA>`에 남긴다. 네이티브 JSON에는 링크를 검사한 실행 파일과 설치한 PATH 차단기, 테스트 종료 상태와 관측한 차단 시도가 들어간다. Hub의 `hub-product-engine-audit`는 검사와 가드의 원본 로그를 보존하며 가드 활성 및 세 경계의 호출 시도 0건을 확인한다. Windows 및 임의 네이티브 후손의 절대 경로 호출에 관한 한계는 앞 절의 범위를 따른다. [제품 회귀 워크플로](../../.github/workflows/document-objects.yml) · [Hub 제품 워크플로](../../.github/workflows/hub-product.yml)

Office 여덟 그룹의 검사 선택이 이전 후보와 일치함을 소스에서 확인했다. 합성 실행기로 Office와 브라우저의 증거 파일 경로 및 실패 종료를 확인했다. 네이티브에는 가짜 테스트 실행 결과와 차단 이벤트를 전달해 증거 생성과 실패 종료를 확인했다. Hub는 합성 Node 검사에서 가드 활성 로그와 SQLite 접근 시도의 실패 종료를 확인했다. Python·YAML·Bash 문법과 `git diff --check`도 확인했다. 전체 제품 실행, 고정 실엔진과 더블 대조, 설치 후보 재실행 및 전체 전후 p50/p95는 그래프 검증에서 확인한다.

## 후보 88092a2 macOS VM의 한글 저장 추출

검증팀이 전달한 `88092a2c74d4ec4bdca73ca78e82a1b198d6cd1d`의 VM 보고서에서 두 사례는 제품 실패다. 두 형식 모두 문단 수가 4→5→4→5로 바뀌었고, 두벌식으로 확정한 `한`이 한 번 들어갔다. Shift+Return 뒤 `Z89` 앞에 캐럿이 놓였으며 원본 형식 저장 및 재열기 화면에는 두 페이지의 `Z89`가 보였다. 원본 추출에는 `Z89` 두 곳, 저장 버전 추출에는 둘째 쪽 한 곳이 있었다. 앱의 추출 텍스트 차이에서도 첫 쪽 `Z89`가 빠졌다.

| VM 사례 | 저장 추출 증거 |
| --- | --- |
| `editor.hangul.paragraph-break.hwp.native` | 저장 버전 ID 3. `hwp-reopen-p1.png`, `hwp-extracted-diff.png`, `versions-final.json` |
| `editor.hangul.paragraph-break.hwpx.native` | 저장 버전 ID 4. `review.json`의 사례별 재열기와 추출 차이 증거 |

배정된 트리에서 후보와 로컬 `origin/main` `a182744323691655cddb3759b5f87d65c9af1341`의 저장·한글 추출 관련 코드를 대조했다. 두 SHA의 `office_lines`를 같은 합성 HWPX에 적용하자 `<hp:lineBreak/>` 다음에 있던 첫 쪽 `Z89`가 모두 빠졌으며 둘째 쪽 `Z89`는 남았다. HWP는 `hwp5txt` 결과를 먼저 사용하고 실패 시 HWPX로 변환해 같은 추출기를 호출한다. VM에서 선택된 HWP 경로와 기준선 설치본 동작은 미확인이다. 두 사례의 기대값과 VM 실패 판정을 유지한다. GitDoc 저장·렌더·추출 런타임 수정은 별도 제품 결함 범위다. [본문 추출 코드](../../extract.py)

이번 인계에서 독립 시간 측정 작업과 엔진 입력 선택의 CI 연결 검사 2건을 확인했다. 전체 제품 검사, 실엔진과 더블의 동등성, 전체 전후 p50/p95는 새 CI 실행과 그래프 검증에서 확인할 항목이다.

## 후보 4ffa0df macOS VM 재현과 추출 경로 진단

검증팀은 `4ffa0df8d864d4380dda8df03ee6a918ff508223`의 임대 macOS QA VM에서 `editor.hangul.paragraph-break.hwp.native`와 `editor.hangul.paragraph-break.hwpx.native`를 실패로 판정했다. 두 형식 모두 원본의 추출 텍스트와 저장본 재열기 화면에서 `Z89`가 두 번 나왔다. 저장 버전 ID 3(HWP)과 ID 4(HWPX)의 추출 텍스트 및 앱의 추출 차이에는 첫 쪽 `Z89`가 빠지고 둘째 쪽 `Z89`와 확정한 `한`이 남았다. 검증팀이 전달한 증거 목록에는 `review.json`, `versions-final.json`과 각 형식의 재열기 화면 및 추출 차이 캡처가 있다.

공식 기준 `d58184e`, 이관 전 측정 기준 `58b6a03`, 로컬 `origin/main` `a182744`와 후보의 `extract_for_version`을 같은 합성 입력으로 대조했다. 네 SHA에서 HWPX 원본은 `Z89`를 두 번 반환했다. 첫 문단을 `<hp:t>한mixed 한글 <hp:lineBreak/>Z89</hp:t>`로 바꾼 뒤에는 네 SHA 모두 첫 쪽 `Z89`를 반환하지 않았고 추출 오류 메시지도 없었다. HWP의 `hwp5txt` 실패와 rhwp의 변환 출력을 더블로 주입하면 같은 누락이 발생했다. `hwp5txt` 성공 응답에 첫 쪽 `Z89`를 넣은 대조에서는 해당 텍스트가 보존됐다. 이 진단은 합성 메모리 ZIP과 프로세스 더블을 사용했다. VM에서 선택된 HWP 추출 경로, 실제 바이너리 HWP의 원인과 기준선 설치본의 동작은 미확인이다. [본문 추출 경로](../../extract.py)

전달된 증거 처리 로그에 `zip() takes no keyword arguments`가 있다. 로컬 Python 3.9.6에서 `zip(..., strict=True)`로 같은 오류를 확인했다. 이 오류는 별도 증거 처리 진단이며 두 제품 사례의 실패 판정을 유지한다. 이번 인계에서는 제품 런타임을 수정하지 않았다. 제품 가드의 전체 호출 수, 고정 실엔진과 더블의 계약 및 변이 결과, 전체 전후 p50/p95와 격리 계약 시간은 위 검증 인계 표의 실행 증거로 확인한다.

## `025c823` 병합의 검증 인계

| 변경 근거 | 병합 후 검증 경로와 기대 결과 |
| --- | --- |
| 엔진 분리 카드 `fe94f2c`의 문단·서식 검사와 `88092a2`의 VM 준비 | 제품 검사에서 합성 HWPX 구조와 서식 범위, 실행 취소·다시 실행을 검증한다. VM은 같은 원본 버전에서 Enter·두벌식 확정·Shift+Return을 차례로 적용하고 저장본의 5개 문단, 확정한 `한`, 두 `Z89`를 확인한다. 네이티브 DOCX는 출시 후보 조판 도구와 SHA-256을 기록하고 브라우저 준비 전에 영수증을 저장한다. |
| 대상 `025c823`의 Shift+Return 추출 수정과 되돌리기 위치 | 제품 검사에서 HWPX 직접 추출과 HWP 변환 더블을 통한 대체 추출을 검증한다. 실제 HWP·HWPX 편집, 커서 복원, 원본 형식 저장·내보내기·재등록 및 두 저장 버전의 추출은 격리 계약에서 확인한다. VM의 Shift+Return 단독 조작은 4개 문단, 첫 `Z89` 앞의 줄바꿈만 반영한 diff와 재열기 후 이어 쓰기를 확인한다. HWP CLI 사례는 별도 변환 입력으로 내보내기·개정 제출·버전 읽기·비교를 검증한다. |
| 대상의 글리프·밑줄과 내장 DOC 저장 | 실제 HWP·HWPX 렌더 검사를 격리 계약으로 이관했다. macOS 네이티브 계약에서 래스터의 페이지·리비전과 글리프 좌표를 대조하고 색·밑줄·상대 위치를 확인한다. DOC 제품 테스트는 메모리 저장소에서 실제 DOC 바이트 편집과 데스크톱 저장·재열기를 검증한다. VM의 DOC 설치본 영수증과 Office 변환 호출 추적도 이어받았다. |

두 네이티브 한글 조작은 같은 사례의 독립 실행으로 기록한다. `expected`는 Shift+Return 단독 저장본, `ime_roundtrip`은 Enter·IME를 함께 사용한 저장본의 기대값이다. 두 결과가 각각 원본 버전을 기준으로 비교되므로 양쪽 기대값을 모두 유지했다. [VM 사례](../../qa/vm/hangul_paragraph_cases.py)

로컬 합성 진단에서는 HWPX의 변경 행과 두 `Z89`, HWP 대체 추출의 두 `Z89` 및 요청 ID로 연결된 변환기 이벤트를 확인했다. 합성 DOC는 SQLite와 자식 프로세스 호출을 거부한 상태에서 데스크톱 진입점으로 등록·저장·재열기했고 저장 텍스트와 원본 바이트를 대조했다. 설치본 두 사례의 재현 결과, 실제 변환기가 선택한 HWP 추출 경로, 전체 제품 가드·동등성·변이 검사 및 전후 p50/p95는 그래프 검증에서 확인한다. 이전 후보의 VM 실패는 해당 후보의 실행 결과다.

### 한글 문자 보존 검사 이관 확인

| 병합 전 검사 | 병합 후 검사와 판정 |
| --- | --- |
| `fe94f2c`의 크기·색 4건 | 제품 가드 아래에서 합성 HWPX의 같은 줄·다른 줄 선택과 실행 취소·재실행·재열기 후 문자 속성을 대조한다. [제품 검사](../../tests/test_hangul_text_edit_preservation.py) |
| `025c823`의 프레임·래스터 4건 | 같은 제품 검사에서 합성 RGBA의 페이지·리비전 일치와 글리프의 소수점 기준선 보정을 확인한다. 정확한 정수 이동은 통과하고 정수 위치에서 1픽셀 벗어난 글리프, 밑줄 이동·누락과 색 변경은 차이로 남는다. [공유 픽셀 비교](../../qa/engine_contracts/text_pixel_checkpoint.py) |
| `025c823`의 실제 렌더·재열기 3건 | 격리 검사에서 HWP·HWPX의 저장 문자 속성, 글리프·밑줄 위치와 페이지 재배치를 확인한다. 병합 중 누락된 `characters` 가져오기를 복구했고, 제품 및 격리 검사 모두 같은 픽셀 비교 모듈을 가져온다. [격리 렌더 검사](../../qa/engine_contracts/hangul_regressions/test_hangul_rendered_text.py) |

두 부모의 테스트 ID가 제품 8건과 격리 3건에 모두 연결됨을 소스로 대조했다. 로컬 합성 진단은 격리 검사 모듈 로드, HWPX 문자 속성 읽기, RGBA 프레임과 기준선·밑줄 대조를 확인했고 제품 가드의 차단 시도는 0건이었다. 첫 진단에서 링크로 설치된 PDFium의 경로가 가드에 차단됐다. 같은 패키지를 임시 `site-packages`에 복사한 뒤 가드를 적용해 재확인했다. 전체 제품 회귀, 고정 실엔진 대조·변이, 설치본 및 전후 p50/p95는 그래프 검증 항목이다.

### 저장 버전과 데스크톱 추출 차이

검증팀의 macOS VM은 `fe94f2c4ffdaa07e6c11f8b87e333a2485bdc2de`의 HWP·HWPX 두 사례에서 저장본 재열기 화면에 두 `Z89`를 표시했고, 저장 버전 추출과 앱의 텍스트 차이에는 둘째 쪽의 `Z89`만 기록했다. 현재 작업 기준 `a494c4bf1c93728395babc4799bd00f284bd0dbd`에 포함된 `025c823`의 추출기로 같은 합성 HWPX를 읽으면 줄바꿈 뒤의 첫 `Z89`와 둘째 섹션의 `Z89`가 모두 남는다. 이전 추출기는 같은 입력에서 첫 `Z89`를 누락했다.

`ParagraphExtractionTests.test_saved_versions_and_desktop_diff_keep_both_markers`는 두 섹션을 가진 합성 문서로 데스크톱의 등록·수정안 제출·버전 읽기·텍스트 차이를 확인한다. 저장 원본 바이트, 확정한 `한`, 두 `Z89`와 변경 행을 단언한다. HWP는 합성 컨테이너와 HWPX 내보내기 더블을 쓰고 HWPX는 저장된 XML에서 직접 추출한다. 제품 가드 아래에서 두 하위 사례가 통과했고 차단 시도는 0건이었다. 이전 추출기를 주입한 음성 대조에서는 두 하위 사례 모두 저장 버전의 텍스트 단언에서 실패했다. 첫 진단에서는 링크로 설치된 PDFium이 가드에 차단됐으며, 같은 패키지를 임시 디렉터리에 복사한 뒤 확인한 결과다. [제품 회귀 검사](../../tests/test_hangul_paragraph_break.py)

이 진단에서 직접 실행한 범위는 합성 저장·추출·비교다. 실제 편집 조작, 물리 파일 저장·렌더링 및 재열기는 격리 계약과 VM의 기존 판정 기준을 따른다. 전체 제품 가드, 고정 엔진 계약과 전체 전후 p50/p95는 위 검증 인계 표의 그래프 실행 증거로 확인한다.

### 후보 `fe213a4`의 VM 결과와 성능 측정 범위

검증팀이 전달한 macOS VM `review.json` 결과에서 HWP는 통과했다. HWPX는 G·K·S를 한 번씩 입력하고 Right로 확정한 뒤 기대 문자열 `한mixed` 대신 `한하mixed`가 표시됐다. HWPX 저장 버전 v1.0.1(ID 4)의 재열기와 추출 텍스트에도 `한하mixed`가 남았다. 두 형식 모두 저장본의 두 쪽과 추출 텍스트에서 `Z89`가 두 번 확인됐다. HWPX IME 사례의 실패 판정을 유지하며 제품 결함 처리는 별도 카드 범위를 따른다.

전체 전후 측정은 같은 기기에서 각 리비전의 잠금 파일로 PDF·DOCX 보조 도구를 미리 빌드한 뒤 9회씩 실행한다. 각 빌드의 로그와 바이너리 SHA-256을 보존한다. 이 준비는 첫 표본에 Cargo 빌드 시간이 섞이거나 뒤 표본에서 조판 도구 발견 여부가 달라지는 문제를 막는다. 표본마다 새 합성 홈·DB·캐시를 사용한다. 기준의 전체 검색에는 기존 SQLite·rhwp 호출 시간이 포함되며 후보의 전체 검색에는 제품 가드가 적용된다. 고정 엔진 계약은 별도 작업에서 실행하고 각각의 로그에 시간을 남긴다. [성능 측정 코드](../../qa/perf/measure_engine_separation.py) · [격리 계약 워크플로](../../.github/workflows/engine-contracts.yml)

합성 진단에서 두 보조 도구 준비가 모든 표본보다 먼저 끝나고 빌드가 실패하면 표본 없이 원본 로그와 실패 원인이 남는 것을 확인했다. 측정 워크플로 연결과 셸 문법도 확인했다. VM 보고서에서 확인한 것은 위 편집 두 사례다. 전체 제품 가드 0회, 고정 엔진 공통 사례와 변이의 실행 결과, 전체 전후 p50/p95는 그래프의 해당 작업에서 확인할 증거로 남아 있다.

### PDF 구조 디코더 자식 프로세스 분리

`ccee23d`의 전체 측정 `after-1`에서 `DocumentReadTests.test_pdf_evidence_reflow`가 MCP `Connection closed`로 실패했다. `structure_pdf.read_pdf`는 PDFium 디코딩을 `python -I -B -c` 자식으로 실행한다. 제품 가드는 `-I`로 가드 경로를 버리는 Python 자식을 `unguarded-python-child`로 차단하고, 이 차단이 `BaseException`이라 메모리 MCP 서버가 종료됐다. 가드는 그대로 둔다.

| 구분 | 경로와 판정 기준 |
| --- | --- |
| 제품 런타임 | `run_decoder`가 기존과 같은 명령·시간 제한·오류 매핑으로 자식을 실행한다. 자식은 자원 제한을 건 뒤 새 순수 함수 `decode`를 호출한다. 응답 형식은 바뀌지 않았다. |
| 제품 검사 | `DocumentReadTests`는 `qa/engine_contracts/pdf_decoder.py`의 `in_process_pdf_decoder`로 `run_decoder`만 교체한다. 같은 `decode`와 JSON 응답을 프로세스 안에서 사용하고, 디코더 예외는 자식의 비정상 종료와 같은 `ValueError`로 매핑한다. 재흐름 검사는 저장한 세 PDF의 SHA-256이 모두 더블을 거쳤음을 단언한다. |
| 격리 계약 | `qa.engine_contracts.test_pdf_decoder`가 `pdf-decoder-v1.json`의 사례(텍스트 층, 텍스트 없는 그래픽, 빈 쪽, 쪽 수 제한, 손상 입력)를 실제 자식과 더블에 각각 적용한다. 선언한 의미와 전체 블록·자산 해시가 일치해야 한다. 시간 초과는 실제 자식에서만 확인하며 더블과의 동등성은 미확인으로 표시했다. |
| 변이 | 디코더 실패를 성공으로 반환하는 더블은 `malformed`에서만, 텍스트 기대값을 바꾼 계약은 실제 자식의 `text_layer`에서만 실패해야 한다. |
| CI | `engine-contracts.yml`의 SQLite 작업(macOS, 고정 Python)에서 실행하고 `pdf-decoder-contract.log`를 보존한다. `structure_pdf.py`와 계약 파일 변경은 기존 경로 조건으로 이 작업을 선택하며 `test_ci_scope`가 이를 확인한다. |

이 작업기에서는 Python 실행 권한이 없어 위 검사를 직접 실행하지 못했다. 합성 입력은 코드에서 결정적으로 만들고 실행마다 SHA-256을 로그에 남긴다. 기대 블록은 디코더 소스에서 도출했다. 고정 해시 값, 실제 자식의 기대 블록 일치, 변이 실패와 대상 제품 검사의 재실행 결과는 그래프 검증에서 확인해야 한다.

### LibreOffice 변환 자식 분리

`6b1660e`의 전체 측정 `after-1`에서 `AdditionalFormatTests.test_libreoffice_formats_create_edit_and_reopen`이 `soffice`를 실행했다. 제품 가드는 이 경로를 `uninspected-script-wrapper (soffice)`로 차단했고 전체 실행의 차단 시도는 9건이었다. 이 실패 표본은 성능 결과에서 제외한다. 가드는 그대로 두고, 제품 검사에서는 변환 자식을 더블로 교체한다.

| 구분 | 경로와 판정 기준 |
| --- | --- |
| 제품 런타임 | `conversion.convert_with_office`와 `extract`의 PPT 대체 추출은 기존처럼 `executable("soffice")`와 `run_office_converter`를 사용한다. 런타임 코드는 바뀌지 않았다. |
| 제품 검사 | `qa/engine_contracts/office_converter.py`의 `office_converter_double`가 `conversion`과 `preview`의 `executable("soffice")`와 `run_office_converter`를 교체한다. 다른 도구 탐색은 원래 함수가 처리한다. 더블은 PPTX→PPT·ODP, XLSX→XLS·ODS 변환에서 `matches_format`을 통과하는 합성 OLE·ODF 사본을 쓰고 원본 OOXML을 기록한다. 역변환은 기록한 OOXML을 그대로 돌려준다. 기록이 없는 입력은 실제 엔진처럼 대상 파일을 쓰지 않는다. 등록되지 않은 필터나 모델링하지 않은 형식 쌍은 `unsupported`에 남기고 `PreviewError`로 처리한다. |
| 이관한 제품 사례 | `test_libreoffice_formats_create_edit_and_reopen`은 PPT·ODP·ODS(MCP)와 ODS(데스크톱)의 생성·편집·재열기, 저장 버전의 파일명·확장자·기준 버전 및 형식 단언을 유지한다. XLS는 저장 경로 대신 `modify_document`와 `read_workbook(for_edit=True)`로 편집·재열기를 확인한다. 재계산 하위 사례는 수식 `A1*2`의 보존, 비운 `A1`, 모든 XLSX→XLS·ODS 저장에서 재계산 프로필 요청을 단언한다. 모든 요청이 합성 `soffice`와 등록 필터를 사용했는지도 확인한다. `test_worksheet_desktop.test_xls_and_ods_expose_and_preserve_formulas_through_round_trip`은 ODS를 데스크톱에서 등록·워크시트 저장·내보내기·재열기하고, XLS는 `modify_document`로 같은 편집을 적용한다. 두 형식 모두 수식 `A1*2`, `Saved` 셀과 재계산 프로필 요청을 단언한다. |
| 격리 계약 | `office-converter-v1.json`의 사례(PPTX↔PPT, PPTX↔ODP, XLSX↔XLS, XLSX↔ODS 왕복과 읽을 수 없는 PPT)를 `tests/test_office_converter_contract.py`가 더블에, `qa.engine_contracts.office_regressions.test_office_formats`가 실제 LibreOffice에 적용한다. 원래 두 제품 사례 전체(저장한 XLS의 BIFF 읽기, 실제 재계산 값 0과 18)는 격리 모듈에 그대로 옮겼다. LibreOffice가 없으면 격리 검사는 건너뛰지 않고 실패한다. 실행 시작 시 `soffice --version`과 사례별 관찰값을 로그에 남긴다. |
| 변이 | 역변환에서 내용을 잃는 더블은 왕복 4개 사례에서만, ODS 셀 기대값을 바꾼 계약은 더블과 실제 엔진 양쪽에서 `xlsx-ods-cell`에서만 실패해야 한다. |
| 동등성 미확인 | 수식 재계산, 저장된 XLS의 직접 BIFF 읽기, PDF·PNG 렌더링은 더블이 모델링하지 않는다. 이 항목은 격리 모듈에서만 확인한다. |
| CI | `engine-contracts.yml`의 rhwp 작업이 변환기를 설치한 뒤 격리 모듈을 실행하고 `office-contract.log`를 보존한다. `qa/engine_contracts/**`, `src/gitdoc/**`, `tests/**` 변경이 이 작업을 선택한다. |

이 작업기에서는 Python과 LibreOffice를 실행할 수 없어 위 검사를 직접 실행하지 못했다. 검증 로그는 작업 트리 밖에 있어 열 수 없었다. 따라서 지정 사례의 6건 이외의 차단 시도 3건은 이름으로 확인하지 못했다. 이전 관찰 기록에서 같은 LibreOffice 경로를 사용한 워크시트 사례 2건은 위와 같이 이관했다. 소스 조사에서 `soffice`를 실제 실행할 수 있는 다른 제품 검사는 `test_blank_documents`(서식 편집·빈 문서 미리보기), `test_document_objects`, `test_docx_commands`, `test_docx_tracked_changes`, `test_legacy_word_review`, `test_legacy_word_structure`·`test_legacy_word_text`(`setUpClass`에서 DOCX→DOC 변환), `test_legacy_word_tables`, `test_office_word_fidelity`, `test_paged_editor_rendering`, `test_presentation_edit`이다. 이 사례들의 이관은 다음 절에 기록한다. 더블 사례 일치, 변이 실패, 지정 사례의 재실행과 전체 가드 0회 및 전후 p50/p95는 그래프 검증에서 확인해야 한다.

### Word·슬라이드 렌더링과 DOC 변환 분리

`0d5dfb3`의 전체 측정 `after-1`도 `uninspected-script-wrapper (soffice)`로 중단됐고 차단 시도는 9건이었다. 이 실패 표본은 성능 결과에서 제외한다. 전체 로그는 작업 트리 밖에 있어 열지 못했다. 소스에서 추정한 내역은 `test_doc_body_reader`의 SQLite 연결 6건, 빈 문서 미리보기의 `soffice` 2건, `WordDocumentObjectTests.setUpClass`의 `soffice` 1건이다. `EngineAttempt`는 `BaseException`이라 `setUpClass`에서 발생하면 전체 실행이 끝난다. 가드와 제품 런타임은 바꾸지 않았다.

| 제품 검사 | 제품 가드 아래의 경로 | 격리 검사 |
| --- | --- | --- |
| `test_doc_body_reader` | 실제 SQLite 초기화를 메모리 저장소로 교체했다. | 저장소 계약은 기존 SQLite 작업에서 확인한다. |
| `test_blank_documents`의 서식 편집, 빈 문서 미리보기 | 변환 더블과 Word 쪽 더블로 같은 흐름을 실행한다. | `BlankRenderingTests` |
| `test_docx_tracked_changes`의 캔버스 기록·재열기 | Word 쪽 더블 | `TrackedCanvasTests` |
| `test_presentation_edit`의 슬라이드 수명 주기 | 변환 더블. 모든 요청이 PDF 변환인지 단언한다. | `SlideLifecycleRenderingTests` |
| `test_legacy_word_review` 4건 | 변환 더블과 Word 쪽 더블. PDF 본문 문구와 추적 설정 요소의 제거는 격리 검사에서만 단언하고, 제품 검사는 쪽 수와 추적이 꺼진 상태를 단언한다. | `LegacyWordReviewRenderingTests` |
| `test_inline_table_cells` | 거부 조건과, 새로 추가한 혼합 서식 셀 교체의 XML 검사 | `DocxInlineCellTests` (셀 좌표, 실행 취소, 저장·재열기) |
| `test_document_objects`의 Word 개체 8건 | 모델 검사만 남는다. | `WordDocumentObjectTests` |
| `test_docx_commands`의 브리지 자식 왕복 | 명령 검사만 남는다. | `DocxBridgeRendererTests` |
| `test_legacy_word_text`·`_tables`·`_objects`의 DOC 왕복 | 모델·패키지 검사만 남는다. | `LegacyWordTextTests`, `LegacyTableBridgeTests`, `LegacyObjectBridgeTests` |
| `test_paged_editor_rendering`의 LibreOffice 서식 픽셀 | Rust 조판의 같은 검사와 캐시 검사가 남는다. | `WordFormattingTests` |
| `test_legacy_word_structure` 전체 | 없음. 파일을 격리 경로로 옮겼다. | `office_regressions/test_legacy_word_structure.py` |
| `test_document_read_boundaries`의 BIFF 통합 문서 | 없음. 다른 형식의 읽기 검사는 남는다. | `test_office_formats`의 `test_binary_workbook_reads_saved_values_and_merges` |

별도로 적지 않은 격리 클래스는 `qa/engine_contracts/office_regressions/test_word_and_slide_rendering.py`에 있다. 사례 본문은 `tests/`의 픽스처 옆에 그대로 두고 두 실행이 함께 사용한다. 격리 실행은 LibreOffice가 없거나 시작하지 못하면 건너뛰지 않고 실패한다.

변환 더블에는 DOCX↔DOC 왕복과 DOC·DOCX·PPTX의 PDF 변환을 추가했다. PDF에는 원본 해시로 정한 색의 사각형만 있어 변경 여부는 드러나지만 문구와 조판은 없다. Word 쪽 더블은 실제 탐색 함수가 만든 문단 목록과 한 쪽짜리 이미지를 돌려준다. 실제 쪽 나눔, 글리프 위치, 표 셀 좌표, 픽셀, Writer의 DOC 정규화는 동등성 미확인 항목이며 격리 검사에서만 다룬다. `office-converter-v1.json`에는 `docx-doc-text` 사례를 추가했다. 내용을 잃는 더블은 이제 왕복 5개 사례에서 실패해야 한다.

CI의 `word-objects-*`, `word-docx`, `word-pixels`, `slides`, `spreadsheet`, `shared` 그룹은 기존에 실행하던 실제 LibreOffice 사례를 제품 가드 밖의 `isolated_check`로 실행한다. `engine-contracts.yml`의 rhwp 작업은 세 격리 모듈 전체를 실행하고 `office-contract.log`를 남긴다. 사례가 늘어 이 작업의 제한 시간을 25분에서 45분으로 올렸다.

환경 변수로 켜는 렌더링 검사(`test_office_text_edit_style_ranges`, `test_docx_editor_selection`, `test_office_word_fidelity`)는 옮기지 않았다. 기본 전체 검사에서는 건너뛰고, Linux CI에서는 가드가 승인한 LibreOffice 경로로 실행한다.

이 작업기에서는 Python, LibreOffice와 셸 스크립트를 실행할 수 없어 위 변경은 소스 대조만 거쳤다. 지정 사례의 재실행, 제품 가드의 차단 0회, 더블과 실제 엔진의 사례 일치와 변이 실패, 격리 모듈의 통과와 소요 시간, 전체 전후 p50/p95는 그래프 검증에서 확인해야 한다. 기준선의 픽셀 실패가 있으면 성능 표본과 분리해 기록한다.

### 슬라이드 기준 미리보기, PDF 쪽 이미지 분리와 기준선 렌더러 일치

`0481b8d`의 전체 측정은 `before-1`과 `after-1`이 모두 실패했다. 두 표본은 성능 결과에서 제외한다. 가드, 제품 런타임, 기준 커밋 `58b6a03`은 바꾸지 않았다.

| 실패 | 원인 | 변경 |
| --- | --- | --- |
| `after`: `SlideRangePreservationTests`의 `soffice` | `Deck`은 열릴 때 전체 슬라이드의 기준 미리보기를 변환한다. 이 검사는 `render`만 교체했다. 이전에는 변환 오류를 `Deck`이 처리해 드러나지 않았다. | 픽셀을 보지 않는 사례는 변환 더블과 임시 미리보기 폴더를 쓴다. 원본과 재열기에서 PPTX→PDF 요청이 한 번씩인지 단언한다. 환경 변수로 켜는 픽셀 사례는 그대로 실제 렌더러를 쓴다. |
| `after`: `PdfObjectsTests`의 `pdftoppm` | 글꼴이 포함되지 않은 PDF는 Poppler로 그린다. 같은 경로를 `PdfTextEditTests` 4건과 `PagedTextChangesTests`의 웹·데스크톱 대조가 사용한다. | 세 클래스에 `pdftoppm_double`을 적용했다. 같은 클래스를 `office_regressions/test_pdf_raster.py`에서 실제 Poppler로 실행한다. |
| `before`: `test_word_format_preserves_other_page_and_persists`의 픽셀 차이 `(142, 145, 319, 170)` | 측정 전에 보조 도구를 빌드하면 캔버스가 Rust 조판을 선택하지만, 과거 검사의 비교 기준은 LibreOffice로 만든다. 차이 영역이 첫 쪽 첫 줄 전체인 점과 맞는다. 소스와 좌표로 추정한 원인이며 재실행으로 확인하지 않았다. | `qa/perf/baseline_discovery.py`가 이 검사 하나에서만 Rust 조판 도구를 숨겨 양쪽 모두 LibreOffice와 같은 글꼴로 그리게 한다. 과거 소스와 단언은 그대로이고 Rust 조판 검사는 빌드한 도구를 계속 쓴다. 실행기의 경로·SHA-256과 보정 내용은 측정 보고서의 `baseline_launcher`에 남는다. |

`pdf-raster-v1.json`은 포함되지 않은 글꼴의 텍스트, 쪽 선택, 회전·자르기, 없는 쪽, 손상 입력의 6개 사례를 정의한다. `tests/test_pdf_raster_contract.py`는 더블에, `test_pdf_raster.py`는 실제 `pdftoppm`에 같은 사례를 적용한다. 실패를 성공으로 바꾼 더블은 오류 2개 사례에서만, 둘째 쪽 기대 위치를 바꾼 계약은 양쪽 모두 `second_page`에서만 실패해야 한다. 글리프 모양, 대체 글꼴의 폭, 안티앨리어싱, 시간 초과의 동등성은 미확인이다.

이 작업기에서는 Python 검사를 실행하지 않았다. 지정 사례의 재실행, 가드 차단 0회, 실제 Poppler의 사례 일치와 전체 전후 p50/p95는 그래프 검증에서 확인해야 한다.

### 후보 `6e0b6bd`의 HWP Enter·한글 조합 실패

검증팀의 macOS VM에서 `editor.hangul.paragraph-break.hwp.native`가 실패하고 HWPX는 통과했다. HWP의 실패 판정을 유지한다. 이전 후보 `fe213a4`에서는 반대로 HWP가 통과하고 HWPX의 한글 조합이 실패했다.

| 관측 | 소스와 전달된 추적에서 확인한 내용 | 미확인 |
| --- | --- | --- |
| Return 뒤 `mixed`가 다음 시각 줄로 이동했지만 첫 쪽 문단은 4개였고, 저장본에서도 4개였다. | 정상 경로는 `hangul_text_break`를 요청한다. 추적에서 실행 취소 직전의 HWP `deck_page`에는 본문 편집만 있고 편집 명령이 비어 있다. Enter가 본문 입력기에 줄바꿈으로 들어간 경우와 맞는다. | Enter가 문단 나누기 경로를 벗어난 이유 |
| G·K·S와 Right 뒤 `ㅎㅏㄴmixed`가 남았다. | 검증팀은 문서함 검색란에서도 자모가 분리됐다고 기록했다. 한글 편집기 밖에서도 같은 증상이 있었다. | 앱의 입력기 상태와 게스트 입력 환경 중 어느 쪽이 원인인지. 위 문단 실패와 원인이 같은지 |

`handle_docx_break_input`은 `engine_ready()`와 `doc_keys_available()`이 모두 참일 때만 Enter를 문단 나누기로 가져간다. 다른 요청을 처리하거나 글자를 조합하는 중이거나 팝업이 열려 있거나 창이 포커스를 잃은 상태에서는 Enter가 본문 입력기로 전달되어 문단 안 줄바꿈이 될 수 있다. VM이 이 조건에 해당했는지는 확인하지 못했다. [Enter 처리 경로](../../apps/desktop/native/src/presentation/docx_selection.rs)

이 후보의 한글 편집·입력기 런타임은 로컬 `origin/main` `e1a2f5fa`와 같다. `apps/desktop/native`의 차이는 테스트가 실행하는 Python 픽스처의 가져오기 경로뿐이고, `desktop/`에서는 픽셀 검사 스크립트만 다르다. 따라서 이 카드의 변경이 원인일 가능성은 낮지만, main 설치본에서 같은 조작을 재현한 결과는 없다. 제품 런타임을 유지하는 이 카드에서는 수정하지 않고 별도 제품 수정 카드로 넘긴다. 그 카드에서는 같은 VM에서 main 설치본을 재현하고, 문서함 검색란의 한글 조합을 먼저 확인한 뒤, 위 조건별로 Enter 요청을 기록해야 한다.

VM에서 실행하지 않은 `engine-separation.*` 네 항목은 정확한 후보의 백그라운드 영수증이 필요하다. 이번 변경은 이 기록뿐이며 네 항목은 계속 미확인이다.

### 남은 변환기 호출 경로의 소스 대조

`ac6b931`의 `tests/`에서 `soffice`와 `pdftoppm`에 닿을 수 있는 경로를 소스로 대조했다. 추가로 옮겨야 할 제품 검사는 찾지 못했다. 검사는 실행하지 않았으므로 가드 차단 0회의 증거로 쓰지 않는다.

| 경로 | 대조한 내용 |
| --- | --- |
| `Deck`을 직접 만드는 `test_presentation_edit`, `test_slide_isolation`, `test_slide_rust_pilot` | `digest` 없이 만들면 기준 미리보기를 변환하지 않는다. 이후 렌더나 `convert`는 각 검사가 더블로 바꾼다. |
| `test_slide_native` | `digest`를 넘기는 사례는 네이티브 렌더러를 켜 변환을 미룬다. 변환기 탐색과 프로세스 시작도 막혀 있다. |
| 캔버스를 여는 `test_docx_editor_selection`, `test_office_docm_editing`, `test_render_trace` | 기본 실행 사례는 `PagedEditor.render`를 더블로 바꾼다. 실제 렌더 사례는 환경 변수로만 켜진다. |
| `test_docx_rust_layout`, `test_paged_editor_rendering` | 조판은 링크를 검사한 `gitdoc-pdf`만 실행한다. `test_docx_rust_layout`의 변환기 대체 사례는 프로세스 경계에서 종료 코드 67을 주입한다. |
| `*Checks` 클래스의 실제 변환 사례 | `unittest.TestCase`를 상속하지 않아 기본 검색이 수집하지 않는다. 격리 모듈이 상속해 실행한다. `BlankRenderingChecks`만 제품 검사도 상속하며, 이때는 변환 더블과 Word 쪽 더블을 쓴다. |
| `test_document_read_boundaries`의 PDF 픽스처 대조 | 제품 검사에서 실제 `pdftoppm`을 실행하는 사례다. 가드는 시작 시점의 `PATH`에서 찾은 도구와 같은 파일일 때만 허용한다. Poppler가 없으면 건너뛴다. |

전체 가드 결과, 실엔진 계약, 전체 전후 p50/p95는 그래프 검증에서 확인해야 한다.

### 측정 중 기준 트리 파일 누락

`6fe6981`의 전체 측정에서 `before-2`가 실패했다. 전달된 오류는 모두 임시 폴더의 기준 트리에 `app.py`, `mcp_server.py`, `SKILL.md`, `dev/langgraph/project.toml`, `apps/desktop/native/Cargo.toml` 중 하나가 없을 때 나는 오류다. 스킬을 제외한 네 파일이 기준 커밋 `58b6a03`에 있음을 Git에서 확인했다. 측정 시작 전 보조 도구 빌드도 압축을 푼 트리의 `Cargo.toml`을 사용한다. 따라서 과거 검사의 회귀가 아니라, 압축을 푼 뒤 측정 도중에 파일이 없어진 것으로 판단한다. 이 실행은 성능 결과에서 제외한다.

- **추정 원인:** `git archive`는 모든 파일에 커밋 시각(2026-12-10)을 기록하고, 이전 도구는 압축을 풀 때 그 시각을 복원했다. macOS는 사용자 임시 폴더에서 접근 시각이 오래된 파일을 주기적으로 지운다. 전달된 증상과 맞지만 삭제 주체와 시각은 확인하지 못했다. 이 작업기에서는 원본 로그 읽기와 Python 실행이 거부됐다.
- **변경:** `measure_engine_separation.py`는 기준 트리를 현재 시각으로 푼다. 준비 단계와 각 표본이 끝날 때마다 시간 측정 구간 밖에서 파일의 존재와 크기를 확인한다. 달라진 파일이 있으면 보고서의 `baseline_tree`에 단계와 경로를 남기고, 백분위 없이 종료 코드 1로 측정을 중단한다. 손상된 `before` 표본은 통과로 세지 않는다. 기준 커밋, 과거 소스와 단언, 제품 가드는 바꾸지 않았다.
- **검사:** `tests/test_engine_separation_timing.py`는 합성 압축 파일로 파일 시각, 누락·크기 변경 검출, 정상 완료와 손상 시 중단을 확인한다. 아직 실행하지 않았다.

그래프 검증에서는 새 검사와 전달된 여섯 사례를 먼저 재실행한 뒤 전체 측정을 다시 시작해야 한다. 같은 누락이 재발하면 `baseline_tree.checked_after`로 발생 구간을 좁힐 수 있다.

### 전체 제품 검색의 상시 가드

`74ff18d`의 CI 명령과 `tests/`를 대조했다. 제품 검사 작업은 파일 이름으로 대상을 고르기 때문에 `test_doc_body_reader`, `test_legacy_slides`, `test_legacy_word_*`, `test_odp_native*`, `test_ods_direct_read`, `test_worksheet_desktop`, `test_slide_*`와 측정 도구 검사 두 파일은 어느 작업에서도 실행되지 않았다. 가드를 적용한 전체 검색은 수동으로 켜는 `measure_product`에만 있었다. 새 검사가 엔진을 호출해도 CI에서 드러나지 않을 수 있었다.

- **변경:** `engine-contracts.yml`에 `product-guard` 작업을 추가했다. macOS에서 `discover -s tests`를 필터 없이 제품 가드로 실행한다. SQLite·rhwp 호출 시도가 한 번이라도 있거나 검사가 실패하면 작업도 실패한다. `product-discovery-guard` 아티팩트에 감사 JSON과 로그를 남긴다. `qa/perf/*.py` 변경도 이 워크플로를 실행한다.
- **검사:** `test_ci_scope`의 `test_every_python_product_check_runs_under_the_guard`가 이 작업에 필터나 실행 조건이 붙지 않았는지 확인한다.
- **범위:** 이 작업은 Poppler와 `gitdoc-pdf`를 준비하지 않는다. 두 도구가 필요한 사례는 건너뛸 수 있으며, 기존 PDF·데스크톱 작업에서 확인한다. 실제 엔진 계약 시간은 이 작업에 포함되지 않는다.

이 작업기에서는 Python 실행이 거부되어 새 검사와 작업을 실행하지 않았다. 전체 가드 결과, 실엔진 계약, 전체 전후 p50/p95는 그래프 검증에서 확인해야 한다.

### 기준 검사 ID의 제품 더블 유지

`d2623e2`의 배포 전 `python: full`에서 `test_version_reader.RustParityTests`, `test_hangul_native_draft.NativeDraftFrames`, `test_hangul_table_cells.HangulTableCellTests`, `test_hangul_text_edit_preservation.HangulRangePreservationTests.test_upper_line_size_preserves_each_saved_character_property`가 실패로 집계됐다. 같은 그룹의 실행 로그에는 네 항목의 실행이나 오류 출력이 없다. 네 항목은 모두 실엔진을 쓰는 검사로, `tests/`에서 격리 계약으로 옮겨 기준 ID가 `tests/`에서 더 이상 해석되지 않았다. 기준 기록에서 표 셀 검사와 윗줄 크기 검사가 실패했던 점도 확인했다([기준 실행](../../qa/perf/engine-separation/full-baseline-attempt.json), [이전 기록](../ppt-binary-text.ko.md)). 그래프가 이 ID를 고르는 규칙은 이 작업기에서 확인하지 못했다.

- **변경:** 네 ID를 `tests/`에 다시 두고, 같은 사건의 GitDoc 쪽 규칙을 엔진 더블로 확인한다. 실엔진 단언은 격리 모듈에 그대로 두고 완화하지 않았다.
  - `RustParityTests`: Rust 읽기 프로세스와 SQLite 세션을 더블로 둔다. 내용·누락·손상 응답과 이력이 Python 읽기 결과와 같은지 확인한다. 잠금·신호·시간초과·실행 실패와 잘못된 JSON에서는 Python으로 돌아가는지, 페이지 이력과 정수가 아닌 ID에서는 읽기 프로세스를 시작하지 않는지 확인한다.
  - `NativeDraftFrames`: 상주 워커 전송을 더블로 둔다. 초안 요청의 문단·세대·쪽 인수, 세대 불일치·패키지 반환·거부 초안의 픽셀·잘린 픽셀·다른 쪽 프레임의 거부, 캐럿 추적 쪽 검증, 오버레이·행·손상 범위의 쪽 단위 변환을 확인한다.
  - `HangulTableCellTests`: 합성 HWPX 패키지에서 편집 가능 셀 목록과 표 모드, 한 셀 편집 뒤 이웃 셀·다른 파트 보존과 이웃 변경 거부, 오래된 셀 거부를 확인한다. 쪽 나눔 모드·머리글 반복은 해당 속성만 바뀌는지 확인한다. 잠긴 표·보호 셀·머리글 없는 표·같은 위치의 표 두 개는 거부돼야 한다.
  - `test_upper_line_size_preserves_each_saved_character_property`: 굵게·기울임·밑줄과 기울임 런에 걸친 윗줄 범위의 크기를 바꾼다. 화면 갱신·실행 취소·다시 실행·저장 파일·재열기에서 글자별 속성 노드 전체가 크기만 바뀐 상태로 남는지 메모리 저장소와 렌더 더블로 확인한다. HWPX만 다루며 HWP 변환과 픽셀 대조는 격리 사례에서 확인한다.
- **대조:** 기준 ID와 제품·격리 ID 및 격리에서만 확인하는 범위를 [유지한 ID 대조](../../qa/perf/engine-separation/retained-product-ids.json)에 남겼다.
- **미확인:** 이 작업기에서는 Python 실행이 거부되어 새 검사를 실행하지 않았다. 네 ID의 제품 가드 실행, 차단 0회와 격리 모듈의 실엔진 결과는 그래프 검증에서 확인해야 한다. 기준 기록의 표 셀·윗줄 크기 실패가 현재 격리 모듈에서 재현되는지도 확인하지 않았다.

### main 9dc8a3b 통합

후보 `43a298f`와 main `9dc8a3b`의 공통 조상은 `e1a2f5f`다. 후보는 제품 검사에서 SQLite·rhwp·네이티브 워커 호출을 막고, main은 한글 Enter를 상주 워커에서 처리해 앞쪽 페이지를 재사용한다. 두 동작은 함께 유지할 수 있어 어느 쪽도 대체하지 않았다.

| 충돌 파일 | 유지한 동작 | 확인할 검사 |
| --- | --- | --- |
| `qa/vm/prepare.py` | DOCX 네이티브 사례는 `gitdoc-pdf` 없이도 준비한다. Shift+Enter 사례와 main의 Enter 사례(`editor.hangul.paragraph-break.vm-*`)를 따로 선택한다. 두 준비 경로는 같은 `configure_rhwp`로 도구를 찾는다. | `qa/vm/test_prepare.py`의 묶음·재시도·재개 선택 검사 |
| `qa/vm/test_prepare.py` | 양쪽 검사를 모두 유지하고 선택 결과를 여섯 항목으로 맞췄다. 실제 rhwp가 필요한 혼합 작업 검사는 훅이 지우던 `DOCVERS_RHWP`를 명시적으로 전달한다. | 같은 파일 |
| `tests/test_hangul_paragraph_break.py` | main의 저장 줄·문단 ID 검사는 제품 검사에 둔다. 실제 워커의 분할·재사용·전체 재조판 대조와 서식을 늘린 저장·재열기는 격리 `test_hangul_paragraph_roundtrip.py`로 옮겼다. | 제품 더블 검사와 격리 검사, `native-hangul` CI 작업 |

- **제품 더블:** Enter 요청의 인수, 같은 리비전의 프레임과 커서, 앞쪽 3쪽 재사용 표시, 실행 취소·다시 실행을 HWP·HWPX에서 확인한다. 이전 워커, 워커 종료, 이웃 문단 변경, 커서 누락에서는 호환 편집으로 돌아가야 한다. 픽셀과 조판 쪽 수는 더블로 증명하지 않는다.
- **배포 전 실패:** `test_revision_transactions`는 7개가 통과했지만 기준 ID `test_experimental_rust_snapshots_reopen_in_both_readers`가 `tests/`에 없어 실패로 집계됐다. 이 ID를 엔진 더블로 다시 두었다. 코덱 선택, 저장 객체의 바이트, 중복 저장, 두 읽기 경로를 확인하며 실엔진 단언은 격리 모듈에 그대로 있다.
- **미확인:** 이 작업기에서는 Python 실행이 거부되어 충돌 해결 뒤의 검사를 실행하지 않았다. 제품 가드, VM 준비 검사와 격리 워커 검사는 그래프 검증에서 확인해야 한다.
