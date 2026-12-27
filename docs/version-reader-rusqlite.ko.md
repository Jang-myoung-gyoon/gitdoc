# rusqlite 버전 읽기 어댑터 (읽기 전환 1단계)

## 기준과 후보 대조

| 항목 | 상태 | 근거 |
| --- | --- | --- |
| 등록 기준 | `origin/main` 1e81bf3490ac1aebaf54530191e25a896808bb94 | 작업 트리 HEAD |
| 저장 최적화(내용 주소 객체, zlib, 깊이 6 이하 델타, SHA-256 중복 제거, 구 인라인 BLOB 이관) | main에 반영됨 | `version_objects.py`, `store.py`의 `read_version_content`·`optimize_storage`, `qa/engine_contracts/compatibility/test_version_storage.py` |
| 후보 2046/01a233ce-c359-71f8-935f-6bae1eda1504의 개별 변경 | 확인 불가 | 저장소 코드·문서에 해당 ID가 없고 이 작업 환경에서 그래프 기록과 원격에 접근할 수 없음 |
| 배포(릴리스·설치본) 반영 여부 | 확인 불가 | 릴리스 기록 조회 불가. 등록 기준 SHA는 배포 증거가 아님 |

## 공통 읽기 경계 (`version_reader.py`)

다른 어댑터는 아래 두 함수에만 의존한다. SQLite 스키마와 blob·압축·중복 제거 형식은 저장소 내부에 둔다.

| 함수 | 입력 | 출력 | 오류 |
| --- | --- | --- | --- |
| `content(document_id, version_id)` | 정수 ID | 원문 바이트, 문서에 없는 버전이면 `None` | `CorruptVersion`(메시지는 `store.read_version_content`와 동일) |
| `history(db, branch)` | 열린 Python 연결, `find_branch` 행 | `store.branch_history`와 같은 열·순서의 dict 목록 | Python 경로와 동일 |

- 기본값은 Python 경로다. `GITDOC_VERSION_READER=rust`일 때만 Rust 실행 파일을 사용한다.
- 실행 파일 위치: `GITDOC_VERSION_READER_BIN` → 패키지 도구 `gitdoc-version-reader` → `desktop/version_reader/target/release/`.
- Rust 종료 코드: 0 성공, 3 버전 없음, 4 무결성 오류(stderr = Python 메시지), 2 그 밖의 모든 경우.
- **Python으로 다시 읽는 조건**: 실행 파일 없음, 정수가 아닌 ID, 프로세스·시간 초과(60초), SQLite 오류·락 대기 초과(15초), 브랜치 head가 호출자의 스냅샷과 다름, 정수·텍스트가 아닌 열 등 예외적인 저장 형식, 출력 형식 오류(종료 코드 2).

## 전환한 진입점과 유지한 경로

| 진입점 | 전환 | 비고 |
| --- | --- | --- |
| 데스크톱 브리지 `detail`(버전 목록) | 읽기 경계 사용 | 나머지 브랜치 정보는 Python 스냅샷 |
| 데스크톱 브리지 `save`·미리보기·표 보기의 원문(`content`) | 읽기 경계 사용 | |
| 웹 `/documents/<id>`, `/documents/<id>/versions/<id>/file` | 읽기 경계 사용 | 메타데이터는 Python |
| 복원·병합·제출·검토 | **Python 유지** | 쓰기 트랜잭션 안에서 읽어야 하므로 이번 단계에서 전환하지 않음 |
| MCP 목록·내보내기, `docvers` CLI | Python 유지 | 다음 단계 후보 |

Rust 목록은 별도 읽기 트랜잭션에서 실행된다. head가 같아도 그사이 커밋된 대기 버전이나 검토 상태 변경은 보일 수 있으며, 이는 같은 요청을 조금 뒤에 Python으로 실행한 결과와 같다.

## 빌드와 검증

```sh
cargo test --offline --locked --manifest-path desktop/version_reader/Cargo.toml
cargo build --offline --locked --release --manifest-path desktop/version_reader/Cargo.toml
PYTHONPATH=.:tests python -m unittest qa.engine_contracts.compatibility.test_version_reader \
  qa.engine_contracts.compatibility.test_version_storage
python -m qa.engine_contracts.product_tests -- discover -s tests -p 'test_revision_*.py'
```

- 의존성: `rusqlite 0.37`(`bundled`), `flate2`, `sha2 0.10`, `serde_json`. 이 크레이트는 `desktop/version_reader/Cargo.lock`으로 고정한다. 오프라인에서 전체 의존 정보를 읽으려면 잠금 파일에 지정된 크레이트가 캐시에 있어야 한다.
- `bundled` SQLite는 Python `sqlite3`와 버전이 다를 수 있다. 측정 기록에는 `gitdoc-version-reader sqlite-version`과 `python -c "import sqlite3; print(sqlite3.sqlite_version)"` 값을 남긴다.
- 실행 파일이 없으면 Rust 대조 테스트는 skip으로 보고되며, 통과로 간주하지 않는다.

