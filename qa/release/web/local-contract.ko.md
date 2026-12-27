# 기존 로컬 웹 계약

기준 커밋은 `8a0f395145fe9b3fef2562d6cae93067bec43ccf`다. 검증은 이 커밋의 `app.py`, 작업 공간 WSGI 처리기, SQLite 저장소, 템플릿과 렌더러를 합성 데이터로 실행했다. 아래의 **확인**은 Flask WSGI 응답에서 관찰한 결과를 뜻한다. 포트 바인딩과 브라우저에서의 표시·조작은 별도로 표시한다.

## 재실행

저장소 루트에서 GitDoc 런타임 의존성이 설치된 Python을 사용한다. 연결된 작업 트리는 주 체크아웃의 가상 환경 Python을 절대 경로로 지정할 수 있다.

```sh
.venv/bin/python -B -m qa.engine_contracts.product_tests --command -- .venv/bin/python -B -m qa.release.web.check_local_contract
.venv/bin/python -B -m qa.engine_contracts.product_tests --command -- .venv/bin/python -B -m qa.release.web.check_local_contract --port 48796
.venv/bin/python -B -m qa.engine_contracts.product_tests --command -- .venv/bin/python -B -m qa.release.web.check_local_contract --wsgi
.venv/bin/python -B -m qa.engine_contracts.product_tests -- discover -s tests -p test_browser_workspace.py -v
```

앞의 두 명령은 자식 프로세스에서 메모리 저장소에 합성 데이터를 등록한 뒤 앱의 `main()`을 기본 포트와 고정 포트에서 각각 실행한다. 시작 로그와 `/healthz`의 작업 공간 ID를 확인한 뒤 HTTP 요청을 보낸다. 실행기는 사례별 메서드, URL, 상태, 콘텐츠 형식과 리디렉션 위치를 출력한 뒤 시작한 서버를 종료한다. `--wsgi`는 소켓이 제한된 환경에서 같은 Flask 처리기를 실행한다. 마지막 명령은 Flask 시작 인자와 CLI 포트 선택 규칙을 검증한다.

[재실행 코드](check_local_contract.py)의 `seed`는 `prepare_upload`와 등록·버전 유스케이스를 사용해 메모리 저장소를 채운다.

| 합성 자료 | 기대 결과의 기준 |
| --- | --- |
| `Contract Table`의 `기준표.csv` 원본과 `revision` 브랜치 수정본 | 원본 바이트는 `id,value\r\na,old\r\nb,same\r\n`, 수정본은 `id,value\r\nb,same\r\na,new\r\n`이다. 행 위치가 바뀌며 `id=a`의 값만 `old`에서 `new`로 변한다. |
| `Contract Pages` PDF의 두 버전 | 200 × 200pt 한 페이지에 검은 사각형이 있다. 수정본은 사각형을 PDF 좌표 x=20에서 x=120으로 옮긴다. 원본 다운로드와 미리보기 PDF의 바이트는 생성 시 보관한 각 버전의 바이트와 직접 대조한다. |
| `Contract Locked` PDF | 같은 원본 형식으로 등록한 암호화 합성 PDF다. 미리보기 정보와 PDF 내보내기에서 422를 재현한다. |

## 시작과 포트

| 경로 | 기대 동작 | 근거와 결과 |
| --- | --- | --- |
| `python app.py` | `127.0.0.1`, 기본 `8796`. `DOCVERS_PORT`로 지정된 포트가 있으면 그 포트 하나를 시도한다. 정수가 아니거나 1–65535 범위 밖이면 오류다. | [단위 테스트](../../../tests/test_browser_workspace.py)에서 정상 진입점이 Flask에 전달하는 호스트·포트와 잘못된 포트가 서버 시작 전에 거부되는 것을 **확인**했다. 실제 실행에서는 기본 포트와 고정 `48796` 모두 소켓 바인딩에서 `Operation not permitted`로 종료 코드 1을 반환했다. 실제 리스너와 HTTP 전송은 **미검증**. |
| `python docvers.py open DOCUMENT --browser --url` | 문서·버전·브랜치 인자를 확인한 뒤 `http://127.0.0.1:PORT/workspace/ID/…`를 출력한다. `--url`은 브라우저 탭을 열지 않는다. `ID`는 정규화된 절대 DB 경로의 파일시스템 바이트를 SHA-256으로 해시한 값이다. | [docvers.py](../../../docvers.py), [desktop_link.py](../../../desktop_link.py), [browser_viewer.py](../../../browser_viewer.py). 작업 공간 식별과 접두 경로는 WSGI에서 **확인**. CLI에서 리스너를 띄우는 흐름은 **미검증**. |
| CLI의 작업 공간 포트 선택 | 포트를 고정하지 않으면 `8796`에 이어 `49152 + (int(ID[:8], 16) + offset) % 16384`의 후보 8개를 순서대로 조회한다. `/healthz`에 같은 `workspace_id`와 `web_review_policy=true`가 있는 실행을 발견하면 앞선 빈 후보보다 우선해 재사용한다. 재사용할 실행이 없으면 첫 빈 후보에서 시작한다. 고정 포트의 기존 서비스가 다른 작업 공간이면 포트 변경 오류로 끝난다. | [browser_viewer.py](../../../browser_viewer.py), [test_browser_workspace.py](../../../tests/test_browser_workspace.py). 후보 범위 순환, 조회 순서, 재사용 우선순위, 첫 빈 대체 포트 선택, 고정 포트 충돌 거부를 **확인**했다. 실제 포트 충돌과 대체 포트 기동은 **미검증**. |

