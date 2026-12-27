# ODT 편집과 원래 형식 저장

## 단일 버전 본문 보기

선택 형식은 ODT다. 기존 Python 엔진이 합성 `simple-body.odt`의 일반 문단 세 개(`첫 문단`, `Second paragraph 02`, `마지막 문단.`)를 순서대로 읽으므로 DOC 대체 경로는 쓰지 않는다.

데스크톱에서 파일을 등록한 뒤 ODT 한 버전을 열면 다음 경로로 표시된다.

| 단계 | 파일과 심볼 |
| --- | --- |
| 열기 요청 | `apps/desktop/native/src/screen.rs`의 `GitDoc::open_view` → 브리지 `view` 요청 |
| 열기 처리 | `src/gitdoc/entrypoints/desktop_bridge/server.py`의 `view`. 단일 ODT 버전의 `auto` 모드에서 `odt_body_open` 추적 이벤트 안에 본문을 읽는다. |
| 엔진 판독 | `extract.py`의 `odt_body_paragraphs`. 저장된 원본 패키지의 `content.xml`에서 본문 문단을 순서대로 읽는다. 표 등 일반 문단이 아닌 구조가 있으면 `None`을 반환해 페이지 미리보기로 넘긴다. |
| 화면 | `apps/desktop/native/src/screen.rs`의 `odt_body_view`. `ODT 본문 · 읽기 전용` 아래에 문단을 선택 가능한 레이블로 표시하며 입력란이 없다. **인쇄 레이아웃**을 누르면 LibreOffice 페이지 미리보기로 전환한다. |

본문 경로는 `pages: 0`을 반환하고 `inspect_preview`를 부르지 않으므로 외부 변환기를 찾거나 실행하지 않는다. `GITDOC_RENDER_TRACE`를 격리된 JSONL 경로로 지정하면 열기마다 `odt_body_open` 이벤트와 판독 지원 여부(`supported`)가 남는다. 이벤트에는 본문과 경로가 들어가지 않는다.

`tests/test_office_odt.py`의 `test_single_version_body_read_uses_original_without_page_preview`가 격리 DB에 합성 문서를 등록하고 두 번 연다. 각 열기에서 세 문단의 순서와 텍스트, `pages: 0`, 등록본 바이트를 확인하고 마지막에 원본 파일 바이트를 대조한다. 이 검사는 `inspect_preview`가 호출되면 실패한다.

| 확인 항목 | 상태 |
| --- | --- |
| 엔진 판독과 브리지 열기·재열기 | 소스 회귀 검사로 확인 |
| 설치 앱 창의 문단 표시, 입력 무시, 닫은 뒤 재열기 | 미검증. 출시 QA 항목 `desktop.odt.body-preview`에서 확인한다. |
| 읽기 전용 결과의 저장 | 미검증 |
| 새 버전 재열기 | 미검증 |

## 편집과 저장

데스크톱의 **본문 편집**에서 문단을 선택하여 텍스트와 줄바꿈, 굵게·기울임·밑줄, 정렬, 개요 수준, 페이지 나누기를 바꿀 수 있다. 최상위 문단 뒤에 표를 삽입하거나 선택한 문단의 끝에 사각형·타원을 넣을 수 있다. **찾기·바꾸기**는 문자 그대로 검색하여 일치 항목 전체를 바꾼다. 글자 서식은 선택한 글자에 적용한다. 선택이 비어 있으면 현재 문단 조각 전체에 적용한다. 한 문단 조각에서 글자 서식의 대상은 저장할 때까지 하나다. 글자 서식을 적용한 뒤 그 조각의 텍스트를 바꾸면 적용할 서식을 다시 지정한다.

로컬 서비스의 `list_odt_targets`로 해당 버전의 문단·개체 ID와 문단 스타일 이름을 조회한다. `edit_revision`에 `operation: "edit_odt"`와 `changes`, `commands` 중 하나 이상을 전달한다. 데스크톱 브리지의 `odt_targets`, `edit`에도 같은 대상과 입력을 사용할 수 있다. ID는 조회한 버전 내부 순번이다. 한 배치에서 삽입한 개체의 ID가 필요하면 저장 후 다시 조회한다. 유효하지 않은 명령이 포함되면 그 배치로 버전을 만들지 않는다.

`changes`는 문단 조각의 `id`, 새 `text`, `style`, `paragraph`, `case`, `selection`을 받는다. `selection`은 새 텍스트의 유니코드 코드 포인트 기준으로 시작을 포함하고 끝을 제외한다. 생략하면 조각 전체가 대상이다. 문단 속성은 조각이 속한 문단 전체에 적용된다. 기존 표 안의 수식·숫자·반복 셀은 편집 대상에서 제외한다.

