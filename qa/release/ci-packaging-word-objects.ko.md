# 릴리스 설치본과 Word 개체 회귀 검증

제출 기준은 `b804a780d8d5572985b8385b1902f9f0cfb6a7c4`다. 배정 워크트리의 작업은 PR #163 병합 커밋 `395cbcd2770b19211caf611d0b8cfb4f9b472d32`에서 시작했다. 검증할 때 로컬의 `origin/main`은 PR #165 병합 커밋 `18213e9e2b1af4d7dd38315262a6345f7f32f51b`였다. 원격 확인은 `Could not resolve host: github.com`으로 중단됐다. 로컬 `origin/main`과의 병합 미리보기에서 `release.yml` 이벤트 선언 충돌을 확인했다. 통합 시 `push.tags: ["v*"]`를 적용하고 한글 워커 예열은 분리된 워크플로의 단일 작업으로 유지한다. 최신 기준에 포함된 macOS DOCX 라이선스 복사도 보존한다.

| 변경 전 기준 | 첫 작업 시작→마지막 작업 종료 | 러너 작업 수 | 생성→시작 대기 합계 | 러너 실행 합계 |
| --- | ---: | ---: | ---: | ---: |
| [PR #163 문서 회귀](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331228) | 300초 | 17 | 76초 | 23.47분 |
| [PR #163 Word 개체 작업](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331228/job/146084708956) | 276초 | 1 | 8초 | 4.60분 |
| [이전 전체 main 문서 회귀](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47647635137) | 305초 | 17 | 56초 | 22.60분 |
| [이전 전체 main Word 개체 작업](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47647635137) | 289초 | 1 | 3초 | 4.82분 |

저장된 GitHub 작업 응답에서 첫 작업 생성→마지막 작업 종료는 PR #163에서 303초, 전체 main에서 308초였다. 두 Word 개체 작업은 GitHub Actions 러너 그룹의 `ubuntu-24.04`에서 Office 이미지 캐시에 적중했다. 이미지 로드는 각각 16초, 검사 단계는 각각 251초와 258초였다.

[PR #163 설치본 실행](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331222)의 저장된 응답에는 Windows와 macOS 작업이 있었다. 각각 생성 후 3초와 9초에 시작했다. Windows는 587초에 끝났으며, 이 응답이 저장될 때 macOS는 실행 중이었다. 전체 설치본 실행 시간과 러너 실행 합계는 완료된 응답에서 대조한다.

PR #163 검사 로그에서 테스트 8개가 248.161초에 통과했다. 검사 단계 시작과 연속 테스트 종료 시각의 차이를 합산하면 표·인접 도형·저장 후 재열기 묶음이 124.6초, 표 삭제·브리지 이동과 크기 조절·편집 취소 묶음이 125.9초다. 첫 구간에 공통 초기화가 포함되며, 이 합계는 분할 근거로 사용한다.

## 로컬 실행 결과

별도 임시 SQLite 경로를 지정했다. 기존 클래스 검색과 두 실행 스크립트가 실제로 넘긴 인자를 Python `unittest` 로더로 각각 읽었다. 수집 결과는 기준 8개, 매트릭스 합계 8개, 누락 0개, 중복 0개였다.

| 매트릭스 작업 | `WordDocumentObjectTests`의 수집된 메서드 |
| --- | --- |
| `word-objects-tables-shapes` | `test_adjacent_tables_stay_distinct_in_saved_doc`, `test_docx_table_width_options_round_trip_as_native_properties`, `test_existing_adjacent_shapes_are_edited_by_source_address`, `test_native_objects_save_reopen_and_render` |
| `word-objects-bridge` | `test_delete_selected_existing_table`, `test_move_existing_objects_to_text_and_resize_through_the_bridge`, `test_move_existing_page_objects_through_the_bridge`, `test_paged_canvas_find_and_replace_keep_pending_text_and_undo` |

```text
$ python -B -m unittest discover -s tests -p test_ci_scope.py -v
test_release_gate_requires_all_tag_jobs_and_package_identities ... ok
test_required_gate_blocks_a_failed_or_missing_word_job ... ok
test_word_jobs_run_each_former_word_case_exactly_once ... ok
Ran 12 tests in 2.147s
OK

$ python -B -m unittest discover -s qa/release -p 'test_*.py' -v
Ran 20 tests in 5.214s
OK
```

`actionlint`, Bash 및 패키징 셸 스크립트 문법 검사와 `git diff --check`를 통과했다. Word 완료 단계의 셸 명령을 실제로 실행해 각 작업의 출력 키를 생성하고, 이 값을 필수 검사에 넘겨 정상·누락·실패를 확인했다. PowerShell 문법 검사는 PR의 Windows 작업에서 실행한다. 태그 경로는 YAML과 게이트 계약으로 검사했다. 로컬에서는 태그와 릴리스를 생성하거나 수정하지 않았다.

기존 단일 작업과 새 Word 작업 두 개를 로컬에서 호출했다. 세 실행 모두 `WordDocumentObjectTests.setUpClass`에서 LibreOffice 첫 변환을 시작할 때 중단됐다. `sandbox-exec`는 종료 코드 71을 반환했고, 최소 명령도 같은 환경에서 `sandbox-exec: sandbox_apply: Operation not permitted`를 출력했다. 전체 Python 검색에서도 변환기 오류가 재현됐고, 정체된 실행은 중단했다. 개발 그래프의 릴리스 테스트는 로컬 Python에 `langgraph`가 없어 로딩에서 중단됐다. 테스트 ID 수집 및 계약 통과와 실제 편집 회귀 통과는 별도로 판정한다.

앞선 독립 검증 재현은 합성 DB에서 기준판 359개와 후보판 361개를 실행했다. 두 실행에서 각각 오류 27개와 건너뜀 50개가 발생했고, 실패 ID 목록은 일치했다. 현재 후보의 Python 3.12 계약 재실행에서는 CI 계약 12개와 출시 QA 계약 20개가 모두 통과했다. CI 계약은 각 새 Word 셸 진입점에서 변환기가 없으면 실패하고 테스트 프로세스의 비정상 종료 코드가 전파되는 것도 확인했다.

```text
Baseline suite exit 5
Ran 0 tests in 0.045s
FAILED (errors=1)
word-objects-tables-shapes exit 5
Ran 0 tests in 0.053s
FAILED (errors=1)
word-objects-bridge exit 5
Ran 0 tests in 0.081s
FAILED (errors=1)
```

후속 확인에서 후보 `a7aad47357e0d42ffff2549dc933c0aca31e74c1`과 로컬 `origin/main` 통합본을 각각 Python 3.12.14와 임시 합성 DB로 검사했다. 통합 미리보기의 유일한 충돌은 `.github/workflows/release.yml`이었다. 임시 트리에 후보의 태그 전용 워크플로를 적용했다. 통합본에 기존 네이티브 DOCX 검증 작업과 macOS DOCX 라이선스 복사가 포함됐고, Bash 및 패키징 셸 문법 검사도 통과했다. 공식 원격 갱신은 읽기 전용 Git 메타데이터에 `FETCH_HEAD`를 쓸 수 없어 차단됐다.

```text
후보: CI 계약 12개 4.446초 OK, 출시 QA 계약 20개 5.008초 OK
통합 미리보기: CI 계약 12개 3.045초 OK, 출시 QA 계약 20개 5.759초 OK
word-objects-tables-shapes: 종료 5, Ran 0 tests in 0.082s, FAILED (errors=1)
word-objects-bridge: 종료 5, Ran 0 tests in 0.076s, FAILED (errors=1)
sandbox-exec: sandbox_apply: Operation not permitted
127.0.0.1 소켓 바인드: PermissionError [Errno 1] Operation not permitted
```

두 Word 작업의 오류는 모두 첫 합성 문서 변환 중 `sandbox-exec` 종료 코드 71이었다. 실제 편집 회귀는 LibreOffice와 로컬 소켓을 사용할 수 있는 검증 러너에서 확인한다.

캐시된 LangGraph 의존성을 사용해 `python -B -m unittest discover -s dev/langgraph/tests -p test_release.py -v`도 다시 실행했다. 24개 중 22개가 통과했다. PR 단계의 필수 검사와 태그 출시 게이트를 확인하는 두 테스트도 통과했다. 병합 대기열 통합 테스트 2개는 그래프 시작 시 공식 `origin/main` 갱신에 실패했다.

```text
test_review_main_checks_and_signed_package_gate_each_step ... ok
test_tag_packaging_cannot_publish_without_a_passing_updater_gate ... ok
test_only_owner_scope_choices_open_a_report ... ERROR
test_stacked_prs_merge_then_continue_to_verified_public_release ... ERROR
ValueError: Could not refresh GitDoc origin/main. Retry after restoring Git access.
Ran 24 tests in 5.205s
FAILED (errors=2)
```

## 정확한 PR HEAD의 CI 실측

각 기준 실행과 새 PR HEAD의 run ID, 시도 번호, 실행 이벤트, 러너 그룹·이미지와 Office 캐시 적중 여부를 함께 기록한다. Word 매트릭스의 첫 작업 시작부터 마지막 작업 종료까지의 경과 시간, 각 검사 단계 소요 시간, 전체 회귀 시작부터 종료까지의 경과 시간과 작업 수를 비교한다. 대기 시간은 작업의 배정 가능 시점과 실제 시작 시각을 구할 수 있을 때 산출한다. API가 그 시점을 제공하지 않으면 관찰 가능한 시작 지연과 선행 작업을 따로 기록한다. runner-minutes는 같은 방식으로 실행된 작업의 시작→종료 시간 합계를 분 단위로 비교한다.

최종 PR HEAD에서 새 두 작업의 실행 구간 중첩, 8개 테스트별 성공, `required-regression` 성공 및 `Release packages` PR 실행 0건을 확인한 뒤 이 기록을 한국어 PR 설명에 반영한다. 이 워크트리에서는 최종 PR HEAD가 아직 제공되지 않아 변경 후 수치가 없다.
