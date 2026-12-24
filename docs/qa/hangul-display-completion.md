# macOS 한글 편집 표시 완료 관측

검사 이름은 `editor.hangul.macos-display-completion`이다. 한글 Enter 검증 카드 `d8c4adb1-ef65-5bcf-84d9-734aebef5939`의 프레임 전제에 연결한다. 설계 단계에서 제공된 origin/main SHA는 `f267438e64d3f12b10bcf1fee92f799f2b26abd9`였다. 이 후보는 구현 브랜치에 병합된 origin/main `025c823fc923518562f0d7898012ef00cf337f9c`를 기준으로 한다. 두 SHA의 조상 관계와 영향 범위는 그래프 검증에서 대조한다. 선행 VM 근거는 `78fafbc8295396eadf2f4d33af6ccb03b50c8ae1`이다. 관측 결과에는 별도 검토 후보 SHA를 추가한다. PR #185와 기존 저장·재열기·보호 페이지 증거는 원래 카드에서 관리한다.

## QA 준비 저장소의 입력과 실행

1. 원래 카드의 합성 픽스처 생성 명세와 Apple 2-Set 키 입력 계획을 재사용한다. HWP와 HWPX는 같은 합성 본문, 편집 대상 문단, 조합 시작 위치, Enter 전후 문단 구분과 커서 위치, 보호 페이지 표식을 사용한다. 원래 카드에 지정된 물리 키와 조합 확정·Enter 이벤트 순서를 보존한다. 형식별로 새 작업 디렉터리와 DB를 만들고 해당 합성 파일 한 개를 등록한다.
2. 각 조작의 독립 기대값에 화면의 본문 원천, 활성 문단의 0부터 시작하는 개체 순번, 앞뒤 선택 끝의 유니코드 스칼라 인덱스, 줄 경계 방향, 조합 상태를 적는다. 제품 소스의 독립 예시인 `hangul_enter_splits_the_paragraph_after_ime_commit_and_types_in_the_new_one`에서는 `Body`의 두 번째 위치에 `한`을 확정한 뒤 Enter로 `Bo한`과 `dy`가 갈라지고, 커서는 두 번째 문단의 위치 0에 놓인다. 원래 카드의 수용 검사에는 원래 픽스처와 키 계획을 사용한다.
3. 그래프에서 `cargo build --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop --features hangul-display-qa`로 후보 앱을 준비한다. Metal이 실제 창을 표시할 수 있는 승인된 macOS 세션에서 후보 바이너리에 `gitdoc://open/documents/<합성 ID>`를 전달한다. `DOCVERS_DB`에는 존재하는 합성 DB의 절대 경로를, `GITDOC_HANGUL_DISPLAY_QA`에는 같은 작업 디렉터리의 아직 없는 JSONL 절대 경로를 넣는다. 기존 타이밍 로거 환경 변수 `GITDOC_RENDER_TRACE`는 해제한다.
4. 실제 문서 창에서 편집을 열고 대상 본문을 화면에 둔다. 앱에 F8을 눌러 프레임 1부터 관측한다. 이전 본문과 커서가 함께 표시되는 기준 구간을 확보하고 원래 카드의 한글 조합과 Enter를 실행한다. Enter 후 기대 본문과 새 문단의 실제 커서가 함께 포함되어야 한다. F8과 F9는 QA 수집을 활성화한 실행에서만 소비된다.
5. 자동화는 조작 전후에 줄바꿈으로 끝난 레코드에서 시도 번호와 결과의 도착을 읽는다. 번호와 종료 경계는 관측 범위를 정하는 데 사용하며, 합성 조작 명세로 기대 쌍을 만든다. 대상 구간의 유효한 결과 도착을 기다린 뒤 F9로 닫는다. 완료가 도착하지 않으면 수집 제한 시점에 F9로 닫아 누락을 남긴다. 닫은 뒤 검사기를 실행하고 QA 창과 직접 시작한 보조 프로세스를 정상 종료한다. 오프스크린 검사와 VM에서 수집한 결과는 실행 환경과 함께 기록한다.
6. 진단 없이 동일 후보의 새 합성 저장소에서 동일 입력과 편집을 반복한다. 일반 OpenGL 실행의 입력·편집 동작과 JSONL이 생성되지 않는 것을 확인한다. QA JSONL의 필드 집합과 합성 본문에 심은 표식·파일 경로가 출력에 없는 것을 확인한다.

