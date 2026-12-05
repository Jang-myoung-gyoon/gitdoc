# 브라우저 미리보기·비교 검증 기록

실행일은 2026-12-05(KST)다. macOS 헤드리스 진단에서 PDF와 XLSX의 미리보기, 비교 차이 표시, 단일 스크롤, 고정 헤더를 확인했다. HWP는 비교 화면 진입까지 확인했고 미리보기, 시각적 차이, 스크롤은 미검증이다. 1단계의 90% 설정과 지정 비교 앱, 2단계의 후보 식별자를 확보하지 못해 해당 조합의 회귀 판정은 미검증이다.

## 실행 환경

| 실행 | OS | GitDoc | 브라우저 | 연결 |
| --- | --- | --- | --- | --- |
| 소스 진단 | macOS 27.2.1 (26B131), arm64 | 미설치 작업 트리 `98d89873b8857977e06a7d8abe27beb42578f0bc` | Playwright 1.63.0, Chromium 153.0.8010.12 헤드리스, 단일 프로세스 | Flask 테스트 클라이언트 |
| 설치본 진단 | macOS 27.2.1 (26B131), arm64 | 로컬 설치본 0.1.9의 웹 엔진과 내장 Python. 설치본 SHA 미확인 | Playwright 1.63.0, Chromium 153.0.8010.12 헤드리스, 단일 프로세스 | Flask 테스트 클라이언트 |

설치본과 작업 트리의 `app.py`, `browser_viewer.py`, `static/app.css`, `static/viewer.js`, `static/workbook.js`, `templates/viewer.html`은 바이트 단위로 같았다. 작업 트리와 로컬 설치본은 진단 대상으로 사용했다.

두 실행은 별도의 합성 SQLite DB를 사용했다. Chromium에서 사용자 진입점과 화면을 조작했고, 브라우저의 GET 요청을 실제 Flask 라우트로 전달해 응답을 받았다. 루프백 바인딩과 변환기용 `sandbox-exec`는 이 작업 환경에서 `Operation not permitted`를 반환했다. 표시 모드의 Chrome for Testing은 시작 중 종료됐다. macOS에서 루프백으로 접속하는 실제 표시 브라우저, 일반 다중 프로세스 헤드리스, 설치본의 데스크톱 실행 경로는 미검증이다. Windows의 설치본·소스 및 표시·헤드리스 모든 조합도 미검증이다.

## 재현 절차

1. 대상 빌드마다 비어 있는 합성 DB를 준비한다. [기존 브라우저 픽스처](../tests/browser_scroll_fixtures.py)와 같은 내용으로 원본과 수정본을 등록한다. PDF는 한글 글꼴 NanumMyeongjo Regular를 내장한 11쪽 파일을 사용했고, 5쪽의 `Page 5 fixture`를 `Page 5 changed`로 바꿨다. XLSX는 100행짜리 `Entries`와 `Summary`의 D26을 `26:4`에서 `updated`로 바꿨다. HWP는 rhwp 0.9.0으로 원본과 수정본을 각각 4쪽의 HWP 5 파일로 만들었으며 054번 문단을 `수정한 문장을 확인합니다.`로 바꿨다.
2. 문서함에서 `QA PDF`, `QA XLSX`, `QA HWP`를 차례로 검색하고 결과 행을 눌러 원본 미리보기를 연다. 상단 **버전 이력**에서 기준 `v1.0.0`과 비교 `v1.0.1`을 선택하고 **두 버전 비교**를 누른다.
3. 각 미리보기와 비교에서 뷰어 영역 위에 포인터를 놓고 420px 휠 입력을 준다. 전후에 스크롤 요소의 `scrollTop`, `body.scrollTop`, `document.scrollingElement.scrollTop`, `window.scrollY`와 `.reader-controls`의 `getBoundingClientRect()`를 기록한다.
4. PDF 페이지 이동에 5를 입력하고, XLSX **이동**에서 `Entries!D26`을 확인한다. HWP는 미리보기 이미지가 표시된 뒤 054번 문단의 양쪽 문구와 차이 표시를 확인하는 항목이다.

진단 설정은 Chromium 뷰포트 1440×900 CSS px, `devicePixelRatio=1`, 브라우저 확대 기본값, PDF·HWP의 앱 내 확대 **맞춤**(선택값 `100`)이었다. XLSX에는 해당 확대 선택 항목이 없다. [기존 뷰포트 문서](browser-viewport.md)는 스크롤 영역 점유율 90% 이상을 검사한다. 이번 실행의 PDF·XLSX는 96.00%였으며, 1단계에서 사용했다는 90% 설정의 항목과 입력값은 미확인이다.

## 관찰 결과

아래는 두 진단 실행에서 일치한 값이다. 헤더의 전후 좌표는 모두 `[x=0, y=0, 폭=1440, 높이=36]` CSS px이었다. PDF·XLSX에서 세 바깥 스크롤 값은 모두 `0 → 0`이었다.

| 화면 | 관찰한 콘텐츠와 차이 | 세로 스크롤 주체 및 위치 |
| --- | --- | --- |
| PDF 미리보기 | 전체 11쪽, 5쪽에 `Page 5 fixture` 표시 | `[data-paper-scroll]` 하나, `0 → 420` |
| PDF 비교 | 5쪽 좌측 `fixture` 분홍색, 우측 `changed` 초록색, 화면과 응답 모두 변경 영역 1개 | `[data-paper-scroll]` 하나, `0 → 420` |
| XLSX 미리보기 | `Entries!D26`에 `26:4` 표시 | `[data-sheet-scroll]` 하나, `0 → 420` |
| XLSX 비교 | `Entries!D26`에 좌측 `26:4`, 우측 `updated`, 양쪽 셀에 변경 표시 | `[data-sheet-scroll]` 하나, `0 → 420` |
| HWP 미리보기·비교 | 두 버전의 비교 헤더를 확인했다. 미리보기 응답은 422였고 추출 내용 대화상자에도 변경 문구가 표시되지 않았다. 페이지 표시와 차이는 미검증이다. | 페이지가 렌더링되지 않아 미검증 |

`test_browser_workspace.py`의 8개 테스트가 합성 DB 실행에서 통과했다. 두 진단 Chromium은 종료했고, 각 Flask 픽스처 프로세스의 종료 코드 0을 기록했다.

## 관찰 증거

로컬 증거 디렉터리는 `/private/tmp/gitdoc-stage3-evidence.HKEK3cHL`이다. `source-fourth.log`와 `installed-fourth.log`에 비교 버전 ID, 스크롤 및 헤더 측정값, HWP 422 응답, 종료 기록이 있다. `source-fourth/`와 `installed-fourth/`의 PNG에 아래 상태를 남겼다.

| 파일 | 관찰 위치 |
| --- | --- |
| `{pdf,xlsx}-{preview,compare}-{before,after}.png` | 휠 입력 전후의 헤더와 문서 화면 |
| `pdf-{preview,compare}-content.png` | PDF 5쪽의 문구와 비교 강조 |
| `xlsx-{preview,compare}-content.png` | Entries D26의 값과 비교 강조 |
| `hwp-{preview,compare}-response.png` | 원본·비교 헤더 및 미리보기 오류 |
