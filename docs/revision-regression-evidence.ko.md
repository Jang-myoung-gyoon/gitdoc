# 저장·버전 생성·검토 결정 회귀 검증

기준은 작업 트리 시작 HEAD `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`이다. 작업 트리와 로컬 `origin/main`이 같은 커밋을 가리켰다. 이 커밋의 조상 `455fdefaecc38ac56840ba0538202b0d0bcb2e56`에서 아키텍처 커밋 `40ceab042818a49660df336da42db479c327bb46`을 병합했다. 샌드박스에서 GitHub DNS 조회가 실패해 공식 원격의 추가 변경 여부는 확인하지 못했다. 이 검증에서는 이전 후보와 이전 측정 결과를 사용하지 않았다.

측정 후보는 그래프가 커밋한 `49762317ec4507cf113cc9de022066585958b56d`다. 아래 네 테스트 파일의 `git diff --binary` 출력에서 SHA-256 `18b812aedc1b664c6ac215307126b1825680e35119e7290e81bdf9a60e5c56a2`를 다시 확인했다. 이후 사전 검사에서 발견한 DOCX·한글 검증 수정은 계측 대상 테스트 묶음에 포함되지 않는다.

```sh
git diff --binary "$before_sha" "$after_sha" -- \
  tests/test_revision_roundtrip.py tests/test_revision_transactions.py \
  tests/test_revision_use_cases.py tests/test_revision_write_failures.py | shasum -a 256
```

이 문서의 측정값과 통과 기록은 위 SHA의 테스트가 실제 SQLite를 사용하던 때의 결과다. 이후 [제품 검사와 엔진 계약을 분리](qa/engine-separation.ko.md)하면서 S와 W는 메모리 저장소를 사용한다. 실제 SQLite에서 저장 실패·롤백·재시도와 반려 기록을 확인하는 단언은 `qa/engine_contracts/compatibility/test_revision_persistence.py`에 있다. R, V와 Rust 스냅샷 검사도 `qa/engine_contracts/compatibility/`에서 실행한다. 한글 문단 나누기 왕복과 연속 페이지 검사는 `qa/engine_contracts/hangul_regressions/`에 있다.

## 동작별 테스트

표의 접두어는 다음 `unittest` 테스트 클래스의 축약이다.

| 접두어 | 모듈과 클래스 |
| --- | --- |
| U | `test_revision_use_cases.RevisionUseCaseTests` |
| S | `test_revision_transactions.RevisionTransactionTests` |
| W | `test_revision_write_failures.WriteFailureAtomicityTests` |
| R | `test_revision_roundtrip.RevisionRoundtripTests` |
| B | `test_revision_boundaries.RevisionBoundaryTests` |
| V | `test_version_storage.VersionStorageTests` |

