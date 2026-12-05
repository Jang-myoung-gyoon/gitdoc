# rusqlite 버전 읽기 어댑터 (읽기 전환 1단계)

## 기준과 후보 대조

| 항목 | 상태 | 근거 |
| --- | --- | --- |
| 등록 기준 | `origin/main` 1e81bf3490ac1aebaf54530191e25a896808bb94 | 작업 트리 HEAD |
| 저장 최적화(내용 주소 객체, zlib, 깊이 6 이하 델타, SHA-256 중복 제거, 구 인라인 BLOB 이관) | main에 반영됨 | `version_objects.py`, `store.py`의 `read_version_content`·`optimize_storage`, `tests/test_version_storage.py` |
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
cargo test --manifest-path desktop/version_reader/Cargo.toml
cargo build --release --manifest-path desktop/version_reader/Cargo.toml
PYTHONPATH=.:tests python -m unittest tests.test_version_reader tests.test_version_storage
```

- 의존성: `rusqlite 0.37`(`bundled`), `flate2`, `sha2 0.10`, `serde_json`. 이 크레이트는 `desktop/native`와 그 `Cargo.lock`, CI(`--locked`)에 포함하지 않는다. 이 작업 환경에서는 crates.io를 조회하지 못해 `Cargo.lock`을 만들지 못했다. 처음 네트워크로 빌드할 때 생성한 lock 파일을 검토한 뒤 커밋한다.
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

## 쓰기 전환 조건

Rust 쓰기는 이번 범위가 아니다. 다음 세 가지를 Python 기준과 비교해 호환성을 확인한 뒤에만 전환 단계를 정의한다.

1. 동시 저장: 두 실행기가 같은 브랜치에 저장할 때 `BEGIN IMMEDIATE` 대기, 번호·라벨 중복 없음, head 경합 오류가 Python과 같을 것.
2. 트랜잭션: 객체 삽입(`version_objects.put`), 버전 행, head 이동이 한 트랜잭션에서 커밋될 것.
3. 롤백: 중단·제약 위반 시 객체와 버전 행이 남지 않고(`test_failed_insert_rolls_back_object_and_corruption_fails_closed`와 같은 기대), 재시도 결과가 동일할 것.
