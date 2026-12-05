# CSV·TSV 편집 기능 F275–F286

기술 오류로 종료된 실행 `01a23e98-35eb-7082-a969-bf372e3439dc`의 F275–F286 범위를 Logic 워크트리 `codex/gitdoc-graph-584835daf2884ec79dd2d4ba3ba74dc1-logic`에서 재개했다. 배정 시 HEAD와 로컬 `origin/main`은 요청된 공식 기준 `e5afd85c6fd683d48cf7497fd745feff98f32437`로 일치했다. `a9836164b1de2c6e23a8b5f56fc9a93c0f1c4143` 기반의 기존 구현 `5a7db6a4c2c42732d90d48c10b14fe554e7325b7`을 `git show`로 검토해 적용했다. 최신 공용 셀 검증 함수 `worksheet_edits`에 CSV·TSV 입력 보존을 연결하고 영한 README와 출시 QA 항목을 병합했다.

작업 중 로컬 `origin/main`은 `f9827b0eb1379166eb7de20d93bd5c12f8f0aa1e`로 전진했다. 테스트와 변경은 지정된 `e5afd85`에 두었다. 두 기준 사이에 공통으로 바뀐 `screen.rs`와 출시 QA 목록은 3방향 병합에서 충돌이 없었다. GitHub API의 DNS 조회가 실패했고 로컬 그래프 서버 포트 2024·2029·2030 연결이 샌드박스에서 거부됐다. 열린 PR과 운영 실행의 중복 확인은 기존 검토·CI 인계에서 수행한다.

참고 기능표의 SHA-256 `f824cf0d737b45463dbabc653deb7d8998c3bf2518fbbea84763de9393d99672`와 TSV의 12개 ID를 확인했다. 목록의 명령 ID·추출 결과·의사코드는 참고용이다. 로컬 Excel 16.115.2는 번들 메타데이터로 식별했으며 동작 관찰 증거는 확보하지 못했다. 아래 판정은 GitDoc 소스와 합성 파일의 실행 결과를 근거로 한다.

## 형식별 기능표

**통과**는 표에 기재한 브리지·파서 범위의 통과를 뜻한다. **부분**에는 지원하는 경로와 남은 동작을 함께 적었다. **미구현**에는 후속 수용 검사를 지정했다. 저장 형식 자체의 제약은 F285에 기록했다.

