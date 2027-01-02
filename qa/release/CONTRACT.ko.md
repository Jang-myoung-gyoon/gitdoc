# 설치 QA 실행 및 증거 계약

`installed.py`는 후보 아티팩트를 설치하고 `qa/release/desktop/run.py`, `qa/release/web/run.py`를 이 순서로 호출한다. 각 진입점은 `--context PATH --result PATH`를 받는다. 상위 프로세스의 합성 `DOCVERS_DB`와 임시 프로필을 물려받고, 사용할 앱과 내장 Python의 절대 경로는 컨텍스트를 사용한다. 현재 브랜치에서 드라이버를 찾지 못하거나 프로토콜에 맞는 결과를 읽을 수 없는 경우 설치 QA는 환경 차단으로 기록한다.

## 입력과 인계

| 컨텍스트 키 | 값 |
| --- | --- |
| `build` | 아래 보고서의 빌드 식별값 |
| `package`, `install_root`, `app`, `python`, `executable` | 검증한 패키지와 설치 경로, 엔진 루트, 내장 Python, 앱 실행 파일 |
| `database`, `workspace`, `output`, `catalog` | 절대 경로의 합성 DB, 임시 작업 폴더, 증거 출력, 기능 목록 |
| `handoff` | 데스크톱 단계가 웹 단계에 넘길 JSON 경로 |
| `office_setup`, `soffice` | Actions의 LibreOffice 준비 결과와 준비된 실행 파일의 절대 경로. 데스크톱 드라이버는 준비가 성공하면 후보 내장 Python의 미리보기 경로로 합성 DOCX를 PDF로 변환한다. 준비나 변환이 실패하면 환경 차단을 기록한다. |

데스크톱 드라이버는 문서와 두 버전이 저장된 후 `handoff`에 `document_id`, `base_version_id`, `target_version_id`를 양의 정수로 기록한다. 웹 드라이버는 컨텍스트의 DB와 해당 ID를 사용해 비교한다. 데스크톱 인계가 없으면 비교 케이스를 환경 차단으로 기록하고 독립적인 MCP 케이스는 진행할 수 있다. 앱을 열 수 있는 대화형 시험 세션과 필요한 변환기·브라우저가 필요하다. 드라이버는 자신이 시작한 시험 앱과 보조 프로세스를 정상 종료하고 PID 종료를 확인한다. 사용한 내장 Python은 `-E -s -B`로 실행한다. 일시적인 IPC, DB, 프로필과 인계 파일은 작업 폴더에 두고, 배포된 앱에는 증거를 쓰지 않는다.

## 보고서와 증거

드라이버는 `--result`에 담당 케이스의 JSON 배열을 기록하고 정상 종료한다. `desktop`은 `desktop.docx.selection-save-reopen`을, `web`은 `web.docx.compare-saved`, `mcp.stdio.edit-reopen`, `web.viewer.print`를 각각 한 건씩 반환한다. 실행을 시도한 뒤 관찰한 제품 결함도 배열에 기록한다. 성공·실패와 차단 모두 관찰 내용과 증거가 있어야 한다.

| 필드 | 형식 |
| --- | --- |
| `case_id`, `target` | 기능 ID와 `macos` 또는 `windows` |
| `commit`, `version`, `package_sha256` | 컨텍스트의 빌드 값 |
| `status`, `failure_kind` | `pass`와 JSON `null`, `fail`과 `product`, 또는 `blocked`와 `environment` |
| `observed` | 조작에서 확인한 변화·보존 항목 또는 차단·실패 이유 |
| `recorded_at` | ISO 8601 UTC, `Z` 접미사 |
| `evidence` | 비어 있지 않은 배열. 각 원소는 `path`와 파일의 `sha256` |

`evidence.path`는 `output` 기준의 상대 경로로 `/`를 구분자로 사용한다. 데스크톱 통과에는 화면 이미지와 판정 로그를, 웹 비교에는 화면 이미지와 Playwright 트레이스 ZIP을 남긴다. stdio에는 초기화·열거·편집·재조회·오류 응답의 판정 로그를 남긴다. 웹 인쇄에는 PDF·HWP·XLSX의 원본 용지 크기 저장본, Chromium 출력본과 `/print-dialog.pdf` 응답, HWP 비교 스크롤 결과(`hwp-comparison-scroll.json`)를 `print-driver/`에 남긴다. 같은 폴더의 `print.log`에는 응답별 쪽수, 용지 크기, 텍스트와 용지 범위 판정을 기록한다. Safari 시스템 인쇄창은 별도 Safari QA 케이스에서 확인한다. 한 파일 안에 여러 케이스의 결과를 담는다면 해당 케이스의 위치를 `observed`에 기록한다. 합성 값만 증거에 포함한다.

공통 보고서 외피는 `schema_version: 1`, `build`, `cases`다. `build`에는 `repository`, `workflow_ref`, `workflow_sha`, `run_id`, `run_attempt`, `artifact_id`, `commit`, `version`, `package_name`, `package_sha256`, `target`, `signing`, `mode`가 모두 필요하다. 실행·시도·아티팩트 ID는 문자열이다. `v*` 태그에서 시작한 GitHub Actions는 `candidate`를 사용한다. 격리된 로컬 리허설은 `rehearsal`을 사용한다. 검증기는 빌드 작업의 출력과 같은 ID로 받은 패키지에서 기대 식별값을 따로 계산하고, 각 증거 파일의 해시를 읽는다. 보고서 시각은 24시간 이내여야 하며 최대 2분의 미래 시각 오차를 허용한다.