- `style`은 `font`, `size`, `bold`, `italic`, `underline`, `color`, `highlight`, `strike`, `script`를 적용한다. `case`로 `upper`, `lower`, `title`을 적용할 수 있다.
- `paragraph`는 `named_style`, `heading`(0은 일반 문단), `align`, `margin_left`, `margin_right`, `margin_top`, `margin_bottom`, `text_indent`, `line_height`, `tabs`, `direction`, `background`, `border`, `padding`, `page_break`, `keep_with_next`, `keep_together`, `widows`, `orphans`를 적용한다. 길이에는 `3mm`나 `0.5in`처럼 단위를 붙인다.
- `insert_paragraph`, `move_paragraph`, `delete_paragraph`, `list_paragraph`, `insert_table`, `text_to_table`은 최상위 본문의 `block`을 기준으로 동작한다. `make_list`는 연속 문단의 `blocks`, 단계별 `levels`와 `kind`를 받는다. 새 표는 행·열 수와 선택적인 머리행 및 문자열 2차원 배열을 받는다. 탭과 줄바꿈으로 된 일반 문단과 일반 셀로 된 최상위 표를 서로 변환할 수 있다.
- `edit_table`은 표 `object`와 `action`을 받는다. 명시적 직사각형 표의 1부터 시작하는 행·열 `index`에 `insert_row`, `delete_row`, `insert_column`, `delete_column`, `column_width`, `row_height`, `keep_row`를 적용한다. `format_cell`, `paste_cells`는 행 `index`와 `column`을 받고, 그 밖에 `repeat_header`, 일반 본문 셀의 사전식 `sort_rows`, 표 전체 `delete`를 지원한다. `table_to_text`로 일반 표를 탭으로 나눈 문단으로 바꿀 수 있다.
- `insert_shape`, `insert_image`, `insert_reference`는 선택한 `block`의 문단 끝에 삽입한다. 그림은 Base64 PNG/JPEG와 너비·높이·대체 텍스트를 받아 패키지에 포함한다. 참조에는 책갈피·HTTP(S) 및 내부 링크·각주·미주·메모·페이지 번호·페이지 수·날짜·제목·주제가 포함된다.
- `edit_drawing`은 개체 ID와 `action`을 받는다. `format`은 너비·높이, 채우기·윤곽선, 투명도, 대체 텍스트, 겹침 순서를 수정한다. 이미 부동 앵커가 있는 개체에서 줄 바꿈을 변경할 수 있다. `replace_image`는 단일 그림 바이트를 교체하며 `delete`는 개체를 삭제한다. `edit_comment`는 메모와 연결된 끝 표식을 삭제한다.
- `named_style`은 이름 있는 문단 스타일을 만들거나 수정하고 `default: true`로 기본 문단 스타일을 바꾼다. `header_footer`와 `page_layout`은 단일 마스터 페이지에서 머리글·바닥글 삽입, 용지 크기·방향·여백·배경·테두리 변경을 지원한다.
- 브리지의 문자 치환은 선택적인 `occurrence`로 일치 순번 하나를 바꿀 수 있다.

기존 스타일이 있는 문단과 개체에 직접 서식을 적용하면 변경된 속성용 스타일을 따로 쓴다. 지원 밖 인라인 요소를 가로지르는 치환은 건너뛴다. 추적 중이거나 변경 표식이 남은 ODT, 서명·암호화된 ODT는 쓰기를 거부한다. 보호된 구역과 외부에서 가져온 구역은 편집 대상에서 제외한다. 미수정 패키지 항목의 내용, 원본 버전 및 기준 HEAD 확인은 기존 버전 저장 경로를 사용한다.

이 구현의 대상은 ODT다. CSV·TSV의 인코딩 및 행 끝 보존은 기존 표 편집 경로에서 처리한다.

## 자동 인계 검증 기록

이전 실행은 `01a23266-d699-742c-8f86-d99a4812fb11`, 후보는 `d26b348c6be0c66e4b015c7cf2ad412d6c7c575b`, 당시 기준은 `8bcf6d8e3c471a3e30f0482705b82f1f761c03f2`다. 복구 작업 트리 `codex/gitdoc-graph-f5b8bc55167d4ab3ae248f0b9f7164ad-logic`의 HEAD와 로컬 `origin/main`은 모두 `0e7ee10734fb8b6c7b130ae488b190d9cfd0f832`다. 검증 대상은 이 기준에 얹은 작업 트리 패치다. 커밋과 후보 SHA는 그래프가 부여한다.