| ID | 형식 | 기준 → 현재 | 소스와 수용 검사 | 실행 또는 후속 단위 |
| --- | --- | --- | --- | --- |
| F275 | CSV | 부분 → 부분 | `delimited.decode`의 자동 UTF-8·BOM UTF-16·CP949. 두 가지 해석이 가능한 바이트에서 인코딩을 명시하고 선택을 재열기·편집·저장에 적용 | 자동 경로 왕복 통과. CP949 저장 후 재감지로 값이 바뀌는 경우 거절. 가져오기 설정 |
| F275 | TSV | 부분 → 부분 | 같은 자동 감지. BOM 없는 UTF-16과 CP949를 명시하고 미리 보기·등록·재열기 대조 | 자동 경로 왕복 통과. CP949 저장 후 재감지로 값이 바뀌는 경우 거절. 가져오기 설정 |
| F276 | CSV | 부분 → 부분 | `SEPARATORS`의 쉼표 기본값. 같은 확장자에서 탭 선택 후 인용된 탭과 인접 쉼표를 대조 | 기본 경로 왕복 통과. 가져오기 설정 |
| F276 | TSV | 부분 → 부분 | `SEPARATORS`의 탭 기본값. 같은 확장자에서 쉼표 선택 후 인용된 쉼표와 인접 탭을 대조 | 기본 경로 왕복 통과. 가져오기 설정 |
| F277 | CSV | 부분 → 부분 | `read_records`의 이중 인용 기본값. 대체 인용 문자의 중복 이스케이프가 미리 보기·재열기에서 같아야 함 | 기본 경로 왕복 통과. 가져오기 설정 |
| F277 | TSV | 부분 → 부분 | 같은 기본값. 대체 인용 문자 안에서 탭·개행과 인용 이스케이프를 함께 대조 | 기본 경로 왕복 통과. 가져오기 설정 |
| F278 | CSV | 통과 → 통과 | `table_rows`, `update_fields`. 선행·연속·후행 빈 필드와 행 폭, 단일 필드 지우기, 빈 레코드 | 이번 왕복과 확장 테스트 |
| F278 | TSV | 통과 → 통과 | 같은 경로에서 선행·연속·후행 탭과 빈 레코드의 필드 배열과 표 크기 대조 | 이번 왕복과 확장 테스트 |
| F279 | CSV | 부분 → 통과 | `editing`, `write_record`. 같은 값 안의 CRLF·LF·CR과 쉼표를 입력하고 등록한 값과 대조 | 이번 왕복 테스트 |
| F279 | TSV | 부분 → 통과 | 같은 경로에서 한 필드 안의 탭·CRLF·LF·CR을 입력하고 재열기 | 이번 왕복 테스트 |
| F280 | CSV | 통과 → 통과 | `read_records`, `write_record`. 인용된 이중 따옴표를 해석하고 편집 값 안의 따옴표를 다시 두 번 씀 | 이번 왕복 테스트 |
| F280 | TSV | 통과 → 통과 | 동일한 따옴표 이스케이프와 인용된 탭을 한 필드에 함께 확인 | 이번 왕복 테스트 |
| F281 | CSV | 통과 → 통과 | `delimited.sheet`의 텍스트 셀. `00123`과 `=literal`의 텍스트 표시와 저장 확인 | 이번 왕복 테스트 |
| F281 | TSV | 통과 → 통과 | 같은 경로에서 `00123`과 `=literal`의 텍스트 표시와 저장 확인 | 이번 왕복 테스트 |
| F282 | CSV | 미구현 → 미구현 | 현재 리터럴 텍스트. 소수점·날짜 순서 선택, 모호한 날짜 및 잘못된 값 처리 | 유형 지정 |
| F282 | TSV | 미구현 → 미구현 | 현재 리터럴 텍스트. 날짜·숫자 선택과 혼합 열의 변환 경계 검증 | 유형 지정 |
| F283 | CSV | 미구현 → 미구현 | `bridge.register` 뒤의 `view`는 등록 후 보기. 등록 전 미리 보기와 실제 등록 결과 일치, 취소 시 DB 쓰기 0건 | 가져오기 설정 |
| F283 | TSV | 미구현 → 미구현 | 같은 경로. 인용된 탭·개행과 빈 열을 포함한 미리 보기·등록 결과 일치 | 가져오기 설정 |
| F284 | CSV | 미구현 → 미구현 | `delimited.sheet`의 전체 텍스트 타입. 같은 행의 텍스트 식별자·날짜·숫자를 열별로 선택하고 결과 비교 | 유형 지정 |
| F284 | TSV | 미구현 → 미구현 | 같은 경로. 빈 값과 변환 불가 값을 열별 규칙과 함께 검증 | 유형 지정 |
| F285 | CSV | 부분 → 부분 / 포맷 제한 | `bridge.save_file`은 이미 CSV인 단일 데이터 표를 저장. 저장 메뉴에 필드 텍스트만 저장된다고 표시. 통합 문서의 선택 시트 내보내기 미구현 | 기존 CSV 저장 왕복 통과. 현재 시트 내보내기 |
| F285 | TSV | 부분 → 부분 / 포맷 제한 | 같은 경로에서 TSV 저장과 제한 안내. 수식·서식·차트·매크로·다른 시트를 TSV로 보존할 수 없음 | 기존 TSV 저장 왕복 통과. 현재 시트 내보내기 |
| F286 | CSV | 부분 → 통과 | `update_fields`의 레코드 경계 유지. BOM 유무, UTF-16 양쪽 바이트 순서, CP949, 혼합 줄 끝, 끝 개행 유무 검증 | 이번 왕복과 확장 테스트 |
| F286 | TSV | 부분 → 통과 | 같은 경로에서 인코딩·BOM과 레코드 줄 끝을 직접 바이트 비교하고 TSV 재등록 | 이번 왕복과 확장 테스트 |

