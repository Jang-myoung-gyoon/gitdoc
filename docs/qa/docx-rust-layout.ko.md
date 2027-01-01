# 일반 본문 DOCX Rust 조판

데스크톱 본문 편집은 문단과 런을 OOXML에서 읽고 글꼴을 직접 조판합니다. 페이지 크기와 여백, 기본 문단 정렬, 문단 간격, 자동·고정·최소 줄간격, 한글 완성형과 일반 라틴 문자의 혼용을 지원합니다. 굵기, 기울임, 한 줄 밑줄, RGB와 크기를 문자 구간별로 적용합니다. 명시한 글꼴의 정확한 글꼴 파일이 필요합니다. 글꼴 선언이 비어 있으면 동봉한 NanumMyeongjo를 사용하며 이 글꼴의 기울임은 윤곽선을 기울여 그립니다.

단일 구역에서 일반 문단과 같은 문단 내부의 줄바꿈, 문단 나누기, 명시한 문단 앞 쪽 나눔 및 문단 단위 쪽 이동을 지원합니다. 문단 내부의 쪽 분할, 양쪽 정렬, 테마 글꼴과 복합 스타일, 머리글·바닥글·표·그림·필드·변경 추적이 필요한 문서는 LibreOffice를 사용합니다. 편집 캔버스에 이 경로를 표시합니다. 페이지 간 이동이나 서식 변경 후 적격성을 다시 판단합니다. 버전 비교의 읽기 미리보기에는 같은 조판의 검색 가능한 PDF를 사용하며 변환 캐시는 별도 경로에 둡니다.

직접 지정한 `w:keepNext` 두 문단이 한 쪽에 들어가면 함께 배치합니다. 쌍 안의 여러 줄 문단에는 `w:keepLines`가 필요합니다. 세 문단 이상의 연쇄, 쌍 안에서 강제 쪽 나눔이 필요한 경우, 한 쪽보다 큰 쌍, 스타일에서 상속된 `w:keepNext`는 기존 LibreOffice 경로를 사용합니다.

[rustybuzz](../../desktop/native/Cargo.toml)로 글리프를 배열하고 tiny-skia로 래스터를 그립니다. 화면의 캐럿, 선택 및 렌더는 같은 좌표를 사용합니다. 편집은 기존 OOXML 직접 수정과 버전 저장·검토를 통과합니다. 입력이 확정된 뒤 처음 표시되는 새 본문은 Rust 프레임으로 그립니다. 응답을 기다리는 동안에는 이전 프레임을 표시합니다.

편집 캔버스는 문서 리비전에서 쪽별 그리기 계획과 글자 좌표를 함께 생성합니다. 새 리비전은 전체 쪽 배치를 다시 확정하고, 이미 그린 쪽의 계획과 좌표가 그대로면 PNG를 재사용합니다. 같은 리비전에서 다른 쪽을 볼 때는 그 쪽의 계획으로만 그립니다. 저장한 버전을 같은 데스크톱 브리지에서 다시 열 때는 저장 바이트의 SHA-256과 글꼴 정책, 사용한 글꼴 파일 및 렌더러가 일치해야 저장 프레임을 재사용합니다.

BetterOffice의 고정 배포물은 빌드와 전이 의존성의 라이선스를 확인해야 채택할 수 있습니다. 이번 구현은 잠금 파일로 재현한 rustybuzz, tiny-skia, unicode-linebreak와 기존 GitDoc 헬퍼로 일반 본문 범위를 지원합니다. macOS와 Windows 패키징은 같은 헬퍼와 추가 의존성 고지를 동봉합니다. [후보 검토](../office-engine-candidates.ko.md) [라이선스 목록](../../desktop/native/docx-licenses/NOTICE.txt)

## 합성 검증