## 검증 범위

| 범위 | 상태 |
| --- | --- |
| Python 경계 계약, Rust 미설치 시 우회, 웹 다운로드·상세 | 테스트 작성, 그래프 검증 단계에서 실행 |
| Rust·Python 바이트·목록·오류 메시지 대조(압축, 델타, 공유 blob, 검토·브랜치, 누락, 손상 8종, 구 스키마, 큰 문서) | 테스트 작성, Rust 빌드 후 실행 필요 |
| Python 쓰기 잠금 중 Rust 읽기(커밋 전 미노출, 커밋 후 노출, 오래된 head 우회) | 테스트 작성, Rust 빌드 후 실행 필요 |
| 데스크톱 브리지에서 Rust 경로 사용 증거(호출 기록 shim) | POSIX만, Rust 빌드 후 실행 필요 |
| 지연·최대 메모리 비교, macOS/Windows, 설치본, 헤드리스 | **미실행** (후속 검증 작업) |
| 실행기 강제 중단 후 재시도, 동시 저장·롤백 | **미실행** (후속 검증 작업) |

## 문서 저장과 검토 경계

- `revision_domain.py`와 `versioning.py`가 내용 중복·확장자·버전 번호·검토 규칙을 제공한다. `formats.py`의 형식 상수는 이 규칙이 공유한다.
- `revision_use_cases.py`는 `revision_ports.py`의 트랜잭션·저장소·시계·편집·업로드 준비 인터페이스를 사용한다. 기존 호출은 `workflow.py`와 `store.py`에서 연결한다. 편집과 추출은 트랜잭션 밖에서 실행하고 저장 직전에 head를 다시 확인한다.
- `store.py`에서 SQLite 쓰기 트랜잭션을 열고 객체·버전 행·head 또는 검토 상태·head를 한 번에 커밋한다.

### 실험용 Rust 스냅샷 압축

`GITDOC_SNAPSHOT_CODEC=rust`를 지정하면, 신규 콘텐츠에서 기존 읽기 바이너리의 `pack-snapshot` 명령으로 RFC 1950 zlib 스냅샷을 계산한다. 이 명령은 표준 입력의 바이트만 사용한다. Python 저장 어댑터가 출력의 크기와 원본 복원을 확인한 뒤 기존 압축·델타 선택 규칙을 적용한다. 도구 부재, 실행 실패, 시간 초과, 잘못된 출력에서는 Python zlib로 다시 계산한다. `GITDOC_SNAPSHOT_CODEC`의 기본 경로는 Python이다.

> 이 옵션의 저장 경로 성능과 번들 호환성은 최종 후보 검증에 포함한다. Rust 프로세스 호출과 출력 검증은 쓰기 잠금 시간에 포함된다.

### 저장 로직 검증과 코덱 탐색 측정

로컬 기준은 `e68c4e9b59f7a1683dfb9132420208eececfd42a`이며 저장 최적화와 PR #144의 읽기 이관이 포함된다. 재검증은 기존 로직 후보 `79b6e906139a7feae4486cdb511035ba794e5931` 위에서 수행했다. GitHub DNS 제한으로 원격의 최신 head와 열린 PR은 그래프에서 다시 대조해야 한다. 최종 후보 SHA는 그래프 스테이징 단계에서 확정한다.

macOS의 합성 DB에서 고정 Python 의존성과 빌드한 읽기 바이너리를 사용해 대상 Python 검사 57건과 Rust 검사 3건이 통과했다. 이 검사는 SQLite 동시 저장과 실패 주입 후 롤백·재시도, 오래된 수정안의 반려, Rust 압축 프로세스 실패 시 Python 압축으로 저장, Python↔Rust 교차 읽기, 브리지·웹·로컬 MCP, DOCX 변경 추적 편집·재열기, HWPX 원본 재열기를 포함한다. 워크트리의 Python 환경에 프로젝트 의존성을 설치해야 하며, 격리 모드로 실행하는 CLI와 MCP 자식 프로세스에도 해당 의존성이 필요하다.

