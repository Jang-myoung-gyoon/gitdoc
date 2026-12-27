# Word 97–2003 DOC 검토·양식·호환 저장

배정 실행은 `cbed9785e1c546dca3ea4d4eb06e49c3`의 logic 작업이다. 재시작 대상은 `b87fcd2e-b21a-5917-9d8a-afb3805a45cf`이며 당시 작업 트리 HEAD는 `90f64f33ba5cfad51e59973eaae50a43196bdeeb`였다. 배정 기준과 로컬 `origin/main`은 모두 `a3227c312a5975f1740d89c3b205761ab3b694d2`였다. 원격 조회는 GitHub DNS 오류로 실패했고 `git fetch origin main`은 관리 샌드박스에서 공유 Git의 `FETCH_HEAD` 쓰기가 거부됐다. 따라서 원격 서버의 그 이후 변경 여부는 미확인이다.

이전 후보 `eb8ad1e391ea6df9034d15339ae06b50f0cf0db6`와 베이스 `8bcf6d8e3c471a3e30f0482705b82f1f761c03f2`가 모두 남아 있다. `git diff 8bcf6d8e eb8ad1e3`과 후보의 `docs/doc-review-mailings-lane.ko.md`를 요구사항 복원에 사용했다. 요구사항 번호는 `dba4a73e:docs/word-rea-feature-gaps.ko.md:73–87,140–143`을 따른다. 구현과 검증의 대상은 Word 97–2003 DOC다.

