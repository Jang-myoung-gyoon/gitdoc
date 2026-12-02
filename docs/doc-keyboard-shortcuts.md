# DOC 편집 단축키

| 동작 | macOS | Windows | 적용 범위 |
| --- | --- | --- | --- |
| 복사, 잘라내기, 붙여넣기, 모두 선택 | ⌘+C/X/V/A | Ctrl+C/X/V/A | 현재 편집 블록과 네이티브 텍스트 클립보드 |
| 실행 취소, 다시 실행 | ⌘+Z, ⌘+Shift+Z 또는 ⌘+Y | Ctrl+Z, Ctrl+Y 또는 Ctrl+Shift+Z | 현재 편집 이력 |
| 저장 | ⌘+S | Ctrl+S | 변경이 있을 때 수정안 저장 대화상자 |
| 굵게, 기울임, 밑줄 | ⌘+B/I/U | Ctrl+B/I/U | 편집 중인 텍스트의 기존 서식 명령 |
| 왼쪽, 가운데, 오른쪽, 양쪽 정렬 | ⌘+L/E/R/J | Ctrl+L/E/R/J | 현재 문단 |
| 글자 크기 1 pt 줄이기, 늘리기 | ⌘+[, ⌘+] | Ctrl+[, Ctrl+] | 선택 범위 또는 이어서 입력할 글자 |
| 찾기, 바꾸기 열기 | ⌘+F, Control+H 또는 ⌘+Shift+H | Ctrl+F, Ctrl+H | macOS의 Control+H는 편집 화면에 포커스가 있을 때 동작 |
| 다음, 이전 일치 항목 | ⌘+G, ⌘+Shift+G | Ctrl+Shift+F로 다음 일치 항목 | 검색어 입력란의 Enter와 Shift+Enter는 양쪽 플랫폼에서 각각 다음과 이전 검색 |
| 단어 단위 이동·선택 | Option+←/→, 선택 시 Shift 추가 | Ctrl+←/→, 선택 시 Shift 추가 | 현재 편집 블록 |
| 문단 단위 이동·선택 | ⌘+↑/↓, 선택 시 Shift 추가 | Ctrl+↑/↓, 선택 시 Shift 추가 | 같은 페이지의 인접 본문 문단으로 이동하거나 현재 블록 안에서 선택 |
| 다음, 이전 셀 | Tab, Shift+Tab | Tab, Shift+Tab | 같은 페이지와 표의 인접 편집 가능 단일 블록 셀 |
| 이전, 다음 페이지 | Page Up, Page Down | Page Up, Page Down | 현재 문서 |
| 닫기 또는 취소 | Esc | Esc | 찾기·바꾸기, 대화상자, 개체 삽입 대기 또는 편집 블록 |

## 복구 근거

- 이전 실행 `01a23265-4cc2-7411-9ad3-b647c0994b78`의 기준 `8bcf6d8e3c471a3e30f0482705b82f1f761c03f2`와 후보 `bc035606f27079e0e4cdb4de9d994407854bceb8`를 비교했다. 이번 검증은 작업 트리의 변경을 포함하며 기준 HEAD와 로컬 `origin/main`은 모두 `97519bf63a2c2de7d03ecf6dec30693245eb8fe1`이었다.
- 기본 클립보드와 블록 선택, 실행 취소·다시 실행, 저장, 굵게·기울임·밑줄, 페이지 이동과 기본 검색은 기존 경로를 사용한다. 정렬 및 크기 증감도 기존 툴바와 같은 동작을 호출한다. 이전 후보에서 누락된 DOC 키 조합과 검색 방향, 제한된 문단·셀 탐색을 복구했다.
- 별도 DOC 본문 후보 `ac5b11c`의 선택 범위 서식, 서식 클립보드, 현재 일치 항목 바꾸기와 페이지 표시 순서에 따른 검색은 해당 후보 범위다. `849ae5f`의 표·그림, `69bfa52`의 검토·메일 병합, `3768cd8`의 DOCX 명령과 각 시험을 대조했다. 앱 공통 새로 만들기·열기·인쇄는 DOC 편집 역할 밖이다.
- 로컬 `origin/main`과 아직 병합되지 않은 원격 추적 브랜치 7개를 대조했다. 관련 호환 저장 브랜치 `8bb8118`의 형식 변환 패치와 `tests/test_additional_formats.py`는 편집 키 입력을 추가하지 않는다. 공개 PR 목록에서는 한글 문서 관련 #7–#12 스냅샷을 확인했다. 공개 API, PR 파일 탭 및 쉘 원격 조회가 실패해 열린 PR 전체와 원격 기준의 실시간 상태는 확인하지 못했다. [공개 PR 목록](https://github.com/Jang-myoung-gyoon/gitdoc/pulls)