| 후보 기능 | 기준 대조와 적용 |
| --- | --- |
| ODT 등록·본문 편집·원래 확장자 저장 | `b0878f3`과 추가 형식 회귀에서 이미 지원한다. 기준 구현의 DOCX 변환 경로를 ODT XML 직접 편집으로 바꾸고 현재 브리지, 변경안 저장, 기준 HEAD 확인 및 내보내기를 재사용했다. |
| ODT 빈 문서, 부분 서식, 문단·표·도형·이미지·참조·페이지 편집 | 기준에는 ODT 전용 패키지 쓰기와 대상 조회가 없다. 후보의 지원 범위 안에서 연결했다. 기본 데스크톱 입력은 현재 본문 편집 대화상자를 사용한다. |
| 단축키와 다른 형식 | `31caed4`의 DOC 단축키·찾기 구현과 `a437149`의 구분 텍스트 범위 붙여넣기가 기준에 포함돼 있다. 후보에 RTF·TXT·MD 편집 구현이 없어 이 형식은 작업 범위에서 제외했다. |
| 공개 PR 확인 | 로컬에 있는 `origin/*` 참조의 분기 패치에서 별도 ODT 네이티브 편집 구현을 찾지 못했다. [공개 PR 목록의 캐시](https://github.com/Jang-myoung-gyoon/gitdoc/pulls)는 #7–#12의 한글 관련 제목을 표시했다. 이 샌드박스의 원격 DNS와 공개 PR 상세 파일 조회가 실패해 최신 열린 PR의 패치와 테스트 상태는 확인하지 못했다. 자동 인계에서 현재 원격 기준과 열린 PR을 다시 비교할 때 이 제한을 반영한다. |

macOS 27.2.1 arm64에서 별도 SQLite DB와 합성 파일로 검증했다.

| 경로 | 입력과 기대값 | 관찰 |
| --- | --- | --- |
| Rust 헤드리스 데스크톱 본문 편집 컨트롤 | `Before Alpha After`에서 역방향으로 `Alpha`를 드래그한 뒤 굵게, 표 삽입, 타원 삽입, 마지막 삽입 취소를 클릭 | 요청의 글자 범위는 `[7, 12]`이고 굵게는 해당 범위에만 지정됐다. 삽입 취소 후 표 요청만 남았다. 전체 네이티브 테스트 68건 통과, 변환기나 외부 환경이 필요한 별도 테스트 4건은 실행 대상에서 제외됐다. |
| 실제 데스크톱 JSON-lines 브리지와 버전 저장 | 합성 ODT 등록 → `edit_contents` → `edit` → `save` → 저장 파일 재등록 → 편집 대상 재조회. `Before Alpha After`에 `한글`을 삽입하고 `[7, 9]`에만 굵게 적용 | 원래 확장자와 저장된 새 내용, 선택 글자의 실제 굵기 스타일, `Neighbor below`의 XML, `styles.xml`, 원본 다운로드의 바이트 일치를 확인했다. 저장 파일에서 문단·개체 ID를 다시 읽었다. 오래된 기준과 유효하지 않은 일괄 편집은 저장을 거부했다. |
| 독립 LibreOfficeDev Writer 26.8.0.0.alpha0 | 합성 `edited.odt`를 임시 프로필에서 열어 Writer ODT로 다시 저장 | 다시 읽은 두 문단은 `Before 한글 After`, `Neighbor below`이고 두 ODT XML에서 `한글`만 굵게 유지됐다. GitDoc 내보내기 SHA-256은 `6a1c4b65ed6fc16835e08fc01dec56529a6852b8bce6f3c5b8182155702fc455`다. 함께 생성한 PDF의 한글 텍스트 추출은 pypdf와 PDFium에서 모두 불일치했다. |
| Python 집중 회귀 | `tests.test_office_odt`, `tests.test_office_blocks`, 추가 형식 직접 왕복·패키지 보존·CSV/TSV 인코딩, DOCX 변경 추적의 변환기 비의존 사례 | 14건 통과. DOCX 캔버스의 별도 테스트는 기존 `sandbox-exec` 변환기 실행이 종료 코드 71을 반환해 완료하지 못했다. ODT 대화형 창, Windows와 IME는 미검증이다. |

브리지 테스트는 표준입력을 닫고 종료 코드 0을 확인했다. Writer는 격리 프로필에서 동기 실행을 마쳤다. 합성 DB, 로그, 내보내기 파일은 임시 검증 폴더에 있다. 그래프에는 이 기록과 검증 가능한 테스트 코드가 포함된다.
