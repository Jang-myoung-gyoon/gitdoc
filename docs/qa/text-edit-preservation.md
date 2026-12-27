# 텍스트 편집 픽셀·배치 보존 검사

그래프가 배정한 기준은 `52ef338b8e9dfef3d06bdd7abff0053580b0c3f0`이다. 재검증 시점의 로컬 `origin/main`은 `8708818640e9184ff769c9f642d55c2d374f9c52`이며, 범위별 CI 병합 커밋 `635b647248d1924a0d397e060307194490eae7be`, Office 컨테이너와 형식별 그룹을 포함한다. 원격 상태는 로컬 추적 참조까지 확인했다. [PR #55](https://github.com/Jang-myoung-gyoon/gitdoc/pull/55) [PR #57](https://github.com/Jang-myoung-gyoon/gitdoc/pull/57) [PR #59](https://github.com/Jang-myoung-gyoon/gitdoc/pull/59)

DOCX 본문과 표 셀의 줄 끝 Enter, 다른 줄 및 같은 줄 뒤쪽 부분 크기에 독립 렌더 검사를 추가했다. 실제 브리지의 렌더 완료·Undo/Redo·동일 형식 재열기를 고정 좌표에서 비교한다. Enter만 입력한 상태와 새 줄에 글자를 입력한 상태를 각각 확인한다. 이 환경에서 옵션을 켠 DOCX 검사 6개는 초기 기준 프레임의 중첩 `sandbox-exec` 종료 코드 71로 중단됐다. Office 소스·데이터 14건, HWPX 소스 4건, PDFium 8건이 통과했다. HWP/HWPX 셀은 지원 rhwp가 없어 건너뛰었다. PPTX 평행 이동 대조군은 보호 0개, 단일 글자 이동은 보호 7개를 검출했다. PDF의 재색칠·오래된 프레임 실패 증거도 다시 생성했다. 전경 앱은 시작하지 않았으며 검사 명령은 모두 종료했다. [DOCX 렌더 로그](../../.build/text-pixels.Zx5vgyrD/word-render.log) [Office 소스와 주입 증거](../../.build/text-pixels.3EY3qTkY) [HWPX 로그](../../.build/text-pixels.FkJOhjdM) [PDFium 로그와 PNG](../../.build/text-pixels.uLR4Yhju)

최신 전체 Python 재검증은 합성 DB에서 157건을 수집했다. 종료 코드 1의 원인인 오류 18건의 이름을 배정 기준과 대조해 모두 일치함을 확인했다. 변환기·미리보기 오류 14건과 로컬 소켓 바인딩 오류 4건이 같았다. 건너뜀 19건에는 선택 실행인 DOCX·PPTX 렌더가 포함된다. 전체 프로필과 macOS·Windows 설치본 통과는 미검증이다. [후보 로그](../../.build/text-qa-full.sOBu73o5/run.log) [배정 기준 로그](../../.build/python-pixel-base.a5bXlhDL/run.log)

PPTX 독립 렌더 검사는 글상자·그룹 글상자·표 셀의 다른 줄 및 같은 줄 뒤쪽 부분 크기·색까지 확대했다. 실제 브리지 렌더 완료, Undo, Redo, 같은 형식 재열기를 비교한다. 보호 좌표는 편집 전 페이지에 고정한다. 대상 세 글자의 렌더 크기·색과 RGB 변화, Redo·재열기의 대상 좌표와 픽셀 일치도 확인한다. Office 소스·데이터 검사 14건과 PDF 합성 렌더 검사 8건이 통과했다. 합성 래스터에서 정상 크기·색 변경과 이력이 통과했고, 최초 렌더를 기준 프레임으로 바꾼 대조군은 실패했다. 이 환경에서 PPTX 독립 렌더는 Enter 3건과 부분 서식 12건 모두 기준 프레임 변환에서 `sandbox-exec` 종료 코드 71로 중단됐다. Office 렌더와 네이티브 즉시 화면은 미검증이다. [Office 소스·데이터 로그](../../.build/text-pixels.EMFt1PE1) [PDF 로그 및 PNG](../../.build/text-pixels.kRc25rqm) [PPTX 변환 로그](../../.build/text-pixels.d8IJxw8Y) [합성 래스터 로그 및 PNG](../../.build/pptx-style-oracle.36nR8g9k)

PPTX 가운데 정렬 줄 끝 Enter에 한해 렌더된 글자의 기준점과 경계로 줄 전체의 이동량을 구한다. 글자마다 같은 이동량인지 확인하고 글꼴·크기·색과 상대 위치를 대조한다. 정수 픽셀 단위로 보호 영역만 비교하며, 대상은 페이지 원래 좌표에서 판정한다. 합성 대조군은 줄 전체를 2픽셀 이동하고 새 줄을 그렸을 때 보호 0·대상 42픽셀로 통과했다. 보호 글자 하나를 1픽셀 더 이동시키면 상대 위치와 RGB가 모두 실패했다. 보호 7·대상 42픽셀과 before/after/diff는 `.build/text-pixels.6DJ1x4HD`에 있다.

`sh desktop/test-text-pixels.sh engine-pptx-render`는 PPTX 글상자·그룹 글상자·표 셀에서 실제 `CanvasSession`의 Enter 및 후속 입력, Undo/Redo, 원래 형식 재열기의 미리보기와 PDF 글자 위치를 판정한다. 이 환경에서는 세 단위 모두 첫 미리보기 단계에서 중첩 `sandbox-exec`가 종료 코드 71을 반환해 작업 후 RGB는 미검증이다. 로그는 `.build/text-pixels.MR9VuvYJ`에 있다. 편집 키와 캐럿의 즉시 상태는 기존 합성 위젯 검사에서 다룬다. Office·PDF·HWPX 문단·설치 보고서 합성 검사 28건이 통과했고, rhwp가 필요한 HWP/HWPX 셀은 건너뛰었다. 전경 앱을 시작하지 않았고 백그라운드 검사 명령은 모두 종료했다.

최근 재검증에서 합성 Python 24건이 통과했다. DOCX의 본문과 표 셀에서 Enter만 적용한 렌더 요청을 확인하고, 이어서 실제 편집기가 보내는 이력 형식으로 Enter와 입력의 Undo/Redo 및 같은 형식 재열기를 확인했다. 표에서는 다른 글꼴 모양의 한·영·숫자 혼합 이웃 셀을 포함해 전체 본문 XML을 대조했다. 이 결과는 렌더러에 전달한 XML에 대한 검증이다. Office 로그는 `.build/text-pixels.ICTfasNy`에 있다.

PDFium에서 다른 줄과 같은 줄 뒤쪽의 부분 색 변경은 보호 0·대상 3,377픽셀이었다. 두 케이스 모두 내장 한글 글꼴로 만든 한·영·숫자 혼합 줄 두 개를 원래 좌표에서 보호했다. 부분 색을 지원하는 Latin 개체에서 소스의 선택 구간과 재열기로 발견한 색을 각각 대조했다. 보호 글자 한 개를 다시 칠한 대조군은 보호 356·대상 3,377픽셀, 오래된 프레임 대조군은 보호 0·대상 0픽셀로 각각 비교에서 실패했다. before/after/diff 및 좌표 기록은 `.build/text-pixels.acEfLZvN`에 있다. 한글 엔진 로그는 `.build/text-pixels.iDrwGG8P`에 있다. HWP/HWPX 표 셀 픽셀 케이스는 지원 rhwp가 없어 건너뛰었다.

독립 검증의 전체 Python 명령을 별도 합성 DB로 다시 비교했다. 배정 기준 125건과 현재 후보 151건에서 오류 목록이 정확히 일치했다. 두 실행 모두 종료 코드 1이며, macOS의 중첩 `sandbox-exec`로 인한 변환기·미리보기 오류 14건, 로컬 소켓 바인딩 오류 4건, 건너뜀 15건을 기록했다. 기준 로그는 `.build/python-pixel-revalidation.RStDua8p/baseline/run.log`, 후보 로그는 `.build/python-pixel-revalidation.j3At8oGw/run.log`에 있다. 전체 Python 프로필은 변환기 실행과 로컬 소켓을 허용하는 검증 워커에서 다시 판정해야 한다. macOS·Windows 설치본과 실제 파일 캔버스의 남은 조작은 미검증이다.

최신 전체 Python 비교는 같은 Python과 워크트리의 PDF 도우미를 사용했다. 기준 125건과 후보 155건에서 오류 18건의 이름이 일치했다. 후보의 건너뜀 17건에는 선택 실행인 PPTX 렌더 테스트 두 개가 포함된다. 실행 명령은 모두 종료했으며 전경 앱은 시작하지 않았다. 이 환경에서는 프로세스 목록을 조회할 수 없어 도우미 PID별 종료를 독립 확인하지 못했다. [기준 로그](../../.build/python-pixel-base.a5bXlhDL/run.log) [후보 로그](../../.build/python-pixel-candidate.3FSrdBdy/run.log)

파일 재열기 검사는 합성 DB의 수정 버전을 `save_file`로 원래 확장자의 새 파일에 내보내고, 그 파일을 `register`로 별도 문서에 등록한다. DOCX·DOCM·PPTX·PPTM 블록 폼은 재등록한 문서의 편집 블록과 XML, XLSX·XLSM은 셀 값·이웃 수식·서식, CSV·TSV는 필드·개행·인코딩, PDF는 편집 개체와 PDFium 픽셀을 확인했다. HWP/HWPX 셀 검사는 재등록한 문서의 캔버스를 열도록 구성했으며 지원 rhwp 준비 단계에서 건너뛰었다. 재검증은 Office 13건, PDF 7건, HWPX 문단 4건이 통과했다. 로그 및 PDF 대조군 이미지는 각각 `.build/text-pixels.CB1XGXk7`, `.build/text-pixels.EWbsNIJl`, `.build/text-pixels.gwNrH1nM`에 있다. 파일 내보내기와 재등록은 백그라운드 브리지에서 실행했다.

HWPX 문단 부분 크기·색과 DOCX/PPTX 캔버스 렌더 요청 검사는 같은 형식으로 내보낸 파일도 재등록해 최종 이력과 일치함을 확인했다. 로그는 `.build/text-pixels.9dPHiwQm`과 `.build/text-pixels.2sC2oUSy`에 있다. PDF 부분 색 두 검사는 저장 경로가 반환한 버전의 첫 PDFium 렌더와 별도로 내보내 재등록한 파일의 렌더를 비교했다. 두 시점 모두 원본 보호 영역 0픽셀, 대상 3,377픽셀이 바뀌었으며 두 렌더는 보호·대상에서 정확히 일치했다. 주입 및 오래된 프레임의 실패 PNG와 로그는 `.build/text-pixels.AEfykgku`에 있다. 이 세 검증에서 전경 앱을 시작하지 않았다.

이번 재검증에서는 합성 Python 27건과 네이티브 비교기·줄 끝 Enter RGB·자동 줄바꿈 3건이 통과했다. HWP/HWPX 셀 1건은 지원 rhwp가 없어 건너뛰었다. PDF 페이지 하단의 기존 줄은 초과 개행을 거부했고 수정 버전도 생성하지 않았다. 허용되는 한 줄 교체 후 PDF로 저장해 다시 열었을 때 보호 줄과 다음 페이지 전체는 각각 RGB 변경 0픽셀, 교체 대상은 8,503픽셀이었다. PDF 로그와 대조군 이미지는 `.build/text-pixels.l65dABDD`에 있다. 네이티브 가운데 Enter 검사는 같은 확장자로 내보낸 파일을 새 문서로 재등록해 캔버스에서 비교하도록 변경했다. 테스트 바이너리는 빌드됐고 DOCX는 첫 미리보기 생성 단계에서 중단됐다. 이 변경의 형식별 캔버스 RGB는 미검증이다. DOCX 실행 로그는 `.build/text-pixels.hwXo4uhN`에 있다. 전경 앱은 시작하지 않았으며 테스트 명령 종료를 확인했다. 프로세스 목록 조회 권한이 없어 도우미 PID별 종료 확인은 남았다. 전체 Python 프로필의 환경 제한과 설치본 미검증 상태는 위와 같다.

## 소스에서 확인한 편집·저장 지원

Enter는 편집 위치에 개행을 삽입하는 조작이다. '크기'와 '색'은 각 편집 단위 안에서 일부 문자만 선택하는 조작이다. 다른 줄과 같은 줄 뒤쪽은 별개의 케이스다. 지원은 코드에 구현된 경로를 뜻한다. 실제 확인 단계는 마지막 열에 표시했다. 형식 목록은 `formats.EXTENSIONS`와 데스크톱 편집 분기를 대조했다.

| 형식 | 편집 단위 | Enter | 부분 크기 | 부분 색 | 같은 형식 저장 경로 및 제한 | 이 작업에서 확보한 증거 |
| --- | --- | --- | --- | --- | --- | --- |
| HWP | 캔버스 본문 문단 | 지원 | 지원 | 지원 | `deck_page`에서 rhwp로 본문 변경. 서식은 HWPX 문단/문자 속성을 적용한 뒤 HWP로 변환. 보호 문서 및 편집 주소가 모호한 문단은 제한 | 위젯 RGB에서 다른 줄 크기 통과, 같은 줄 크기 회귀. 실제 형식 렌더·재열기 미검증 |
| HWPX | 캔버스 본문 문단 | 지원 | 지원 | 지원 | `deck_page`의 HWPX 조작 후 `deck_save`. 캔버스에 편집 가능한 문단으로 매핑돼야 함 | 다른 줄 크기 위젯 RGB 통과, 같은 줄 크기 위젯 회귀. 두 줄 위치의 부분 크기·색 브리지 이력과 같은 형식 저장본 재읽기 통과. 실제 문서 렌더·앱 재열기 미검증 |
| HWP | 지원 표 셀 | 미구현 | 미구현 | 미구현 | `edit_table_cell`로 셀 전체 단일 줄 교체. rhwp `set-cell --keep-style`와 구조 검증. 지원 셀만 변경 가능 | 렌더 완료·Undo/Redo·재열기 RGB 검사 구현. rhwp 준비 단계에서 건너뛰어 미검증 |
| HWPX | 지원 표 셀 | 미구현 | 미구현 | 미구현 | `edit_table_cell`로 셀 전체 단일 줄 교체, 섹션 ZIP 항목 갱신 | 렌더 완료·Undo/Redo·재열기 RGB 검사 구현. rhwp 준비 단계에서 건너뛰어 미검증 |
| HWP, HWPX | 문서 전체 찾기·교체 API에서 일치하는 텍스트 | 미구현 | 미구현 | 미구현 | `edit → modify_document → hancom_replace`. 동일 형식으로 교체하고 버전 저장 | 이번 픽셀 검사 미검증 |
| DOC | 캔버스에 매핑된 Word 문단/본문 표 셀 안의 문단 | 지원 | 지원 | 미구현 | 작업본 DOCX. Word 색 도구는 문단 서식을 적용한다. `deck_save`에서 DOC로 다시 변환 | 위젯 RGB에서 다른 줄 크기 통과, 같은 줄 크기 회귀. 실제 형식 렌더·재열기 미검증 |
| DOCX | 캔버스에 매핑된 Word 문단/본문 표 셀 안의 문단 | 지원 | 지원 | 미구현 | `deck_page`가 DOCX 문단과 run을 수정, `deck_save`. Word 색 도구에 선택값이 전달돼도 저장은 전체 문단 범위 | 다른 줄 크기 위젯 RGB 통과, 같은 줄 크기 위젯 회귀. 본문과 표 셀의 두 부분 크기 및 줄 끝 Enter에서 브리지 이력과 같은 형식 저장본 재읽기 통과. 6개 독립 렌더 케이스는 변환기 실행 제한으로 미검증. 앱에서 즉시 편집 및 재열기 미검증 |
| DOCX (블록 폼), DOCM, ODT | 목록에 나온 문단/텍스트 그룹. 가용 OOXML 파트의 본문·표·머리글·바닥글·각주·미주 | 미구현 | 미구현 | 미구현 | `edit_contents → edit(edit_blocks)`. 블록 폼은 개행을 공백으로 정규화한다. DOCM 패키지 직접 갱신. ODT는 DOCX 변환 후 복귀. 별도 API는 블록 전체에만 서식을 적용한다 | DOCX·DOCM의 지원 텍스트 교체와 주변 서식 보존을 브리지 저장·재열기에서 확인. ODT 및 GUI 미검증 |
| PPTX | 텍스트 프레임, 그룹 내 텍스트 프레임, 병합에 가려지지 않은 표 셀의 텍스트 프레임 | 지원 | 지원 | 지원 | `Deck.page → deck_save`, 원래 PPTX. 문단 경계와 소프트 브레이크를 구별. 가로 중앙 정렬 줄 끝 Enter의 평행 이동 예외는 이 형식의 지원 캔버스에 적용 | 위젯 줄 끝 Enter·자동 줄바꿈·다른 줄 크기 통과, 같은 줄 크기 위젯 회귀. 브리지 Undo/Redo·저장·재열기의 슬라이드 XML 통과. 세 편집 단위의 가운데 정렬 Enter RGB 검사 구현, 변환기 실행 제한으로 미검증. 창에서 재열기 미검증 |
| PPT | 슬라이드의 블록 폼 텍스트 그룹 | 미구현 | 미구현 | 미구현 | `edit(edit_blocks)`에서 PPTX 변환 후 PPT로 복귀. 중앙 정렬 텍스트를 갖고 있어도 현재 블록 폼의 Enter는 미구현 | 미검증 |
| PPTX (블록 폼), PPTM, ODP | 슬라이드의 블록 폼 텍스트 그룹 | 미구현 | 미구현 | 미구현 | `edit(edit_blocks)`. PPTM 패키지 직접 갱신. ODP는 PPTX 변환 후 복귀 | PPTX·PPTM의 지원 텍스트 교체와 주변 서식 보존을 브리지 저장·재열기에서 확인. ODP 및 GUI 미검증 |
| ODP | 문서 전체 찾기·교체에서 모든 일치가 슬라이드의 한 텍스트 노드(같은 서식) 안에 있는 문구 | 미구현 | 미구현 | 미구현 | `edit → modify_document → odp_edit.replace_odp_text`. 외부 변환기 없이 `content.xml`의 해당 텍스트만 바꾸고 다른 패키지 항목·순서를 그대로 복사한다. 서식·링크·공백 요소 경계를 넘는 일치, 노트에만 있는 문구, 공백 해석이 바뀌는 교체, 매크로·서명·암호화 패키지, `GITDOC_ODP_NATIVE_EDIT=0`은 기존 PPTX 변환 경로 또는 원본 보존 오류로 보낸다. `metrics`에 `odp_backend`와 `converter_called`를 기록한다 | 합성 ODP의 브리지 새 버전 저장·빈 DB 재열기, 슬라이드 순서·숨김 속성·패키지 항목 대조와 원본 해시를 `tests/test_odp_native_edit.py`에서 검사. 설치본 증거는 `odp/native-text-replace`로 macOS·Windows 모두 요구 |
| XLSX, XLSM | 셀의 텍스트·숫자·수식·값 지우기, 범위 붙여넣기 | 텍스트 값 내 개행 지원. 변경 시 기존 대상 셀 값 전체를 교체 | 미구현 | 미구현 | `edit → update_cells`가 워크시트 OOXML을 갱신한다. 인접 rich text run 보존과 대상 셀 부분 서식 편집은 별개 | 실제 브리지 저장·재열기에서 혼합 서식 이웃 및 수식 보존 통과. GUI/픽셀 미검증 |
| XLS, ODS | 셀의 텍스트·숫자·수식·값 지우기, 범위 붙여넣기 | 텍스트 값 내 개행 지원 경로. 변환 후 보존 미검증 | 미구현 | 미구현 | `edit → XLSX 변환 → update_cells → 원형식 변환`. XLS는 A1–IV65536 범위 | 미검증 |
| CSV, TSV | 데이터 시트의 필드 텍스트·값 지우기·범위 붙여넣기 | 인용된 필드 안 개행 지원 | 형식 한계 | 형식 한계 | `edit → update_fields`가 원래 구분자·인코딩·BOM, 레코드 줄 끝, 변경하지 않은 레코드를 보존한다. 변경한 레코드의 인용 표기는 다시 직렬화할 수 있다. 숫자처럼 보이는 값도 텍스트 | 합성 DB의 브리지 편집·저장·재등록에서 전체 필드, 인코딩·BOM·CRLF/LF 통과. [F275–F286 검증 범위](../csv-tsv-feature-parity.ko.md) |
| PDF 기존 본문 | 조건을 충족하는 텍스트 개체 한 줄 또는 기존 2–12줄 단락 | 형식/편집기 한계. 원래 줄 수와 원래 영역 안에서 교체 | 미구현 | 지원. 안전하게 구간을 분리할 수 있는 표준 Latin 단일 바이트 텍스트 개체만 | `edit_pdf_contents → edit(replace_text_object / replace_text_paragraph / recolor_text_range)`. 기존 글꼴이 표시할 수 있는 문자, 검증된 스트림/텍스트 개체 필요. 스캔 본문, 암호화·잠금 및 부적합 개체는 제한 | 저장·재열기 뒤 PDFium RGB로 부분 색 2건과 교체 4건 통과. 교체에는 한·영·숫자 혼합 줄과 독립 페이지 경계 케이스가 포함된다. GUI 미검증 |
| PDF 삽입 글상자 | 삽입 전 글상자 입력, 저장된 개체의 이동·삭제 | 신규 삽입 시 빈 줄을 제외한 멀티라인 내용 지원. 기존 개체 ID로 텍스트를 수정하는 기능은 미구현 | 미구현 | 미구현 | `pdf_objects → edit(edit_page_objects)`. 글상자 텍스트는 12pt로 렌더링 | 새 글상자의 두 줄 및 기존 본문을 브리지 미리보기·Undo/Redo 요청·재열기에서 PDFium RGB로 확인. GUI 미검증 |

편집 진입은 [screen.rs](../../desktop/native/src/screen.rs), [office_editor.rs](../../desktop/native/src/office_editor.rs), [pdf_text_tools.rs](../../desktop/native/src/pdf_text_tools.rs)를 확인했다. 저장 분기는 [bridge.py](../../desktop/bridge.py), [paged_editor.py](../../desktop/paged_editor.py), [presentation.py](../../desktop/presentation.py), [editing.py](../../editing.py), [pdf_text_edit.py](../../pdf_text_edit.py)에서 확인했다. 모든 브리지 저장은 `workflow.save_proposal`의 확장자 검사를 통과하며 작업공간 설정에 따라 수정안을 만들거나 확정한다.

## 실행 및 판정

`sh desktop/test-text-pixels.sh [all|engine-hangul|engine-canvas|engine-docx-rust-canvas|engine-office|engine-word-render|engine-pptx-render|engine-pdf|native|widget-rgb|widget-size|hwp|hwpx|doc|docx|pptx]`는 새 합성 DB를 사용하고 로그와 PNG를 `.build/text-pixels.*`에 보관한다. 기본 `all`은 제품 가드를 사용한다. 물리 캔버스 검사는 `engine-canvas`에서 모아 실행한다. 캔버스 형식은 자체 DB와 프로세스로 실행되므로 앞선 형식의 준비 실패가 다른 형식을 막지 않는다. CI에서 `DOCVERS_PYTHON`은 의존성 설치를 마친 인터프리터로 지정한다. `DOCVERS_QA_EXPECTED_SHA`를 추가하면 해당 커밋의 깨끗한 작업 트리에서만 검사를 실행한다. macOS의 `widget-rgb`는 CGL과 egui로 합성 위젯을 그린다. 문서 캔버스 검사는 LibreOffice, 설치 글꼴, 지원 버전의 rhwp도 필요하다. 일반 `cargo test`에는 RGB 음성 대조군과 헤드리스 위젯 논리 케이스가 들어간다. 설치본 검사는 별도 단계다.

- 공통 비교기는 기준 프레임의 고정 픽셀 범위에서 RGB 값만 비교한다. 보호 픽셀 변화 0과 대상 변화 여부를 모두 확인한다. 실패에는 형식, 조작, 시점, 보호/대상 좌표와 변화 수, before/after/diff를 남긴다. 대조군의 정상 변경은 보호 0·대상 1이었고, 재색칠 주입은 보호 3·대상 1이었다. 오래된 프레임은 대상 0으로 검출됐다.
- 기존 HWP/HWPX, DOC/DOCX/PPTX 가운데 Enter 검사를 공통 비교기로 이관했다. 캐럿 획을 그림 스타일에서 끄고 논리 캐럿은 확인한다. 기존 한글 선택 강조 도형만 기준 프레임에서 제거한다. 즉시 Enter/입력, Undo/Redo, 브리지 렌더 완료 및 저장본 재열기에서 보호 좌표를 재사용한다. 대상 범위의 새 줄 위치는 즉시 프레임에서 산출하며 원문 좌표의 빈 배경과 대조한다.
- macOS arm64에서 다섯 캔버스 형식을 개별 실행했다. HWP/HWPX는 rhwp 지원 버전 확인, DOC는 합성 변환, DOCX/PPTX는 `deck_open` 미리보기에서 중단됐다. 변환기에 사용하는 중첩 `sandbox-exec`가 `Operation not permitted`로 실패하는 것을 별도 확인했다. 다섯 형식 모두 RGB 비교 전 환경 단계에서 중단되어 렌더 결함 여부는 미검증이다. `.build/` 아래의 로그 디렉터리는 형식 순서대로 `text-pixels.4H3MJXak`, `text-pixels.wSwsw9bk`, `text-pixels.CvBr4Jqu`, `text-pixels.1EC2CM7f`, `text-pixels.1HqegTwZ`다.
- Hangul·Word·Slides 위젯의 줄 끝 Enter는 합성 입력에서 검증했다. 같은 프레임에서 빈 줄과 캐럿 이동을 확인했고 Undo/Redo와 다음 줄 입력이 통과했다. 실제 파일·페이지 텍스처가 없는 헤드리스 위젯 검사다.
- 같은 세 위젯에서 `기준 A12 English`를 실제 편집 이벤트로 입력해 기준 프레임을 만들었다. macOS의 오프라인 CGL 렌더러를 켠 뒤 줄 끝 Enter, 다음 줄 입력, Undo 2회, Redo 2회를 1배율 RGB로 비교했다. 보호 영역은 모든 단계에서 0픽셀이 달라졌다. 입력한 새 줄은 Hangul·Word 584픽셀, Slides 877픽셀을 바꿨고 Undo·Redo는 각 상태에 해당하는 프레임과 일치했다. 위젯 자체의 즉시 입력 경로를 검증했다. 형식별 변환기 렌더, 동일 형식 재열기 및 가운데 정렬 이동 보정은 남아 있다.
- macOS CGL 부분 크기 검사는 Hangul·Word·Slides의 실제 위젯에서 `B34`만 선택해 28pt로 바꿨다. 요청의 문자 오프셋과 화면의 문자별 글자 크기를 확인했다. 다른 줄 케이스는 세 위젯 모두 보호 0픽셀, 대상은 각각 470·470·734픽셀이 바뀌었다. Undo는 기준과, Redo는 변경 프레임과 일치했다.
- 같은 줄 부분 크기는 세 위젯 모두에서 확인된 배치 회귀다. 기존 프레임 좌표에 고정한 선택 앞쪽 보호 범위가 즉시 Hangul·Word 1,067픽셀, Slides 1,657픽셀 바뀌었다. 대상은 468·468·731픽셀이 바뀌었고 세 위젯에서 Undo는 완전히 복원했지만 Redo는 같은 회귀를 다시 일으켰다. `widget-size`가 실패를 반환하며 `.build/text-pixels.2pEuYWGH`에 시점별 좌표 및 before/after/diff를 남겼다. 합성 위젯에서 확인한 결함이며 파일별 변환 후 배치는 미검증이다.
- PPTX에서 같은 줄 뒤쪽과 다른 줄의 크기·색을 네 개 테스트로 실행했다. 실제 포맷터로 한·영·숫자와 여러 서식이 있는 합성 프레젠테이션을 수정하고 패키지로 직렬화한 뒤 문자별 서식을 재확인했다. 선택한 `B34`만 요청한 크기 또는 색으로 바뀌었고 글꼴·굵기와 이웃 run은 유지됐다. 컨버터와 앱 미리보기 단계는 미검증이다.
- PPTX 그룹 안 글상자와 표 셀에서 같은 네 가지 범위를 실행했다. 지정한 텍스트 프레임의 `B34`와 이웃 글상자 또는 셀의 직렬화된 텍스트 프레임을 대조했다.
- HWPX의 같은 줄 뒤쪽과 다른 줄에서 부분 크기·색을 각각 `CanvasSession`으로 편집했다. 렌더러 경계에서 소스 문단과 서식 지원 여부를 읽어 개체 매핑을 구성했다. 변경 후 `B34`만 바뀌었고 글꼴 참조와 굵기는 유지됐다. Undo, Redo, 같은 확장자로 저장한 버전을 다시 열 때도 각각의 예상 문자 서식과 일치했다. 색 변경 응답에서도 선택 범위를 확인했다.
- 폭이 좁은 슬라이드 편집 위젯은 별도 케이스에서 텍스트 입력 후 두 번째 시각 행으로 줄바꿈됐다. 실제 텍스트에 개행이 추가되지 않았고 Undo/Redo 후 시각 행과 원문을 확인했다. 자동 페이지 넘김과 저장 후 재배치는 미검증이다.
- 중앙 정렬 PPTX 글상자, 그룹 안 글상자와 표 셀에서 줄 끝 Enter 및 Enter 후 입력을 각각 직렬화했다. 개체 위치·크기, 두 문단의 가로 중앙 정렬과 기존 문자·run 서식이 유지됐다. 표의 인접 셀도 유지됐다. 평행 이동 보정과 글자별 상대 위치는 캔버스 RGB 단계의 검증 항목이다.
- PPTX 세 편집 단위에 대해 `CanvasSession`의 개별 Enter와 다음 줄 입력, 네 가지 부분 크기·색 조작을 실행했다. 렌더 요청의 전체 슬라이드 XML이 Undo마다 직전 편집 상태, Redo마다 해당 변경 상태와 일치했다. 같은 형식으로 저장한 버전을 `CanvasSession.open`으로 다시 열어 최종 편집 상태와 비교했다. DOCX 줄 끝 Enter도 같은 진입점으로 저장본을 다시 열었다. 두 검사는 렌더러 호출에서 XML을 채집한다.
- DOCX 본문 및 표 셀의 같은 줄 뒤쪽과 다른 문단에서 `CanvasSession`의 편집 요청으로 `B34`만 27pt로 바꿨다. 렌더러 경계에서 읽은 문자별 서식으로 요청 직후의 소스, Undo, Redo, 같은 확장자로 저장한 버전의 재읽기를 대조했다. 보호 문자의 텍스트·글꼴·색·크기가 모든 단계에서 유지됐다.
- DOCX 본문 줄 끝에 Enter 후 한·영·숫자 혼합 문자열을 입력하는 브리지 요청을 검사했다. `CanvasSession`이 렌더러에 넘긴 원본, 입력, Undo 두 단계, Redo 두 단계의 XML 전체와 같은 형식 저장본에서 다시 읽은 XML을 비교했다. 원래 글자와 서식이 보존되고 Enter는 `w:br` 하나를 삽입하며 Undo·Redo가 개행과 입력을 각각 원복·재적용했다. 이 검사는 렌더러 경계에서 XML을 캡처하며 픽셀 판정은 별도다.
- PDF의 부분 색 범위와 재열기 색을 여러 글꼴·크기·색이 섞인 합성 파일로 확인했다. 정상 조작은 보호 0, 대상 3,377픽셀이었다. 보호 줄의 첫 글자만 재색칠한 음성 대조군은 보호 356, 대상 3,377픽셀이었으며 전후 이미지와 diff를 남겼다. 증거 경로를 지정하지 않은 검증에서도 임시 디렉터리에 PNG 3장과 좌표·픽셀 수를 저장한다. Latin 한 줄 및 단락 내 한 줄 교체의 보호는 0, 대상은 8,503픽셀이었다. 내장 글꼴 본문의 `대상 English B34`를 `대기 English A12`로 교체하고 재열어 다른 한글 줄과 서식이 다른 Latin 두 줄을 각각 확인했다. 보호 영역은 모두 0, 대상은 809픽셀 변경됐다. 같은 합성 파일의 CID 본문에는 부분 색 선택 범위가 제공되지 않았다. 기존 PDF 본문 편집의 즉시 UI와 Undo/Redo는 미검증이다.
- HWP/HWPX 단일 줄 셀 교체에 PDF와 같은 Python RGB 비교기를 연결했다. 동일한 한·영·숫자 값이 든 이웃 셀을 원래 좌표에 고정해 보호한다. 대상 셀을 교체한 렌더, 교체 Undo, Redo, 같은 형식 재열기에서 해당 셀과 이웃 셀의 값 및 픽셀을 검사한다. 변환기가 제공된 격리 환경에서 `PYTHONPATH=tests python -m unittest discover -s qa/engine_contracts/hangul_regressions -p test_hangul_table_cells.py -k test_edit_exact_cell_save_and_reopen_both_formats -v`로 실행한다. 이 환경은 지원 rhwp 준비에서 건너뛰었고 로그는 `.build/hangul-cells.jyzKgO11`에 있다.
- 새 PDF 글상자는 한·영·숫자 혼합 두 줄을 삽입했다. 브리지 미리보기, Redo와 PDF 재열기는 두 줄에서 각각 722·878 픽셀이 바뀌었고 보호 영역은 모두 0이었다. Undo 요청에서 두 대상 영역은 기준과 일치했다. Redo와 재열기의 각 대상은 첫 미리보기와 RGB로 일치했다. 요청은 Rust 화면의 이력과 동일한 브리지 인자를 사용했다. 실제 화면 조작은 남아 있다.
- DOCX·DOCM·PPTX·PPTM 블록 폼은 한·영·숫자와 서로 다른 글꼴·크기·색·굵기가 섞인 합성 파일로 확인했다. 실제 브리지에서 `B34`를 `X90`으로 교체하고 같은 확장자로 저장해 다시 열었다. 변경 문자 외에는 같은 XML 파트의 정규화된 트리 전체가 기준과 일치했다.
- 전경 GUI 없이 실행했고 직접 시작한 테스트 명령은 종료를 확인했다. 재검증 환경은 프로세스 목록 조회를 제한했다.
- CSV UTF-16BE BOM과 TSV CP949에서 한·영·숫자가 섞인 인용 필드를 바꾸고 재열었다. 다른 필드, 수식처럼 보이는 문자열, 앞자리 0, 대상의 줄바꿈, 인코딩·BOM이 보존됐다. XLSX/XLSM에서는 다른 셀의 혼합 서식 XML과 이웃 수식이 그대로였고 대상 셀의 개행을 재열기에서 확인했다. 이 검사는 데스크톱 브리지 함수와 실제 SQLite를 사용한다. 창이나 설치본을 실행하지 않는다.

네이티브 재검증에서는 비교기·캐럿·자동 줄바꿈과 줄 끝 Enter RGB가 통과했다. 로그는 `.build/text-pixels.r9QemTLs`와 `.build/text-pixels.fJFxXLb1`에 있다. 앞서 #55의 macOS 명령으로 실행했을 때 63건 통과, 4건 건너뜀과 주입 증거를 기록했다. 증거는 `.build/desktop-pixel-ci.XF7bqcZX`에 있다. 배정 기준에 작성한 CI 연동을 로컬 `origin/main`과 3방향 비교해 #55의 범위 선택과 `required-regression`이 양쪽 증거 업로드와 함께 유지되는 것을 확인했다. 형식별 테스트는 각 검사 그룹을 선택하며 공통 비교기 변경은 모든 그룹을 선택한다. 비교 결과는 `.build/text-pixel-ci-check.PeeUw9iM`에 있다.

## 남은 케이스와 CI 연결

1. 같은 줄 부분 크기 회귀를 `widget-size`로 재현하고 렌더 배치 수정을 검증한 뒤, 변환기 실행이 허용된 macOS 시험 환경에서 기존 Enter 이관분을 먼저 재실행한다. 합성 DB마다 시작한 앱과 도우미 PID를 기록하고 종료를 확인한다. GUI를 사용할 수 있으면 창을 여는 설치본 검증은 시험 계정에서 진행한다. 지원 조작의 보호 픽셀 또는 대상 렌더 실패는 정확한 시점과 증거를 붙여 회귀로 기록한다.
2. 실제 형식마다 여유 있는 기본 페이지/슬라이드/시트에 보호 줄 `기준 A12`와 변경 부분 `대상 B34`를 둔다. 한 줄 뒤쪽 조작은 두 문자열을 같은 줄 안에서 충분히 띄운다. 글꼴, 크기, 굵기, 색을 섞고 변경값은 원본과 구분되게 지정한다. 줄 끝 Enter, 다른 줄 부분 크기, 다른 줄 부분 색, 같은 줄 뒤쪽 부분 크기, 같은 줄 뒤쪽 부분 색을 각각 초기 파일에서 실행한다. 페이지 경계와 폭이 좁은 자동 줄바꿈은 이 기본 자료와 별개로 생성한다.
3. 줄 끝 Enter의 즉시 상태는 두 번째 줄과 이동한 캐럿을 검증하고 필요하면 입력 글자 확인 프레임을 추가한다. 같은 줄 크기/색은 선택 앞쪽, 다른 줄은 기준 줄 전체를 보호한다. 실제 UI의 범위와 저장본의 run별 크기·색을 함께 대조한다. Redo는 변경 프레임과 대상·보호 양쪽이 일치하고 Undo는 기준 프레임과 양쪽이 일치해야 한다. 색처럼 즉시 반영이 지원되지 않는 조작은 요청 직후의 중간 프레임과 완료 프레임을 별도 기록한다.
4. DOCX 줄 끝 Enter·부분 크기와 PPTX 가운데 정렬 줄 끝 Enter·부분 크기·색의 브리지 RGB는 #57의 Office 컨테이너를 재사용한다. #59의 Office 그룹에 따라 Word, Slides, Spreadsheet 검사를 실행한다. Spreadsheet 그룹은 XLSX/XLSM 및 CSV/TSV 데이터 보존을 실행한다. 컨테이너에는 합성 DB와 호스트 증거 폴더를 전달한다. `origin/main`과의 3방향 합성에서 증거 업로드와 `required-regression`이 유지됐다. 합성 실행으로 개별 형식과 공용 브리지 변경의 그룹 선택 및 실패 전달을 확인했다. 실제 컨테이너 실행, 네이티브 즉시 조작, DOC·PPT 등의 미검증 항목은 이어서 확인한다. [CI 합성 결과](../../.build/text-qa-ci.g139QQr5/combined.yml) [그룹 선택과 실패 전달 로그](../../.build/text-qa-ci.g139QQr5/scope-probe.log)
5. PR/main의 Python 검사는 #55의 기존 범위 선택기와 `required-regression`을 사용한다. HWP/HWPX는 hangul의 `test_hangul_*.py`에, PDF는 pdf의 `test_pdf_*.py`에 포함된다. `preview.py`, `document_render.py`, `editing.py`, `font_policy.py`, `desktop/bridge.py` 변경은 전체 소비 검사로 분류된다. CI 아티팩트는 체크아웃 SHA, 플랫폼과 실패 증거를 담는다. 별도 캔버스 실행에는 그 체크아웃 SHA를 `DOCVERS_QA_EXPECTED_SHA`로 전달한다.
6. 줄 끝 Enter와 다른 줄 크기 위젯 RGB는 #55의 macOS `desktop-toolbar`가 실행하는 일반 `cargo test`에 포함된다. 기존 작업은 체크아웃 SHA와 플랫폼, 공통 비교기의 주입 및 실패 PNG를 아티팩트로 업로드하도록 연결했다. 같은 줄 크기 회귀 재현은 `widget-size` 또는 `all`에서 필수 판정으로 실행되고 실패 종료한다. 회귀 수정 후 테스트의 `ignore`를 제거해 필수 데스크톱 검사에 포함한다. 실제 문서 캔버스 검증은 형식별 진입점과 해당 변환기·글꼴을 연결하고 실패 시 `.build/text-pixels.*`을 업로드하는 작업이 남아 있다. 지금 제공하는 캔버스 진입점은 다섯 형식의 기존 가운데 Enter를 실행한다. 지원 조작과 형식별 검증이 채워지면 개별 편집기 변경은 해당 소비 형식을, 공용 경로 변경은 전체 소비 형식을 선택하고 필수 결과를 확인한다.
7. 출시 후보는 macOS 및 Windows 설치본에서 모든 지원 형식의 대표 케이스를 검증한다. 게시 워커의 `GITDOC_DEV_INSTALLED_TEXT_QA_DIR` 아래 `<후보 전체 SHA>/macos.json`과 `<후보 전체 SHA>/windows.json`에 실제 설치본 보고서를 둔다. 게시 워커는 아래 검사와 같은 검증 함수로 이 두 보고서를 정확한 Actions 설치 파일과 대조한 뒤에만 릴리스 쓰기를 진행한다. 같은 후보의 [Release packages](../../.github/workflows/release.yml) 패키징·마이그레이션 및 [Desktop updater regression](../../.github/workflows/desktop-updates.yml) 통과도 필요하다. 합성 게시 테스트에서 보고서 누락과 설치 파일 해시 불일치가 쓰기 전에 거부되고 두 일치 보고서가 검증을 통과했다. 양쪽 설치본의 조작 실증 및 실제 게시 워커 적용은 남아 있다.

설치본 검증 결과에는 다음 케이스를 플랫폼별로 모두 기록한다. 각 행의 모든 확장자를 별도로 실행하고, 결과를 승인할 때 설치에 사용한 파일의 SHA-256과 실행 중인 앱의 버전을 대조한다. 증거에는 Enter 또는 서식의 즉시·완료·재열기 결과와 지원되는 Undo/Redo를 포함한다. 블록 폼과 시트는 실제 입력으로 바꾼 값을 저장한 뒤 다시 열어 보호 값과 포맷을 확인한다.

| 대상 확장자 | 설치본에서 확인할 대표 편집 |
| --- | --- |
| HWP, HWPX | 본문 줄 끝 Enter와 선택 범위 크기·색, 지원 표 셀 교체 |
| DOC, DOCX | 본문 및 표 셀 문단의 줄 끝 Enter와 부분 크기. DOCX 블록 폼 교체 |
| DOCM, ODT | 블록 내 텍스트 교체와 주변 서식 |
| PPTX | 캔버스의 가운데 정렬 줄 끝 Enter와 부분 크기·색, 그룹 및 표 셀의 편집 대상 확인 |
| PPT, PPTM, ODP | 블록 폼 교체와 다른 블록 서식 |
| ODP (`odp/native-text-replace`) | 빈 캐시로 합성 ODP 열기 → 같은 서식 텍스트 한 곳 찾기·바꾸기 → 새 ODP 버전 저장 → 캐시 비우고 재열기. 외부 변환기 미호출 기록, 유효한 ODP와 편집값, 대상 밖 화면·슬라이드 순서·숨김 속성·패키지 구조와 원본 해시 대조. 서식 경계를 넘는 교체가 기존 경로로 이어지는지 함께 확인 |
| XLS, XLSX, XLSM, ODS | 셀 개행과 인접 수식·서식 |
| CSV, TSV | 인용 필드 내 개행과 문자열·인코딩 유지 |
| PDF | 본문 교체, 지원 문자 구간 색 변경, 삽입 글상자 두 줄 |

플랫폼별 결과 JSON은 `platform`(`macos` 또는 `windows`), `commit`(전체 SHA), `version`(실행 중 확인한 `X.Y.Z`), `package_sha256`(설치한 패키지의 SHA-256), `cases`를 담는다. `cases`의 키는 [검사 코드](../../packaging/check-installed-text-qa.py)의 `확장자/케이스`다. 실제 조작과 해당 체크포인트를 모두 검증한 케이스에만 `pass`를 기록하고 로그와 이미지를 보고서와 함께 저장한다.

```sh
python packaging/check-installed-text-qa.py --commit "$candidate_sha" --version "$app_version" \
  --macos-package "$dmg" --macos-report "$macos_report" \
  --windows-package "$setup_exe" --windows-report "$windows_report"
```

명령은 두 보고서를 실제 게시 후보 패키지에 대조한다. 형식별 결과 누락과 SHA·버전·설치 파일 해시 불일치는 실패한다. 합성 보고서 검사 2건이 전체 지원 확장자 일치, 두 보고서 통과, 잘못된 SHA·버전·설치 파일 해시 거부 및 형식 누락 거부를 확인했다. 로컬 `origin/main`과의 3방향 합성에서 보고서 검증 단계, 증거 업로드 및 `required-regression`이 유지됐다. 합성 결과는 `.build/text-pixel-ci-check.uWbstdxj`에 있다.

## PR #62 Linux Office 재검증

배정된 통합 커밋 `541c710e474a4f014f117656e753805912522210`의 두 번째 부모가 요청된 PR HEAD `6d236ed14795861a2457a49214fe861e9bfc1cfd`임을 편집 전에 확인했다. 원격 ref 재조회는 DNS 오류로 종료됐다. 이번 조사의 원격 기준은 Linux Office 실행 `46823242515`이다. [PR #62](https://github.com/Jang-myoung-gyoon/gitdoc/pull/62) [Actions 실행](https://github.com/Jang-myoung-gyoon/gitdoc/actions/runs/46823242515)

macOS arm64의 LibreOfficeDev 26.8에서 Word 표 두 셀의 텍스트가 PDFium 추출 결과에서 한 줄로 묶였다. 원래 비교기는 해당 줄 전체가 대상 셀 문구와 일치해야 한다고 가정했다. 셀 문구의 글자 순서와 기준선으로 대상 셀을 찾고, 모든 이력 단계에서 원래 글꼴·글자 경계·기준점과 RGB를 대조했다. 표 셀은 Enter와 Undo에서 대상 변화 0픽셀, 입력·Redo·재열기에서 대상 변화 1,452픽셀이었으며 보호 픽셀은 전 단계에서 0이었다.

기존 합성 파일에 GitDoc을 거치지 않고 같은 구간 크기를 직접 작성해 LibreOffice로 변환했다. DOCX 본문은 기준선 Y가 0.1113에서 0.1122로 이동해 보호 1,472픽셀, PPTX 글상자는 0.1750에서 0.1899로 이동해 보호 2,964픽셀이 바뀌었다. 두 수치는 기존 픽스처를 GitDoc에서 편집했을 때와 같았다. 보호 글자의 Apple SD Gothic Neo 및 Arial과 선택 글자의 Courier New는 각 전후 프레임에서 같았다. 같은 줄 크기 렌더 픽스처에서는 선택 문자와 같은 글꼴의 편집되지 않는 36pt 글자가 줄 높이를 확보한다. 원본 좌표의 RGB 차이 0과 정확한 보호 글자 좌표를 요구하며, 원래 가변 줄 높이 픽스처는 OOXML 서식·이력·저장 검사에서 계속 사용한다.

기본 macOS 진입점은 중첩 `sandbox-exec`에서 종료 코드 71을 반환했다. 로컬 렌더 증거는 합성 파일 전용 프로세스에서 변환기를 직접 호출해 수집했다. DOCX 크기 4개와 PPTX 크기·색 12개 조합에서 보호 변경 0픽셀과 대상 변경, Undo/Redo 및 저장 후 재열기를 검증했다. 보호 글자 한 개를 이동한 PPTX 대조군은 보호 변경 7픽셀을 검출했다. Linux 컨테이너 런타임과 해당 실행의 원본 아티팩트는 로컬에서 사용할 수 없었다. 기존 PR의 고정 Office 이미지에서 Word와 Slides 검사를 다시 실행하고, 원격에서 보고된 DOCX 보호 2,384픽셀 및 로컬에서 재현되지 않은 PPTX 색 변경을 글꼴·글자 좌표·before/after/diff로 확인해야 한다.