## 대표 읽기 경로

표에서 `W`는 `/workspace/ID`, `D`는 `/documents/DOC`, `V`는 `D/versions/VERSION`이다. 별도 표시가 없으면 GET이다. 사례 이름은 실행기 출력과 일치하며, 요청 URL·헤더와 본문 단언은 [재실행 코드](check_local_contract.py)의 `replay`에서 확인할 수 있다. 표의 응답은 모두 WSGI에서 **확인**했다.

| 경로와 사례 | 관찰한 계약 |
| --- | --- |
| `/healthz`, `W/healthz` · `health-*` | 200 JSON, 같은 `store`와 `workspace_id`, 작업 공간 이름, 웹 승인·표 편집·검토 정책 플래그. |
| `W`, `W/?q=+Table+&q=Pages&unused=x` · `workspace-*` | 접두 경로만 사용해도 200이며 CSS와 문서 링크에 접두 경로가 붙는다. 검색은 첫 `q`를 사용하고 양끝 공백을 제거한다. 두 번째 `q`와 추가 필드는 결과에 영향을 주지 않았다. 150자 제한은 [index 코드](../../../app.py)의 규칙이며 경계 길이는 **미검증**. |
| `W/D` · `scoped-reader`, `*-document`, `invalid-version`, `missing-version`, `missing-branch`, `post-to-reader` | 200 HTML과 선택된 버전의 표 URL. `version=bad`는 400, 존재하지 않는 문서·버전·브랜치 및 정수 경로가 아닌 문서 ID는 404. HEAD는 200과 빈 본문, OPTIONS는 200과 `Allow: GET, HEAD, OPTIONS` 집합, POST는 같은 허용 메서드 집합과 405. `sheet`와 `cell`에 따른 브라우저 이동은 **미검증**. |
| `W/D/compare` · `compare-row-key`, `compare-default-base`, `compare-*-error`, `compare-missing-base` | 200 HTML의 추출 차이에서 `데이터!B2`의 `old`가 제거되고 `new`가 추가된다. 숫자가 아닌 `base`는 수정본의 부모 버전으로 대체된다. 잘못된 대상 또는 행 기준 열은 400, 유효한 정수지만 찾을 수 없는 기준 버전은 404. |
| `W/V/file` · `download-*`, `inline-pdf`, `cross-document-file` | CSV는 `preview=1`에서도 첨부용 `application/octet-stream`이다. UTF-8 `filename*`의 값과 `Content-Length`, 개행을 포함한 전체 바이트를 대조한다. PDF는 정확히 `preview=1`일 때 `application/pdf`와 `inline`이다. `preview=true`는 첨부로 처리된다. 다른 문서에 속한 버전은 404. `Range: bytes=0-1`은 206, `Accept-Ranges: bytes`, 해당 `Content-Range`와 첫 2바이트를 반환한다. 범위 밖 요청은 416과 `Content-Range: bytes */전체길이`. |
| `W/V/workbook` · `workbook-*` | 200 JSON은 원본 행 순서의 셀 값과 시트 크기를 반환한다. 두 버전과 `row_key=id`를 지정하면 정렬된 B2의 `new`와 원본 행 매핑 `[1,3,2]`를 반환한다. 버전 쌍 누락은 400 HTML, 잘못된 기준 열은 422 JSON, PDF에 대한 표 요청은 404. |
| `W/V/preview`, `/preview/1.png` · `pdf-preview-metadata`, `pdf-png-*`, `pdf-page-missing`, `locked-pdf-metadata` | 200 JSON의 페이지 수·크기·PDF URL을 검사한다. PNG는 1650 × 1650이며 각 버전의 사각형 내부와 배경 픽셀을 따로 대조한다. 범위 밖 PNG는 404, 암호화 PDF 정보는 422 JSON. |
| `W/D/page-alignment` · `pdf-page-alignment`, `pdf-alignment-bad-pair` | 정상 버전 쌍은 200 JSON과 `[[1,1]]` 페이지 대응, 잘못된 버전 쌍은 400 HTML. |
| `W/static/app.css` · `scoped-static`, `conditional-static` | 200 CSS와 `Last-Modified`, `ETag`. 동일한 `If-None-Match`는 빈 본문과 304. |