## 합성 DOC 확인 방법

```sh
cargo test --offline --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop
qa_dir=$(mktemp -d)
DOCVERS_DB="$qa_dir/qa.sqlite3" cargo test --offline --manifest-path desktop/native/Cargo.toml \
  --bin gitdoc-desktop binary_doc_keyboard_save_and_reopen -- --ignored --nocapture
```

왕복 시험은 데스크톱 Python 의존성과 LibreOffice가 필요하다. macOS 네이티브 위젯에 두 플랫폼의 키 이벤트를 전달하고 같은 작업 트리의 데스크톱 브리지와 합성 SQLite를 사용한다. 기본 변환 호출은 이 작업자의 중첩 `sandbox-exec`에서 종료 코드 71을 반환했다. 합성 시험용 하네스에서만 LibreOffice와 렌더링 자식이 작업자의 기존 제한을 상속하도록 실행했다. 실제 macOS·Windows 창의 OS 키 이벤트는 검증 범위에 포함되지 않는다.

| 시험 | 기대값과 관찰값 |
| --- | --- |
| Rust 데스크톱 회귀 | 67개 통과. 변환기 등이 필요한 4개는 기본 실행에서 제외된다. 위젯 시험에서 macOS와 Windows의 주 단축키, 잘못된 보조키, 검색·저장 중 서식 키 차단, 제거된 중복 붙여넣기를 확인했다. |
| macOS·Windows 키 매핑으로 합성 DOC 왕복 | 두 매핑에서 위아래 화살표로 인접 문단을, Tab과 Shift+Tab으로 두 셀을 이동했다. 블록 전체 선택과 클립보드 이벤트, 실행 취소를 확인했다. Enter는 첫 `alpha`의 `[9, 14]`, Shift+Enter는 끝에서 되감은 두 번째 `alpha`의 `[15, 20]`을 선택했다. |
| 저장 결과 | ⌘/Ctrl+E로 첫 문단만 가운데 정렬했다. ⌘/Ctrl+]로 두 번째 `alpha`만 키웠다. 저장한 OLE 바이너리 DOC를 다시 열고 편집 문단, 인접 문단, 표 두 셀을 대조했다. 저장 파일을 독립 변환해 선택 범위의 글자 크기와 문단 정렬을 확인했다. 최초 합성 파일과 저장소의 기준 버전은 바이트가 같았다. 시험 종료 시 브리지 자식 프로세스의 종료를 확인했다. |
| Python 회귀 | 프레젠테이션 9개, Office 블록 4개, 기존 DOC 구조 저장·독립 재열기 1개 통과. 이전 일치 항목이 앞 페이지에서 마지막 페이지로 되감기는 공용 검색도 포함한다. |

검증 기준은 위의 `97519bf`와 적용된 제품·테스트 패치다. 해당 패치의 SHA-256은 `2fc14239c8faae8c35092e61eba8328c48437ccd4f302ab16884adfb8b1df6b5`다. LangGraph가 검증 후보 커밋을 생성한다.
