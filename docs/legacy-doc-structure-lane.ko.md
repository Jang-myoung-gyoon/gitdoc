# 레거시 DOC 쪽 설정·참조·필드

`docvers word DOCUMENT_ID VERSION_ID`로 본문 문단, 책갈피, 링크, 각주·미주, 필드를 조회합니다. `--edits FILE.json`으로 작업 배열을 넘기면 GitDoc의 데스크톱 검토 설정에 따라 새 버전을 저장합니다. 아래 예시는 이미 둘 이상의 구역을 가진 문서의 두 번째 구역과 본문 두 번째 문단을 대상으로 합니다.

```json
[
  {"op":"page_setup","section":2,"properties":{"margins":{"left":1700}}},
  {"op":"running_text","section":2,"kind":"header","text":"Middle section"},
  {"op":"bookmark","paragraph":1,"name":"SourceAnchor"},
  {"op":"hyperlink","paragraph":2,"text":"Open source","target":"#SourceAnchor"},
  {"op":"field","paragraph":2,"kind":"reference","name":"SourceAnchor"}
]
```

문단과 구역은 각각 1부터 셉니다. 문단 번호는 본문 바로 아래의 문단 순서이며, 작업 중 문단이나 구역이 추가되면 뒤따르는 작업은 갱신된 번호를 사용합니다. 용지 크기와 여백은 트윕 단위입니다.

| 기능 | 작업 |
| --- | --- |
| 쪽·구역 | `page_break`, `section_break`, `page_setup`의 용지·여백·균등 단·행 번호·시작 쪽 번호·첫 쪽 설정·구역 나누기 종류·단선 테두리 |
| 머리글·바닥글 | `running_text`로 지정한 구역의 기본·첫 쪽·짝수 쪽 영역에 문구 또는 PAGE 필드 저장. 여러 구역에서 짝수 쪽을 편집하려면 문서의 홀짝 설정이 이미 활성화되어 있어야 합니다. |
| 하이픈과 문단 끊기 | `hyphenation`과 `paragraph_flow`의 `suppressAutoHyphens`, `pageBreakBefore` |
| 참조 | `bookmark`, `hyperlink`로 내부·웹·메일 링크 삽입과 단순 링크 문구 수정·해제, `note`, `move_note`, `convert_note`로 자동 번호 각주·미주 편집 |
| 필드 | `field`의 TITLE, CREATEDATE, SEQ, REF, XE와 `set_title`, `static_date`, `update_fields`. 새 목차와 색인의 자동 생성은 이번 검증 범위 밖입니다. |

브리지 `legacy_word_structure`는 저장본의 구조를 조회합니다. `edit`의 `fields`에 `operation: edit_legacy_word`와 `edits`를 넘기거나, 캔버스 브리지의 `deck_page`에서 같은 작업 이름과 `value` 배열을 사용합니다. 캔버스에서는 기존 되돌리기, 다시 실행, 저장을 사용합니다.

## 복구 기준

- 배정 작업 트리의 `HEAD`와 로컬 `origin/main`은 `90f64f33ba5cfad51e59973eaae50a43196bdeeb`였습니다. 이전 실행은 `01a23264-6da1-7041-ba0b-923012845c74`이며, 당시 기준 `8bcf6d8e3c471a3e30f0482705b82f1f761c03f2`와 후보 `3171d4c3d6a212576a25a1b593072b6f57e07a94`의 차이를 확인했습니다.
- 기준 소스의 DOC 캔버스·일반 Office 본문 편집·원래 형식 저장과 DOCX 변경 추적은 기존 경로를 사용합니다. DOC의 쪽 설정, 머리글·바닥글, 책갈피·링크·각주·미주, 필드에는 이전 후보의 구조 작업과 검증을 현행 브리지와 저장 경로에 연결했습니다.
- 등록된 동시 후보의 패치와 테스트를 대조했습니다. DOC 본문·문단 표현은 `ac5b11c`의 `test_legacy_word_text.py`, DOC 표·그림 편집은 `5355af8`의 `test_legacy_word_tables.py`와 `test_legacy_word_objects.py`, DOCX 명령은 `3768cd8`의 `test_docx_commands.py`, 별도 단축키는 `c409989`에 있습니다.
- 공개 PR 목록에서 확인한 스냅샷은 #7–#12의 HWP/HWPX 빈 문서, 선택·삽입, 인라인 도형, 표 셀 레이아웃·분할·외관입니다. 대응하는 로컬 브랜치와 기준 이력을 확인했습니다. 스냅샷은 배정 기준보다 오래됐고 GitHub API에 접근할 수 없어 현재 열린 PR의 HEAD와 테스트 상태는 이 기록에서 확인되지 않았습니다. [GitDoc 공개 PR 목록](https://github.com/Jang-myoung-gyoon/gitdoc/pulls)

## 합성 파일 검증

`python -B -m unittest qa.engine_contracts.office_regressions.test_legacy_word_structure -v`로 재현합니다. LibreOffice가 없으면 실패합니다. 테스트마다 메모리 저장소와 임시 캐시, 합성 DOC 사본을 사용합니다. 편집·저장·내보내기는 데스크톱 캔버스 브리지와 CLI 경로를 호출하고, 별도의 LibreOffice 프로필에서 저장된 DOC를 다시 엽니다.

| 경로 | 재열기에서 검사하는 값 |
| --- | --- |
| 세 구역 중 둘째 구역을 편집하고 DOC로 저장 | 왼쪽 여백 1440 / 1700 / 1440 트윕, PDF 머리글 `Original running header` / `Revised middle header` / `Original running header`, 둘째 문단의 링크와 REF 결과 `Synthetic Alpha`, 첫째 문단의 기존 책갈피·각주, 셋째 문단과 기존 2×2 표의 셀 내용 |
| 캔버스에서 새 구역·다단·가로 용지·쪽 번호를 적용 | 되돌리기와 다시 실행, 두 쪽, 둘째 쪽 A4 가로, 1710·1240 트윕 여백, 두 단, 머리글, PAGE 결과 7, 단 나누기 |
| CLI에서 참조·필드를 저장하고 브리지에서 다시 편집 | 내·외부 링크, TITLE, CREATEDATE, SEQ 1·2, REF, 각주·미주와 자동 번호, 링크 표시 변경 및 각주 변환·이동, 제목 갱신 |
| 표지·빈 쪽·테두리·색인 항목과 손실 거부 | 표지와 빈 쪽의 순서, 테두리 4면, XE 명령, 계산 결과가 없는 목차 작업의 저장 거절과 기존 버전 유지 |

저장한 파일의 WordDocument FIB와 OLE 테이블 스트림, 원본 사본과 SQLite 원본 버전의 동일성을 검사했습니다. DOC 구조 회귀 4건, Office 블록 4건, DOCX 변경 추적 4건과 `git diff --check`가 통과했습니다.

관리형 macOS 실행 환경에서 중첩 `sandbox-exec`는 종료 코드 71을 반환했습니다. 테스트 러너에서만 LibreOfficeDev 26.8.0.0.alpha0 자식이 기존 작업 샌드박스를 상속하도록 실행했고, 각 변환에 별도 임시 프로필을 사용했습니다. 네이티브 GUI와 Microsoft Word 재열기는 검증 범위 밖입니다.