| 항목 | 기준 main의 동작과 근거 | 이번 동작과 검증 근거 |
| --- | --- | --- |
| 추적 설정과 개별 검토 (Q01–Q02) | `desktop/paged_editor.py:684–688`은 DOCX만 추적 설정을 받고 `desktop/bridge.py:376–381` 및 `editing.py:1160–1165`는 DOC에 변경 목록과 결정을 제공하지 않았다. `desktop/native/src/presentation/toolbar.rs:47`의 검토 탭에도 DOC가 없었다. | DOC의 검토 탭에서 설정을 켜거나 끈다. 일반 인라인 입력을 Word 삽입·삭제 표시로 쓰고 설정을 DOC에 기록한다. 저장 및 필요 시 버전 승인 후 확정본에서 작성자, 시각과 수정 문구를 읽고 하나씩 수락·거절한다. 설정 및 텍스트의 실행 취소·다시 실행을 합성 DOC에서 확인했다. [캔버스 상태](../desktop/paged_editor.py#L681) · [브리지 목록](../desktop/bridge.py#L376) · [저장 경로](../editing.py#L1162) |
| 양식 값과 보호 (Q07) | `desktop/legacy_word.py:792–812`의 구조 조회는 필드 코드와 캐시 값을 읽었다. `842–865`의 구조 저장은 일반 레거시 양식의 값을 비교하지 않았다. `45–59`의 바이너리 검사는 암호화·매크로·서명을 검사했다. | 변환 후 인식한 양식 필드의 명령·저장된 값·메타데이터를 비교한다. 보호되지 않은 합성 `FORMTEXT`에서 캔버스로 변경한 값, 기존 필드 이름과 길이 설정을 재열어 검사했다. 활성 양식 보호와 바이너리 쓰기 예약은 편집 전에 거부한다. [DOC 검증 코드](../desktop/legacy_word.py#L846) · [보호 테스트](../tests/test_legacy_word_review.py#L161) |
| 원본 형식 및 버전 저장 (F02, F05) | `README.md:201`과 `README.ko.md:203`은 Word 97–2003 DOC 저장을 명시했다. `desktop/paged_editor.py:500–509`의 일반 저장은 DOC로 변환하고, 구조 편집 경로는 별도로 재열었다. | 저장본의 WordDocument FIB 버전과 FIB가 가리키는 OLE 테이블 스트림을 검사한다. 검토·양식이 있는 저장본을 재열어 설정, 표시, 양식 값, 본문과 참조를 비교한다. 강제 왕복 불일치에서 버전이 생기지 않고 편집 세션과 원본이 유지되는 것을 확인했다. [호환 저장](../desktop/legacy_word.py#L958) · [데스크톱 저장](../desktop/bridge.py#L442) |
| 기존 서식·구조 및 개체 보존 | `tests/test_legacy_word_text.py:195`의 `test_selected_format_paint_and_history_round_trip`, `qa/engine_contracts/office_regressions/test_legacy_word_structure.py`의 `test_canvas_structure_save_and_independent_reopen`, `tests/test_legacy_word_tables.py:117`의 `test_desktop_bridge_draft_export_and_independent_reopen`, `tests/test_legacy_word_objects.py:61`의 `test_picture_and_shape_edits_survive_native_doc_save_and_reopen`이 기존의 일반 DOC 왕복을 검증했다. | 새 복합 합성 문서에서 인접 문단의 굵게 서식, 원본 바이트, 브랜치 HEAD, PDF로 렌더링한 텍스트를 확인했다. 사용자 안내는 두 README에 있다. [DOC 통합 테스트](../tests/test_legacy_word_review.py#L89) · [README](../README.ko.md#L205) |

## 확인 범위

- 개별 검토에는 해당 확정본에서 조회한 변경 번호를 쓴다. 수락·거절 후에는 남은 변경을 다시 조회한다. 캔버스의 신규 기록은 본문과 본문 표 안의 일반 텍스트이며 작성자는 GitDoc이다. 이미 기록된 변경이나 필드를 가로지르는 입력과 서식 작업은 추적 중 제한된다.
- 이전 후보의 머리글 검토, 작성자 필터·일괄 결정, 메모와 비교본 생성은 현재 DOC 제품에서 별도 사용자 동작으로 남아 있다. 복합 서식·구조 변경을 가져온 경우, 변환 후 인식한 지원 밖 변경을 검사하고 저장을 중단한다. 별도 양식 설계·보호 설정·보호 예외 지정, 체크박스·드롭다운 조작은 이 검증의 대상 밖이다.
- 이 검사는 가져온 작업본과 재열기 결과의 의미를 비교한다. 최초 가져오기에서 변환기가 인식하지 못한 기능, Microsoft Word 독립 판독과 픽셀 단위 렌더링 동등성은 미확인이다.

## 재현 환경

`python -m unittest discover -s tests -p 'test_legacy_word*.py' -v`를 실행한다. 테스트는 합성 DOC와 일회용 SQLite 및 미리보기 캐시를 사용한다. 데스크톱 브리지는 저장된 바이너리를 다시 열고, 별도의 LibreOffice 변환에서 문서 구조와 파일 형식을 읽는다. PDF 렌더링은 페이지의 추출 텍스트로 대조한다.

macOS의 LibreOfficeDev `26.8.0.0.alpha0`를 사용했다. 관리 환경의 중첩 `sandbox-exec` 호출은 `sandbox_apply: Operation not permitted`(71)로 실패했다. 합성 데이터 테스트용 임시 하네스에서만 LibreOffice 자식 프로세스가 바깥 작업 샌드박스를 상속하게 했다. 변환은 각각 독립 LibreOffice 프로필에서 실행했다. 네이티브 UI는 실제 창 없이 egui 이벤트를 사용했다.

기존 DOC 회귀 21건과 새 검토 시나리오 2건을 함께 실행해 23건 모두 통과했다. 이후 빈 검토 상태의 재열기 회귀 2건을 추가해 최종 DOC 검토 테스트 4건을 다시 실행했고 모두 통과했다. 네이티브 기본 테스트는 77건 통과했고 기본 제외 5건 중 `binary_doc_keyboard_save_and_reopen`을 별도 합성 DB에서 실행해 통과했다. `ribbon_review_reuses_the_docx_review_dialog`는 DOC의 추적 명령과 변경 검토 버튼을 확인했다.
