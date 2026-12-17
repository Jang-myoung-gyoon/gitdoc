# MCP·CLI 엔진 계약

현재 Python 엔진(`mcp_server.py`, `docvers.py`, `store.py`의 sqlite3)이 외부에 보이는 동작을 기록한다. 이후 공식 `modelcontextprotocol/rust-sdk`의 rmcp 어댑터나 rusqlite 후보는 같은 계약 테스트를 그대로 통과해야 한다.

- 등록 기준 공식 `origin/main`: `1e81bf3490ac1aebaf54530191e25a896808bb94` (작업 데이터 `main_sha`: `aa62bb63ead95070152c7dd6da65b693f8604c4d`)
- 테스트: [`qa/engine_contracts/compatibility/test_engine_contract.py`](../qa/engine_contracts/compatibility/test_engine_contract.py)
- 엔진: Python sqlite3. Rust·rusqlite 빌드 없이 실행된다.

## 실행

```sh
# 현재 작업 트리
python -m unittest discover -s qa/engine_contracts/compatibility -p test_engine_contract.py -v

# 설치본의 엔진 폴더와 번들 Python
GITDOC_CONTRACT_ENGINE="<PACKAGED 표시가 있는 엔진 폴더>" \
GITDOC_CONTRACT_PYTHON="<번들 python>" \
GITDOC_CONTRACT_RECORD="$TMPDIR/gitdoc-contract.json" \
python -m unittest discover -s qa/engine_contracts/compatibility -p test_engine_contract.py -v
```

테스트 실행 파일은 `mcp` 클라이언트 패키지(`requirements-mcp.txt`)가 있는 Python이어야 한다. 서버와 CLI는 `GITDOC_CONTRACT_PYTHON`으로 `-E -s -B` 격리 실행한다. `GITDOC_CONTRACT_RECORD`를 지정하면 엔진 경로, 패키지 여부, 원본 SHA, 플랫폼, 협상된 프로토콜 버전과 실행한 확인 목록을 JSON으로 남긴다.

데이터는 임시 폴더의 합성 CSV와 저장소만 사용하며, 테스트가 끝나면 삭제한다. 저장소 격리에는 `workspace-a.sqlite3`와 `workspace-b.sqlite3`를 사용하고, 기본 서버 시작에는 새 `write-server.sqlite3` 경로를 사용한다. stdio 클라이언트가 종료될 때 서버도 함께 종료되고, CLI는 실행이 끝날 때까지 대기한다.

## MCP stdio

| 항목 | 계약 |
| --- | --- |
| 실행 | `python -E -s -B mcp_server.py --read-only`, 환경 변수 `DOCVERS_DB=<저장소>` (에이전트 설치 방식과 같음) |
| 초기화 | `serverInfo.name = "document-versions"`, 협상 버전은 클라이언트 SDK 지원 목록 안, `capabilities.tools` 있음, instructions에 GitDoc 포함 |
| 목록 | 읽기 전용 도구 19개를 노출한다. `prepare_bug_report`, `search_documents`, `list_branches`, `list_versions`, `read_version`, `read_document`, `read_document_delta`, `read_document_image`, `get_document_capabilities`, `get_preview_info`, `render_document_page`, `list_visual_changes`, `get_pdf_notes`, `inspect_workbook`, `compare_versions`, `compare_branches`, `list_editable_blocks`, `list_docx_tracked_changes`, `list_pdf_text_targets` |
| 주석 및 출력 스키마 | 모든 도구가 `readOnlyHint=true`, `destructiveHint=false`를 표시한다. `render_document_page`와 `read_document_image`는 이미지와 JSON 메타데이터를 콘텐츠 블록으로 반환하며 `outputSchema`를 생략한다. 다른 조회 도구는 객체형 `outputSchema`를 제공한다. |
| `search_documents` 입력 | `query`(기본 ""), `limit` 1–100, `offset` ≥ 0, 필수 항목 없음 |
| `search_documents` 출력 | `documents[]` 항목 키 `id,title,filename,version,version_label,version_id`, `next_offset` |
| `read_version` 입력 | `document_id`, `version_id` 필수, `length` 최대 20000 |
| 잘못된 입력 | `isError=true`, 텍스트 블록에 검증 오류 |
| 없는 버전 | `isError=true`, `Error executing tool read_version: 버전을 찾을 수 없습니다.` |
| 권한 거부 | 읽기 전용 서버에서 쓰기 도구(`register_document`) 호출 시 `isError=true`, 저장소 변화 없음 |
| 알 수 없는 서버 옵션 | 종료 코드 1, stdout 비어 있음, stderr `Unexpected MCP server options.` |
| 없는 저장소 | 읽기 전용 서버는 파일을 만들지 않고 도구 오류를 반환 |
| 쓰기 서버 | 옵션 없이 실행하면 시작 시 저장소를 초기화·이전하고 모든 도구를 노출 |

## CLI (`docvers.py`)

