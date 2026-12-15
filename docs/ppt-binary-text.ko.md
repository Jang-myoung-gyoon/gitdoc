# 바이너리 PPT 직접 텍스트 저장

[바이너리 PPT 편집 어댑터](../src/gitdoc/adapters/documents/legacy_ppt.py)는 PowerPoint 97–2003 `.ppt`의 슬라이드 텍스트를 외부 변환기 없이 원래 형식으로 저장하는 QA 경로다. 범위 이름은 `ppt97-single-save-same-length-slide-text`이다.

## 입력 조건

- `Current User`와 `PowerPoint Document` 스트림이 있는 CFB 파일이다. 헤더 토큰은 암호화되지 않은 `0xE391C05F`이고 문서 버전은 3.0(`0x03F4`)이다.
- `UserEditAtom`이 하나뿐인 전체 저장본이다(`offsetLastEdit == 0`). 암호 세션, VBA 프로젝트, 서명·암호화 저장소가 없다. VBA 프로젝트 참조와 매크로 플래그가 모두 0인 빈 표식은 보존한다. [MS-PPT VBAInfoAtom](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-ppt/93d20ef2-1514-43f9-901c-50c56d3a3073)
- 슬라이드 목록(`SlideListWithText` instance 0)과 각 슬라이드 그림의 텍스트 상자를 지속 디렉터리로 찾을 수 있다.

## 편집 조건

- `edit_blocks`의 텍스트만 바꾸고 서식 변경은 포함하지 않는다.
- 새 문단은 원래 문단과 저장 길이가 같다. UTF-16 원자는 BMP 문자만 사용해 코드 단위 경계를 보존한다. 1바이트 원자는 Latin-1 문자만 쓴다.
- 대상 문단에 제어 문자가 없고, 같은 텍스트 그룹에 필드(슬라이드 번호·날짜·머리글·바닥글), 하이퍼링크, 책갈피 범위가 없다.
- 텍스트가 슬라이드 그림의 텍스트 상자에 직접 들어 있거나 단일 상자에서 참조된다.

저장 전에 다시 연 파일을 원본과 비교한다. 바뀐 바이트가 편집한 문단 범위 안에만 있어야 한다. 파일 크기, 슬라이드 순서·ID·숨김 속성, 텍스트를 가린 문서 스트림 해시, 다른 스트림과 저장소가 모두 같아야 한다. 하나라도 다르면 저장을 중단한다.

지원되는 입력에서 직접 저장 조건을 벗어난 편집은 기존 LibreOffice 변환 경로로 처리한다. 변환 전후의 같은 슬라이드에서 원래 텍스트가 한 곳씩 확인될 때만 편집을 적용한다. 새 버전을 기록하기 전에 변환 결과를 바이너리 PPT 뷰어와 텍스트 편집기가 읽을 수 있는지 확인하고, 같은 순서에서 기대한 슬라이드 텍스트와 숨김 상태를 확인한다. 파일이 QA 입력 조건을 벗어나거나 대상이 모호하거나 저장본의 내용이 기대와 다르면 원본과 기존 버전 이력을 보존한다. QA 경로에서 발급한 단락 ID는 변환본의 단락 번호와 구분된다. 설정을 바꾼 뒤에는 문서를 다시 열어 편집 대상을 선택한다.

## 기본 활성화

`EVIDENCE`에 macOS와 Windows 설치본의 빌드 식별자, 읽기·화면 비교·저장·빈 캐시 재열기 통과와 변환기 호출 0건이 모두 기록된 범위만 기본으로 켠다. 현재 설치본 증거는 비어 있다. 설치본 QA에서는 `DOCVERS_PPT_NATIVE_TEXT=1`로 직접 쓰기 후보 경로를 켜고 `0`으로 끈다.

각 설치본은 빈 캐시에서 다음 순서로 실행한다. 합성 `.ppt`를 열고, 같은 길이로 편집한 뒤 새 `.ppt` 버전으로 저장한다. 캐시를 비우고 다시 연다. 기록할 항목은 다음과 같다.

- 저장본의 CFB 스트림
- 편집값
- `legacy_ppt.compare` 보고서(슬라이드 순서, 숨김 속성, 구조, 다른 스트림)
- 원본과 저장본에서 편집 대상 밖 화면이 같은지 비교한 결과
- 원본 해시
- 앱에서 열기부터 재열기와 화면 비교까지 집계한 변환기 호출 수

길이 변경의 변환 경로와 원본 해시를 확인한다. 미지원 파일이나 모호한 변환 대상의 편집 시도 뒤에는 버전 목록과 원본 해시를 다시 확인한다.

합성 데이터베이스의 브리지 테스트는 PR #167의 슬라이드 ID 기반 열기·텍스트 비교와 새 버전 저장을 함께 검증한다. 브리지 응답은 슬라이드 텍스트, 순서, 숨김 상태를 제공한다. 데스크톱 앱의 단일 버전 화면과 비교 화면은 이 응답의 텍스트를 슬라이드별로 표시하며, 그림과 배치는 표시하지 않는다. 변환 거부, 모호한 매핑, 데이터베이스 쓰기 실패 시 원본과 버전 이력이 유지되는지도 확인한다. 편집 대상 밖 화면은 양쪽 설치본에서 비교한다.

이 검증은 중단 카드 `cc36b36e-1c62-5559-b60d-5f8029b77009`의 구현 후보 `9da9d3e26c532d8c8b7631364f06fb74f9a02ca1`를 이어간다. 원래 편집 차이의 시작점은 `b93ea4a`이며, PR #167에 병합된 읽기·비교 기능을 사용한다.

## 회귀 검사 재개

