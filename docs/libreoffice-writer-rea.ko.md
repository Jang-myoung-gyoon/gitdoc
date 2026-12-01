# LibreOffice Writer, Word for Mac 및 GitDoc 편집 비교

GitDoc 기능 판정과 코드 링크의 기준은 공개 검토용 커밋 `cafce983bc4aa12678ac2cc78e125b305e373397`이다. Writer의 관찰 및 실행 결과는 원본 보고서 `aa0480c5`에서 인용했다. Word 기능 ID와 Mac 관찰 범위는 [Word 비교 보고서][word-rea]를 따른다. Word 16.115.2에서는 클립보드·서식 그룹, 표·도형 삽입 컨트롤, 변경 추적·수락·거절 컨트롤과 기존 변경 표시를 관찰했다. 당시 라이선스 화면으로 편집·저장 실행은 제한됐다. 나머지 Word 동작은 비교 후보이며, 단축키는 Microsoft 공식 문서를 근거로 한다. [Word 공식 단축키][word-keys]

## 근거와 확인 범위

| 출처 | 확인한 내용 |
| --- | --- |
| 설치본 정적 검사 | Apple Silicon `arm64`, `org.libreoffice.script`, `26.8.3.1`, 실행 파일 `Contents/MacOS/soffice`. 설치본과 검사 복사본의 plist SHA-256은 `39a44b5270cc3ed02964eb5c162ddf4ecfd6128929ce5153202dae200ec49a4f`로 일치했다. |
| 등록 | 설치본 `Contents/Info.plist`에서 27개 그룹을 직접 세었다. `OpenDocument Text` → `org.oasis-open.opendocument.text`, `3rd party formats` → `com.microsoft.word.doc`, `org.openxmlformats.wordprocessingml.document`. 모두 `Editor` 역할이며 macOS 파일 연결 선언이다. 보관된 발췌 기록에는 앞 20개 그룹이 포함돼 있다. |
| 공식 문서 | Bookshelf의 Writer Guide 26.2는 기능과 메뉴 흐름의 근거다. Writer Help의 `latest`는 조회 시 26.8을 표시했다. 문서상 동작·단축키와 설치본에서 열람한 정적 액셀러레이터는 아래 표에 표시했다. [Bookshelf][books] · [Writer Guide][guide] · [Writer Help 단축키][writer-keys] |
| 헤드리스 실행 | 선행 RTF → DOC·DOCX·ODT 저장본과 각 저장본을 다시 읽어 생성한 PDF를 직접 검사했다. 세 PDF에서 합성 문단 두 개의 순서와 텍스트가 일치했다. 원본 보고서의 후속 격리 실행은 세 형식 모두 첫 출력 파일 생성 전 중단됐다. 설치본 `--version` 출력은 `LibreOffice 26.8.3.1 861effc5289d539f15c4c18d1ba8579ffd78728b`였다. |
| 실제 GUI 실행 | 고유 프로필과 합성 FODT로 실행한 Writer 프로세스가 신호 6으로 종료됐다. 디스플레이 캡처도 `could not create image from display`로 실패했다. 창·메뉴 표시, 물리 키 입력, 클립보드, 저장 대화 상자에서 확인한 동작은 0건이다. 시작한 GUI 프로세스의 종료를 확인했다. |

설치본과 검사 복사본의 `Contents/MacOS/soffice` SHA-256은 `2652ab79cb36fbaa7ea15be180e2c346a4a8af3f742b0aa6d1a7c6ea321866b8`로 일치했다. 아래 정적 키 증거는 설치본의 `Contents/Resources/registry/main.xcd`에서 `org.openoffice.Office.Accelerators`의 `PrimaryKeys/Global` 및 `PrimaryKeys/Modules/com.sun.star.text.TextDocument` 기본값과 플랫폼 덮어쓰기를 읽은 결과다. 명령 레이블은 인접한 `writer.xcd`의 `org.openoffice.Office.UI.WriterCommands/UserInterface/Commands`에서 확인할 수 있다.

## 기능별 비교