주요 근거는 [파서와 편집 저장](../delimited.py), [셀 편집 서비스](../editing.py), [브리지](../desktop/bridge.py), [데스크톱 셀 수정과 저장 메뉴](../desktop/native/src/screen.rs), [합성 DB 왕복 검사](../tests/test_office_text_edit_data_preservation.py), [출시 QA 기능 목록](../qa/release/catalog.json)이다. 직접 수정한 레코드는 필드 값과 줄 끝을 유지하며 따옴표 표기를 재직렬화할 수 있다.

## 검증과 인계

- 합성 DB를 쓴 왕복 테스트는 각 형식에서 UTF-8, UTF-8 BOM, UTF-16LE/BE BOM, CP949의 `sheet_save` → 새 버전 → 같은 확장자 내보내기 → 재등록 → 표 데이터 확인을 실행했다. 인접 필드, 원본 버전과 원본 파일, 바이트 수준 레코드 경계, 빈 행·필드를 확인했다. CP949로 표현할 수 없거나 저장 후 UTF-8로 잘못 재감지되는 수정은 거절한다.
- macOS arm64에서 텍스트 보존 7건, CSV·TSV 워크시트 1건, 웹 워크스페이스 8건, 버전 저장소 5건, 출시 QA 목록 3건이 통과했다. 별도 브리지 프로세스에서도 두 형식의 `register → sheet_open → sheet_save → save → register → view`와 정상 종료를 확인했다. 이 경로에서 그리드 데이터와 저장 바이트를 비교했다. PDF 인쇄 미리보기는 변환 오류로 생성하지 못했고, 별도 회귀의 XLS·ODS 변환은 `sandbox-exec` 권한 오류(종료 코드 71)로 실패했다.
- 네이티브 헤드리스 그리드 3건이 통과했다. CSV·TSV 케이스에서 인용된 탭과 CRLF·CR이 포함된 붙여넣기 요청, 브리지 응답 적용, 실행 취소, 인접 필드 보존과 저장 요청의 리터럴 값을 확인했다.
- macOS 27.2.1 arm64에서 개발용 GitDoc 0.1.9를 빌드했다. 합성 CSV와 별도 `gitdoc-ui-qa.sqlite3`를 지정한 실행에서 `com.apple.hiservices-xpcservice` 연결 오류가 발생했다. 테스트 프로세스에 종료 신호를 보내 종료를 확인했다. `orca`를 실행할 수 없어 실제 클릭, 단축키, 저장 메뉴 안내와 재열기 화면은 미검증이다. 데스크톱 워크시트에는 실행 취소가 있으며 다시 실행은 후속 워크시트 단위다. 플랫폼별 CI는 이번 로컬 검증에서 실행하지 않았다.
- **가져오기 설정**은 F275–F277과 F283을 묶는다. 파일별 설정의 저장·재열기 계약과 원본 바이트 보존을 정의한 뒤, 같은 파서로 미리 보기와 등록을 실행한다. UTF-8과 CP949의 모호한 입력, 반대 구분자, 대체 인용 문자, 등록 취소, 기존 버전 기본값을 검사한다.
- **유형 지정**은 가져오기 설정을 선행 조건으로 F282·F284를 제공한다. 명시적으로 고른 날짜·숫자 규칙을 열별로 적용하고, 텍스트 열의 `00123`과 날짜처럼 보이는 ID를 보존한다. 미리 보기·등록·재열기와 변환 오류를 비교한다. CSV·TSV 자체에는 열 타입 메타데이터를 저장할 수 없다.
- **현재 시트 내보내기**는 이 왕복에서 검증한 구분 표 직렬화 규칙을 바탕으로 F285의 통합 문서 진입점을 추가한다. 두 시트에 서로 다른 표식과 수식·서식을 넣고 활성 시트의 필드 텍스트만 CSV·TSV에 있는지, 저장 전 제한 안내와 원본 보존을 확인한다.
- **워크시트 조작 검증**은 기존 CSV·TSV 저장 경로를 사용한다. 다시 실행을 연결한 뒤 두 형식에서 인용된 여러 줄을 붙여넣고 실행 취소·다시 실행한다. 저장 메뉴의 형식 제한을 확인하고 같은 확장자로 내보낸 파일을 다시 열어 셀 표시, 인접 셀, 원본 버전을 대조한다.