`sh desktop/test-text-pixels.sh docx-rust`는 메모리 저장소와 실패 센티널로 변환 호출을 확인합니다. 지원하는 경로의 빈 편집 캐시, 대상 픽셀 변화, 보호 좌표·RGB, 서식과 개행의 OOXML 독립 판독, Undo/Redo 및 원래 확장자의 새 버전 재열기를 검사합니다. `sh desktop/test-text-pixels.sh engine-docx-rust-canvas`의 macOS CGL 오프스크린 단계는 실제 편집기 위젯과 브리지를 연결해 드래그·입력·화면 프레임을 검사합니다. 설치본 결과는 출시 QA 기능 목록의 플랫폼별 항목에서 확인합니다. [회귀 검사](../../tests/test_docx_rust_layout.py) [출시 QA](../../qa/release/catalog.json) [공통 픽셀 판정](text-edit-preservation.md)

기준 `2b109028dcc191c708716e6bca5b1839601290b3`의 그래프 작업 트리에서 다음을 확인했습니다.

| 실행 범위 | 관측 결과 |
| --- | --- |
| macOS arm64 데스크톱 Python 브리지 및 Rust 헬퍼 | 합성 검사 7개 통과. 첫 열기와 편집·서식·Undo/Redo·재열기에 Rust 조판 10회, soffice 0회, 편집 PDF 캐시 파일 0개. 확정 프레임 8표본 p50 72 ms, p95 75 ms. 지원 밖 표는 실패 센티널을 1회 호출했습니다. |
| macOS arm64 네이티브 CGL 오프스크린 | 실제 편집 위젯의 드래그, 입력·IME 확정, Undo/Redo, 저장·재열기 통과. 즉시·확정·재열기에서 보호 문단 RGB 차이 0, 확정·재열기 좌표 동일. 응답 대기 화면은 기존 대상 픽셀을 표시했고 확정 시 대상 픽셀 438개가 바뀌었습니다. soffice 0회, 편집 PDF 캐시 파일 0개. 첫 열기 639 ms, Apple Software Renderer에서 입력과 두 번의 화면 읽기를 포함한 확정 833 ms(1표본). 소프트웨어 화면 측정은 공통 성능 목표인 500 ms를 넘었습니다. |
| 호환성 회귀 | 네이티브 데스크톱 회귀 126개 통과. DOCM 보존, Office 원본·런 보존, 기존 DOCX 캐시와 입력 병합, PDF 편집, QA 카탈로그와 CI 범위 검사도 통과했습니다. 실제 LibreOffice 변환이 필요한 기존 테스트의 일부는 이 환경의 중첩 샌드박스 제한 또는 실행 옵션으로 건너뛰었습니다. |
| macOS 및 Windows 설치본 | 설치본 검증과 Windows 실행은 통합 검증 대상으로 남아 있습니다. |

## `keepNext` 문단 쌍의 검증

공식 `main`의 `18213e9e2b1af4d7dd38315262a6345f7f32f51b`에서 PR #164의 병합 커밋 `d430d03`과 후보 HEAD `0dffd219`가 모두 조상임을 확인했습니다. 기존 합성 일반 본문은 Rust에서 열렸고, 새 합성 문서는 직접 지정한 `w:keepNext` 때문에 LibreOffice 경로를 탔습니다.

고정 합성 파일은 NanumMyeongjo·Arial, 직접 지정한 색·굵기·기울임, 기존 소프트 줄바꿈을 포함합니다. 2쪽의 본문 오프셋 7에서 Shift+Enter를 입력하면 문단 쌍이 3쪽으로 이동하고 뒤 문단은 4쪽으로 넘어갑니다. 후보에서 1쪽의 픽셀·좌표와 2쪽의 보호 문단을 비교하고, 원본 버전과 다른 문단의 OOXML, Undo/Redo, 새 버전의 확장자와 재열기 프레임을 대조합니다.

`qa/perf/docx_keep_next.py --samples 20 --output <경로>`를 기준 및 후보 체크아웃에서 각각 실행합니다. 기준에서 실행할 때는 이 측정 스크립트와 합성 픽스처 생성 함수만 복사하고, 그 체크아웃에서 빌드한 `gitdoc-pdf`를 지정합니다. 각 표본은 새 합성 데이터베이스를 사용하고 같은 소프트 줄바꿈, 저장, 재열기를 실행합니다. 열기·편집·재열기 시간에는 PNG 디코드가 포함됩니다. 실제 표시 시점은 네이티브 화면 및 셸 추적에서 확인합니다. LibreOfficeKit 시작 시도, 내보내기 호출, soffice 실행 시도 및 성공을 따로 집계합니다.

