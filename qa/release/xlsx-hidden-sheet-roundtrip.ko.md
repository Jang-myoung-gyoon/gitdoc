# 숨김 시트와 XLSM 왕복 검증

GitDoc 기준 `8a0f395145fe9b3fef2562d6cae93067bec43ccf`. 작업 2의 후보 `36ad64f3649404d69ead382929f4cea322c21af4`에서 `rust_sheet_scope`, `worksheet_pilot_edit_history_save_and_reopen`과 출시 QA 기록을 확인했다. 후보의 판정 함수를 같은 합성 원본에 적용했다. 단일 시트의 기본 XLSX는 후보가 선택됐고, 다중·숨김 시트 XLSX와 XLSM은 모두 기존 형식별 경로로 판정됐다. GitDoc은 이 두 조합을 기존 ZIP/XML 셀 편집과 같은 확장자 내보내기로 처리한다.

현재 기준의 데스크톱 셀 편집기에 다시 실행을 연결했다. 작업 2 후보도 편집 이력을 수정하므로 통합 빌드에서는 후보의 확정 미리보기 갱신을 포함해 Undo/Redo 왕복을 다시 확인해야 한다.

## 보존과 활성 콘텐츠 확인

- `Inputs!A1`의 초기값은 `3`, 편집값은 `7`이다. `B1`은 `Hidden`, `VeryHidden`, `Protected`의 `A1`을 참조한다. 브리지 편집·저장·내보내기·재등록 및 웹 시트 조회에서 `Inputs`와 `Protected` 탭만 반환됐다. 브리지의 보호 시트 변경 요청은 같은 배치의 정상 셀 변경과 함께 거절됐다.
- 두 형식 모두 ZIP 검사, ZIP 항목 집합, 숨김 상태·내용·시트 관계와 보호 시트의 원본 파트 바이트를 대조했다. 편집 시트는 `A1` 값만 변경됐고 `B1` 수식은 유지됐다. 저장된 XLSM의 VBA 파트 원본 바이트, 통합 문서 관계 및 콘텐츠 형식은 각각 일치했다.
- 셀 편집 경로는 XLSM을 ZIP/XML에서 읽고 대상 셀을 기록한다. 브리지 회귀 테스트에서 열기·편집·저장·재열기 동안 미리보기 및 내보내기용 Office 변환 호출은 0회였다. XLSM 인쇄 미리보기가 별도 변환 프로세스를 시작할 때는 전용 프로필에 `MacroSecurityLevel=3`, `DisableMacrosExecution=true`, `DisableActiveContent=true`가 전달되는 것을 변환기 대역으로 확인했다.
- VBA 파트는 바이트 보존을 검증하는 합성 데이터다. 실행 가능한 VBA 프로젝트의 양성 대조군과 실행 관찰은 미검증이다. macOS에서 인쇄 변환에 필요한 중첩 `sandbox-exec`가 종료 코드 71과 `sandbox_apply: Operation not permitted`를 반환했다. Windows·Linux 설치본과 macOS 실제 창의 OS 키 입력도 미검증이다.

| 환경·진입점 | XLSX | XLSM |
| --- | --- | --- |
| macOS 오프스크린 데스크톱 편집기 | 편집·Undo/Redo·저장·재열기 통과. 내보낸 패키지는 `Inputs!A1`만 변경 | 편집·Undo/Redo·저장·재열기 통과. `Inputs!A1` 변경 및 VBA 패키지 보존 확인 |
| macOS 데스크톱 JSON 브리지 | 숨김·보호 시트의 직접 OOXML 왕복 통과 | 직접 OOXML 왕복과 VBA·관계·콘텐츠 형식 보존 통과. 실행 가능한 VBA 관찰 미검증 |
| macOS Flask 테스트 클라이언트 | 저장 전후 시트 조회에서 숨김 탭 제외 통과 | 저장 전후 시트 조회에서 숨김 탭 제외 통과 |
| macOS 인쇄 미리보기 | 변환 미검증 | 매크로 차단 프로필 검사 통과. 실제 변환·실행 미검증 |
| Windows·Linux | 미검증 | 미검증 |

오프스크린 시험에서 내보낸 XLSM의 `xl/vbaProject.bin` SHA-256은 원본과 같은 `1837797a088eb62f156d31fbde5be84a7409e6060fcfb43c449312460f515963`이었다. 두 포맷 모두 대상 시트를 제외한 모든 파트가 바이트 단위로 일치했다.

## 재현

저장소 루트에서 개발 의존성이 설치된 Python과 macOS Rust 도구를 사용한다. 네이티브 테스트는 오프스크린 OpenGL에 실제 편집 화면을 그리고 별도 Python 브리지를 호출한다.

```sh
python -m unittest discover -s tests -p test_worksheet_desktop.py -k ooxml
python -m unittest discover -s tests -p test_worksheet_desktop.py -k xlsm
cargo test --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop worksheet::tests
qa_dir=$(mktemp -d)
PYTHONPATH=tests python - "$qa_dir" <<'PY'
from pathlib import Path
import sys
from test_worksheet_desktop import preservation_fixture

folder = Path(sys.argv[1])
for extension in ("xlsx", "xlsm"):
    (folder / f"source.{extension}").write_bytes(preservation_fixture(extension))
PY
DOCVERS_DB="$qa_dir/synthetic.sqlite3" DOCVERS_PYTHON="$(command -v python)" \
  cargo test --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop \
  worksheet_preservation_edit_history_save_and_reopen -- --ignored --nocapture
```