### 복구 후보 통합 검증

배정 당시 `HEAD`와 로컬 `origin/main`은 제출 기준 `d81ef1c1b92e51b68c652570c020bc498019d84b`와 일치했다. 고정 참조 `refs/gitdoc/recovery/22b2f9fc-77b0-5f02-a8f1-cf73f635d447`는 `245ba9cac1d3f5ee1705e60d81954ad7c6dee6db`를 가리켰다. Git으로 두 커밋의 병합 트리를 계산해 충돌 없이 작업 트리에 적용했다. 로컬 `origin/main`이 `05394f3537e45acbcf616b3b15be93fe27dc6f75`로 이동한 뒤 병합 트리에서 Python 검사를 실행했다. 이어 데스크톱 종료 처리가 들어간 `416a77412806c81b7b00d975ef2aad47cbd8c004`와 통합해 네이티브 검사 6건을 재실행했다. 두 기준 사이에는 Python 변경이 없었다. 초기 `HEAD`는 그래프 커밋의 기준으로 유지했다.

macOS arm64에서 임시 합성 DB로 다음 검사를 실행했다.

| 명령 | 결과 |
| --- | --- |
| `python -m unittest discover -s tests -p test_office_text_edit_data_preservation.py -k DelimitedTextPreservationTests -v` | 5건 통과. CSV·TSV의 저장 바이트, 원본 버전 및 파일, 재등록한 셀의 값과 행·열 경계를 확인했다. |
| `python -m unittest discover -s tests -p test_worksheet_desktop.py -k test_csv_and_tsv_save_with_literal_fields_and_same_row_order -v` | 1건 통과. 리터럴 값과 행 순서를 확인했다. |
| `python -m unittest discover -s tests -p test_additional_formats.py -k test_table_edit_keeps_other_values_and_the_original_encoding -v` | 1건 통과. 원본 인코딩과 인접 데이터, 셀 한도를 확인했다. |
| `python -m unittest discover -s qa/release -p test_catalog.py -v` | 3건 통과. 출시 QA 목록과 등록된 진입점을 대조했다. |
| `cargo test --offline --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop worksheet::tests` | 4건 통과. CSV·TSV 붙여넣기 전후 인접 행·열의 그리기 위치, 실행 취소 후 셀 표시와 저장 요청을 확인했다. |
| `cargo test --offline --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop <test>` | `screen::tests::new_document_format_menu_selects_hangul_office_and_table_formats`와 `screen::tests::spreadsheet_addresses_are_bounded` 각각 통과. |

전체 Python 검사, 설치 앱의 실제 조작과 PDF 인쇄 미리보기는 이번 집중 검사 범위에서 제외했다. 작업 트리와 새 `origin/main` 기준 병합 트리에서 `git diff --check`를 통과했고, 새 기준 대비 변경은 CSV·TSV 관련 파일 11개다. 작업 트리에는 그래프가 커밋할 변경을 남겼고, GitHub 필수 검사와 기존 배포 인계를 사용한다.