macOS arm64에서 동일한 문서 SHA-256 `168487bd6c5834cba8d072c4cc02adc58b3a350cab69db4d65e59a701b4a4718`로 20회씩 시도했습니다. 기준은 중첩 샌드박스가 LibreOfficeKit 시작·soffice 실행을 각각 20회 막아 완료 표본이 0개였습니다. 기준 전체 경로의 p50/p95 및 Windows 설치본 결과는 별도 검증이 필요합니다.

| 구간 | 기준 p50/p95 (ms) | 후보 p50/p95 (ms) | 후보 조판 / 쪽 그리기 (20회 합계) |
| --- | --- | --- | --- |
| 처음 열기 | 미측정 | 91.4 / 125.5 | 20 / 20 |
| Shift+Enter | 미측정 | 89.9 / 152.4 | 20 / 20 |
| 버전 저장 | 미측정 | 8.2 / 12.9 | 0 / 0 |
| 새 버전 재열기 | 미측정 | 10.2 / 17.0 | 0 / 0 |

후보에서 LibreOfficeKit과 soffice 호출은 네 구간 모두 0회였습니다. 측정 원본은 작업 트리의 `.build/docx-comparison/baseline-20.json`과 `.build/docx-comparison/candidate-20.json`에 저장했습니다.

macOS CGL 오프스크린 프로필에서 일반 본문과 문단 쌍의 네이티브 편집을 확인했습니다. 문단 쌍은 실제 캔버스의 클릭·Shift+Enter·Command+Z·Command+Shift+Z를 거쳐 저장한 뒤 같은 쪽과 글자 좌표로 재열렸습니다. 브리지 합성 검사 11개, 데스크톱 네이티브 회귀 검사 126개, QA 카탈로그 검사 3개가 통과했습니다. 확대 Python 회귀 검사에서는 LibreOffice가 필요한 변경 추적 캔버스 1건이 기준과 후보에서 같은 샌드박스 오류를 냈습니다. CGL 추적과 화면은 테스트 프로필이 출력한 증거 디렉터리에 저장했고 테스트 앱과 브리지 종료를 확인했습니다.

## 본문 자간 확장

