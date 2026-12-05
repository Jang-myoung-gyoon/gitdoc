# DOCX 확정 프레임 계측과 LibreOffice 기준선

DOCX를 열고 편집해 화면에 프레임이 나타날 때까지의 요청을 추적하는 방법과 기준선 기록 양식이다. 목표는 **편집 입력 → 정확한 레이아웃의 확정 프레임 표시 p50 ≤ 300ms, p95 ≤ 500ms**이다.

## 요청 경로와 이벤트

Python 브리지는 `render_trace.py`로 이벤트를 기록한다. 요청 ID, 이벤트 이름, 소요 시간(ms), 종료 시각(epoch ms)과 확장자·캐시 적중·래스터 백엔드·편집 버전(문서 SHA-256 앞 12자) 같은 스칼라 값만 남기며 경로·본문·문서 바이트는 기록하지 않는다. `GITDOC_RENDER_TRACE=<파일>`을 지정하면 Python 브리지와 데스크톱 셸이 같은 JSONL 파일에 이벤트를 추가한다.

| 순서 | 이벤트 | 프로세스 | 구간 |
|---|---|---|---|
| 1 | `draft_input` → `draft_next_frame` | 셸 | 입력을 처리한 프레임 → 다음 프레임 시작. 초안은 입력 프레임에서 로컬로 그려지므로 초안 표시의 관측 가능한 상한이다. OS 입력 대기열 지연은 포함하지 않는다. |
| 2 | `deck_open` / `deck_page` / `deck_save` | 브리지 | 제품 진입점 요청 전체. 같은 요청 ID 아래 3–7번 이벤트가 묶인다. |
| 3 | `edit_apply` | 브리지 | 편집 내용을 DOCX 패키지에 반영 |
| 4 | `convert` | 브리지 | LibreOffice 한 번 실행. **프로세스 시작+문서 로드+조판+PDF 내보내기 합산**(`covers` 필드). 한 요청에 여러 번 나오면 개체 위치 확인·표 셀 탐색용 추가 변환이다. |
| 5 | `pdf_ready` | 브리지 | PDF 캐시 확인부터 PDF 생성 완료까지. `cache_hit`으로 초기/재사용을 구분한다. **PDF 생성 완료 시점**이다. |
| 6 | `raster` / `raster_ready` | 브리지 | PNG 래스터. 새로 래스터링하면 `raster.backend`가 `pdfium`(운영)인지 `pdftoppm`(폴백)인지와 폴백 사유를 남긴다. PNG 캐시를 재사용하면 `raster_ready.cache_hit`를 기록한다. |
| 7 | `frame_ready` | 브리지 | 해당 편집 버전의 PDF·레이아웃 분석·래스터를 포함한 확정 프레임 PNG 준비 완료 |
| 8 | `shell_reply`, `shell_decode` | 셸 | 브리지 왕복, 프레임 디코드 또는 기존 이미지 재사용 |
| 9 | `shell_texture_queued` → `shell_next_frame` | 셸 | egui 텍스처 등록 또는 재사용 → 다음 프레임 시작. 이 구간은 **화면 표시의 관측 가능한 상한**이다. GPU 업로드와 표시를 따로 나누지 못해 합산한다. |

입력 → 확정 프레임 표시 = `deck_page` 시작(= `shell_reply` 종료 시각 − `shell_reply.ms`)부터 `shell_next_frame` 종료 시각까지. PDF 생성 완료(`pdf_ready`)와 화면 표시(`shell_next_frame`)는 별도 이벤트이다.

## 헤드리스 기준선 실행

```sh
python qa/perf/docx_confirmed_frame.py --samples 20 --output /tmp/gitdoc-docx-frame.json
```

- 빌드·문서·폰트 고정: 결과의 `environment`에 커밋, 작업 트리 변경 여부, soffice·pdftoppm·pypdfium2 버전, 폰트 정책 키를 기록하고, 각 조합에 합성 문서의 SHA-256을 남긴다. 합성 DOCX는 결정적으로 생성한다(작은 문서 1쪽, 다중 페이지 12쪽, 쪽마다 6문단).
- 조합: 문서(small, multi) × 캐시(initial: 표본마다 빈 PDF·래스터 캐시, reused: 같은 열기·편집·저장 순서를 같은 캐시에서 먼저 실행) × 백엔드(operating: PDFium, fallback: PDFium 실패를 강제해 실제 pdftoppm 폴백 경로 실행) = 8개.
- 표본마다 열기 → 문단 하나 편집 → 저장 → 저장본 재열기를 실행하고, 단계별로 표본 수·p50·p95(최근접 순위)·최대, 요청 수, 변환 횟수(합계·요청당 p50·최대), PDF 캐시 적중 수, 래스터 백엔드별 횟수를 보고한다.
- LibreOffice 분해: `office_startup_ms`는 새 프로필로 `--terminate_after_init`만 실행한 프로세스 시작 시간이다. 각 조합의 `load_layout_export_estimated_ms`는 `convert` p50에서 이 값을 뺀 추정치로, 측정 구간이 아니라 합산 범위의 추정이다. 문서 로드·조판·PDF 내보내기는 한 번의 변환 안에서 분리할 수 없다.
- 헤드리스 하네스는 셸이 없어 초안 프레임과 GPU 반영을 관측하지 않는다. 확정 프레임은 PNG 준비와 RGBA 디코드(셸 디코드와 같은 작업)까지 재며, 이는 화면 표시 시간의 하한이다. 판정은 하한만으로도 목표를 넘으면 `fail`, 목표 이내면 `undetermined-display-not-observed`로 남긴다.

## 앱 내 계측

1. 위와 같은 커밋으로 데스크톱 앱을 빌드하고 `GITDOC_RENDER_TRACE=/tmp/gitdoc-trace.jsonl`을 지정해 테스트 인스턴스를 실행한다.
2. 하네스가 만든 것과 같은 합성 DOCX를 격리된 테스트 데이터베이스에 등록해 열고 편집·저장·재열기를 반복한다.
3. 요청 ID와 편집 버전으로 셸·브리지 이벤트를 묶어 입력 → 확정 프레임 표시를 계산하고, 하네스 결과와 같은 표에 표시 시점을 채운다.

## 기준선 결과

기준 커밋 `aa62bb6` 이후 이 계측을 추가한 커밋에서 측정한다. 아래 표는 하네스 출력의 `combinations[].phases.confirmed`를 옮겨 적는 칸이다. **현재는 실측 전이다.**

| 문서 | 캐시 | 백엔드 | n | 확정 프레임 준비 p50/p95/최대 (ms) | PDF 생성 p50 | 변환/요청 | 화면 표시 p50/p95 | 판정 |
|---|---|---|---|---|---|---|---|---|
| small | initial | operating | – | – | – | – | 미관측 | 실측 전 |
| small | initial | fallback | – | – | – | – | 미관측 | 실측 전 |
| small | reused | operating | – | – | – | – | 미관측 | 실측 전 |
| small | reused | fallback | – | – | – | – | 미관측 | 실측 전 |
| multi | initial | operating | – | – | – | – | 미관측 | 실측 전 |
| multi | initial | fallback | – | – | – | – | 미관측 | 실측 전 |
| multi | reused | operating | – | – | – | – | 미관측 | 실측 전 |
| multi | reused | fallback | – | – | – | – | 미관측 | 실측 전 |
