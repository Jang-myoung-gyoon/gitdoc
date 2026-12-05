# PPTX Rust 슬라이드 편집·렌더 파일럿

기준: 공식 `origin/main` `1e81bf3490ac1aebaf54530191e25a896808bb94`(#113 병합 커밋, #112 포함). 이 작업 트리 브랜치 `codex/gitdoc-graph-c712f1fadca44a7b82bb28e1a02fe646-logic`에서 시작했다. #112의 단독 슬라이드 렌더(`isolated_slide`, `Deck.source_page`, `render_stats`, `preview.conversion_log`)는 다시 구현하지 않고 그대로 사용한다.

## 1. 제품 코드에서 확인한 office_oxide 담당 범위 (`office-oxide==0.1.17`, `requirements.txt`)

| 기능 | 현재 담당 | 호출 지점 |
| --- | --- | --- |
| DOCX/PPTX 찾기·바꾸기 수정안 | office_oxide `EditableDocument.from_bytes` → `replace_text` → `to_bytes`. 결과 XML이 GitDoc 결과와 c14n으로 같을 때만 채택 | `editing.py` `oxide_text_parts` |
| 빈 문서·QA 문서 생성 | office_oxide `create_from_markdown`, `XlsxWriter` | `blank_documents.py`, `qa/release/desktop/run.py`, `desktop/native/src/presentation/workspace.rs` |
| 캔버스 텍스트 상자 편집 | python-pptx (`Deck.edit_text`, `resize_paragraphs`) | `desktop/presentation.py` |
| 레이아웃·줄바꿈 계산 | LibreOffice Impress 렌더 결과(`text_hits`, `use_rendered_fonts`) | `desktop/presentation.py` |
| 활성 슬라이드 렌더 | #112 단독 슬라이드 LibreOffice 변환과 전체 덱 폴백, PDFium 래스터 | `Deck.source_page`, `preview_png` |
| 기존 패키지 저장 | python-pptx `save` → `CanvasSession.save` | `desktop/bridge.py` |

제품에서 쓰는 office_oxide Python API는 위 세 가지다. 슬라이드·도형 단위 텍스트 지정, 레이아웃 측정, 슬라이드 래스터 API는 제품 코드와 이 작업 트리에서 확인하지 못했다. 그래서 그 기능은 후보로 쓰지 않는다.

## 2. 후보 비교와 도입 조건

| 후보 | 고정 버전 | 라이선스 근거 | API 확인 | 유지보수·macOS/Windows | 판정 |
| --- | --- | --- | --- | --- | --- |
| office_oxide | 0.1.17 (`requirements.txt`) | MIT OR Apache-2.0, README 라이선스 고지와 같음. GitDoc MIT와 호환 | 제품 호출로 `from_bytes`/`replace_text`/`to_bytes`/`close` 확인 | 기존 설치본 의존성으로 배포 중. 이번에 별도 빌드 실측 없음 | 텍스트 저장 한 기능만 선택 사용 파일럿 |
| BetterOffice (`openooxml/betteroffice`) | 미고정 | 미확인 | 미확인 | 미확인 | **도입 보류** |

웹 조사 요청은 "Local web research is disabled"로 실패했다. 이 작업 트리 밖의 파일도 읽을 수 없어서 BetterOffice의 LICENSE, 커밋, API와 빌드 요건을 확인하지 못했다. 수용 기준에 따라 외부 코드를 가져오지 않고 보류한다. 위 저장소를 버전 고정해 확인하는 일은 후속 조사로 남긴다.

## 3. 파일럿 연결 범위

- 진입점: `CanvasSession.page/save` → `Deck.page(text_edit=…)` → `Deck.text_output` → `desktop/slide_rust.py` `rust_text_package`.
- 기본값은 끔이다. `DOCVERS_PPTX_RUST_TEXT=1`일 때만 office_oxide를 호출한다. 렌더는 계속 #112 경로가 맡는다(`DOCVERS_SLIDE_ISOLATION`).
- 적용 대상(최소 유형): 표 셀이 아닌 텍스트 상자, 단락 수가 같고 한 단락만 바뀐 편집, 수정 전 단락이 텍스트가 있는 런 하나뿐인 경우, 글자 크기 범위 없음. 덱 전체에서 `replace_text`가 정확히 1건이어야 한다.
- 채택 조건: python-pptx 결과를 먼저 만든다. office_oxide 패키지의 부품 목록이 같고, 모든 XML/rels 부품이 c14n으로, 나머지 부품은 바이트로 같아야 채택한다. 슬라이드·마스터·테마·글꼴·표·그래프·도형·이미지·노트 부품을 모두 이 방식으로 비교한다.
- 폴백(`Deck.edit_stats`의 `fallback:<사유>`): `disabled`, `table-cell`, `size-runs`, `paragraph-count`, `paragraph-scope`, `run-structure`, `not-unique`, `mismatch`, `size`, `error`. 폴백하면 기존 python-pptx 출력을 그대로 저장한다.
- 매크로 형식: `CanvasSession.open`은 `pptx`만 `Deck`으로 연다. `pptm`은 캔버스에 들어오지 않고 기존 형식별 블록 편집 경로를 유지하므로 Rust 경로가 매크로 부품을 다시 쓰지 않는다.
- 복합 슬라이드: 숨김 슬라이드, 슬라이드 번호 필드, 슬라이드 링크, 한 장짜리 덱의 렌더는 #112 `isolation_blocker`가 전체 덱 변환으로 폴백한다. 텍스트 저장은 위 채택 조건에 따른다.
- Undo/Redo: 저장 결과는 기존 `append_edit` 상태에 바이트로 들어간다. 텍스트 체크포인트는 기존 python-pptx 경로로 다시 만든다.

## 4. 계측

`Deck.timings`(최근 512건)에 `{"stage": "edit"|"render", "backend", "seconds"}`를 남긴다.

- `edit`: 텍스트 적용 후 저장 바이트가 나올 때까지(입력→초안 데이터). 백엔드는 `rust-text`/`python-pptx`.
- `render`: 확정 프레임용 단독/전체 덱 변환, 래스터, 글꼴 추출까지. 백엔드는 이번 렌더의 `render_stats` 증가분(`isolated`, `slide-cache`, `base-cache`, `fallback:*+full-deck`).
- 변환 호출 수·시간은 #112 `preview.conversion_log()`에서 얻는다.

## 5. 검증 상태와 미검증 범위

이 작업 환경에는 셸 실행 도구가 없었다. 그래서 테스트, 앱, LibreOffice를 직접 실행하지 못했고 직접 띄워 종료할 프로세스도 없었다. 그래프 검증 단계에서 실행할 대상:

```
python -m pytest tests/test_slide_rust_pilot.py tests/test_presentation_edit.py tests/test_slide_isolation.py
```

- `tests/test_slide_rust_pilot.py`: 기본값 끔, 일치 패키지 채택·저장·재열기·Undo/Redo, 중복·불일치·오류 폴백, 범위 밖 편집에서 office_oxide 미호출, 실제 office_oxide 0.1.17로 3장 합성 덱(제목·텍스트 상자·표·그래프·이미지·노트) 왕복과 다른 장·마스터·테마·노트 보존.
- 실측 미수행: 초기/재사용 캐시, 작은/다중 슬라이드, 운영/폴백별 p50/p95/최대, GPU 반영 시간, 확정 프레임 목표(p50 ≤ 300ms, p95 ≤ 500ms) 판정.
- 미검증 환경: macOS·Windows 설치본, 헤드리스 UI, 실제 앱 창 조작, 보호 영역 픽셀 비교, Microsoft PowerPoint 재열기.
- 위 측정에서 충실도·속도 기준을 통과하기 전에는 Rust 경로를 기본값으로 켜지 않는다.