Writer 열은 공식 문서의 기능 설명이고, GitDoc 열은 기준 커밋에서 조사한 구현 범위다. 설치본의 정적 등록, 실제 실행 결과 및 재열기 시 보존해야 할 값은 각 근거의 범위에 맞춰 읽는다.

| Word ID | Writer 공식 범위 | GitDoc 지원 범위와 근거 |
| --- | --- | --- |
| H01, H04–H07, H09–H11, D01–D02 | 본문 입력, 범위 선택, 직접 글자·문단 서식, 글자·문단 스타일과 상속, 음영·테두리, 기본 스타일 수정. Word의 테마·스타일 집합과 Writer 스타일은 각각의 문서 모델을 따른다. [본문][text-basics] · [스타일][styles] | DOCX/DOC 캔버스에서 PDF 레이아웃에 매핑된 본문 블록과 내부 줄바꿈을 편집한다. 글꼴·크기는 지원 블록 내 선택 범위, 굵게·기울임·밑줄·색은 블록, 정렬은 소속 문단에 적용된다. 이름 있는 스타일과 테마, 간격·들여쓰기·테두리 작성은 없다. ODT는 제한된 블록 편집만 가능하다. [본문 쓰기](../desktop/paged_editor.py#L1089-L1138) · [서식 쓰기](../editing.py#L323-L442) |
| H08, H12–H13 | 글머리·번호·다단계 목록, 찾기·바꾸기, 정규식과 속성 조건, 실행 취소·다시 실행. Word 원표의 와일드카드와 Writer의 정규식은 서로 다른 검색 문법이다. [Writer Guide 3·12장][guide] | DOCX/DOC 캔버스에서 매핑된 텍스트 찾기·바꾸기, 실행 취소·다시 실행이 있다. Word 문서의 목록 정의와 정규식·서식 조건 편집은 없다. [캔버스 동작](../desktop/paged_editor.py#L576-L620) · [찾기](../desktop/paged_editor.py#L657-L669) |
| D03, L01–L03, I05–I06 | 페이지 스타일로 용지·방향·여백·배경·테두리, 머리글·바닥글, 쪽 번호, 페이지 나누기와 단을 설정한다. 문단의 페이지 흐름도 설정할 수 있다. Writer 페이지 스타일과 Word 섹션 속성의 대응은 저장본에서 확인한다. [기본 페이지][pages] · [고급 페이지][pages-advanced] | 기존 DOCX 머리글·바닥글의 지원 텍스트는 블록 경로에서 편집한다. 페이지 스타일·섹션 속성, 페이지 나누기, 장식, 쪽 번호 필드 및 페이지 흐름 쓰기는 없다. [텍스트 파트](../editing.py#L178-L192) · [본문 쓰기](../desktop/paged_editor.py#L1089-L1138) |
| I01, T01–T07 | 표 삽입·삭제, 셀 입력·이동, 행열 삽입·삭제, 병합·나누기, 너비·자동 맞춤, 머리행 반복과 행 나눔, 정렬·수식을 제공한다. [표][tables] · [Writer Help 단축키][writer-keys] | DOCX/DOC에 1–12행·열의 기본 표를 삽입하고 기존 최상위 표를 선택해 삭제한다. DOCX 셀의 기존 지원 텍스트는 블록 경로에서 편집한다. 셀 주소에 대한 구조 편집, 반복 헤더·행 분할·스타일 변경은 없다. [표 생성·삭제](../desktop/document_objects.py#L18-L171) · [형식별 셀 처리](../desktop/paged_editor.py#L996-L1041) |
| I02–I03, L04, P01–P03, S01–S04 | 그림과 도형을 삽입·편집하며 그림 크기·자르기·앵커·둘러싸기, 도형 채우기·윤곽선·순서·그룹을 조작할 수 있다. 저장 대조는 이미지와 도형을 서로 다른 개체로 수행한다. [이미지와 그래픽][graphics] | DOCX/DOC는 사각형·타원·삼각형·오른쪽 화살표 생성, 지원 독립 인라인 도형의 선택·크기·삭제 및 허용 인접 문단 이동을 제공한다. Word 경로에 그림 파트 삽입·교체·자르기, 부동 배치·그룹 편집은 없다. [형식별 개체 처리](../desktop/paged_editor.py#L1042-L1088) · [도형 편집](../desktop/shape_editor.py#L353-L391) |
| I04, I09, R01–R05 | 하이퍼링크·책갈피, 페이지·날짜·문서 속성 필드와 갱신, 제목 기반 목차, 색인·참고 문헌, 각주·미주, 캡션과 상호 참조. Word 법률 인용 목차와 같은 동작은 확인 범위 밖이다. [본문][text-basics] · [목차·색인·참고 문헌][indexes] · [필드][fields] | DOCX의 기존 각주·미주 텍스트 일부를 블록 경로에서 수정한다. 책갈피·참조·노트 구조, 캡션·목차·필드 생성 및 갱신 쓰기는 없다. [텍스트 파트](../editing.py#L178-L192) · [블록 쓰기](../editing.py#L445-L526) |
| Q01–Q04, Q07 | 기록·표시, 이전/다음, 수락·거절, 목록 관리, 기록 보호를 제공한다. 문장 등에 붙는 주석과 변경 기록에 붙는 설명은 별도 명령이다. [변경 추적][track] · [기록][record] | DOCX의 지원 본문·표 문단에서 기존 단순 텍스트 `w:ins`/`w:del`을 나열해 개별 수락·거절한다. 새 변경 기록 작성과 일괄·필터 결정, 추적 잠금 설정은 없다. 기준 파일 버전에 한정된 변경 ID는 수정 뒤 다시 조회한다. [변경 파서·결정](../editing.py#L195-L263) · [대상 조회](../desktop/bridge.py#L291-L296) |
| Q05–Q06 | 주석의 범위 앵커, 답글·해결 및 주석 간 이동을 설명한다. 문서 비교·합치기는 변경 추적 도구의 별도 명령이다. [주석][comments] · [변경 추적][track] | Word 파일의 네이티브 주석·스레드 작성은 없다. GitDoc 저장 버전·브랜치의 비교와 병합, 검토 사유는 저장소 기능이며 Word 변경·주석 파트를 만드는 경로와 구별한다. [버전 비교](../app.py#L155-L215) · [버전 검토](../workflow.py#L64-L112) |
| H02–H03 | 일반 붙여넣기, 형식 선택 대화 상자, 서식 없는 텍스트를 서로 다른 명령으로 제공한다. 실제 제공되는 형식은 원본이 클립보드에 넣은 데이터에 따라 달라진다. [본문][text-basics] · [공통 단축키][general-keys] | Word 캔버스 클립보드는 현재 편집 텍스트 범위의 복사·잘라내기·붙여넣기와 선택을 처리한다. 서식이 포함된 런·링크·개체 붙여넣기 명령은 없다. [클립보드](../desktop/native/src/presentation.rs#L1309-L1337) |
| V01–V05 | Navigator에서 쪽, 제목, 표, 그림, 책갈피 등으로 이동할 수 있다. 인쇄 레이아웃·보기, 확대, 눈금자, 인쇄·PDF 내보내기를 문서에서 다룬다. [탐색][navigator] · [Writer Guide 7장][guide] | DOCX/DOC 캔버스에 페이지 탐색, 확대, 눈금자·쪽 윤곽, 제한된 서식 기호 표시가 있다. 제목별 탐색 트리·재배치, 섹션별 눈금자 편집, 동일 작업본의 다중 편집 뷰는 확인되지 않았다. 저장본 인쇄·PDF 출력은 별도 진입점이다. [탐색](../desktop/native/src/presentation/workspace.rs#L302-L469) · [출력](../desktop/bridge.py#L206-L235) |

## 플랫폼별 기본 단축키

`⌘`는 Command, `⌥`는 Option, `⇧`는 Shift이다. Windows·Linux 열은 Writer 공식 문서의 공통 기본값이다. macOS 열에는 Help와 설치본 키 등록이 일치하는 항목 및 차이가 있는 항목을 적었다. 실제 키를 눌러 확인한 플랫폼은 없으며, 기능 키 전달과 키 충돌은 OS·키보드·포커스에 따라 달라진다. [Writer Help 단축키][writer-keys] · [Writer Guide 부록 A][writer-guide-keys] · [공통 단축키][general-keys]

| Word ID · 동작 | Writer macOS | Writer Windows · Linux | Word 및 GitDoc 연결 |
| --- | --- | --- | --- |
| H02, F01–F05 · 전체 선택, 잘라내기·복사·붙여넣기, 저장 | `⌘A/X/C/V/S` | `Ctrl+A/X/C/V/S` | Word 공식 문서도 동일 계열이다. GitDoc의 선택·클립보드는 텍스트 편집 포커스에 한정되며 저장 키는 수정안 저장 창을 연다. [Word 단축키][word-keys] · [GitDoc 저장 단축키](../desktop/native/src/presentation.rs#L1540-L1585) |
| H03 · 선택하여 붙여넣기 / 서식 없는 텍스트 | `⌘⇧V` 대화 상자. Help의 직접 서식 제거 키는 `⌘⌥⇧V`이며 등록 키는 `V_SHIFT_MOD1_MOD2` | `Ctrl+Shift+V` 대화 상자, `Ctrl+Alt+Shift+V` 텍스트만 | Word Mac의 `⌘⇧V`와 Windows의 `Ctrl+Shift+V`는 텍스트만 붙여넣기다. GitDoc의 기본 붙여넣기와 별도 명령으로 인수 검증한다. [Word 단축키][word-keys] · [클립보드](../desktop/native/src/presentation.rs#L1309-L1337) |
| H12–H13 · 찾기·바꾸기, 실행 취소·다시 실행 | 찾기 `⌘F`. 바꾸기는 Help 공통 표에서 `⌘H`로 읽히며 설치본 Mac 키 덮어쓰기는 `F_MOD1_MOD2` → `.uno:SearchDialog`(`⌘⌥F`). `⌘Z` / `⌘⇧Z` | `Ctrl+F`, `Ctrl+H`, `Ctrl+Z`, `Ctrl+Y` | Word Mac 공식 기본값은 바꾸기 `Control+H`, 다시 실행 `⌘Y`다. GitDoc 핸들러는 Command 또는 Ctrl 기반 찾기와 `⌘⇧H`/물리 `Ctrl+H`를 구분한다. 실제 OS 전달, 메뉴 표기, 찾기 입력·캔버스 포커스를 따로 검증한다. [Word 단축키][word-keys] · [GitDoc 찾기 키](../desktop/native/src/presentation/find_replace.rs#L13-L38) · [편집 이력 키](../desktop/native/src/presentation.rs#L1464-L1490) |
| H05, H07–H08, H11 · 글자·문단, 목록·스타일 | `⌘B/I/U`, `⌘L/E/R/J`, `F12`/ `⇧F12` 번호/글머리, `⌘0` 본문, `⌘1–5` 제목, `⌘T` 스타일 창 | `Ctrl+B/I/U`, `Ctrl+L/E/R/J`, `F12`/ `Shift+F12`, `Ctrl+0`, `Ctrl+1–5`, `F11` | GitDoc은 본문에 포커스가 있을 때 기본 강조 키를 처리한다. 스타일·목록 동작은 기능 행 참조. [GitDoc 편집 단축키](../desktop/native/src/presentation.rs#L1540-L1554) |
| I01, I05, I09, L02, T02 · 삽입·셀 순회 | `⌘F12` 표, `Tab`/ `⇧Tab` 셀, `⇧Enter` 줄, `⌘Enter` 페이지, `⌘⇧Enter` 단, `⌘F2` 필드 삽입, `F9` 갱신 | `Ctrl+F12`, `Tab`/ `Shift+Tab`, `Shift+Enter`, `Ctrl+Enter`, `Ctrl+Shift+Enter`, `Ctrl+F2`, `F9` | 셀과 본문의 Tab, 소프트 줄바꿈과 페이지 나누기, 필드 표시값과 명령을 구분한다. |
| Q02, Q05 · 변경 기록과 주석 | 주석 `⌘⌥C`(`C_MOD1_MOD2` → `.uno:InsertAnnotation`). 기록의 공식 메뉴 경로는 `Edit → Track Changes → Record`다. | 주석 `Ctrl+Alt+C`. 기록의 공식 메뉴 경로는 macOS와 같다. | Word의 변경 추적은 `⌘⇧E`/ `Ctrl+Shift+E`이며, Writer 기본 키의 `E_SHIFT_MOD1`은 `.uno:JumpToFootnoteOrAnchor`에 연결된다. Word 주석은 Mac `⌘⌥A`, Windows `Ctrl+Alt+M`이다. [Word 단축키][word-keys] · [Writer 기록][record] · [Writer 주석][comments] |
| V02–V03 · Navigator, 쪽 이동, 단어·줄·문서 경계 | `F5` Navigator, `⌘⇧F5` 쪽 이동, `⌥←/→` 단어, `⌘←/→` 줄, `⌘↑/↓` 문서 경계 | `F5` Navigator, `Ctrl+Shift+F5` 쪽 이동(Help), `Ctrl+←/→` 단어, `Home/End` 줄, `Ctrl+Home/End` 문서 경계. Guide 1장은 `Ctrl+G`도 쪽 이동으로 제시한다. | GitDoc의 `PageUp/PageDown`은 캔버스 쪽 전환이다. Writer의 화면 높이만큼 스크롤, 쪽 시작으로 이동, 본문 커서 이동은 각각 다른 동작이다. [탐색][navigator] · [GitDoc 쪽 전환](../desktop/native/src/presentation.rs#L1577-L1585) |

## 파일 형식 제약과 저장·재열기 인수 기준

DOC는 Word 97–2003의 OLE 바이너리, DOCX는 OOXML 패키지, ODT는 ODF 패키지다. Writer 필터 등록은 출력 경로의 근거다. 표·도형·필드·검토 메타데이터의 보존 여부는 출력 형식별로 재열어 확인한다. DOCX와 ODT는 패키지 내 구조를 검사할 수 있으며, DOC의 FODT 재출력은 Writer가 해석한 문서 구조를 보여 준다. 암호·매크로·서명과 관련된 변환 거부 조건은 아래 GitDoc 저장 경로에 해당한다. [공식 변환 필터][filters]

| ID | Writer 등록·필터와 실행 상태 | GitDoc 저장 경로 |
| --- | --- | --- |
| F01 · DOCX | OOXML, `docx:Office Open XML Text`. 선행 최소 RTF 사례 통과. 후속 복합 문서 1차 저장에서 종료 코드 1 및 산출물 없음. | DOCX 블록·개체·제한된 검토는 OOXML 파트 쓰기 후 같은 확장자로 버전을 만든다. [패키지 쓰기](../editing.py#L57-L68) · [캔버스 저장](../desktop/bridge.py#L355-L373) |
| F02 · DOC | Word 97–2003 OLE, `doc:MS Word 97`. 선행 최소 RTF 사례 통과. 후속 복합 문서 1차 저장에서 종료 코드 1 및 산출물 없음. | 캔버스는 DOC → DOCX → DOC. 일부 암호·매크로 포함 DOC를 거부한다. 같은 확장자와 컨테이너 검사에 더해 변환 전후 의미 보존을 확인해야 한다. [DOC 캔버스 왕복](../desktop/paged_editor.py#L399-L434) · [인접 표 회귀](../tests/test_document_objects.py#L76-L92) |
| F04 · ODT | ODF 패키지, `odt:writer8`. 선행 최소 RTF 사례 통과. 후속 복합 문서 1차 저장에서 종료 코드 1 및 산출물 없음. | 미리보기와 외부 수정본 제출 외에 블록 진입점에서 ODT → DOCX → ODT를 사용한다. DOC/DOCX 캔버스 기능은 ODT에 연결되어 있지 않다. 편집 변환은 매크로·서명 포함 ODF를 거부한다. [블록 열기](../editing.py#L313-L320) · [형식별 쓰기](../editing.py#L746-L783) · [캔버스 대상](../desktop/bridge.py#L307-L335) · [변환 제약](../desktop/exporting.py#L65-L83) |
| F05 · GitDoc 버전과 내보내기 | Writer의 파일 저장 및 PDF 출력과 구별한다. 필터 지원은 문서와 설치 등록으로 확인했다. [공식 변환 필터][filters] | 버전 쓰기 트랜잭션에서 기준 HEAD, 확장자, 콘텐츠 해시를 검증하고 정책에 따라 수정안을 대기 또는 승인으로 저장한다. 파일 내보내기 경로는 원본 및 PDF 외에 DOC→DOCX/ODT, DOCX→DOC/ODT, ODT→DOCX를 제공한다. [버전 저장](../workflow.py#L29-L61) · [내보내기](../desktop/exporting.py#L17-L63) |

### 선행 스모크 산출물 확인

합성 시험의 상대 경로를 기준으로 각 `bin/roundtrip-*.<확장자>`는 해당 `<확장자>/source.<확장자>`와 바이트가 같았다. `pdf/roundtrip-*.pdf`는 모두 한 쪽(612 × 792 pt)이며 두 문단 `GitDoc Writer round-trip marker`, `Second synthetic paragraph`를 이 순서로 담았다. DOCX와 ODT의 본문 XML에서도 각각 독립된 문단 두 개를 확인했다. 선행 시험의 보관 산출물 검사 결과다. 새 프로필에서의 후속 실행은 다음 절에 기록했다.

| ID | 저장본 경로 | 컨테이너 검사 | 저장본 SHA-256 |
| --- | --- | --- | --- |
| F01 | `bin/roundtrip-docx.docx` | ZIP, `word/document.xml`의 `w:p` 두 개 | `42483fa19729812cfedb2943c110304091e675421616adc918eb3168f837cfb0` |
| F02 | `bin/roundtrip-doc.doc` | OLE, `WordDocument`와 `1Table` 스트림 | `40a62f35189b49d02f5fbce5ef174638f3dbdf628018608677e948fdfc563787` |
| F04 | `bin/roundtrip-odt.odt` | ODF MIME, `content.xml`의 `text:p` 두 개 | `e736979e0bf255e5f8d3140e55da99d41da243f38cd25ced51a3f6459646302a` |

### 새 프로필을 사용한 복합 문서 실행

후속 실행은 macOS 27.2.1 arm64에서 수행했다. 합성 입력은 `synthetic.fodt`이며 SHA-256은 `34a4a9a23567f76b6e4f7f626f56b4bcf210efbaf6f28f211335989b6cebf13a`다. 매 실행마다 새 폴더와 프로필을 지정하고 출력 파일과 종료 상태를 모두 검사했다. 예시의 `profile_uri`는 해당 단계에서 새로 지정한 프로필 디렉터리의 파일 URI다.

```sh
"${WRITER_BIN:-soffice}" "-env:UserInstallation=$profile_uri" --headless --norestore \
  --convert-to "$filter" --outdir "$destination" "$synthetic_source"
```

- F01·F02·F04의 복합 입력에는 이름을 지정한 문단·글자 스타일, 내부 줄바꿈, A4 가로 비대칭 여백, 머리글 쪽 번호, 강제 쪽 나눔, 2×2 반복 머리행 표, 인라인 PNG와 사각형, 책갈피와 참조 필드, 각주, 작성자·날짜가 다른 삽입·삭제 기록, 범위 주석을 넣었다. 기존 기록을 읽고 보존하는 사례이며 추적 켜기·신규 변경 작성·주석 해결·목차 갱신은 별도 사례다.
- 1차 저장 후에는 형식별로 다른 프로필을 써 같은 형식으로 재저장하고 두 저장본의 구조를 대조한다. DOCX는 `word/document.xml`, `word/styles.xml`, `word/header*.xml`, `word/footnotes.xml`, `word/comments.xml`, `word/_rels/document.xml.rels`, `word/media/`에서 속성·대상 관계를 센다. ODT는 `mimetype`, `content.xml`, `styles.xml`, `META-INF/manifest.xml`, `Pictures/`를 본다. DOC는 OLE 시그니처와 Writer가 다시 읽어 출력한 `fodt:OpenDocument Text Flat XML`의 구조를 확인한다. FODT는 Writer가 재해석한 모델이므로 바이너리 내부 값과 구별한다.
- 레이아웃·표·그림은 다시 연 파일을 `pdf:writer_pdf_Export`로 별도 출력해 페이지 수·용지 크기·머리글 표시·텍스트 순서·이미지 수를 비교한다. PDF는 렌더링 근거로 쓴다. 메모 앵커, 필드 갱신 가능 여부, 표 머리행 속성과 변경 작성자·일시는 구조 검사 대상으로 남긴다.
- DOC, DOCX, ODT 각각 새 프로필로 실행했으나 모두 첫 출력 전 종료 코드 1, stdout·stderr 공백이었다. 최소 합성 RTF → ODT도 실패했고, 검사 복사본으로 같은 변환을 재시도한 경우 역시 종료 코드 1이었다. 재열기·PDF/구조 비교에 쓸 후속 실행의 저장본은 없으며 보존 항목은 전부 **미검증**이다. GUI 실행도 창이 열리기 전 종료됐다. 환경 또는 필터 내부의 원인은 판정할 증거가 없다.
- 원본 보고서의 GitDoc 합성 DB 회귀에서 `test_office_blocks` 4건, `test_docx_tracked_changes` 3건, `test_desktop_review` 1건, `test_browser_workspace` 8건을 통과했다. DOC 인접 표 회귀는 공통 준비 단계에서 필요한 호환 변환 도구가 없어 건너뛰었다. `test_additional_formats.AdditionalFormatTests.test_libreoffice_formats_create_edit_and_reopen`의 ODT 하위 케이스는 첫 DOCX→ODT 변환에서 GitDoc의 `sandbox-exec` 래퍼 명령이 코드 71로 종료됐다. DOC와 ODT의 GitDoc 왕복 실측 상태는 미검증이다. [ODT 회귀](../tests/test_additional_formats.py#L71-L91) · [변환 실행](../preview.py#L61-L70)

| 적용 ID | 재열기 후 비교할 값 | DOC / DOCX / ODT |
| --- | --- | --- |
| H01, H05, H11 | `QAHeading`, `QABold`의 정의·적용과 `SecondLine` 앞의 문단 내 줄바꿈 | 미검증 |
| I05–I06, L01 | A4 가로, 왼쪽 20 mm·오른쪽 30 mm, `PageTwoToken`의 새 쪽 위치, 머리글의 쪽 번호 필드와 1·2 출력 | 미검증 |
| I01, T06, I02–I03, P03, S01 | 2×2 셀 순서, 첫 행 반복 속성, PNG 대체 텍스트·인라인 앵커, 편집 가능한 사각형과 `ShapeToken` | 미검증 |
| I04, I09, R02, R04 | `QAMark`의 범위, 참조의 대상·표시값, `FootnoteToken`과 본문 노트 참조 | 미검증 |
| Q01, Q05 | `InsertedToken`·`DeletedToken`의 유형과 작성자·일시, `AnchoredToken`에 연결된 `CommentToken`의 범위·작성자·일시 | 미검증 |

### 실제 GUI 재검증 항목

| ID | 격리된 Writer에서 재현할 동작 | 원본 보고서의 실행 결과 |
| --- | --- | --- |
| H01–H03, H11–H13 | 두 스타일과 링크가 있는 합성 본문에서 두 문단을 가로질러 선택한다. 복사 후 일반·형식 선택·텍스트만 붙여넣기를 각각 실행하고 실행 취소·다시 실행으로 복구한다. 찾기 및 바꾸기 키를 본문과 검색 입력 포커스에서 각각 누른다. | 미검증 |
| I01–I03, L01–L04, T02–T06, P03, S01 | 합성 문서에서 페이지 방향과 나누기, 표 머리행 반복과 셀 이동, 그림 둘러싸기와 사각형 크기를 변경한다. 형식을 선택해 저장하고 다시 열어 표·개체 속성과 페이지 배치를 확인한다. | 미검증 |
| I04, I09, R01–R04, Q01–Q05, V02–V03 | 제목과 책갈피를 Navigator에서 찾아 이동한다. 참조 대상을 변경한 뒤 필드를 갱신한다. 추적을 켜고 삽입·삭제를 작성한 다음 각 변경을 개별 결정한다. 범위를 골라 주석을 추가하고 답글·해결 상태를 재열어 확인한다. | 미검증 |

## GitDoc 코드와 인수 검증 범위

- **형식 F01·F02·F04·F05** — `formats.py:3–17`, `desktop/exporting.py:17–83`, `preview.py:61–99`, `desktop/bridge.py:285–335,355–373`, `desktop/paged_editor.py:399–434`, `editing.py:746–783`, `workflow.py:29–61`. 본문·페이지 H01/H11/I05/I06/L01, 표·그림·도형 I01–I03/T06/P03/S01, 참조 I04/I09/R02/R04, 검토 Q01–Q05를 형식별 재열기 결과와 연결한다. 저장 성공의 기준은 확장자·시그니처·버전 연결, 편집 대상 값, 미변경 구조 및 다시 연 파일의 페이지 출력이다.
- **단축키 H01–H03·H05·H11–H13·T02·Q02/Q05·V02/V03** — `desktop/native/src/presentation/find_replace.rs:13–38`, `desktop/native/src/presentation.rs:1309–1337,1464–1490,1540–1585`, `desktop/native/src/presentation/workspace.rs:302–469,906–938`. 특히 검색 바꾸기의 macOS 문서·등록 차이, Paste Special과 텍스트만의 충돌, 쪽과 커서 이동의 차이, 본문·셀·찾기·주석 포커스를 첫 실제 키 검증에 포함한다.

[word-rea]: word-rea-feature-gaps.ko.md
[word-keys]: https://support.microsoft.com/en-us/accessibility/word/keyboard-shortcuts-in-word
[books]: https://books.libreoffice.org/
[guide]: https://books.libreoffice.org/en/WG262/WG262.html
[navigator]: https://books.libreoffice.org/en/WG262/WG26201-IntroducingWriter.html
[text-basics]: https://books.libreoffice.org/en/WG262/WG26202-TextBasics.html
[styles]: https://books.libreoffice.org/en/WG262/WG26208-IntroStyles.html
[pages]: https://books.libreoffice.org/en/WG262/WG26205-FormattingPagesBasics.html
[pages-advanced]: https://books.libreoffice.org/en/WG262/WG26206-FormattingPagesAdvanced.html
[graphics]: https://books.libreoffice.org/en/WG262/WG26211-ImagesAndGraphics.html
[tables]: https://books.libreoffice.org/en/WG262/WG26213-Tables.html
[indexes]: https://books.libreoffice.org/en/WG262/WG26215-TOCsIndexesBiblios.html
[fields]: https://books.libreoffice.org/en/WG262/WG26217-Fields.html
[comments]: https://help.libreoffice.org/latest/en-US/text/shared/01/04050000.html
[track]: https://help.libreoffice.org/latest/en-US/text/swriter/track_changes_toolbar.html
[record]: https://help.libreoffice.org/latest/en-US/text/shared/01/02230100.html?DbPAR=WRITER&System=WIN
[writer-keys]: https://help.libreoffice.org/latest/en-US/text/swriter/04/01020000.html
[writer-guide-keys]: https://books.libreoffice.org/en/WG262/WG26222-KeyboardShortcuts.html
[general-keys]: https://help.libreoffice.org/latest/en-US/text/shared/04/01010000.html
[filters]: https://help.libreoffice.org/latest/en-US/text/shared/guide/convertfilters.html
