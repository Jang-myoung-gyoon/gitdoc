# 파일 왕복·매크로 기능표 (F373–F381)

작업 트리 `3b9bcb914f8d4b198a65ea187df458bf`의 서명 검사 후보 `160d6a9`는 `5b12b4e6236431119d869724c7a2e4840ceeb860`를 기반으로 한다. 이번 후속에서 로컬 `origin/main`의 `b8d367f7b05a1098dd277aa57eecd92d75f245d8`까지 대조했다. 이 구간에서 서명 검사, 저장 브리지 및 해당 회귀 파일의 변경은 없었다. [공개 PR 목록](https://github.com/Jang-myoung-gyoon/gitdoc/pulls)의 캐시에는 HWP/HWPX 편집 후보가 있었지만 GitHub API DNS 오류로 최신 열린 PR과 공식 원격 SHA를 재확인하지 못했다. 운영 실행 목록과 실행 URL은 미확인이다. 아래 후속 단위는 배정 전 열린 PR 및 운영 실행과 다시 대조한다.

외부 기능표의 SHA-256 `f824cf0d737b45463dbabc653deb7d8998c3bf2518fbbea84763de9393d99672`와 TSV의 해당 행을 확인했다. F373–F381은 모두 공통 검증 항목이며 의사코드와 파트 해시 함수는 비교 절차의 참고 자료다. 이 행에 연결된 상용 앱의 명령 ID나 관찰된 입출력은 없다. 아래 통과 범위는 GitDoc의 합성 테스트 근거다.

| ID | 형식 및 상태 | 구현·테스트 근거 | 후속 단위와 수용 조건 |
|---|---|---|---|
| F373 | DOCM·XLSM·PPTM **브리지 통과**. DOCX·XLSX·PPTX 및 DOC·XLS·PPT에서 VBA 프로젝트가 포함된 새 파일로 변환하는 경로는 **미구현**. 빈 매크로 가능 형식에는 VBA가 없다. | [브리지의 원래 확장자 저장](../../desktop/bridge.py), [빈 문서](../../blank_documents.py), [합성 파트 내보내기와 재등록](../../tests/test_additional_formats.py) | 1차 후속. Office에서 만든 무해한 합성 VBA를 가진 세 형식으로 등록·편집·원래 형식 저장·재열기·렌더. 각 형식의 GUI 검증과 외부 편집기 재열기까지 기록. |
| F374 | DOCM 본문, XLSM 셀, PPTM 슬라이드 텍스트 **브리지 통과**. VBA 기능 보존 전반은 **부분**. DOC·XLS·PPT의 프로젝트 편집 왕복은 **포맷 제한**. | [직접 OOXML 쓰기](../../editing.py), [세 형식에서 대상 XML만 변경](../../tests/test_additional_formats.py), [DOCM 캔버스 서비스 Undo/Redo 및 비교](../../tests/test_office_docm_editing.py). [기존 DOCM 실행과 렌더링 범위](../docm-editing-qa.ko.md). | 1차 후속. 실제 VBA 스트림·서명·관계·콘텐츠 유형과 원본·이웃의 동일성 확인. 편집 범위별 GUI Undo/Redo와 재열기. |
| F375 | DOCM·XLSM·PPTM 및 DOC·XLS·PPT **미구현**. ODF 스크립트는 별도 구조다. | [지원 편집 작업](../../editing.py)에 VBA 소스 편집 경로가 없다. | 2차. F374와 F377 검증 이후 무해한 모듈만 바꾸고 저장·재열기, 원본과 다른 모듈 보존, 서명 상태 변화 및 실행 0건 확인. 바이너리 형식은 F379에 의존. |
| F376 | DOCM·XLSM·PPTM, DOC(X)·XLS(X)·PPT(X), ODT·ODS·ODP 및 CSV·TSV의 **Office 변환 프로필 통과**. HWP·HWPX는 별도 rhwp 경로. 실제 실행·외부 요청 계측은 **부분**. | [공통 LibreOffice 프로필](../../preview.py), [편집·내보내기 변환](../../desktop/exporting.py), [추출](../../extract.py), [프로필 회귀](../../tests/test_font_policy.py). | 모든 단위의 공통 수용 조건. 대상 플랫폼에서 무해한 자동 실행 이벤트의 파일 표식과 통제된 외부 연결 수신 건수가 등록·미리보기·편집·내보내기·재열기 모두에서 0건인지 확인. |
| F377 | DOCM·XLSM·PPTM **부분**. VBA 프로젝트·서명 파트의 읽기 상태와 패키지 서명 연결 구조를 브리지에서 확인한다. 패키지 서명은 원본 관계·콘텐츠 유형·서명 XML을 검사하며 불완전·읽기 실패·연결됨(미검증)을 구분한다. 암호학적 유효·무효 및 인증서 신뢰 판정과 사용자 화면은 **미구현**. 바이너리 Office 및 HWP 계열의 서명 검사도 **미구현**. | [OPC 상태 검사와 편집 제한](../../editing.py), [서명 없음·누락되거나 외부인 대상·잘못된 콘텐츠 유형·불완전하거나 손상된 XML·존재하지만 미검증을 대조하고, 편집 차단 및 바이트 단위의 내보내기·재등록을 확인하는 회귀](../../tests/test_additional_formats.py). | 1차 후속. VBA와 패키지 서명을 따로 검사. 임시 테스트 인증서로 서명한 합성본, 검증 대상만 변조한 사본 및 미서명본을 사용해 암호학과 인증서 신뢰 결과를 각각 확인. UI 표시와 QA도 함께 적용. |
| F378 | ODT↔DOCX, ODS↔XLSX, ODP↔PPTX 변환 경로 **부분**. DOCM·XLSM·PPTM의 ODF 변환은 **포맷 제한**. | [기존 형식 매핑](../../desktop/exporting.py), [합성 ODF 저장·재열기 회귀](../../tests/test_additional_formats.py). | 3차. F376을 조건으로 양방향 변환에서 삽입·실행 취소·다시 실행·재열기·렌더와 머리글·표·수식·차트·슬라이드 개체 보존 및 차이를 검사. |
| F379 | DOC↔DOCX, XLS↔XLSX, PPT↔PPTX **부분**. VBA가 있는 XLS·PPT의 변환 편집은 **포맷 제한**. | [변환 편집 보호](../../desktop/exporting.py), [DOC 구조와 왕복 검증](../../desktop/legacy_word.py), [기존 DOC QA](../legacy-doc-structure-lane.ko.md), [XLS·PPT 기본 왕복 테스트](../../tests/test_additional_formats.py). | 4차. F376을 조건으로 복합 합성 파일에서 페이지 구역·개체·표·인접 셀·슬라이드 레이아웃과 원본 유지, 내보내기 및 재열기 검사. |
| F380 | HWP↔HWPX **부분**. rhwp 변환과 페이지 검사 경로가 있으며 편집 대상별 보존 범위가 다르다. | [형식 변환](../../desktop/exporting.py), [셀 편집 회귀](../../qa/engine_contracts/hangul_regressions/test_hangul_table_cells.py), [별도 호환 저장 후보](https://github.com/Jang-myoung-gyoon/gitdoc/tree/codex/compatible-save-formats) 로컬 추적 SHA `8bb8118`. 열린 PR 여부 미확인. | 5차. rhwp 지원 버전 필요. 본문·표·도형·그림·구역·인접 개체를 합성해 양쪽 형식으로 왕복하고 구조와 렌더링을 검사. |
| F381 | CSV·TSV 필드·인코딩 **회귀 근거 있음**. 시트 구조·수식 의미·서식·개체·병합은 **포맷 제한**. 변환 손실 안내 및 구조 점검은 **미구현**. | [구분 텍스트 서비스](../../delimited.py), [인코딩 및 인접 레코드 회귀](../../tests/test_additional_formats.py). 개행 보존 별도 로컬 그래프 후보 `5a7db6a`는 기준 커밋에 포함되지 않았다. | 6차. 두 형식의 개행 보존 후보와 대조 후 BOM·인코딩·끝 빈 셀·인용 필드·수식처럼 보이는 텍스트를 검사. 표 형식 구조를 내보낼 경우 저장 전 손실을 명시하고 재열기에서 대조. |

## 구조 상태와 출처

브리지 `macro_status`는 지정한 저장 버전의 VBA 프로젝트, VBA 서명, OPC 패키지 서명 상태를 별도로 반환한다. `present_unverified`는 중복이나 자기 참조 없이 VBA 서명 관계의 대상 파트를 ZIP 체크섬까지 읽었거나, 패키지 서명 원점에서 올바른 콘텐츠 유형과 기본 XML 요소를 갖춘 서명 파트가 연결됐다는 뜻이다. `incomplete`는 표식은 있지만 관계·파트·필수 구조의 연결이 불완전한 상태다. `unreadable`은 파일, 검사 대상 파트, 관련 메타데이터를 읽을 수 없는 상태다. ZIP 체크섬이 손상된 VBA 파트는 해당 상태 필드에서만 읽기 실패로 표시한다. `absent`는 지원하는 구조 표식이 발견되지 않았다는 뜻이다. 편집 경로에서는 서명 표식에 대해 기존 보호를 그대로 적용한다. [OPC 디지털 서명 구조](https://learn.microsoft.com/en-us/previous-versions/windows/desktop/opc/digital-signatures-overview)

기술 근거는 [Microsoft VBA 프로젝트 파트 명세](https://learn.microsoft.com/en-us/openspecs/office_standards/ms-offmacro2/5f8fa94a-5c40-41b8-9c68-3d1229067246)와 [VBA 서명 파트 명세](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xlsb/8fbb98c8-bf03-429e-b6e8-ae024539b5b9), LibreOffice의 [보안 설정](https://sources.debian.org/src/libreoffice/4:25.2.3-2%2Bdeb13u5~bpo12%2B1/officecfg/registry/schema/org/openoffice/Office/Common.xcs), [Writer 링크 설정](https://github.com/LibreOffice/core/blob/master/officecfg/registry/schema/org/openoffice/Office/Writer.xcs), [Calc 링크 설정](https://github.com/LibreOffice/core/blob/master/officecfg/registry/schema/org/openoffice/Office/Calc.xcs)이다.

출시용 QA는 [기능 목록](../../qa/release/catalog.json)의 `editor.macro-preservation`에서 관리한다. 이 단계의 VBA와 서명 파트는 연결된 합성 자리표시자다. 저장·재열기 및 파트 바이트 비교에 사용했다. 실제 VBA 모듈, 신뢰 체인, Windows·Linux CI와 설치본 GUI 검증은 후속 항목으로 남아 있다.

## VBA 파트 읽기 검증

- 후속 기준은 배정 트리의 `c4cb77f`다. 로컬 추적 `origin/main` `5c8d1611d319847de0de6bcd454371389c9443c4`에는 XLSX·XLSM 시트 추가 저장이 포함되어 있어 XLSM 후속 검증의 편집 경로에 포함해야 한다. 열린 PR과 운영 실행의 최신 원격 상태는 이 역할에서 확인하지 못했다.
- macOS 27.2.1에서 DOCM·XLSM·PPTM별로 VBA 프로젝트 또는 VBA 서명 파트만 손상시킨 합성 패키지 6건을 검사했다. 손상된 파트만 읽기 실패로 보고했고 같은 형식 저장·재등록 뒤 나머지 상태, 저장본과 원본 바이트가 일치했다. 별도 JSON Lines 브리지에서도 세 형식의 손상된 VBA 서명을 검사했으며 프로세스는 종료 코드 0으로 끝났다.
- 대상 매크로·패키지 서명 5건, Office 편집 26건, Office 변환 프로필을 포함한 글꼴 검사 8건, 출시 QA 카탈로그 및 도구 검사 20건이 통과했다. Office 편집 검사 4건은 렌더러 또는 글꼴이 필요해 건너뛰었다. 전체 Python 검사에서 보고된 오류 23건은 기준 `5b12b4e`에서도 같은 테스트에서 재현됐다. 중첩 변환 샌드박스와 테스트 HTTP 서버의 로컬 소켓 제한이 해당 환경의 전체 검증을 막았다.
- 이 후속의 검사 범위는 ZIP 파트 읽기와 브리지 저장이다. 실제 무해한 VBA 모듈의 왕복, 암호학적 유효성, 네이티브 화면·렌더 및 플랫폼별 CI는 표의 후속 단위에 남아 있다. Orca CLI가 없어 이번 후속의 GUI 조작은 수행하지 못했다.

## 서명 구조 후속 검증

- macOS 합성 DB에서 DOCM·XLSM·PPTM별 패키지 서명 7가지 상태를 대조했다. 내부 연결, 원점만 존재, 대상 누락, 외부 대상, 서명 값 누락, 콘텐츠 유형 오류, 손상된 XML을 검사했다. 각 사례에서 편집 거부와 같은 형식 저장·재등록 후 바이트와 상태 보존을 확인했다.
- 실제 JSON Lines 브리지 프로세스로 3개 형식의 연결된 서명과 원점만 있는 서명을 각각 저장·재등록했고 종료 코드 0을 확인했다. 매크로 대상 회귀, Office DOCM 편집 회귀, 변환 프로필이 포함된 글꼴 회귀 및 출시 카탈로그 검사도 통과했다.
- 이번 실행 범위는 합성 파트와 브리지다. 실제 무해한 VBA 프로젝트, 서명 암호학 검증, 렌더링 및 네이티브 GUI, 플랫폼별 CI, 실행·외부 요청 계측은 표의 후속 단위에서 확인한다.

## 선행 후보 `160d6a9`의 실행 결과

- 매크로 대상 회귀 4건, 기본 형식 생성·재열기 1건, 변환 프로필 포함 글꼴 회귀 8건, QA 카탈로그 3건 통과. Office 편집 회귀 30건 중 26건 통과, 렌더러와 픽스처 글꼴이 필요한 4건은 건너뛰었다. XLSM·XLSX 및 CSV·TSV의 브리지 저장도 통과했다. 별도 JSON Lines 프로세스에서 합성 DOCM 등록과 `macro_status` 반환값을 확인하고 표준 입력을 닫아 종료 코드 0을 확인했다.
- macOS 27.2.1에서 LibreOfficeDev 26.8.0.0.alpha0으로 매크로가 없는 합성 DOCM·XLSM·PPTM의 PDF 렌더링과 XLS·ODS의 수식 왕복을 확인했다. 일반 XLS·ODS 검사는 중첩 `sandbox-exec`의 코드 71로 실패했다. 재실행에서는 합성 파일에 한해 테스트 프로세스에서 중첩 실행 호출을 대체하고 실제 변환기와 GitDoc 프로필을 사용했다. 플랫폼별 외부 요청 0건의 계측은 별도로 남는다.
- macOS GitDoc 0.1.9 개발 빌드와 코드 서명 검사는 통과했다. 시작한 격리 네이티브 프로세스는 테스트 DB 초기화 전에 종료됐다(`SIGABRT`). 해당 프로세스의 종료를 확인했고 브리지 PID는 생성되지 않았다. Orca CLI도 이 환경에서 찾을 수 없어 GUI 조작 증거는 확보하지 못했다. `git diff --check` 통과.