| 동작 | 기준 테스트 | 후보 테스트와 범위 |
| --- | --- | --- |
| 제목 검증과 초기 번호·라벨 | U.test_registration_validates_title_and_assigns_initial_label | 같은 ID에서 제목 경계, 최초 사유·승인 상태·head를 확인한다. |
| 신규 버전 번호·라벨 및 검토 정책 | U.test_proposal_preserves_policy_and_numbering, W.test_write_failure_atomicity, R.test_write_path_legacy_roundtrip | U에서 정책별 번호·라벨·상태·head를 확인한다. R은 CLI 출력의 라벨과 실제 클라이언트 간 상태 전달을 확인하고, W는 SQLite 재조회로 저장 결과를 확인한다. |
| 같은 바이트로 버전 생성 방지 | U.test_rejects_missing_stale_identical_and_inconsistent_uploads_before_writing, R.test_write_path_legacy_roundtrip, S.test_experimental_rust_snapshots_reopen_in_both_readers | U.test_save_identical_bytes_preserves_version_count_and_head에서 별도 복사본을 편집 진입점에 전달하고 결과와 저장 상태를 비교한다. U.test_tracked_commit_rejects_unchanged_bytes에서 추적 파일 규칙을 확인한다. S의 Rust 인코더 미호출 검증을 유지한다. |
| 오래된 기준에서 저장 시 충돌 | U.test_rejects_missing_stale_identical_and_inconsistent_uploads_before_writing, U.test_render_runs_outside_transaction_and_head_is_rechecked, B.test_repository_ports_share_stale_base_and_approval_contract, S.test_concurrent_auto_approvals_allow_one_save_from_the_same_head | U.test_stale_proposal_preserves_new_head와 실제 앞선 저장을 만드는 U.test_render_runs_outside_transaction_and_head_is_rechecked에서 패자의 버전·head 보존을 확인한다. B의 포트 계약과 S의 두 연결 경합 검증을 유지한다. |
| 승인·거절, 두 번째 검토, 승인 시 head 이동 | U.test_review_uses_clock_and_allows_rejecting_a_stale_draft, S.test_stale_draft_can_be_rejected_without_moving_the_approved_head, W.test_write_failure_atomicity | U.test_review_approval_records_the_clock_and_moves_head, U.test_stale_draft_can_only_be_rejected_and_cannot_be_reviewed_twice에서 결정과 상태를 확인한다. S.test_rejected_draft_persists_without_moving_either_head에서 새 연결로 거절 기록·본문·두 head를 확인한다. |
| 부적절한 입력 | U.test_rejects_missing_stale_identical_and_inconsistent_uploads_before_writing, U.test_review_uses_clock_and_allows_rejecting_a_stale_draft, R.test_write_path_legacy_roundtrip | U.test_proposal_rejects_invalid_input_before_writing, U.test_review_rejects_invalid_requests_without_mutation, U.test_save_rejects_invalid_editor_input_before_editing에서 오류와 상태 보존을 확인한다. R의 워크시트 입력 오류 브리지 응답과 웹 응답은 유지한다. |
| 실패 후 상태 보존과 재시도 | W.test_write_failure_atomicity, S.test_save_rollback_includes_object_and_version_and_can_retry, S.test_review_failure_rolls_back_the_decision_and_both_heads | 편집기 및 시계 실패는 U.test_editor_and_clock_failures_leave_state_unchanged에서 확인한다. W는 실제 편집 저장 중 객체 저장 실패와 같은 진입점 재시도를 확인한다. S는 실제 SQLite 트리거가 head 쓰기를 실패시켰을 때 객체·버전·검토 정보·두 head의 롤백과 재시도를 확인한다. |
| 호환 DB와 저장 형식 | R.test_write_path_legacy_roundtrip, V.test_legacy_status_read_then_interrupted_migration_and_retry, V.test_split_packs_legacy_sources_and_keeps_original_bytes, S.test_hwpx_proposal_reopens_in_its_original_format, `test_docx_editor_selection.DocxEditorSelectionTests.test_multiblock_font_and_size_bridge_save_and_reopen` | 같은 ID를 유지한다. R은 기준과 대상 트리가 서로 다를 때 기존 DB와 새 DB를 모두 비교한다. 같은 트리에서는 CLI·웹·브리지·MCP 경계를 한 번 재생한다. |
| 공개 진입점과 실제 변환기 | S.test_experimental_rust_snapshots_reopen_in_both_readers, S.test_failed_rust_process_falls_back_and_commits_a_readable_version, `test_desktop_review.DesktopReviewTests.test_workspace_policy_keeps_existing_drafts_reviewable`, `test_browser_workspace.BrowserWorkspaceTests.test_web_paste_follows_the_shared_policy_and_requires_the_current_head`, `test_browser_workspace.BrowserWorkspaceTests.test_web_approval_uses_the_same_head_when_desktop_review_is_off`, `test_mcp_document_tools.DocumentToolTests.test_move_via_mcp_saves_a_pending_draft_and_preserves_the_original` | 기존 ID를 유지한다. 설치 엔진 계약, DOCX/HWPX 편집기 픽셀·렌더링 및 출시 QA 파일도 그대로 유지한다. |

`tests/test_revision_boundaries.py`, `tests/benchmark_version_storage.py`, CI 스코프 및 출시 QA에는 변경이 필요하지 않았다. 새 계측 스크립트는 `test_*.py` 검색 범위 밖에 두었다.

CLI와 MCP의 오류 응답과 종료 코드는 기존 `test_engine_contract.EngineContractTests.test_invalid_input_and_missing_records_report_errors`가 별도로 다룬다.