지원하는 DOCX 본문에서 문자 서식의 `w:spacing` 0–60twip을 글리프 배치, 줄바꿈, 캐럿, 데스크톱 읽기 미리보기에 함께 적용합니다. 글자별 배치를 확정할 수 있는 경우 최대 3pt까지 지원합니다. 음의 자간, 3pt를 넘는 값, 여러 글자가 하나의 글리프 묶음으로 조판되는 경우, 자간 때문에 한글 단어 내부에서 끊기는 여백 경계는 LibreOffice를 사용합니다. 음의 자간 −20twip의 한글·영문 혼합 대조군은 전환 지점에서 기준기와 최대 2.03pt 차이가 있었습니다. [OOXML 문자 간격](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.spacing?view=openxml-3.0.1) · [LibreOffice Writer DOCX 가져오기 소스](https://raw.githubusercontent.com/LibreOffice/core/master/sw/source/writerfilter/dmapper/DomainMapper.cxx)

macOS 27.2.1 arm64의 LibreOfficeDev 26.8.0.0.alpha0 빌드 `2c87e51eeaa2b413ff4ae097b2705eea1995d8e5`에서 `tracking_fixture()`로 만든 세 합성 DOCX를 비교했습니다. 기준기는 파일별 격리 프로필과 저장소의 NanumMyeongjo 글꼴만 지정한 Fontconfig로 실행했습니다. 각 헤드리스 변환 프로세스는 정상 종료했습니다. REA의 기존 Writer 설치본 관찰 자료를 대조했습니다. 이번 빌드에서 시도한 REA의 plist 분석은 macOS 프로세스 헬퍼의 Swift 모듈 캐시 쓰기가 거절돼 산출물을 얻지 못했습니다. [기존 Writer 관찰](../libreoffice-writer-rea.ko.md)

0·1·3pt 모두 기준기와 읽기 미리보기에서 1쪽으로 나왔습니다. 대상 글자 순서와 줄 경계가 일치했고, 가로 글자 원점의 최대 오차는 0.10pt였습니다. 두 줄의 간격은 26pt였습니다. 비교 허용치는 쪽 크기 0.03pt, 가로 원점 0.45pt, 줄 간격 0.10pt였습니다. 두 엔진의 PDF 페인트 차이는 동일한 2배 래스터화의 비교 이미지에 남겼습니다. 보호 문단의 좌표와 픽셀은 Rust 편집 전후에 정확히 일치했습니다. 재열기한 버전의 글자 간격 속성과 캔버스가 저장 전과 일치했고 지원 케이스에서 LibreOffice 탐색과 실행 시도는 0회였습니다. 미지원 대조군은 각각 폴백을 시도했고 원본 바이트를 보존했습니다.

세 파일의 PDF 생성 시간 중앙값은 LibreOffice에서 새 프로필 2,029ms, 같은 프로필로 새 프로세스를 실행했을 때 1,603ms였습니다. Rust 읽기 미리보기는 캐시 미적중 137ms, 적중 2.2ms였습니다. macOS의 기존 CGL 오프스크린 편집·저장·재열기 회귀도 통과했습니다. 자간이 있는 파일의 Windows·배포본 실행과 화면 표시 시간은 미측정입니다. `.build/docx-tracking/`에 합성 입력, 글꼴과 입력 해시, 비교 이미지, 추출 좌표와 실행 로그를 보존했습니다. 로컬 테스트는 `sh desktop/test-text-pixels.sh docx-rust`로 재현합니다.

후보 `0e3303c`의 macOS VM에서 `spacing-60.docx` 본문 편집 중 2벌식 r·k가 조합 중 `ㅏ`만 표시했고, 확정한 호환 자모가 Rust 조판의 지원 문자 범위를 벗어나 LibreOffice 폴백을 시도했습니다. macOS의 Apple 2벌식 첫 키 재시도가 HWP/HWPX 본문에만 켜져 있었기 때문입니다. 이제 Rust DOCX 본문이 입력 초점을 가진 프레임에서도 같은 재시도를 요청합니다. 재시도 요청과 `가` 확정 후의 Rust 조판 요청은 데스크톱 회귀 `rust_docx_body_opts_into_the_korean_first_key_retry`에서 확인합니다.

## 미리보기·인쇄·PDF 내보내기 공통 경로

지원하는 DOCX의 저장 버전은 데스크톱 읽기 화면, 웹 미리보기와 PDF 내보내기, MCP 미리보기·비교·내보내기, 데스크톱과 CLI 인쇄에서 같은 Rust PDF를 사용합니다. 진입점은 [preview_version](../../src/gitdoc/entrypoints/formats.py)이고, 조판과 캐시는 [docx_reader_preview](../../src/gitdoc/adapters/documents/preview.py)가 맡습니다. 헬퍼가 없거나 문서가 지원 범위를 벗어나면 LibreOffice로 변환합니다. 지원 여부는 문서 해시, 헬퍼, 글꼴 정책별로 프로세스 안에 기억하므로 쪽마다 본문을 다시 판정하지 않습니다. 폴백은 렌더 추적의 `docx_reader_fallback`에 예외 종류만 남깁니다.

이 PDF의 글자는 144dpi 이미지 대신 글리프 윤곽선으로 그리므로 인쇄와 확대에서 선명합니다. 검색용 투명 텍스트에는 문단 단위 구조 태그를 붙입니다. LibreOffice PDF와 달리 글꼴 파일을 포함하지 않고, 문서 제목·작성자·언어 정보를 기록하지 않습니다. 한쪽 버전만 지원 범위에 드는 비교에서는 두 엔진의 래스터와 좌표 차이가 변경 영역으로 표시될 수 있습니다.

회귀는 `tests/test_docx_rust_layout.py`의 `test_web_mcp_print_and_pdf_export_share_native_pages_without_office`, `test_vector_pdf_matches_the_editing_canvas`, `test_shared_pdf_falls_back_once_and_preserves_unsupported_documents`입니다. 공통 경로의 LibreOffice 탐색·실행 0회, 캔버스와 벡터 PDF의 잉크 경계 차이 2px 이하(2배 래스터), 미지원 표 문서의 폴백과 원본 보존을 확인합니다. 작성 세션에서는 `cargo`와 Python 실행이 허용되지 않아 빌드와 이 회귀를 실행하지 못했습니다. 이 PDF와 LibreOffice의 인쇄 결과 대조, 냉간·재실행 시간, macOS·Windows 설치본도 미실행입니다.

후보 `6763ec4`의 여러 쪽 PDF에서는 투명 텍스트의 글꼴 크기가 줄 상자 높이와 같았습니다. Poppler 26.11.0은 이 크기로 인접 줄의 텍스트를 묶어 한글과 영문을 섞었습니다. 투명 Type 3 글리프를 줄 중심에 놓고 글리프의 세로 경계를 확장해 선택 상자를 유지하면서 텍스트 크기를 줄였습니다. 기존 내보내기 회귀는 MCP가 저장한 3쪽 합성 DOCX PDF의 줄 순서를 PDFium과 Poppler의 기본·레이아웃 추출로 대조합니다. 벡터 PDF 회귀는 캔버스와 PDFium의 첫 글자 선택 상자도 대조합니다.

같은 후보의 사전 빌드로 합성 파일에서 문제를 재현했습니다. 새 수치를 PDF 스트림에 적용한 실험 사본에서는 두 엔진이 세 쪽 모두 원문 순서로 추출했습니다. 두 엔진의 전후 픽셀은 144dpi에서 같았고 PDFium의 글자 선택 좌표도 일치했습니다. 수정된 Rust 헬퍼의 빌드와 회귀는 그래프 검증에서 확인합니다.

Poppler가 없는 호스트에서는 Poppler 추출 대조를 실행하지 않고 로그에 남깁니다. 대신 모든 호스트에서 PDF에 저장된 텍스트 행렬을 읽어 행의 순서와 글자 수, 명목 글자 크기가 줄 간격의 절반보다 작은지 검사합니다. Poppler 추출 대조는 Poppler를 설치하는 macOS CI 작업에서 실행합니다.

## DOCM 저장 버전

매크로 문서의 본문은 DOCX와 같은 OOXML이므로 저장 버전의 미리보기·인쇄·PDF 내보내기에 같은 조판을 사용합니다. 지원 여부는 DOCM 본문 형식, 내부 `vbaProject.bin` 연결, 위의 DOCX 본문 조건으로 판정합니다. 이 경로는 매크로 프로젝트를 읽거나 실행하지 않으며 저장된 원본을 바꾸지 않습니다. 패키지 서명, 편집 제한, 켜진 변경 추적, 손상되거나 외부를 가리키는 매크로 연결이 있으면 매크로를 막은 기존 LibreOffice 변환을 사용합니다. VBA 프로젝트 서명은 배치에 영향이 없어 허용하며 유효성은 판정하지 않습니다.

DOCM 편집 캔버스는 블록 번호 체계가 달라 LibreOffice 프레임을 계속 사용합니다. 편집 화면과 저장 버전 미리보기의 래스터가 다를 수 있습니다.

회귀는 `test_docm_uses_the_docx_model_and_rejects_other_packages`와 `test_docm_preview_print_and_pdf_match_docx_and_keep_macro_parts`입니다. 같은 본문의 DOCX와 쪽별 픽셀을 대조하고, 본문 수정 후 원래 확장자로 저장·재열기했을 때 매크로와 서명 파트의 바이트, LibreOffice 탐색·실행 0회를 확인합니다. 표가 있는 DOCM의 폴백은 `test_shared_pdf_falls_back_once_and_preserves_unsupported_documents`에서 확인합니다. 작성 세션에서는 Python 스크립트와 `cargo` 실행이 허용되지 않아 이 회귀를 실행하지 못했습니다. LibreOffice의 DOCM 결과와 직접 비교하지 않았고 macOS·Windows 설치본도 미실행입니다.

표·개체의 배치와 원본 보존, 호환 형식 변환 및 기타 포맷은 [LibreOffice 대체 수용 목록](../libreoffice-replacement-acceptance.ko.md)에서 추적합니다.