## 표시 보장과 리비전

합성 QA에서만 winit의 실제 AppKit 편집 뷰에 `CAMetalLayer` 하위 클래스를 설치한다. wgpu Metal 백엔드는 NSView에 명시된 이 backing layer를 사용한다. 최종 egui paint job 준비 단계에서 본문과 커서 리비전을 넘기고, 레이어의 `nextDrawable` 호출에서 표면마다 시도 번호를 먼저 발급한다. 레이어는 wgpu가 그대로 렌더·표시할 drawable에 `addPresentedHandler`를 등록한 뒤 반환한다. 획득한 drawable의 레이어와 콜백의 객체 주소·`drawableID`로 해당 시도를 확인한다. 주소와 drawable ID는 파일에 기록하지 않는다. 콜백의 양의 유한한 `presentedTime`은 화면에 표시된 호스트 시각(초)이다. 문서 상태는 콜백에서 다시 읽지 않는다. [Apple 표시 핸들러](https://developer.apple.com/documentation/metal/mtldrawable/addpresentedhandler(_:)), [Apple 표시 시각](https://developer.apple.com/documentation/metal/mtldrawable/presentedtime?changes=_5)

준비한 paint job의 진단 콜백이 drawable을 획득한 뒤 같은 egui 렌더 패스 안에서 실행됐는지도 시도별로 확인한다. 표시 콜백은 준비 단계에서 고정한 리비전과 이 렌더 패스 확인을 사용한다. 렌더 패스 확인은 리비전과 drawable의 연결을 검증한다. 화면 표시 증거는 해당 drawable의 Metal 시각에서 얻는다.

`body_revision`은 편집기에서 설치한 네이티브 본문 영상의 순번 `epoch`와, 실제 화면 텍스처를 만든 draft request의 `generation`을 `(epoch << 10) | generation`으로 묶는다. 페이지 설치 순번은 1부터 시작한다. 해당 페이지의 기준 영상이면 generation은 0이다. 초안 generation은 편집기의 요청 순번이며 superseded 요청으로 인해 건너뛸 수 있다. QA는 후보 소스의 페이지·초안 전이와 합성 입력 순서를 대조해 예상 원천을 정한다.

`cursor_revision`은 실제 커서·선택을 그린 좌표 원천과 화면에 매핑한 입력 범위에서 계산한다.

```python
cursor = (
    (geometry_revision << 43) | (object_slot << 35)
    | (primary_index << 19) | (secondary_index << 3)
    | (primary_prefers_next_row << 2) | (secondary_prefers_next_row << 1)
    | composing
)
```

좌표 원천은 본문 원천과 독립적으로 고른다. 문단 끝에서 Enter로 만든 빈 문단은 설치된 페이지의 빈 문단 좌표로 커서를 그릴 수 있다. 이때 본문은 사용한 텍스처에서, 커서는 설치된 페이지 좌표에서 리비전을 얻는다. 커서가 깜박임·클리핑·대기 상태로 그려지지 않으면 `cursor_revision`은 `null`이다. 합성 검사의 인코딩 한계는 epoch 1023, generation 1023, 개체 순번 255, 인덱스 65535다. 추적한 네이티브 영상 밖의 경로 또는 한계 초과는 해당 프레임의 유효한 리비전 증거를 만들지 않는다. 정수는 64비트 정밀도를 보존하는 판독기로 읽는다.

Affinity 비트는 실제 커서 그리기 경로가 받은 값을 보존한다. QA 준비 단계에서는 행 끝과 행 내부, 키 이동과 클릭 배치, IME의 두 선택 끝과 Enter 후 재개된 위젯을 구분해 독립 기대값을 계산한다. 예를 들어 한 행의 끝은 위젯에서 범위를 다시 제한할 때 `prefer_next_row=false`가 될 수 있다. Enter가 문단 중간을 나누면 새 문단의 인덱스 0은 비어 있지 않은 행의 시작이고, 문단 끝을 나누면 빈 행의 끝이기도 하다. 합성 명세와 후보의 좌표 선택 규칙을 대조해 기대 쌍을 작성한다.

## 파일과 판정

| 이벤트 `name` | 나머지 필드 |
| --- | --- |
| `hangul_display_attempt` | `surface`, `frame`, `body_revision`, `cursor_revision` |
| `hangul_display_result` | 시도와 같은 필드, `result`, `presented_time`, `failure_reason` |
| `hangul_display_end` | `surface`, `first_frame`, `last_frame` |

해당 렌더 패스를 확인했고 같은 drawable의 콜백에서 양의 유한한 시각을 받은 경우 `result=presented`, 플랫폼 시각, `failure_reason=null`을 기록한다. 실패는 `result=failed`이고 시각은 `null`이다. 판독기는 다음 실패 원인을 구분한다.

| `failure_reason` | Metal 관측 |
| --- | --- |
| `drawable-unavailable` | 레이어가 drawable을 반환하지 않음 |
| `drawable-mismatch` | drawable의 레이어 또는 콜백 객체가 해당 시도의 drawable과 다름 |
| `render-pass-unconfirmed` | Metal 콜백 시점에 해당 시도의 편집기 렌더 패스 확인이 없음 |
| `drawable-not-presented` | 렌더 패스를 확인했고 Metal 시각이 0임. Metal은 미표시나 건너뛴 프레임에 0을 반환함 |
| `invalid-presentation-time` | 시각이 음수이거나 유한하지 않음 |
| `invalid-drawable-result` | 지원하지 않는 네이티브 결과 코드 |

판독기는 이전 후보의 `presentation-time-unavailable`을 그대로 읽고, 실패 원인 필드가 없는 이전 기록에는 `display-failed`를 적용한다. 종료 경계까지 결과가 도착하지 않은 시도는 누락으로 분류한다. 관측 종료 레코드는 표면별 마지막 시도를 포함한다. 타이머, VNC 표본, GPU 명령 완료, 큐 제출, CPU paint 및 기존 `*_next_frame` 타이밍 이벤트는 판정에 사용하지 않는다.

후보 `6416e71fd59f74015b72f105f2d4966161911829`의 임대 VM에서 414건 모두 실패로 기록됐다. 후보 `d6c96818cd308f741d076eeb6ad86d3ec1352f9f`에서는 322건이 모두 `presentation-time-unavailable`이었다. 후보 `6aea93848ce1eb9a4c6346d81a73de131f59e08b`에서는 8회에 걸쳐 같은 drawable의 Metal 콜백 547건을 모두 받았고 시각은 전부 0이었다. 이 후보까지의 기록에는 렌더 패스 확인이 없었다. 후보 `b8370139fb21e183ce66937dbddb4e84a5b9d22c`에서는 8회 모두 렌더 패스를 확인했고 Enter 전후 기대 리비전 쌍이 시도에 있었으며 F9 종료 경계도 갖춰졌다. 그러나 결과 476건이 모두 `drawable-not-presented`였다. 따라서 프레임 전제는 아직 충족되지 않았다.

## 환경 대조 실험

같은 QA 빌드는 문서를 열지 않는 대조 실험을 제공한다. `GITDOC_HANGUL_DISPLAY_PROBE`에 아직 없는 JSONL 절대 경로를 넣고 `gitdoc-desktop --hangul-display-probe`를 실행한다. 이 모드는 DB, 브리지, 문서를 사용하지 않는다. 편집 창처럼 layer-backed AppKit 뷰의 backing layer로 `CAMetalLayer`를 만들고, 합성 색상 120프레임을 그린다. 렌더 명령 버퍼를 커밋한 뒤 wgpu처럼 별도 명령 버퍼로 같은 drawable을 표시하고, 표시 전에 `addPresentedHandler`를 등록한다. 수집 기한은 대기 시간의 상한일 뿐이며, 도착하지 않은 콜백은 성공으로 세지 않는다.

결과는 `name=hangul_display_probe` 한 줄이다. 필드는 `check`, `frames`, `metal_device`, `drawable_unavailable`, `presented_callbacks`, `positive_presented_time`, `zero_presented_time`, `invalid_presented_time`, `strictly_increasing`, `window_visible`, `result`다. 모든 프레임에 콜백이 오고, 시각이 모두 양수이며 엄격히 증가할 때만 `result=presented`다. 해석은 다음과 같다.

- 대조 실험이 `failed`이고 양의 시각이 0건이면, 그 macOS 세션은 창 표시 시각을 보고하지 않는 환경이다. 편집 창의 `drawable-not-presented`도 제품 결함으로 판정하지 않고 환경 미검증으로 기록한다. 이때는 수용 조건을 낮추거나 다른 신호로 대체하지 않는다. 승인된 실제 디스플레이 macOS 세션에서 대조 실험과 편집 창 수용 검사를 다시 실행한다.
- 대조 실험이 `presented`인데 편집 창 결과가 `drawable-not-presented`이면, 같은 세션에서 eframe·wgpu 표시 경로의 결함이다. 제품 결함으로 보고한다.

대조 실험 결과는 편집 창 수용 판정에 쓰지 않는다. 환경 진단으로만 기록하며, 편집 창 JSONL과 같은 실행 묶음에 넣는다.

QA 준비 저장소에서는 새 결과와 함께 호스트·게스트 macOS 버전, 실제 또는 가상 디스플레이, 앱의 전면·가시 상태를 실행 메타데이터에 남긴다. 편집 창 검사 직전과 직후에 같은 세션에서 대조 실험을 실행한다. 편집 창 수용 판정에는 닫힌 편집 창 JSONL과 독립 기대 쌍을 사용한다.

QA 준비 저장소의 관측 스크립트는 `qa/vm/hangul_display_check.py TRACE.jsonl PHASES.json`을 실행한다. `PHASES.json`의 `surfaces`는 표면 번호 문자열을 조작 구간 목록에 매핑한다. 구간마다 `first_frame`, `last_frame`, `allowed`를 주고, 실제 표시가 필수인 쌍은 `required`에 적는다. 같은 표면에서 Enter 앞뒤의 필수 조작 구간에 각각 `stage: "before-enter"`, `stage: "after-enter"`를 지정한다. 두 구간에 실제 커서가 있고 필수 본문 리비전도 달라야 한다. 예를 들어 첫 본문 리비전이 1024이고, 첫 문단의 위치 0에서 두 affinity 플래그가 꺼져 있다면 다음처럼 계획의 한 구간을 적을 수 있다.

```json
{
  "surfaces": {
    "1": [{
      "stage": "before-enter",
      "first_frame": 1,
      "last_frame": 3,
      "allowed": [[1024, null], [1024, 9007199254740992]],
      "required": [[1024, 9007199254740992]]
    }]
  }
}
```

실제 검사 계획은 해당 표면의 모든 프레임 번호를 연속으로 포함하고 Enter 전후의 기대 쌍을 각각 요구한다. 깜박임이나 완전한 이전·이후 상태가 가능한 구간은 가능한 쌍을 명시하며 서로 다른 원천을 조합해 허용하지 않는다. 검사기는 각 표면의 시도와 결과를 대조하고 중간·마지막 누락, 실패, 중복, 미추적 프레임, 리비전 불일치와 필수 쌍 미표시를 실패로 보고한다. 콜백이 기록된 순서와 관계없이 한 표면의 플랫폼 시각은 프레임 번호 순서로 엄격히 증가해야 한다. 같거나 역전된 시각은 `presentation-time-out-of-order`다. 판정 JSON에는 안정된 검사 이름과 기존 프레임 카드 ID가 포함된다. 형식별 JSONL과 계획·판정, 후보 SHA, macOS 실행 환경을 한 묶음으로 인계한다. 실제 macOS HWP·HWPX 실행은 그래프 검증에서 수행한다.