이번 통합의 배정 기준은 `origin/main`의 `d56583014bf646d5184daa500c0bb0c6c1493818`이다. 로컬 이력에서 리팩터링 기준 `58b6a038`, PPT 읽기·비교의 `fcdd8b9`와 XLSM 픽스처 수정 `7f7df77`이 모두 포함된 것을 확인했다. 데스크톱 브리지의 `edit_contents`, `edit`, `save_file`, `register`, `view`가 편집, 버전 저장, 빈 캐시 재열기 검사의 진입점이다.

데스크톱 `view` 응답의 `slides`와 `slide_pairs`는 PPT의 슬라이드 ID별 텍스트·순서·숨김 상태를 표시한다. ODP는 같은 화면에서 슬라이드 위치로 대응한다. 기준 브랜치의 바이너리 DOC 비교는 `doc_comparison`과 `text_only`로 본문 차이 또는 실패한 버전 라벨을 표시하고 인쇄 레이아웃 전환을 제공한다. 두 화면 경로는 각각 `converter_free_slides_show_text_in_single_and_comparison_views`와 `doc_comparison_shows_body_diff_or_failed_version_with_print_layout_toggle`로 검증한다.

VM 준비 훅은 한 요청에서 PPT, DOCX, DOC 케이스를 같은 격리 데이터베이스에 준비한다. 케이스 목록을 생략하면 PPT와 DOCX를 준비한다. DOC는 개별 ID 또는 그룹으로 선택하며 그룹과 개별 ID가 함께 있으면 지정된 DOC 케이스만 준비한다. 준비 영수증에 PPT의 `launch_env`, DOC와 DOCX의 `launch_environment` 및 워크스페이스 정보, 기존 케이스를 보존한다. DOCX 도구가 없어도 먼저 준비된 PPT·DOC의 영수증으로 재개할 수 있다.

`python: full 2/4`의 Word 서식 검사에서 편집 캔버스가 Rust 조판을 사용할 수 있었지만 기준 래스터는 LibreOffice PDF에서 만들었다. `tests/test_paged_editor_rendering.py`에서 각 렌더러를 명시하고 같은 렌더러의 독립 출력과 비교하도록 바꿨다. 두 케이스는 대상 쪽의 변경, 다른 쪽의 픽셀·객체 보존, 실행 취소·다시 실행, 저장 뒤 새로 연 쪽의 픽셀을 확인한다.

`tests/test_legacy_ppt.py`의 `ppt_bytes`와 `deck`은 숨김 슬라이드, 서식 레코드와 비대상 OLE 스트림을 갖는 합성 파일을 만든다. XLSM은 `tests/test_worksheet_desktop.py`의 `preservation_fixture`, `active_fixture` 및 빈 XLSM에 VBA 스트림을 추가한 픽스처를 사용한다. 설치본 카탈로그 케이스 ID는 `editor.slides.binary-ppt-text`다. 통합 후보의 그래프 검증에서는 아래 검사를 우선 실행한다.

```sh
qa_dir=$(mktemp -d)
DOCVERS_DB="$qa_dir/synthetic.sqlite3" PYTHONPATH=.:tests:qa/release:qa/vm python -m unittest -v \
  test_legacy_ppt test_legacy_slides \
  test_office_text_edit_style_ranges.SlideRangePreservationTests test_presentation_edit \
  test_office_text_edit_data_preservation.BlockFormTextPreservationTests \
  test_odp_native_edit test_revision_transactions test_revision_write_failures \
  test_revision_doc_body_comparison test_prepare \
  test_paged_editor_rendering.PageRasterTests.test_word_format_preserves_other_page_and_persists \
  test_paged_editor_rendering.PageRasterTests.test_rust_word_format_preserves_other_page_and_persists \
  test_worksheet_desktop.WorksheetDesktopTests.test_xlsm_save_copies_vba_and_preserves_adjacent_formula \
  test_worksheet_desktop.WorksheetDesktopTests.test_xlsm_roundtrip_preserves_vba_bytes_relationship_and_content_types \
  test_worksheet_desktop.WorksheetDesktopTests.test_xlsm_with_broken_vba_relationship_is_not_saved \
  test_catalog
```

이전 `58b6a038` 기준 기록은 66건 중 62건 통과, 4건 건너뜀이다. 이번 통합의 Python·Rust 회귀 검사, 필수 CI 및 macOS·Windows 설치본 검증은 그래프에서 실행한다. 이번 판정은 통합 후보의 실행 결과를 사용하며 설치본 증거가 기록되기 전까지 기본 비활성 상태를 적용한다.

구현 워크트리에서 변경한 Python 파일의 구문, 카탈로그 항목과 테스트 참조를 확인했다. 보관된 Impress 합성 PPT를 메모리에서 편집하고 다시 읽어 빈 VBA 표식, 슬라이드 상태, 비대상 스트림과 원본 해시를 확인했다. VBA 참조나 매크로 플래그가 있는 저장본과 중복 단락 매핑은 거부됐다. 데스크톱 브리지의 버전 저장·실패 시 롤백, 실제 LibreOffice 변환, Rust 화면 검사와 두 운영체제의 설치본 검증은 그래프에서 실행한다.

이전 그래프의 `python: full 3/4`에서는 `test_hangul_text_edit_preservation.HangulRangePreservationTests.test_upper_line_size_preserves_each_saved_character_property`의 HWP·HWPX `wrapped suffix`가 RGB 오차 `0.5972`로 한도 `0.2`를 넘었다. 해당 실행 당시 배정된 `origin/main`과 카드의 한글 엔진 및 해당 테스트 소스가 같은 것을 확인했다. 최신 기준에서의 실행 결과는 아직 없다.