작업 2와 같은 구간으로 입력→초안, 입력→확정, 저장→재열기를 기록한다. 마지막 구간은 같은 확장자 내보내기와 재등록, 재열기 프레임의 픽셀 읽기를 포함한다. 작업 2 기록에는 수치 합격선이 없어 지연 통과 여부는 미판정이다. 두 표본 모두 후보 경로의 적용 조건에서 제외되어 Rust 경로의 사용자 입력 지연은 해당 없음이다.

macOS 27.2.1 ARM64, Apple Software Renderer, 1280×860의 기존 경로에서 각 형식 6회가 통과했다. 통계는 작업 2와 같은 p50(중앙값) / p95(올림 순위) / 최대이며 단위는 ms다. XLSM 첫 표본은 XLSX에 이어 같은 프로세스에서 실행해 렌더러와 글꼴 캐시를 공유했다.

| 형식 | 표본 | 횟수 | 입력 → 초안 | 입력 → 확정 | 저장 → 재열기 |
| --- | --- | ---: | ---: | ---: | ---: |
| XLSX | 첫 표본 | 1 | 332.4 / 332.4 / 332.4 | 1262.5 / 1262.5 / 1262.5 | 1085.5 / 1085.5 / 1085.5 |
| XLSX | 재사용 | 5 | 545.4 / 914.0 / 914.0 | 2341.0 / 2771.8 / 2771.8 | 1718.4 / 1804.0 / 1804.0 |
| XLSM | 첫 표본 | 1 | 268.7 / 268.7 / 268.7 | 818.6 / 818.6 / 818.6 | 722.1 / 722.1 / 722.1 |
| XLSM | 재사용 | 5 | 259.7 / 386.6 / 386.6 | 795.8 / 1110.3 / 1110.3 | 732.0 / 1778.5 / 1778.5 |

## 최신 main 통합 재검증

배정 워크트리의 초기 HEAD와 로컬 `origin/main`은 모두 `d81ef1c1b92e51b68c652570c020bc498019d84b`였다. 로컬 `main`의 `cb6ce064dacafa615f6e6655b421199b5b31745d`는 이 기준의 조상이다. 복구 참조 `refs/gitdoc/recovery/d524f3c9-6f73-5bb1-b983-f97e7004b6cf`는 후보 `625056284d64f411a3b69cb4bfe5af8822d7a182`와 일치했다. 통합 시 최신 XLSX 파일럿과 실행 취소·다시 실행의 미리보기 갱신을 유지하고, OOXML 뷰와 편집기에서 숨김 탭을 제외하는 동작을 반영했다.

합성 파일과 격리 SQLite에서 검사했다. Python 워크시트 검사 9개, 출시 카탈로그 검사 3개, 네이티브 워크시트 회귀 4개가 통과했다. 네이티브 회귀는 개발 프로필과 GitDoc 크레이트 최적화를 끈 프로필에서 각각 통과했다.

```sh
python -B -m unittest discover -v -s tests -p test_worksheet_desktop.py \
  -k ooxml -k xlsm -k pilot -k plain_sheet -k native_batch -k csv_and_tsv
python -B -m unittest discover -s qa/release -p test_catalog.py
cargo test --offline --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop worksheet::tests
```

macOS Apple Software Renderer의 오프스크린 검사에서 XLSX와 XLSM을 각 6회 렌더링하고, 편집·실행 취소·다시 실행·저장·재열기를 확인했다. 재열기 화면에는 `Inputs`와 `Protected` 탭만 표시됐다. 두 형식 모두 원본과 내보낸 ZIP의 CRC, 파트 목록 및 시트별 숨김 상태를 대조했다. `Inputs!A1`만 `3`에서 `7`로 바뀌었고 다른 파트는 바이트 단위로 일치했다. XLSM의 `xl/vbaProject.bin` SHA-256은 저장 전후 모두 `1837797a088eb62f156d31fbde5be84a7409e6060fcfb43c449312460f515963`이었다.

기본 단일 시트 XLSX의 기존 파일럿 회귀도 두 모드에서 각각 1회 통과했다. `office_oxide` 모드에서 확정 미리보기 응답이 1회 있었고, 기존 경로 모드에서는 0회였다. 아래에서 `preservation_dir`은 위에서 만든 두 형식의 합성 파일이 있는 폴더다. `pilot_dir`과 `fallback_dir`의 `source.xlsx`는 각각 `plain_workbook().to_bytes()`로 생성했다.

```sh
export DOCVERS_PYTHON="$(command -v python)"
DOCVERS_DB="$preservation_dir/synthetic.sqlite3" DOCVERS_XLSX_RUST_CELLS=1 \
  cargo test --offline --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop \
  worksheet_preservation_edit_history_save_and_reopen -- --ignored --nocapture
DOCVERS_DB="$pilot_dir/synthetic.sqlite3" DOCVERS_XLSX_RUST_CELLS=1 GITDOC_QA_XLSX_BACKEND=office_oxide \
  cargo test --offline --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop \
  worksheet_pilot_edit_history_save_and_reopen -- --ignored --nocapture
DOCVERS_DB="$fallback_dir/synthetic.sqlite3" DOCVERS_XLSX_RUST_CELLS=0 GITDOC_QA_XLSX_BACKEND=fallback \
  cargo test --offline --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop \
  worksheet_pilot_edit_history_save_and_reopen -- --ignored --nocapture
```

전체 Python 테스트는 재실행하지 않았다. 실행 가능한 VBA와 설치형 앱의 OS 키 입력은 별도 검증 범위다. GitHub 필수 검사와 배포는 그래프의 기존 인계에서 진행한다.