## 결함 주입

후보와 동일한 모듈을 테스트 프로세스에 로드해 아래 한 가지 변경만 적용했다. 각 검증 뒤 수정 없는 별도 프로세스로 같은 ID를 실행했다.

| 변경 | 검출한 ID | 결과 |
| --- | --- | --- |
| `review`에서 승인 시 `move_head`를 생략 | U.test_review_approval_records_the_clock_and_moves_head | head 비교에서 `1 != 2`로 실패. 원래 모듈로 재실행해 통과. |
| `validate_proposal`의 동일 해시 검사를 생략 | U.test_save_identical_bytes_preserves_version_count_and_head | 중복 오류가 발생하지 않고, 버전 2가 추가된 상태 비교에서도 실패. 원래 모듈로 재실행해 통과. |

## 재현

Python 3.12와 프로젝트 의존성을 설치한 환경에서 실행한다. 전후 커밋에서 엔진 소스가 동일한지 확인하고 같은 Rust 실행 파일을 사용한다. `DOCVERS_PDF_EDITOR`에는 빌드하거나 패키지에서 꺼낸 `gitdoc-pdf`의 절대 경로를 지정한다.

```sh
before_sha=58b6a0387059214d3bd2e0ad3d741fa3d36f2706
after_sha=49762317ec4507cf113cc9de022066585958b56d
scratch=$(mktemp -d)
mkdir "$scratch/before" "$scratch/after" "$scratch/legacy"
git archive "$before_sha" | tar -x -C "$scratch/before"
git archive "$after_sha" | tar -x -C "$scratch/after"
git archive 40ceab042818a49660df336da42db479c327bb46 | tar -x -C "$scratch/legacy"

CARGO_TARGET_DIR="$scratch/cargo" \
  cargo build --locked --release --manifest-path engines/version-reader/Cargo.toml
export DOCVERS_PDF_EDITOR="$pdf_editor"
python -B tests/benchmark_revision_regressions.py "$scratch/before" "$scratch/after" \
  "$scratch/cargo/release/gitdoc-version-reader" "$scratch/logs" > "$scratch/results.jsonl"

GITDOC_REVISION_BASELINE="$scratch/legacy" GITDOC_CONTRACT_ENGINE="$scratch/after" \
  DOCVERS_DB="$scratch/compat.sqlite" PYTHONPATH=tests \
  python -B -m unittest -v test_revision_roundtrip
```

계측 스크립트가 각 표본에 새 작업 폴더와 DB를 할당한다. `-B`는 Python 바이트코드 쓰기를 끄며 각 호출은 별도 `unittest` 프로세스에서 실제 테스트를 실행한다. 각 표본은 준비 시간, 테스트 프로세스 전체 벽시계와 `unittest` 자체 시간을 기록한다. 첫 전후 표본 쌍은 별도 표시하고 이후 반복으로 p50·p95·최대를 계산한다. p95는 nearest-rank 값이다. 빌드와 검증 슬롯 대기는 테스트 프로세스의 계측 범위 밖이다.

## 측정 환경과 규칙·트랜잭션 결과

macOS 27.2.1 aarch64에서 Python 3.12.14, SQLite 3.53.1, Cargo 1.100.0을 사용했다. 별도 Cargo 빌드는 약 10분 뒤 호스트 부하로 중단하고 동일한 기빌드 Rust 도구를 전후에 사용했다. `gitdoc-version-reader` SHA-256은 `f1881a95279407c312483626f2bc43c893eb9b94e6958b69e4cb9df8c5e7ba35`, `gitdoc-pdf` SHA-256은 `8daf42cd30545a05dccfd8f791d9ca772a31aa793d32ce8a5f9b0c0c13b6a340`이다. LibreOfficeDev 26.8.0.0.alpha0는 별도의 렌더링 검사에서 사용을 시도했다. 소스 아카이브와 Python 환경은 계측 전에 준비했다. 표의 준비 시간은 표본별 격리 폴더 및 실행 환경을 설정한 시간이다. 계측 중 빌드와 검증 슬롯 대기는 각각 0초였다.