## 리디렉션과 공통 응답

- `normalized-path`의 `W/documents//DOC?branch=revision&version=2&page=2&x=a%2Bb&x=c`는 단일 슬래시로 정규화된 절대 `Location`과 308을 반환했다. 작업 공간 접두 경로, 쿼리 순서, 중복 키, 인코딩이 그대로 남았다. `trailing-slash`의 `W/D/`는 404이며 `Location`이 없었다.
- Flask에 도달한 응답에는 `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`와 CSP가 붙었다. 실행기는 CSP 전체를 대조한다. `Host: localhost`는 200이고 외부 호스트 예시는 400이었다. 외부 작업 공간 접두 경로는 WSGI에서 곧바로 404 `text/plain`을 반환했다. 그 응답에는 `Cache-Control: no-store`가 있으며 Flask 후처리에서 붙는 두 헤더는 없었다.
- `review-setting-redirect`에서 검토 설정 변경은 303과 `Location: W/`를 반환했다. 요청의 `return`과 `x`는 전달되지 않았다. 별도 GET인 `review-setting-enabled`에서 변경된 설정을 확인했다.
- [작업 공간 단위 테스트](../../../tests/test_browser_workspace.py)에서 합성 승인의 303과 `Location: W/D/compare?branch=main&base=BASE&target=TARGET`을 **확인**했다. 비교 쿼리는 확정본의 브랜치와 버전 ID로 구성되며 요청의 `x`와 `branch=discard`는 전달되지 않았다.

## 기존 처리기에 남길 경로

| 경로 | 확인 범위 |
| --- | --- |
| 접두 경로가 없는 `/`, `/healthz`, `D`, `V/file` | 기존 URL이 직접 200으로 응답했다. 접두 경로로 보내는 리디렉션도 없었다. 접두 경로 없는 HTML은 같은 형식의 정적 자산·문서 링크를 생성한다. |
| `D/branches/compare` | `source=revision`은 기본 `target=main`과 비교한 HTML을 반환했다. `source` 누락은 404. |
| `V/preview/export.pdf`, `V/notes/PAGE`, `V/preview/PAGE/text`, `D/pdf-page-changes` | PDF 내보내기는 200 inline과 동일 바이트, 암호화 PDF 내보내기는 422 HTML. PDF의 빈 메모는 200 JSON, CSV 메모는 404. 범위 밖 텍스트 페이지는 404. PDF 차이 요청은 이동한 사각형의 변경 영역을 반환했고 범위 밖 비교 페이지는 404였다. 유효한 페이지의 텍스트·OCR 결과와 `renderer=poppler` 분기는 **미검증**. |
| `POST /settings/review`, `POST V/approve`, `POST V/workbook/paste` | 빈 요청은 각각 400 HTML, 400 HTML, 400 JSON을 반환했다. `POST D/edit`는 404였다. 기존 단위 테스트에서 합성 요청의 Origin·검토 정책·오래된 버전 충돌을 별도로 확인했다. |

## 검증 환경

Darwin arm64에서 Flask 3.1.3, Werkzeug 3.1.9, pypdf 6.21.4, PDFium 바인딩 5.15.0, Pillow 12.2.0으로 `--wsgi` 요청 62개와 `test_browser_workspace.py`의 테스트 12개가 통과했다. 독립 `browser` 프로필의 `node tests/test_browser_scroll.cjs`는 합성 HWP 생성 단계에서 macOS 변환기 샌드박스가 종료 코드 71을 반환해 중단됐다. 별도의 Chromium 시작 확인도 Mach 포트 권한 오류로 종료됐다. 실제 HTTP 리스너와 CLI 포트 충돌, 브라우저 JS 탐색·다운로드 UI·반응형 배치, 다른 파일 형식의 외부 변환 및 저장소 손상에 대한 500 응답은 **미검증**이다.
