# 릴리스 설치본과 Word 개체 회귀 검증

제출 기준은 `b804a780d8d5572985b8385b1902f9f0cfb6a7c4`다. 배정 워크트리의 작업은 PR #163 병합 커밋 `395cbcd2770b19211caf611d0b8cfb4f9b472d32`에서 시작했다. 검증할 때 로컬의 `origin/main`은 PR #165 병합 커밋 `18213e9e2b1af4d7dd38315262a6345f7f32f51b`였다. 원격 확인은 `Could not resolve host: github.com`으로 중단됐다. 로컬 `origin/main`과의 병합 미리보기에서 `release.yml` 이벤트 선언 충돌을 확인했다. 통합 시 `push.tags: ["v*"]`를 적용하고 한글 워커 예열은 분리된 워크플로의 단일 작업으로 유지한다. 최신 기준에 포함된 macOS DOCX 라이선스 복사도 보존한다.

| 변경 전 기준 | 관측 범위 |
| --- | --- |
| [PR #163 문서 회귀](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331228) · [Word 개체 작업](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331228/job/146084708956) | 요청에 첨부된 측정값은 작업 276초, 검사 단계 251초다. |
| [PR #163 설치본](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47650331222) | PR에서 설치본이 실행된 비교 기준이다. |
| [이전 전체 main 문서 회귀](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/47647635137) | 전체 회귀 비교 기준이다. PR 회귀와 별도로 비교한다. |

이 작업 환경에서 GitHub 기준 실행의 원본 로그를 읽을 수 없었다. 작업 트리에 있던 4개씩의 배정을 유지했다. 테스트별 소요 시간과 배정의 균형은 기준 로그를 확보한 뒤 확인해야 한다.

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
Ran 12 tests in 1.976s
OK

$ python -B -m unittest discover -s qa/release -p 'test_*.py'
Ran 20 tests in 5.673s
OK
```

YAML 파싱과 Bash 및 패키징 셸 스크립트 문법 검사를 통과했다. PowerShell 문법 검사는 PR의 Windows 작업에서 실행한다. 태그 경로는 YAML과 게이트 계약으로 검사했다. 로컬에서는 태그와 릴리스를 생성하거나 수정하지 않았다.

기존 단일 작업과 새 Word 작업 두 개를 로컬에서 호출했다. 세 실행 모두 `WordDocumentObjectTests.setUpClass`에서 LibreOffice 첫 변환을 시작할 때 중단됐다. `sandbox-exec`는 종료 코드 71을 반환했고, 최소 명령도 같은 환경에서 `sandbox-exec: sandbox_apply: Operation not permitted`를 출력했다. 전체 Python 검색에서도 변환기 오류가 재현됐고, 정체된 실행은 중단했다. 개발 그래프의 릴리스 테스트는 로컬 Python에 `langgraph`가 없어 로딩에서 중단됐다. 테스트 ID 수집 및 계약 통과와 실제 편집 회귀 통과는 별도로 판정한다.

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

## 정확한 PR HEAD의 CI 실측

각 기준 실행과 새 PR HEAD의 run ID, 시도 번호, 실행 이벤트, 러너 그룹·이미지와 Office 캐시 적중 여부를 함께 기록한다. Word 매트릭스의 첫 작업 시작부터 마지막 작업 종료까지의 경과 시간, 각 검사 단계 소요 시간, 전체 회귀 시작부터 종료까지의 경과 시간과 작업 수를 비교한다. 대기 시간은 작업의 배정 가능 시점과 실제 시작 시각을 구할 수 있을 때 산출한다. API가 그 시점을 제공하지 않으면 관찰 가능한 시작 지연과 선행 작업을 따로 기록한다. runner-minutes는 같은 방식으로 실행된 작업의 시작→종료 시간 합계를 분 단위로 비교한다.

최종 PR HEAD에서 새 두 작업의 실행 구간 중첩, 8개 테스트별 성공, `required-regression` 성공 및 `Release packages` PR 실행 0건을 확인한 뒤 이 기록을 한국어 PR 설명에 반영한다. 이 워크트리에서는 최종 PR HEAD가 아직 제공되지 않아 변경 후 수치가 없다.