| 항목 | 계약 |
| --- | --- |
| 공통 | `-C/--directory` 작업 폴더. `optimize-storage`를 제외한 명령은 시작 시 선택한 저장소를 만들거나 이전한다 |
| 성공 | 종료 코드 0, stderr 비어 있음 |
| 처리 오류 | 종료 코드 1, stdout 비어 있음, stderr에 메시지 한 건 (`ValueError`, `OSError`, `KeyError`, 하위 프로세스 실패) |
| 인수 오류 | argparse 종료 코드 2, stderr가 `usage:`로 시작 |
| `add FILE -t TITLE` | `1 · main v1.0.0 · sample.csv` |
| `list [QUERY]` | 줄마다 `<id> · <title> · main <version_label>` |
| `tool` | 쓰기 서버의 모든 도구 정의 JSON. 읽기 도구의 `inputSchema`·`outputSchema`는 MCP 목록과 같음 |
| `tool NAME --json OBJ\|-` | 구조화 결과 JSON을 stdout에 출력하며 MCP `structuredContent`와 같음. 객체가 아니면 `도구 인수는 JSON 객체로 입력하세요.` |
| `tool` 오류 | 같은 도구 오류 메시지를 stderr에 출력 (MCP 오류 텍스트와 같음), 종료 코드 1 |
| `checkout ID` / `status` | `main v1.0.0 · sample.csv` / `변경 없음` |

## 워크스페이스와 권한

- 저장소는 `DOCVERS_DB`로 선택한다. 지정하지 않으면 개발 체크아웃은 `data/documents.sqlite3`, 설치본은 사용자 데이터 폴더의 `GitDoc/documents.sqlite3`를 사용한다.
- `get_document_capabilities`의 `workspace_id`는 해석된 저장소 경로의 SHA-256이다. `workspace_name`은 기본 저장소일 때 `기본 문서함`, 그 밖에는 파일 이름에서 확장자를 뺀 값이다.
- MCP와 CLI는 선택된 저장소의 문서만 읽는다.
- `checkout`한 작업 폴더는 해당 저장소에 고정된다. 다른 저장소로 `status`를 실행하면 종료 코드 1과 `이 작업 폴더는 다른 로컬 저장소를 사용합니다.`를 출력한다.
- 에이전트용 연결은 읽기 전용 서버만 등록하고, 문서 변경은 앱이나 쓰기 서버에서만 한다.

## 검증 범위

| 범위 | 상태 |
| --- | --- |
| 개발 체크아웃, macOS, 헤드리스 stdio·CLI | 이 테스트가 대상으로 함. 실행 결과는 격리 엔진 계약 CI 결과로 확인 |
| 설치본(macOS `.app`, Windows) | `GITDOC_CONTRACT_ENGINE`/`GITDOC_CONTRACT_PYTHON`으로 실행할 수 있으나 이 변경에서는 실행하지 않음 |
| Windows CLI 출력 | UTF-8 출력을 위해 테스트가 `-X utf8`을 추가함. 기본 콘솔 코드 페이지에서의 출력은 미검증 |
| rmcp 어댑터, rusqlite 엔진 | 아직 없음. 후속 슬라이스에서 같은 테스트로 검증 |
| 시작 시간·p50/p95, DB 버전별 복원, 병행 변경 중 전환·복구 | 후속 검증 슬라이스 범위 |

## 복구 후보 검증 기록

제출 기준, 작업 트리의 초기 `HEAD`, 로컬 `origin/main`은 모두 `d81ef1c1b92e51b68c652570c020bc498019d84b`였다. 복구 참조가 가리키는 `4b58119eacd92912bde65fc5e9ef6270f419cf4a`의 네 파일을 적용하고 Git의 병합 트리와 대조했다. 여기에 기본 MCP 서버의 합성 저장소 초기화 검사와 페이지 렌더러의 출력 스키마 검사를 보완했다. 그래프가 이 작업 트리를 커밋한다. 원격 `main` 조회는 DNS 제한으로 확인할 수 없었다.

이전 전체 Python 검사는 시간 초과 기록에 따라 재실행 범위에서 제외했다. 공용 회귀 검사와 `required-regression` 판정은 기존 GitHub CI와 그래프 배포 인계에서 진행한다. 로컬 계약 검사는 Python sqlite3 엔진의 실제 MCP stdio·CLI 진입점을 실행했다. Rust 검사는 기존 네이티브 데스크톱 CI 명령을 사용했다.

| 명령 | 로컬 결과 |
| --- | --- |
| `python -E -s -B -m unittest discover -s tests -p test_engine_contract.py -v` | 초기 후보는 `render_document_page`의 생략된 출력 스키마를 객체로 검사해 종료 1. 수정 뒤 6건 통과, 종료 0, 61.617초. 협상 프로토콜 `2025-11-25`. |
| `python -E -s -B -m unittest discover -s tests -p test_ci_scope.py -v` | 기존 검사 5건 통과, 종료 0. |
| `python -B .github/scripts/ci_scope.py` | 합성 PR·push 이벤트 17건에서 선택한 검사, 문서 매트릭스, 브라우저 이미지 재빌드 조건이 모두 예상과 일치, 종료 0. 계약 파일만 변경하면 `core`를 선택하고, 이번 후보 전체처럼 CI 설정도 바뀌면 모든 검사를 선택한다. |
| `cargo test --locked --offline --manifest-path desktop/native/Cargo.toml -- --skip updates::tests` | 네이티브 테스트 107건 통과, 실패 0건, 기존 `ignore` 13건, 업데이트 필터 3건, 종료 0. |
| `git diff --check` | 후보 커밋과 최종 작업 트리를 각각 검사했다. 임시 인덱스로 신규 파일을 포함한 네 파일의 변경 범위와 공백을 확인했다. 종료 0. |