DOCX의 Rust 레이아웃 경로에서는 저장 전후의 페이지 비교와 래스터 렌더를 확인했다. LibreOffice를 사용하는 DOCX 변경 추적 캔버스 렌더는 기준과 후보 모두 macOS의 중첩 `sandbox-exec` 실행 제약으로 실패했다. HWPX 캔버스 렌더는 지원되는 `rhwp` 부재로 두 실행에서 건너뛰었다. 전체 Python 프로필에서 재현한 XLSM 픽스처 경로 오류는 파일명과 검사할 관계 대상의 분리로 수정했고, 두 관계 대상의 저장 거부를 확인했다. 수정 후 전체 프로필은 406건을 보고했으며 렌더러 실행과 로컬 소켓 바인딩에서 오류 25건, 환경 및 플랫폼 조건으로 건너뜀 47건을 기록했다. Windows, macOS·Windows 설치본과 최종 후보의 필수 PR/main 검사는 실행 결과를 별도로 확보해야 한다. 이 결과는 출시 승인에 사용하지 않는다.

macOS 27.2.1 arm64, Python 3.12.14, Rust 1.100.0에서 캐시를 비우지 않고 입력별 2회 워밍업 후 20회 측정했다. 매회 새 Python 프로세스에서 4 KiB 합성 바이트 또는 12 MiB 비압축 ZIP을 읽고, 코덱 실행 구간만 계측했다. RSS는 부모와 자식 각각의 피크 중 최댓값이며 합산 피크는 측정하지 않았다. Rust 경로에는 프로세스·파이프와 Python 복원 검증 비용이 포함된다.

| 입력 | 경로 | p50 / p95 / 최대 (ms) | CPU p50 (ms) | 최대 RSS (MiB) | 도구 호출 |
| --- | --- | --- | --- | --- | --- |
| 4 KiB | Python | 0.15 / 0.18 / 0.77 | 0.15 | 26.23 | 0 |
| 4 KiB | Rust 실험 | 57.04 / 151.27 / 153.20 | 7.48 | 26.11 | 1 |
| 12 MiB | Python | 485.07 / 1862.66 / 1894.55 | 410.59 | 62.38 | 0 |
| 12 MiB | Rust 실험 | 803.20 / 1682.61 / 1843.30 | 596.05 | 91.84 | 1 |

입출력이 거의 없는 Rust 실행도 p50이 9.50~36.34 ms로 표본 간 편차가 컸다. 12 MiB Rust 실험의 p50은 318.13 ms, CPU p50은 185.46 ms, 최대 RSS는 29.46 MiB 증가했다. 작업 트리의 `.build/revision-qa/codec-probe.json`에 개별 수치가 있다. 재실행은 빌드한 실행 파일을 `GITDOC_VERSION_READER_BIN`으로 지정하고 `PYTHONPATH=. python .build/revision-qa/codec_probe.py`를 사용한다. 프로세스 방식만 계측했으며 최종 DOCX/HWPX 저장 시나리오 및 테스트 러너 비용은 후보 커밋에서 별도로 비교한다.

### 다음 그래프 과제 후보

| 측정 후 검토할 과제 | 소유 경계와 수용 조건 |
| --- | --- |
| 대용량 저장의 델타 범위 계산·복원 | `version_objects.py`와 버전 코덱의 별도 작업 트리에서 ZIP 멤버 재사용·깊이 제한·오류 처리를 검증한다. 기준/후보에서 대용량 CPU·RSS·벽시계와 데이터 전달 비용을 함께 비교한다. |
| 저장 해시·압축의 프로세스 비용 절감 | 같은 파일을 소유하므로 델타 과제 결과를 통합한 뒤 진행한다. 호출당 프로세스 방식과 배치 또는 인프로세스 방식의 비용을 비교하고 macOS·Windows 번들에서 교차 읽기와 실패 복구를 검사한다. |
| 읽기 배치 | 저장 경계 고정 뒤 `version_reader.py` 및 읽기 어댑터를 소유한다. 페이지·브랜치 조회의 왕복 수와 잠금 중 읽기 일관성을 검사한다. Rust 크레이트를 수정하는 저장 과제와 순서를 맞춘다. |
| 비교·추출·미리보기 | 후보 경로의 프로파일과 열린 작업을 대조한다. 비용이 확인된 비교, 추출, 미리보기 단위의 소유 파일을 각각 지정한다. 포맷별 텍스트·렌더 동등성 및 실제 진입점에서의 개선을 확인한다. |

## 쓰기 전환 조건

다음 세 가지를 Python 기준과 비교해 호환성을 확인한 뒤 기본 전환을 결정한다.

1. 동시 저장: 두 실행기가 같은 브랜치에 저장할 때 `BEGIN IMMEDIATE` 대기, 번호·라벨 중복 없음, head 경합 오류가 Python과 같을 것.
2. 트랜잭션: 객체 삽입(`version_objects.put`), 버전 행, head 이동이 한 트랜잭션에서 커밋될 것.
3. 롤백: 중단·제약 위반 시 객체와 버전 행이 남지 않고(`test_failed_insert_rolls_back_object_and_corruption_fails_closed`와 같은 기대), 재시도 결과가 동일할 것.