`--group rules --repeats 10`은 저장·버전·검토 결정 유스케이스와 SQLite 트랜잭션을 묶어 실행했다. B/C는 각각 기준과 후보이며, 반올림 전 원시 결과와 전체 로그는 아래 재실행 명령이 생성한다. 기준은 매회 14개, 후보는 매회 21개가 통과했으며 실패와 스킵은 모두 0개였다.

| 실행 | B 준비 (s) | C 준비 (s) | B 프로세스 (s) | C 프로세스 (s) | B unittest (s) | C unittest (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 최초 | 0.001290 | 0.000629 | 15.740635 | 17.539833 | 8.790000 | 10.679000 |
| 1 | 0.000959 | 0.001212 | 20.650159 | 13.004563 | 14.371000 | 8.674000 |
| 2 | 0.000936 | 0.001267 | 12.582904 | 18.832437 | 8.444000 | 12.315000 |
| 3 | 0.000438 | 0.000734 | 19.225754 | 13.873254 | 10.712000 | 8.478000 |
| 4 | 0.000713 | 0.000768 | 14.807870 | 12.642545 | 9.574000 | 7.659000 |
| 5 | 0.000665 | 0.001489 | 19.388967 | 16.610143 | 12.284000 | 11.249000 |
| 6 | 0.000686 | 0.000839 | 17.360029 | 18.462938 | 10.912000 | 12.362000 |
| 7 | 0.000707 | 0.000678 | 15.364527 | 10.566929 | 11.172000 | 6.511000 |
| 8 | 0.000422 | 0.000690 | 15.726402 | 20.675574 | 7.787000 | 13.794000 |
| 9 | 0.001818 | 0.000791 | 16.233029 | 21.419116 | 9.753000 | 14.313000 |
| 10 | 0.000680 | 0.000829 | 9.004465 | 9.238521 | 6.036000 | 6.260000 |

| 지표 | 기준 (s) | 후보 (s) | 절감 (s) | 절감률 |
| --- | ---: | ---: | ---: | ---: |
| 프로세스 p50 | 15.980 | 15.242 | +0.738 | +4.62% |
| 프로세스 p95 | 20.650 | 21.419 | -0.769 | -3.72% |
| 프로세스 최대 | 20.650 | 21.419 | -0.769 | -3.72% |
| unittest p50 | 10.232 | 9.962 | +0.271 | +2.65% |
| unittest p95 | 14.371 | 14.313 | +0.058 | +0.40% |
| unittest 최대 | 14.371 | 14.313 | +0.058 | +0.40% |

이 표본 수에서 nearest-rank p95와 최대는 같다. 반복 중 호스트 부하가 높았고 프로세스 p95는 증가했다. 중앙값은 이 표본에서의 차이이며 다른 기기나 CI에서 같은 차이를 보장하지 않는다.

```sh
python -B tests/benchmark_revision_regressions.py "$scratch/before" "$scratch/after" \
  "$scratch/cargo/release/gitdoc-version-reader" "$scratch/rules-logs" \
  --group rules --repeats 10 > "$scratch/rules.jsonl"
```

## 후보 검증

- 유스케이스, SQLite, 구조·CI 스코프, 레거시 SQLite 마이그레이션·분리, DOCX/HWPX 저장·재열기, 웹·데스크톱·MCP 및 CLI/MCP 오류 계약을 합친 51개가 통과했다. 실패와 스킵은 0개였다.
- `GITDOC_REVISION_BASELINE`을 `40ceab0` 아카이브에 연결한 `test_revision_roundtrip`이 438.515초에 통과했다. 기준 클라이언트 재생, 기존 DB의 후보 클라이언트 재생, 후보의 새 DB 재생 결과를 비교했다.
- `python -B -m unittest discover -s qa/release -p 'test_*.py'`의 21개가 통과했다.
- `DOCVERS_QA_RENDER_WORD=1`의 DOCX 렌더링 검사는 중첩 `sandbox-exec`가 종료 코드 71을 반환해 시각 결과를 확인하지 못했다. 실제 파일을 저장하고 다시 연 DOCX 브리지 및 DOCX MCP 케이스는 통과했다.

## 전체 동작 묶음

`--group all`은 앞의 규칙·트랜잭션에 CLI·브리지·웹·MCP 재생, 데스크톱·웹 검토 정책, DOCX 저장·재열기와 SQLite 레거시 마이그레이션을 더한다. 기준 21개와 후보 28개가 최초 및 각 10회 반복에서 모두 통과했다. 각 실행의 실패와 스킵은 0개였다. 빌드된 PDF 도구를 지정하지 않은 첫 계측 시도는 300초 제한에 도달했다. 두 트리에 같은 기빌드 PDF 도구를 지정해 아래 표본을 다시 수집했다.

| 실행 | B 준비 (s) | C 준비 (s) | B 프로세스 (s) | C 프로세스 (s) | B unittest (s) | C unittest (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 최초 | 0.002196 | 0.000588 | 282.125717 | 57.677169 | 265.431000 | 55.929000 |
| 1 | 0.000928 | 0.000487 | 70.163738 | 16.868104 | 67.815000 | 15.641000 |
| 2 | 0.000497 | 0.000723 | 51.038366 | 21.579682 | 49.875000 | 20.093000 |
| 3 | 0.000733 | 0.002271 | 53.785608 | 21.316526 | 52.152000 | 19.766000 |
| 4 | 0.000778 | 0.000561 | 66.525566 | 17.917183 | 64.773000 | 16.688000 |
| 5 | 0.000416 | 0.000381 | 56.177096 | 11.034941 | 55.152000 | 10.304000 |
| 6 | 0.000389 | 0.000349 | 31.719110 | 12.228286 | 30.872000 | 11.321000 |
| 7 | 0.000317 | 0.000327 | 34.285358 | 11.511011 | 33.400000 | 10.674000 |
| 8 | 0.000314 | 0.000770 | 56.975971 | 23.242708 | 55.951000 | 21.355000 |
| 9 | 0.000396 | 0.000454 | 75.892887 | 14.322590 | 74.680000 | 13.440000 |
| 10 | 0.000340 | 0.000292 | 27.292717 | 10.366945 | 26.500000 | 9.533000 |

| 지표 | 기준 (s) | 후보 (s) | 절감 (s) | 절감률 |
| --- | ---: | ---: | ---: | ---: |
| 프로세스 p50 | 54.981 | 15.595 | +39.386 | +71.64% |
| 프로세스 p95 | 75.893 | 23.243 | +52.650 | +69.37% |
| 프로세스 최대 | 75.893 | 23.243 | +52.650 | +69.37% |
| unittest p50 | 53.652 | 14.540 | +39.111 | +72.90% |
| unittest p95 | 74.680 | 21.355 | +53.325 | +71.40% |
| unittest 최대 | 74.680 | 21.355 | +53.325 | +71.40% |

최초 쌍은 높은 호스트 부하가 낮아지던 구간에 실행돼 통계에서 따로 표시했다. 추가 실행은 두 스냅샷과 두 Rust 바이너리를 그대로 사용했다. 같은 트리를 재생하는 기본 경로의 CLI·브리지·웹·MCP 왕복은 세 차례에서 한 차례로 줄었다. 서로 다른 트리를 지정하는 레거시 DB 검사는 세 차례 재생을 유지한다.

## 사전 검사 후 재검증

- 기준 `58b6a03`에서 DOCX 렌더링 브리지의 `soffice` 탐색 실패를 재현했다. 브리지는 합성 문서 전용 홈에서 실행되므로 부모 테스트가 확인한 실행 파일을 자식 환경에 전달한다. 직접 렌더링 옵션은 아키텍처 전환 후 변환기 프로세스를 실행하는 `external_tools`에 적용한다. 실제 LibreOffice 렌더링과 브리지 저장·재열기를 포함한 `test_docx_commands` 10개가 310.245초에 통과했다.
- 한글 상주 편집기는 편집 내역을 렌더러에 유지하다가 저장 시 바이트를 내보낸다. 문단 나누기 검사는 저장 경로와 같은 `final_data()`로 각 단계의 본문·구조를 확인한다. HWP 셀 편집 실패 검사는 같은 시점의 바이트와 편집 이력 위치·길이를 비교한다. 재시도는 호환 편집기가 반환한 새 렌더링 키와 표 주소를 사용하며 첫 셀이 그대로인지 확인한다.
- 저장·검토 유스케이스, SQLite, 구조와 CI 범위, 대표 DOCX/HWPX 저장·재열기, 데스크톱·웹·MCP 공개 경계를 포함한 52개와 출시 QA 21개가 통과했다. 별도 레거시 DB 왕복 1개가 122.406초에 통과했다. 두 결함 주입은 각각 기존 단언에서 실패했고 복원 후 해당 테스트가 각각 통과했다.
- 실제 rhwp 0.9.0의 호환 경로에서 HWP와 HWPX의 문단 나누기·저장·재열기가 기준과 후보에서 통과했다. 후보와 동일한 엔진 소스로 빌드한 상주 워커(SHA-256 `6933ccf28cb948edb090a22a644fca85152f0ab5eebcd41dc1a94d3be88bd168`)를 연결했을 때 `test_hangul_continuous_pages` 3개가 7.249초에 통과했다. 여기에는 손상된 미리보기 거부, 편집 재시도, 저장·재열기가 포함된다.
- 같은 워커와 수정한 테스트를 기준 제품과 후보 제품에 각각 연결했다. 두 트리 모두 `test_hangul_paragraph_break.DesktopParagraphBreakTests.test_enter_saves_and_reopens_two_paragraphs_in_hwp_and_hwpx`에서 문단 나누기 실행 취소 응답의 `selected`와 `hangul_selection`이 HWP·HWPX 모두 누락됐다. 두 형식 모두 본문 복원, 다시 실행, 저장·재열기 단언은 통과했다. 선택 단언을 하위 검사로 유지해 이후 저장 검사를 실행했다. 마지막 재검증에서 후보의 한글 검사 8개 중 이 케이스만 실패했고 기준 단독 실행에서도 같은 두 하위 검사가 실패했다. 상주 편집 경로의 선택 복원은 별도 제품 수정이 필요한 선행 배포 검사다.
- 마지막 워크트리에서 규칙·SQLite·구조·왕복 검사 28개와 출시 QA 21개를 다시 통과했다. 승인 head 갱신 생략과 동일 바이트 검사 생략도 다시 적용해 실패를 확인했고, 복원 후 각 테스트가 통과했다.

```sh
GITDOC_DOCX_TEST_DIRECT_RENDER=1 DOCVERS_DB="$scratch/docx.sqlite" PYTHONPATH=tests \
  python -B -m unittest -v test_docx_commands

DOCVERS_RHWP="$rhwp" DOCVERS_NATIVE_HANGUL_WORKER="$native_worker" \
  DOCVERS_DB="$scratch/hangul.sqlite" PYTHONPATH=tests \
  python -B -c 'import preview, unittest; from gitdoc.adapters.documents import external_tools; external_tools.converter_args = lambda args, macos_socket=None: args; unittest.main(module=None)' \
  -v test_hangul_continuous_pages test_hangul_paragraph_break
```

위 직접 변환기 호출은 중첩 샌드박스를 만들 수 없는 이 테스트 환경에서 합성 입력에 사용했다. 위 명령의 `PYTHONPATH`에 작업 트리의 절대 `tests` 경로를 지정하고 기준 아카이브에서 실행하면 동일한 테스트가 기준 제품에 연결된다.

### 고정 SHA에서 추가 계측

위 두 SHA의 소스 아카이브를 새로 풀고 Python 3.12.14, SQLite 3.53.1, 같은 기빌드 Rust 도구로 다시 실행했다. 이번 Rust 리더 SHA-256은 `034fb5f58a19b070d7c1fea742d0651aaed20fe20e9880dcb0b4e30349e85cc8`이며 PDF 도구는 앞선 측정과 같다. 표본별 준비와 실행을 분리했고 빌드와 검증 슬롯 대기는 각각 0초였다. 최초 쌍과 반복 쌍은 위 재현 명령으로 생성한다.

규칙·트랜잭션 묶음은 전후 각 10회 반복했다. 최초와 반복에서 기준 14개, 후보 21개가 매회 통과했고 실패와 스킵은 0개였다.

| 실행 | B 준비 (s) | C 준비 (s) | B 프로세스 (s) | C 프로세스 (s) | B unittest (s) | C unittest (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 최초 | 0.000772 | 0.000762 | 3.968826 | 4.260828 | 2.894000 | 3.267000 |
| 1 | 0.000729 | 0.000666 | 3.917464 | 4.706638 | 3.069000 | 3.717000 |
| 2 | 0.000640 | 0.000619 | 3.896412 | 4.277815 | 2.876000 | 3.237000 |
| 3 | 0.000609 | 0.000651 | 3.127910 | 3.837077 | 2.358000 | 3.073000 |
| 4 | 0.000448 | 0.000731 | 3.021736 | 3.850042 | 2.082000 | 3.068000 |
| 5 | 0.000669 | 0.000611 | 3.007437 | 3.372390 | 2.330000 | 2.611000 |
| 6 | 0.000688 | 0.000468 | 3.024365 | 3.635242 | 2.290000 | 2.876000 |
| 7 | 0.000633 | 0.000676 | 2.972337 | 3.143936 | 2.241000 | 2.460000 |
| 8 | 0.000695 | 0.000637 | 2.676409 | 3.306650 | 2.035000 | 2.579000 |
| 9 | 0.000605 | 0.000431 | 2.837166 | 2.249420 | 2.171000 | 1.702000 |
| 10 | 0.000646 | 0.000588 | 1.966865 | 2.013587 | 1.488000 | 1.532000 |

| 지표 | 기준 (s) | 후보 (s) | 절감 (s) | 절감률 |
| --- | ---: | ---: | ---: | ---: |
| 프로세스 p50 | 3.015 | 3.504 | -0.489 | -16.23% |
| 프로세스 p95 | 3.917 | 4.707 | -0.789 | -20.15% |
| 프로세스 최대 | 3.917 | 4.707 | -0.789 | -20.15% |
| unittest p50 | 2.266 | 2.744 | -0.478 | -21.10% |
| unittest p95 | 3.069 | 3.717 | -0.648 | -21.11% |
| unittest 최대 | 3.069 | 3.717 | -0.648 | -21.11% |

전체 묶음의 추가 확인에서는 최초 쌍의 프로세스 시간이 129.170090초에서 45.101346초, unittest 시간이 124.516000초에서 42.956000초로 바뀌었다. 준비 시간은 각각 0.000885초와 0.000633초였다. 기준 21개와 후보 28개가 통과했고 스킵은 0개였다. 전체 묶음의 반복 통계는 위의 완료된 10회 표를 사용한다. 추가 확인은 병행 검증 부하가 있던 최초 쌍을 확인한 뒤 반복을 중단했다.

이 작업 호스트에서 수집한 추가 검증 원자료는 `/private/tmp/gitdoc-revision-recheck.LqDgzn/`에 있다. `rules.jsonl`과 `rules-logs/`에는 규칙·트랜잭션 10회 반복을, `benchmark.jsonl`과 `benchmark-logs/`에는 전체 묶음 최초 쌍을 기록했다. 같은 경로의 `*-mutated.log`, `*-restored.log`, `docx.log`, `compat.log`에 결함 주입과 경계 검증 출력이 있다.

### 배포 전 한글 검사

후보 `432825f2d2d549956802d56ca7d88df10e6c26db`의 전체 Python 검사 2/4는 113개를 시작했다. HWP·HWPX에서 같은 실행 취소 커서 단언이 실패했다. 합성 문서로 추적한 결과, 문단 나누기 뒤 첫 상주 입력이 이전 `bytes` 이력 항목을 `ResidentRevision`으로 바꾸고 기존 항목의 객체 ID에 연결된 커서 상태가 남았다. 실행 취소로 본문은 복원됐지만 커서 상태를 찾을 수 없었다. 기준 제품과 후보 제품의 재현 로그, 호환 경로 통과 로그, 이력 추적은 `/private/tmp/gitdoc-revision-followup.fNHeQS/`에 있다.

Rust 리더를 연결해 저장·검토·SQLite·구조·DOCX/HWPX 왕복 29개를 스킵 없이 통과했다. 마지막 인계 검증에서 구조·CI 스코프 20개와 출시 QA 21개가 통과했다. 두 결함 주입을 다시 실행해 해당 단언의 실패와 복원 후 통과를 확인했다.

제품 수정 담당자가 별도 후보에서 이력 항목 교체 시 커서 상태를 이전하는 방향을 확인했다. 수정 후보와 재검증 결과는 대기 중이다. 배포 전에는 해당 제품 수정과 함께 HWP·HWPX 상주 경로의 실행 취소 커서 단언 및 전체 Python 검사를 다시 확인해야 한다.

### 최종 후보 SHA 계측

위 재현 명령에서 `after_sha`를 `432825f2d2d549956802d56ca7d88df10e6c26db`로 지정하고 `--group all --repeats 10`을 실행했다. 기준 SHA는 `58b6a0387059214d3bd2e0ad3d741fa3d36f2706`이다. 두 SHA의 소스 아카이브를 읽어 실행했다. 이 절은 테스트 소스 변경 없이 인계 보고서에 추가했다.

Python 3.12.14, SQLite 3.53.1, macOS 27.2.1 arm64, Cargo 1.100.0을 사용했다. 두 스냅샷에 동일한 기빌드 Rust 리더와 PDF 도구를 지정했다. 바이너리 SHA-256은 위 고정 SHA 추가 계측과 같다. 빌드·검증 슬롯 대기는 각각 0초였다. 기준 21개와 후보 28개가 첫 실행과 완료된 반복에서 매번 통과했다. 완료된 쌍의 실패와 스킵은 모두 0개였다.

| 실행 | B 준비 (s) | C 준비 (s) | B 프로세스 (s) | C 프로세스 (s) | B unittest (s) | C unittest (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 최초 | 0.000436 | 0.000267 | 30.093364 | 12.782390 | 29.321000 | 11.805000 |
| 1 | 0.000308 | 0.000270 | 73.084369 | 12.475916 | 71.881000 | 11.580000 |
| 2 | 0.000291 | 0.000260 | 32.358205 | 11.552036 | 31.351000 | 10.631000 |
| 3 | 0.000262 | 0.000312 | 42.043666 | 11.503868 | 41.143000 | 10.715000 |
| 4 | 0.000273 | 0.000336 | 39.682779 | 12.412292 | 38.803000 | 11.592000 |
| 5 | 0.000269 | 0.000836 | 43.323889 | 20.436945 | 41.772000 | 17.601000 |
| 6 | 0.000403 | 0.000501 | 83.103674 | 20.299095 | 81.927000 | 18.681000 |
| 7 | 0.000441 | 0.000645 | 93.841857 | 22.694673 | 92.372000 | 20.859000 |
| 8 | 0.001127 | 0.001350 | 342.836140 | 64.593167 | 339.738000 | 59.599000 |
| 9 | 0.000767 | 0.000738 | 54.910324 | 29.066738 | 52.281000 | 26.134000 |
| 10 | 0.001170 | 0.000505 | 52.505368 | 17.717433 | 49.814000 | 16.383000 |

| 지표 | 기준 (s) | 후보 (s) | 절감 (s) | 절감률 |
| --- | ---: | ---: | ---: | ---: |
| 프로세스 p50 | 53.708 | 19.008 | +34.700 | +64.61% |
| 프로세스 p95 | 342.836 | 64.593 | +278.243 | +81.16% |
| 프로세스 최대 | 342.836 | 64.593 | +278.243 | +81.16% |
| unittest p50 | 51.047 | 16.992 | +34.056 | +66.71% |
| unittest p95 | 339.738 | 59.599 | +280.139 | +82.46% |
| unittest 최대 | 339.738 | 59.599 | +280.139 | +82.46% |

원자료는 `/private/tmp/gitdoc-revision-final.2vPc26/results.jsonl`과 같은 폴더의 `logs/`에 있다. `source-shas.txt`의 첫 행은 기준, 두 번째 행은 후보 SHA다. `tools.sha256`과 `platform.txt`에 바이너리 해시와 도구 환경을, `structure.log`, `release.log`, `*-mutated.log`, `*-restored.log`에 인계 검증 출력을 남겼다.

8회차의 기준 실행이 p95와 최대를 결정했다. 해당 구간에서 호스트 부하가 높았고, 완료한 표본 전부를 통계에 포함했다. 다른 호스트의 CI 소요 시간을 추정할 때에는 각 검증 환경에서 다시 계측해야 한다.
