# GitDoc · Local document version control

English · [한국어](README.ko.md)

<img src="assets/gitdoc-mascot.png" width="640" alt="Git and documents share a long orange body and four blue sneakers">

GitDoc opens Hangul, Word, PDF, PowerPoint, and Excel files inside a desktop window. Compare versions side by side, make supported edits, and review proposals or merge branches in a local version history. [Project brief and mockups (Korean)](기획서.md)

## GitDoc Hub

The [GitDoc Hub](hub/README.md) is a separate hosted workspace for shared text documents, repository invitations, review, version history, and MCP.

## Getting started

The macOS and Windows desktop window uses Rust and [eframe](https://github.com/emilk/egui/tree/main/crates/eframe). It starts the Python document engine as a child process and talks to it over standard input and output. The desktop app and MCP share the engine and SQLite repository.

On Windows, the desktop window uses Direct3D 12, with a system software adapter when available on a machine without a compatible GPU.

The macOS desktop uses OpenGL by default. The optional [synthetic Hangul display QA mode](docs/qa/hangul-display-completion.md) observes presentation on the native editor's Metal surface.

### Download

Experimental packages are attached to each release on the [Releases page](../../releases). They include the Python engine and PDFium, so no Python or Rust installation is needed.

| System | File |
| --- | --- |
| macOS 13 or later, Apple Silicon | `GitDoc-<version>-macos-arm64.dmg` |
| Windows 10 or later, x64 | `GitDoc-<version>-windows-x64-setup.exe` |

The macOS package is for Apple Silicon.

- **macOS**: open the disk image, drag GitDoc to Applications, and launch it from there. Starting with v0.1.2, the public app and disk image use Developer ID signing, and the disk image carries Apple's notarization ticket.
- **Windows**: run the setup file. Use the signed installer for updater-enabled releases and verify the publisher shown by Windows. It installs for the current user without administrator rights and registers `gitdoc://` links. Uninstalling removes the app and the link handler.

Packaged apps keep the repository, preview cache, and logs in `~/Library/Application Support/GitDoc` on macOS and `%APPDATA%\GitDoc` on Windows. Uninstalling or replacing the app leaves this folder in place. `DOCVERS_DB` still selects a different repository file.

The macOS arm64 and Windows x64 installers include rhwp 0.9.0 for offline HWP and HWPX creation, preview, and editing. Install LibreOffice, Poppler, and Tesseract separately as needed. See [Version history and comparison](#version-history-and-comparison).

The bundled Python runs the CLI and MCP server against the same repository. On macOS use `/Applications/GitDoc.app/Contents/Resources/python/bin/python3` with `/Applications/GitDoc.app/Contents/Resources/app/docvers.py` or `mcp_server.py`. On Windows use `python\python.exe` and `app\docvers.py` or `app\mcp_server.py` in `%LOCALAPPDATA%\Programs\GitDoc`.

### Run from source

Install Python 3.12 and a current stable Rust toolchain with Cargo. On macOS 12 or later, install Xcode Command Line Tools. On Windows, use the MSVC Rust toolchain and the Visual Studio Build Tools C++ desktop development workload.

**macOS**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-mcp.txt -r requirements-desktop.txt
.venv/bin/python docvers.py open
```

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-mcp.txt -r requirements-desktop.txt
.\.venv\Scripts\python.exe docvers.py open
```

`docvers.py open` builds the executable with Cargo on first launch. After updating the source, rebuild with `cargo build --locked --manifest-path apps/desktop/native/Cargo.toml`. On macOS, run `./apps/desktop/macos/build.sh` to build `.build/GitDoc.app` for Finder.

When a development app runs from a linked Git worktree, it can reuse the main checkout's `.venv` and `data/tools/rhwp/rhwp` (`rhwp.exe` on Windows). Install these tools once in the main checkout, or set `DOCVERS_PYTHON` and `DOCVERS_RHWP` to select them explicitly.

The repository defaults to `data/documents.sqlite3`. Set `DOCVERS_DB` to use a different file and give the desktop app, CLI, and MCP the same value.

### Version storage

GitDoc stores identical files once per SQLite repository using SHA-256. New versions use a full snapshot or a lossless binary delta, with at most six deltas between a version and its full snapshot. Downloads, original-format exports, and restores reproduce the exact bytes of the selected version.

- `python docvers.py optimize-storage --status` reports logical version bytes, stored payload bytes, SQLite page bytes, and reusable page bytes.
- `python docvers.py optimize-storage` converts older inline versions in batches of up to eight. Rerun it to resume after an interruption.
- `python docvers.py optimize-storage --vacuum` also returns free pages to the filesystem. Close other GitDoc sessions first and allow temporary disk space for SQLite to rebuild the database.

Developers can build the [experimental Rust snapshot compressor](docs/version-reader-rusqlite.ko.md#실험용-rust-스냅샷-압축) for synthetic storage tests. Python compression is the default.

Back up the repository before upgrading. An older GitDoc build needs a pre-upgrade copy of the database. Savings depend on the files and their revision history. [Implementation and benchmark report (Korean)](docs/version-storage-report.ko.html).

### Desktop updates

The bottom-right status bar shows the running app version. **Settings → Check for updates** compares the installed version with the latest stable release. If they match, GitDoc displays **You’re using the latest version** and offers **Reinstall the same version**. Confirm separately to continue with either an update or a reinstall. On macOS, follow the Sparkle installation prompt. With an unsigned Windows release or a build without a native updater, confirmation opens the official release page for manual installation. See the [desktop update release checklist](docs/desktop-updates.md) for signing and publication requirements.

### Cutting a release

The [release workflow](.github/workflows/release.yml) builds both packages with `packaging/macos.sh` and `packaging/windows.ps1`, installs each one on a clean runner, and checks it with `packaging/smoke.py` and `packaging/smoke-hangul.py`. Pushes of `v*` tags run packaging, installed QA and desktop updater regression. Pull requests and pushes to main check packaging script syntax and release contracts, and select regression jobs by changed files.

1. Set the new `version` in `apps/desktop/native/Cargo.toml`, refresh `Cargo.lock` with `cargo update --manifest-path apps/desktop/native/Cargo.toml --package gitdoc-desktop`, and merge the change. The packages take their version from this file.
2. Tag that commit `vX.Y.Z` and push the tag: `git tag v0.2.0 && git push origin v0.2.0`.
3. The workflow checks that the tag matches the version. After the installation tests, macOS Developer ID signing, notarization, stapling, and Gatekeeper assessment succeed, publish the Mac DMG, its signed appcast, and the verified Authenticode-signed Windows installer together using the repository owner account.

The macOS signing and notarization steps run on version-tag pushes in the upstream repository. They use the Actions secrets `MACOS_CERTIFICATE_P12_BASE64`, `MACOS_CERTIFICATE_PASSWORD`, `APPLE_ID`, `APPLE_TEAM_ID`, and `APPLE_APP_SPECIFIC_PASSWORD`. Pull requests and manually dispatched builds use ad-hoc signing.

To build locally, run `sh packaging/macos.sh` on an Apple Silicon Mac or `./packaging/windows.ps1` in PowerShell 7 with Inno Setup 6 and the licensed Visual Studio C++ build tools and x64 redistributable component installed. Output goes to `dist/`. The local macOS bundle uses ad-hoc signing. Packaging verifies the SHA-256 of the official rhwp CLI archive. For a build using a local copy, set `GITDOC_RHWP_ARCHIVE`. The installed license and third-party notices are under `Contents/Resources/licenses/rhwp` on macOS and `app/licenses/rhwp` on Windows. [rhwp v0.9.0 assets](https://github.com/edwardkim/rhwp/releases/expanded_assets/v0.9.0)

Apple Silicon packages build and sign the [native Hangul canvas worker](engines/hangul-native/README.md) from the pinned rhwp release source and Skia libraries. GitDoc discovers it in the app bundle and uses it for supported HWP and HWPX input, character size changes, and selection color changes. In supported body paragraphs, ordinary typing and Hangul IME composition use the same native renderer and caret geometry as confirmed text. The macOS app, including development runs, starts HWP and HWPX body editing only after the native worker loads the original file and returns its first frame. Reopening the same active edit reuses its worker. In a new blank document, typing and immediately pressing Enter splits the paragraph in that same worker. If the worker is missing, cannot run, or does not support the file, GitDoc explains why and keeps the read-only view. Windows uses the existing rhwp editing path. The macOS package check runs the bundled desktop executable without opening a window and checks draft frames and multi-page table cell edits with synthetic files.

For supported multi-page edits, the worker also supplies the visible paragraph ranges, caret page, and page count from the layout used for the pixels. This includes verifiable text fragments in inline-table host paragraphs that use compatibility caret handling.

In supported body paragraphs with an existing soft line break, inserting plain text within a line preserves the break and surrounding character formatting when saved in the original format.

The [product icon source](static/gitdoc.svg) is shared by the web header and favicon, native app, and desktop packages. To regenerate the checked-in PNG, ICO, and ICNS, install `resvg` 0.45.1 on macOS and run `python packaging/generate-icons.py` in the project environment with Pillow installed.

## Reporting a bug

Select the bug icon in the desktop header. Enter a title, reproduction steps, expected result, and actual result. Preview the public text and confirm before submitting. GitDoc version and operating system are optional. The form sends the displayed title and body.

Direct submission uses your GitHub account. To enable it, set `DOCVERS_GITHUB_APP_CLIENT_ID` in the app process environment to the public client ID of a GitHub App with device flow enabled. Install the GitHub App on the GitDoc repository only, with repository **Issues: Read and write**, and enable expiring user access tokens. Keep the signing key and client secret outside the app. Access tokens are held in memory for the current app session. GitHub enforces both the user's and the app's permissions. Verify that a non-collaborator can authorize the app and submit in a test repository before enabling this for a public build. [GitHub device flow and token permissions](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app), [issue creation permissions](https://docs.github.com/en/rest/issues/issues#create-an-issue).

**GitHub 작성 화면 열기 (직접 등록)** opens a filled issue draft in your browser. Review and submit it there. After a lost response, GitDoc preserves the draft in the current app session and blocks repeat transmission of the same body and title. Check the issue list to see whether GitHub received it.

The installed GitDoc skill can organize the details of a bug that comes up in conversation. After you approve the public draft, the agent can submit it through an authorized GitHub connection. The skill provides a prefilled GitHub link for manual submission when that connection is unavailable.

## Browser viewer

The document viewer fills the browser window. Page and sheet controls, version history, and comparison navigation stay above the scrolling document area. Use **더보기** for file actions, branch tools, the change list, and location copying. In the page view of a single version, **미리보기 PDF 열기** in that menu opens the saved version as a PDF you can download. For workbooks and CSV/TSV, choose **인쇄 레이아웃 보기** first. Choose **전체 화면** to expand the viewer to the whole screen in browsers that support it. On narrow screens the control is under **더보기**. Choose **전체 화면 종료** or press Escape to return.

Choose **인쇄** in the toolbar or under **더보기** on narrow screens. In a comparison, choose **인쇄** under the version you want. GitDoc prepares every page of that version and opens the browser's print preview. Workbooks use their saved print area and page breaks. Use the system dialog to select the printer, page range, paper, orientation, and scale. A PDF saved from that dialog uses its selected paper, orientation, and scale, which can change the content position and margins. GitDoc prepares pages for Safari to fit within typical A4 and Letter printer margins. Safari can rotate content to suit the selected paper. For workbooks, GitDoc reduces shared blank space at the page edges before shrinking the sheet content. For smaller paper, check the preview and reduce the scale as needed.

To keep each page's original size, orientation, and margins, choose **원본 용지 크기로 PDF 저장** under **더보기** or under the version in the comparison print dialog. GitDoc downloads the PDF directly.

Cancelling print preview returns you to the same reading position and the control you used to start printing. The web viewer shows a message if it cannot prepare the print pages or the original-size PDF. You can retry from the same reading position. Text and table values typeset by GitDoc's native Hangul renderer stay searchable in both the original-size PDF and the PDF saved from Safari's print dialog.

The desktop app and web viewer share the same document workspace. Check the workspace label and ID in both headers. Select **브라우저에서 보기** to open the current version or comparison in your default browser. To open it in Codex's built-in browser, paste the address from **웹 링크 복사**. Use **웹 문서함 링크 복사** to open the workspace library instead. Document links carry over the branch, versions, page or changed region, and spreadsheet position. Reload the browser to see changes saved from the desktop app or command-line tools. Open **검토 대기** in the document toolbar, select a draft, then choose **검토 및 확정** in the comparison toolbar.

Use `python docvers.py open --browser` to open the local library. For Codex's built-in browser, use the MCP tool `open_browser_view` or add `--url` to start the local viewer and print its URL without opening the default browser.

```sh
python docvers.py open 1 --version 2 --page 3 --browser --url
python docvers.py open 1 --base 2 --target 3 --browser --url
```

The viewer listens on loopback, normally `127.0.0.1:8796`. Open its URL in a browser on the same computer. If the default port serves another workspace, GitDoc finds a separate port. Set `DOCVERS_PORT` to use a fixed port, or run `python app.py` in the foreground. A workspace link verifies the store before resolving the document ID.

To try the axum listener from source, build it with `cargo build --release --manifest-path apps/local-web/Cargo.toml` and set `DOCVERS_AXUM_BIN` to the absolute path of `apps/local-web/target/release/gitdoc-local-web` (add `.exe` on Windows). Run `python app.py` to start it with the existing SQLite engine. Browser links reuse an already running viewer for the workspace.

## Version history and comparison

Use the browser's pinned toolbar to switch branches or inspect version history without losing your place. Use the desktop sidebar to submit a file proposal. In a current workbook, select a cell or Shift-select a range, then choose **셀 범위 편집**. Arrow keys move the selection and Shift with arrow keys extends it. Copy and paste tab-separated values with standard shortcuts. **선택 범위 비우기** stages a clear, and **저장** writes one revision in the original format. When review is required, **검토용으로 저장** opens the pending draft for comparison. Pasted nonempty values are stored as text and empty fields clear existing cells. Paste up to 1,000 cells at a time. This works with XLS, XLSX, XLSM, ODS, CSV and TSV. MCP also accepts `paste_cells` through `edit_revision`, with `sheet`, starting `cell` and `clipboard` fields.

In the browser, select text on a rendered page, navigate to a text change, or click a spreadsheet cell. Then select **수정 위치 복사**. Paste the JSON into an agent conversation. It contains the exact document and version, selected text and rendered page coordinates, or the sheet and source cell address. The included link reopens the location.

1. Use **＋ 문서 등록** next to the **문서함** heading and select the original file to create `v1.0.0` on `main`. Open a document or pick a specific version to read it in the app. **Save original** exports the stored file. GitDoc stores the original bytes of supported files up to 30 MiB each by default. Set `DOCVERS_MAX_FILE_MIB` to an integer from 1 to 100 before starting the desktop app, CLI, or MCP server to change the upload limit.
2. Create branches or submit file revisions. When review is required, review the changes and approve or reject them. In **Compare two versions**, choose a different revision from the history to change the target while keeping the chosen base. Select **View one version** to leave comparison.
3. Compare branch heads and their common ancestor. To resolve a conflict, submit a merged file of the same format. Restoring an older version records a new version.
4. In the desktop app or browser, scroll through successive pages or use the page buttons to jump. The page number follows scrolling. The viewer prioritizes visible pages and pre-renders one page above and below them. Comparisons align pages by content and show each version’s original page number. Below the page controls, use **Previous change** and **Next change** to jump between visual changes. The raster comparison merges nearby highlights into at most seven boxes per page. If they cover at least 80% of the page, the viewer highlights the entire page as one change. The total appears after scanning finishes. GitDoc matches spreadsheets by sheet name, so a reordered sheet keeps its identity. You can open a specific sheet and cell address.

| Format | Preview and comparison |
| --- | --- |
| PDF | Render and compare pages side by side |
| HWP, HWPX | Convert to PDF with rhwp |
| DOCX, DOCM | Bundled Rust layout for supported bodies in desktop, browser and MCP previews, printing, and PDF export. LibreOffice for other files in these formats |
| ODT with plain body paragraphs | Opening a single version in the desktop app displays the body text in a read-only view without LibreOffice. **인쇄 레이아웃** opens the page preview. |
| ODT | Compare current body paragraphs directly in the desktop app, including empty paragraphs, explicit spaces, and line breaks within paragraphs. Explicit spaces can be compared when they are the only body content. Unchanged repeated paragraphs around an edit stay aligned. The comparison skips comments, footnotes, endnotes, text in drawing objects, and deleted text stored in change tracking. The app identifies versions whose body text cannot be extracted, including packages with duplicate `content.xml` entries or multiple body elements or body types. It also identifies versions that exceed the comparison limits, for example through a long run of explicit spaces or an oversized `content.xml`. Print layout shows ODT files within the [supported range](docs/odt-editing.ko.md#내장-읽기-화면) in the built-in reader and renders other ODT files with LibreOffice. |
| PPT, PPTX, PPTM, ODP | Convert to PDF with LibreOffice |
| DOC | Register Word 97–2003 documents and open a single version as read-only body text without LibreOffice. The app shows a notice for a version whose body cannot be read. Desktop version comparison shows paragraph changes and identifies versions whose bodies cannot be read. Choose **인쇄 레이아웃** for page viewing or comparison. |
| PPT (unencrypted PowerPoint 97–2003) | In the desktop app, read slide text, display order, and hidden state directly without LibreOffice. Comparisons match slides by slide ID, so a moved or hidden slide still lines up with itself. Other PPT files use the LibreOffice path above. |
| ODP with text-only slides | In the desktop app, read slide text, stored order, and hidden state directly without LibreOffice. Hidden slides are marked in the comparison. Slides with tables, embedded objects, macros, or signatures use LibreOffice conversion. |
| XLS, XLSX, XLSM, ODS | Compare cell values, merges, and some formatting by sheet and address. Print-layout preview is also available. |
| CSV, TSV | View and compare literal cell values. Compare by row number or by a shared unique header selected in the desktop app or passed as `--row-key`. The bundled Rust layout produces A4 pages for print layout, printing, and PDF export without LibreOffice. Quoted tabs stay within their cells. Tables with a row or column larger than a page, more than 25,000 cells or 500,000 characters, right-to-left text, or combining marks use LibreOffice. |

The paged reader compares text across PDF, Word, Hangul, and ODT previews in document order when the text is available. It highlights changed text and supported formatting on each version where the change occurs. Existing text that wraps or moves to another line or page stays out of the change list. Graphic changes use the raster comparison. Eligible DOCX comparisons use the same Rust body layout in the desktop and browser readers.

The native app renders pages with PDFium. The Python bridge supplies cached PDF paths, document metadata, and the paged reader’s text comparison regions. The Rust worker calculates visual regions for the other desktop page comparisons. If Poppler is unavailable, the desktop PDF comparison uses bundled PDFium. GitDoc reuses cached page fingerprints across the browser and desktop app. The browser uses PDFium for most previews and Poppler's `pdftoppm` for forms and font substitution. Both sides of a browser comparison use Poppler if either side requires it. Without Poppler, browser previews, printing, and comparisons use the bundled PDFium. LibreOffice's `soffice` can be found on PATH or in standard installation locations. The installed engine uses the bundled [rhwp](https://github.com/edwardkim/rhwp) for Hangul files. Source checkouts and older installations can use PATH or `tools/rhwp/rhwp` (`rhwp.exe` on Windows) in the GitDoc data folder. Use `DOCVERS_PDFTOPPM`, `DOCVERS_SOFFICE`, and `DOCVERS_RHWP` to supply explicit tool paths.

Drag across text on a rendered page, then press **Cmd+C** on macOS or **Ctrl+C** on Windows. You can select text on either side of a comparison. GitDoc uses embedded text where available and prepares OCR after displaying the page for scans and outlined text. The macOS app build includes an Apple Vision helper. For OCR without that helper, install Tesseract with Korean and English language data and put it on PATH or set `DOCVERS_TESSERACT`. `DOCVERS_OCR_LANGUAGES` sets the Tesseract languages and defaults to `kor+eng`. Recognized text can contain errors.

To save an image-only PDF page as searchable, choose **페이지 도구** → **스캔 페이지 OCR** and save the revision. In MCP, call `edit_revision` with `{"operation":"ocr_page","page":1}` using the current branch head. GitDoc adds an invisible OCR text layer for that page and checks that its rendered pixels stay the same. For several image-only pages, choose **선택 페이지 OCR** and select the pages. GitDoc saves one revision after every selected page passes recognition and pixel verification. Export the new version to search or copy its text in another PDF viewer. Pages that already have selectable text, forms, signatures, or encryption are ineligible.

Use **페이지 도구** → **선택 페이지 추출** to select any combination of pages from the current branch head. **별도 PDF로 저장…** saves them once each in source order, preserving page content and supported annotations. Choose a new filename. To save one file per page, check **쪽마다 PDF 파일 하나씩 저장** and choose a folder. GitDoc uses the original page numbers in names such as `page-3.pdf` and refuses to replace existing files. Canceling the chooser leaves the selection open. Encrypted or signed PDFs, forms, layers, and selected pages with unsupported annotations or external PDF dependencies are ineligible.

In **페이지 도구** → **내장 이미지 추출**, select an embedded raster image resource from the current page and save it as PNG at its embedded resolution. **주석 요약 내보내기** saves the document's notes and markup with page numbers, available authors, comments and recoverable marked text as UTF-8 TXT, HTML, or Markdown. Both commands require a new filename. **저장** → **TXT** exports the selected revision's embedded body text in page order. For an image-only scan, run the existing OCR command first and export the saved searchable revision. These exports preserve the original PDF and its GitDoc history.

Inserted and deleted pages appear separately with a placeholder on the side where the page is absent. Pages with identical rendered content remain paired after a shift. Repeated footer-only differences are still highlighted and shown separately from the main change count. Hangul and Office layout depends on the converter and installed fonts. The spreadsheet view shows values and XLSX formulas, with differences in cell values, merged ranges, and some formatting. Use print-layout preview to review charts and printed pages. Original downloads are available for encrypted files or files that fail to render. GitDoc preserves the original revision and keeps existing VBA projects in DOCM, XLSM, and PPTM when editing text or cells. The conversion profile disables macro execution. CSV uses commas and TSV uses tabs. Both accept UTF-8, BOM-marked UTF-16, and CP949. To compare reordered rows, choose a common header in the same column position with unique, nonblank values on both sides. The table view supports up to 25,000 fields per version. The original and PDF export remain available for larger tables.

Use **＋ 새 문서** in **문서함** to create a blank DOCX, PPTX, XLSX, PDF, HWP, HWPX, PPT, XLS, ODT, ODS, ODP, DOCM, XLSM, PPTM, CSV, or TSV at `main` / `v1.0.0`. HWP and HWPX creation, Web preview, and desktop editing share the installed rhwp. A nonempty `DOCVERS_RHWP` takes precedence, and blank creation with that override requires version 0.9.0 or later. Without an override, the bundled executable takes precedence over PATH and data-folder tools. New HWP, HWPX, DOCX, and PPTX files open directly in the editor. Click anywhere on the blank page or slide to start typing. The local MCP tool `create_blank_document` uses the same service and returns the new document and version IDs and the desktop link. **＋ 문서 등록** imports a file from disk.

To start from a Word template, choose **＋ 새 문서 → Word 서식 선택…**, select a `.dotx` file and enter the new document title. GitDoc opens an independent DOCX at `main` / `v1.0.0` with the template’s text and formatting and leaves the template file intact. Macro-enabled and signed templates are unsupported.

## Fonts in document previews

On macOS arm64, supported HWP and HWPX versions use the bundled Hangul engine for web PNG and PDF previews, MCP previews, and the desktop canvas. Saved previews use the version digest and font policy. The editor keeps in-progress input and selections in a separate session. GitDoc reports when a preview uses the converter and preserves the original version.

GitDoc scans system and user font folders. Office previews use installed or embedded fonts when available and substitute missing families with installed alternatives. Hangul previews use system fonts and choose Korean fallbacks for missing serif and sans-serif families. Browser and desktop previews use Poppler for PDFs with unembedded fonts when it is available. The native PDFium renderer can also use system font folders. The stored file remains intact.

Use `python docvers.py fonts` to list installed families. To check a family or choose a replacement for a missing font, run:

```sh
python docvers.py fonts --resolve "Calibri"
python docvers.py fonts --set "Calibri" "Arial"
python docvers.py fonts --remove "Calibri"
```

Substitution rules are stored in `font-substitutions.json` beside the local database and apply to LibreOffice and Poppler previews. Reopen a preview to apply a changed rule. Set `DOCVERS_FONT_DIRS` to a platform-separated list of additional directories for discovery, rhwp, Fontconfig, and native PDFium. Set `DOCVERS_UI_FONT` to a local font file to prefer it for desktop UI text. Substitutions can affect glyph widths or line breaks.

## Automatic version labels

Each document starts at `v1.0.0`. GitDoc measures edits against the selected branch's base version and assigns document-wide labels in issuance order. Labels stay fixed after approval or rejection. Existing history receives display labels while keeping version IDs and original files.

| Edit size | Rule | Example |
| --- | --- | --- |
| Small | Up to 4 changed units | `v1.0.0` → `v1.0.1` |
| Medium | At least 5 changed units, below the large threshold | `v1.0.1` → `v1.1.0` |
| Large | At least 30 changed units and at least half the size of the larger version | `v1.1.0` → `v2.0.0` |

Spreadsheet units are cell values and extracted formulas keyed by sheet and address. Other formats use extracted words and punctuation. Files with identical or unavailable extracted text receive a small version increment. Use the comparison view to inspect visual differences, and MCP's `version_label`, `change_scale`, and `change_basis` to inspect the assigned label and how it was calculated.

## Editing in the app

In the desktop version history, right-click a commit to rewind the current branch to that version or to remove that commit and the newer commits from the branch. GitDoc asks for confirmation and creates a `recovery-…` branch at the old head. A regular restore instead records the old contents as a new version. The rewind is also available through `reset_document_branch`.

Select a non-main branch under **브랜치** and choose **새 문서로 분리…**. Enter a title and confirm removal of that branch from the original document. The new document has its own `main`, starting at `v1.0.0` from the split point, followed by the copied versions, with a link to its origin. Old links that specify a version ID still open the original record. Pending reviews and branch dependencies or merge history outside the transferable range must be resolved before splitting. The MCP tool is `split_document_branch` and requires the branch ID, expected head ID and explicit confirmation.

Open **텍스트 수정** from an approved version to change its text beside the preview. Saving opens the comparison with the previous version. If the head changes while editing, start again from the latest version.

Web and desktop edits advance the selected branch by default. Choose **검토 필요 켜기** in the web library or **설정 → 수정안 검토 사용** in the desktop app to send future edits and desktop file submissions to review. The setting is shared across the workspace. Existing drafts stay pending until reviewed, even after switching review off. Initial document registration creates the starting version. MCP and CLI draft tools continue to create pending revisions.

[PPTX design](assets/editor-designs/pptx.png) · [DOC design](assets/editor-designs/doc.png) · [HWP design](assets/editor-designs/hwp.png)

PPTX opens with slide navigation and slide and object tools. DOC, DOCX, and DOCM open with page navigation, a ruler in centimeters, and text formatting tools. HWP and HWPX open with a list of editable paragraphs on the current page. Page and zoom controls stay along the bottom. The current page's thumbnail uses the existing render.

In HWP and HWPX editing mode, scroll through consecutive pages in one canvas. Use the bottom controls to scroll to a page, or click a visible paragraph or supported table cell to edit it. Scrolling alone keeps the current caret and any in-progress input in place. Typing across a page boundary updates the page count and keeps the caret in the paragraph.

Use the fixed upper row to undo, redo, find and replace, or save a draft. **편집** groups clipboard and formatting controls. **입력** (HWP/HWPX) or **삽입** opens insertion tools. PPTX adds **슬라이드** for slide operations and DOCX adds **검토** for tracked changes. Table and object controls become available with the relevant content. In narrow windows, open **더보기** to show the additional controls for the active tab. Under **보기**, change zoom, toggle the navigator, page outline or paragraph marks, and enter full screen. **도구 접기** hides the current tab’s tools while keeping the quick actions available. Switching tabs and dismissing toolbar menus returns input to the current caret or selection. Change the point size with text selected to resize that range. With only a caret, the size applies to subsequent typing, including after Enter.

In the DOC canvas, use Command on macOS and Ctrl on Windows for formatting and saving. See [DOC keyboard shortcuts](docs/doc-keyboard-shortcuts.md) for search, paragraph movement, and table-cell navigation.

You can keep typing while formatting refreshes the current paragraph or text box. When moving between editable blocks on the same page, GitDoc also continues input while applying the previous block when the change keeps the document structure intact. Saving and page changes wait for the preceding edit to finish.

Click whitespace beside a body line in a Word or Hangul document, or inside a PowerPoint text box, to place the caret after the closest character to the left. Clicking to the left of the line puts the caret at its start. The caret blinks while the editor keeps keyboard focus.

Click editable text and open **글꼴** to search available fonts. In HWP and HWPX, the menu is in **편집** and **서식** and includes fonts already registered in the document. The font applies to the selected characters. With a caret, it applies to the current paragraph in Hangul or Word and the active text box in PPTX. In a blank Hangul or Word paragraph, choose a font before typing. Applying a font keeps the selected range visible. Press Enter immediately afterward to continue from the end of the range in the chosen font. The HWP and HWPX font picker lists fonts with Hangul support first, including in search results.

With no text selected, the format readout at the end of the ribbon and the size and text color controls show the font, size, and color of the character just before the caret in the same paragraph or cell. At a boundary between two formats they use the earlier character. At the start of a paragraph or cell they show that paragraph's or cell's input format. A selected range shows differing values as mixed. Moving the caret does not change the text or the undo history.

In the Word and Hangul body editor, the bold, italic, underline, and strikethrough buttons show which formats are active at the caret or throughout the selection. A fully formatted selection turns off on click. A mixed selection shows a dash and receives the format throughout on click. With only a caret, a toggle changes the format of subsequent input. In the LibreOffice-backed DOCX editor, keyboard undo and redo reflect local text and its formatting in the preview immediately.

In DOCX, drag across editable text blocks to apply a font or point size to the full selection. Undo and Redo each formatting change before saving a new DOCX version. See the [Word-format feature inventory](docs/word-feature-inventory.ko.md) for DOCM, DOC, and ODT coverage.

In the legacy DOC editor, select text to apply character formatting, change case, or copy its direct formatting. **서식 포함 클립보드** copies text within the current editing session and offers **원본 런 서식 유지**, **대상 서식과 병합**, and **텍스트만 붙여넣기**. **편집** also provides paragraph styles, single-level lists, spacing, indents, borders, shading, page-flow controls, and the default paragraph font. Use **찾기·바꾸기** to replace a selected match and **보기 → 제목 탐색** to navigate to an outlined heading. Saving keeps the original version and writes the revision as a Word 97–2003 DOC through LibreOffice.

Candidate builds offer an opt-in binary DOC save test for a same-length substitution of letters or digits in a single unformatted body run. See the [installed-build verification procedure](docs/qa/native-doc-body-save.ko.md).

In DOC, use **검토 → 변경 추적** to record plain inline insertions and deletions in the body, including table cells. The tracking setting is stored in the DOC. Save the edit, then use **변경 추적 검토** on the branch head to accept or reject one supported change at a time. With tracking off, you can edit the visible value of a simple unprotected legacy text form field. GitDoc reopens the binary to check the tracking setting, supported change marks, and legacy form fields before saving. DOCs with enforced form protection or write restrictions remain available for viewing. See [DOC review and compatibility coverage](docs/doc-review-compatibility.ko.md).

In the desktop app, open the current workbook and choose **셀 수정**. Select a sheet at the bottom or enter a cell address or range in the name box. Use the row and column headers to select a full row or column. Double-click a cell or press F2 to edit in place. The formula bar also shows and edits the selected cell's input. Enter moves down, Tab moves right, and Shift reverses those moves. Arrow keys move between cells outside edit mode, and Shift+arrow extends the selection. Esc cancels a cell edit or moves focus from the grid to the name box.

The Home controls copy, paste, clear, undo, redo, and save. Paste uses tab-delimited plain text. Undo and Redo restore the prior and next contents, including formulas, before saving. Hidden XLSX and XLSM sheets stay out of the tab list and retain their visibility settings when saved. XLSX and XLSM workbooks open on the sheet stored as active, or on the first visible sheet when that tab is hidden. Saving them does not call LibreOffice, and GitDoc refuses the save without creating a revision if untouched parts would change or an XLSM's VBA relationship points to a missing part. A save creates one revision in the original format with up to 1,000 changed cells. In a workbook, prefix an entry with an apostrophe to enter literal text. See the [worksheet feature and format matrix](qa/release/README.ko.md#데스크톱-스프레드시트-셀-편집).

Set `DOCVERS_XLSX_RUST_CELLS=1` when launching the desktop app to try the office_oxide pilot. It covers one rectangular range of existing text or number cells in a verified plain, single-sheet XLSX. Other edits use the established workbook path. See the [pilot verification report](qa/release/xlsx-rust-cell-pilot.ko.md).

Set `DOCVERS_PPTX_NATIVE_SLIDE=1` to try the slide frame pilot. GitDoc then draws the active PPTX slide without LibreOffice when the slide uses only plain text boxes, rectangles, and ellipses with explicit colors and installed fonts. Hidden slides, placeholders, theme styles or fonts, missing fonts, pictures, and tables keep the existing renderer. Installed-app checks on macOS and Windows are still pending. See the [slide pilot contract](docs/pptx-rust-slide-pilot.ko.md#6-libreoffice-없는-활성-슬라이드-편집-프레임-i1-후속).

| Format | In-app edits |
| --- | --- |
| HWP, HWPX | Type in body paragraphs, insert tables and shapes, or find and replace text in the body and tables |
| DOC, DOCX, DOCM | Type in mapped paragraphs, apply text formatting, and insert tables and shapes. DOCX and DOCM also offer a text-block editor. |
| PPTX | Type directly on slides and in table cells, format text, and edit slides and objects |
| XLSX | Edit cells and formulas in the worksheet editor. Excel recalculates formulas based on workbook settings. |
| PDF | Rotate or delete a page, add a note annotation, or insert a blank page or pages from another PDF. |
| ODT | Edit text, apply basic paragraph and character formatting, insert tables and shapes, and find and replace |
| PPT, ODP, PPTM | Edit slide text or find and replace |
| XLS, ODS, XLSM | Edit cell text, numbers and formulas, or clear a cell |
| CSV, TSV | Edit and clear text fields. Use the original row order when comparing revisions. |

CSV and TSV edits preserve the detected encoding and BOM, record line endings, and untouched records. Blank fields, leading zeroes, quotes, and line breaks inside fields round-trip as text. Saving a CSV or TSV revision exports its single data table. These formats store field text only. Workbook formulas, formatting, charts, macros, and additional sheets require a workbook format.

The desktop bridge accepts `edit` with `fields: {"operation":"add_sheet"}` for XLSX and XLSM. It appends an empty sheet and saves a new version in the original format, preserving existing sheet order, cell contents, and XLSM VBA parts. The [spreadsheet feature inventory](docs/spreadsheet-feature-inventory.ko.md) tracks sheet-tab integration, Undo/Redo, and format-specific verification.

Creating or editing PPT, XLS, ODS, or ODP requires LibreOffice. GitDoc converts those edits back to the original format when saving a revision, which can change some advanced layouts or features. ODT creation and structural editing write the native package directly. Desktop ODT body text edits change one place within a single formatting run and save a new ODT version. The saved revision reopens as ODT. GitDoc rejects ambiguous Writer body structures and edits that could lose content before creating a version. Save text edits separately from formatting or structural edits. The desktop app displays ODT files within the supported range without LibreOffice. Other ODT previews and PDF export use LibreOffice. The local `edit_odt` operation adds granular formatting, table and drawing edits, embedded PNG/JPEG images, references, page layout and notes. See [ODT commands and compatibility](docs/odt-editing.ko.md). The MCP `edit_blocks` operation also supports basic paragraph and slide-text formatting. For macro-enabled Office files, GitDoc edits text or cells and preserves existing VBA projects. New DOCM, XLSM, and PPTM files start with no macros. DOCM edits save as `.docm` and preserve the VBA project, VBA signature parts, package relationships, and content types. GitDoc’s LibreOffice conversion profile disables macro execution, active OLE and DDE content, and automatic Writer and Calc link refresh. Documents with package-level signatures or enforced write protection have restricted editing. When Word change tracking is enabled in a DOCM, use **변경 추적 검토** to resolve supported existing revisions.

The desktop bridge’s `macro_status` operation reports the VBA project, VBA signature structure, and package signature structure for a stored DOCM, XLSM, or PPTM revision. It checks that linked VBA parts can be read through their ZIP checksums. Signature states distinguish absent markers, incomplete links or parts, unreadable data, and readable, linked signature parts with unverified cryptographic validity. See the [format-by-format QA matrix](docs/qa/file-roundtrip-macros.ko.md).

Open **슬라이드 편집** from the current approved PPTX version and click text or a table cell on the canvas. Use the keyboard to type, select, copy, paste, undo, and redo. The toolbar includes font, size, bold, italic, underline, color, alignment, lists, indentation, and spacing. It also adds, duplicates, and deletes slides and inserts text boxes, images, shapes, and tables. Use **↑ 앞으로** and **↓ 뒤로** in the navigation pane to move the selected slide one position at a time. The comparison pairs slides whose rendered content stays identical after reordering. Shift-click objects to group them. A duplicate keeps the source slide’s layout, pictures, transition settings, and formatted speaker notes, including links. The editor writes changes with [python-pptx](https://github.com/scanny/python-pptx). Text embedded in an image requires editing or replacing the image. [Presentation feature inventory (Korean)](docs/presentation-editor-inventory.ko.md)

Save with **수정안 저장**, **Cmd+S** on macOS, or **Ctrl+S** on Windows. The change reason is optional. Press **Enter** in the reason field to save. Changing text-box alignment redraws only that box on the editing canvas. When the slide order stays the same at save time, GitDoc renders the changed slides and reuses the verified unchanged pages for the comparison preview.

Open **본문 편집** in DOC, DOCX, DOCM, HWP, or HWPX. Use **표** to select 1–12 rows and columns, or **도형** to insert a rectangle, ellipse, triangle, or right arrow. In Hangul, the body caret stays visible while you use **입력**, and the object is inserted at that position. If there is no insertion caret, choose the table or shape first, then click its position in the body. Press **Esc** to cancel. Shapes inserted at a paragraph end use the standalone shape controls. Use **수정안 저장** to save a new version in the original format, then review the comparison. When you reopen DOCX or HWPX for editing, the saved page stays visible until the editor is ready. Select **취소**, press **Esc**, or select **편집 종료** to stop opening and stay in the reader.

In **본문 편집** or **슬라이드 편집**, open **찾기·바꾸기**. Press **Ctrl+F** or **⌘F** to find text, and **Ctrl+H** or **⌘⇧H** to replace it. **다음 찾기** selects the next match in editable canvas text, including on a later page or slide. **모두 바꾸기** updates matching text in the document and can be undone before saving.

In DOCX, **다음 찾기** highlights the match and shows the total match count. While a search runs, you can close it with **닫기** or **Esc**, save, or exit the editor.

In HWP and HWPX, click a table or select it from **기존 표**. GitDoc outlines the selection. In DOC and DOCX, use **문서 표** to select a top-level body table by its order, dimensions, and text. **표 전체 삭제** removes the selected table and its contents. Undo is available before saving.

In DOCX, use **편집** for character effects, existing paragraph styles, single-level lists, spacing, borders and shading, page flow, and bookmarks or links to bookmarks in the same document. Select a text range for character effects and bookmark commands. Place the caret in a plain body paragraph and use **삽입** to embed a local PNG or JPEG, insert a page or column break, or add a page field, merge field, footnote, or endnote. Use **페이지 설정** to change orientation, paper size, margins, or column count. In a document with multiple sections, select a body paragraph in the section you want to edit. The table menu can append a blank row to a rectangular table, repeat its first row, or set row splitting across pages and add alternative text. Standalone DrawingML shapes with solid RGB colors offer fill and outline presets. Select a text range and use **검토** to add a Word comment. Apply pending text and turn off change tracking to use these commands. Use **수정안 저장** to save the result as DOCX.

In a mapped DOCX body paragraph, use ↑ and ↓ to move by visual line. Hold Shift to extend the selection. To change text color, drag over the characters you want to recolor, then choose **글자색** in **편집**. You can drag across multiple mapped body paragraphs. The color command requires a text selection.

In DOCX, press Enter to start a separate paragraph or Shift+Enter to start a new line within the current paragraph. Both keys work with change tracking off in editable plain-text body paragraphs and regular table cells with identifiable positions. Each paragraph has its own alignment and spacing. Fields, links, embedded objects, and unresolved revisions restrict paragraph splitting.

In HWP and HWPX body text, Enter likewise saves a separate paragraph with the same paragraph and character formatting and puts the caret at its start, and Shift+Enter adds a line break inside the paragraph. Automatic wrapping never adds a line break to the file. Table cells keep their current line-break behavior.

On macOS, the native Hangul editor can keep earlier pages in a single-column document when explicit page breaks isolate the edited text. It reflows the affected pages, including any new page created by Enter.

In DOCX, HWP, and HWPX, click inside a supported table cell to place the caret and type on the page, including in empty cells. Use the arrow keys to move the caret and hold Shift to extend the selection. In the single-line cell editor, Tab or Shift+Tab moves to the next or previous editable cell in the same table. Navigation stops at the table edge or an unsupported neighbor. In HWP and HWPX, Enter applies the current cell. Esc cancels pending input, and Undo and Redo are available before saving. Protected, merged, nested, or ambiguous cells show an explanation. **수정안 저장** creates a new version in the original format.

In DOC, open **문서 표** and choose a cell by its row and column. Edit its text, paste a tab-separated range, or use the row, column, merge, and split controls. **DOC 표 속성** fits column widths to the current content, distributes columns, repeats header rows, controls page splitting, shades a cell, sorts rows, or splits the table.

To embed a PNG or JPEG in DOC, select a body paragraph and use **그림 삽입**. Use **도형 선택** to pick the picture for replacement, proportional resizing, cropping, deletion, or inline and floating placement. **도형 색** sets the fill and outline of a supported standalone shape. GitDoc checks supported objects after converting the revision to Word 97–2003 DOC, before saving it.

For existing standalone inline shapes, open **도형 선택** under **도형 서식** in Word documents or **도형 도구** in Hangul documents. Pick the shape by paragraph and size. Move it one paragraph up or down where available, enter its width and height in millimeters, or delete it. Undo is available before saving. Floating and grouped shapes require additional support. Rotation and resizing rotated shapes are outside these controls.

In DOCX, HWP, and HWPX, drag a supported shape by its body or move handle. Drag a body table by its outer edge or move handle. Drop on a marked character, line, or paragraph boundary on the same page. Inline shapes follow the character anchor. When a block table is dropped inside a paragraph, GitDoc splits the paragraph at the indicated character. Select the object and drag its lower-right handle to set its width and height. For regular tables the handle adjusts the last column and row. Each completed drag creates one undo step. Press **Esc** or leave the canvas to cancel. Protected, nested, overlapping, and unsupported floating objects can prevent the operation.

In HWP and HWPX, select a standalone body table by its outer edge or move handle. Then press **Cmd+C** or **Cmd+X** on macOS, **Ctrl+C** or **Ctrl+X** on Windows, or use the toolbar's copy and cut buttons. To paste the table, place the caret at the start or end of a body paragraph, or select a body table, and press **Cmd+V** or **Ctrl+V**. A table pasted at the start of a paragraph goes before it; at the end or on a selected table, it goes after. The pasted table keeps its rows, columns, cell text, and table and cell formatting. Cut removes the original only after GitDoc keeps a copy, and each cut or paste is one undo step. Text selected in cells or body paragraphs still copies and pastes as text. Table objects can be pasted only inside GitDoc, into a document with the same extension and the same style definitions. Other apps receive the cell text followed by a `[GitDoc 표 조각 …]` marker line. After you copy something else, GitDoc pastes that content as text. Inline tables, protected or nested tables, and tables with pictures, fields, notes, or bookmarks cannot be copied as table objects.

In HWP and HWPX, **도형 선택** also lists shapes placed between characters on the current page. The menu identifies each by section, paragraph, order and character position. Use **한 글자 앞** or **한 글자 뒤** to move a supported shape within its paragraph, or enter width and height in millimeters and choose **크기 적용**. The shape stays selected after a successful edit. Movement stops at other objects and complex character sequences. GitDoc checks the page layout and saves the edit in the original format.

In Hangul documents, **편집**, **서식**, and **입력** give access to clipboard tools, formatting, and object insertion. In **서식**, use font, size, bold, italic, underline, strikethrough, color, character width, and character spacing on supported body text. Select text to change just that range. With a caret, character tools apply to the paragraph. **글자 색** requires a selection and supports custom colors. Paragraph tools set alignment, percentage or fixed or minimum line spacing, first-line indent, and spacing above and below the paragraph.

The desktop canvas service also supports superscript, subscript, and shading on selected Hangul text and page-boundary settings on mapped tables. [Native-format editing and save checks](docs/hangul-ribbon-parity.md#common-editing-recovery)

In the document and slide canvases, **Ctrl+Z** or **⌘Z** undoes consecutive typing in word and separator groups. Line breaks, pastes, deletions, and formatting changes undo separately. The editor keeps these steps when you move to another paragraph or page.

When an HWP or HWPX page contains a table, GitDoc shows the **표 레이아웃** tab. Click a table cell to open the tab, or use **기존 표** in the tab to choose the table and cell coordinates. In **줄/칸 편집**, insert a row above or below the selected cell, insert a column to its left or right, or confirm removal of the whole selected row or column. The table must be fully visible and have a regular grid of unmerged, unprotected, plain-text cells. The last row or column cannot be removed, and a new column must fit on the page. Choose the first cell and use **범위 끝 선택** or Shift-click another cell to select the rectangle. **셀 합치기** keeps its text and paragraph formatting in row order when the selected cells share the same cell-level formatting. **병합 셀 나누기** restores the existing grid boundaries of a merged cell. It keeps all content in the upper-left cell and leaves the other cells empty. Protected or nested cells and conflicting formatting block the operation.

In **표 레이아웃**, select a cell or a rectangular range and use **가로 맞춤** and **세로 맞춤**. Alignment applies to unprotected text cells, including merged cells if the selection covers them fully. **셀 크기** sets the width of every column or the minimum height of every row touched by the selection, in millimeters. Content can make a row taller. Sizing is available in unmerged regular tables that fit on the current page.

Select a single regular cell and use **행·열로 나누기** to create up to six rows and six columns inside it. Leave one count at 1 to split in just one direction. The original text stays in the upper-left cell and the other cells start blank with matching formatting. Neighboring cells span the new boundaries as needed. **병합 셀 나누기** restores the existing boundaries of a merged cell. Subdivision requires a fully visible, regular table without merged or protected cells, and space for the new cells and their margins.

Use **셀 테두리** to set a solid line or remove the line on one or all four sides of each selected cell. **셀 배경** sets or clears a solid color. These actions support a single cell or a rectangle that fully covers any merged cells it touches. An adjoining cell's border can still draw a visible line along a shared edge. The commands leave protected or nested cells and unsupported styles unchanged. HWP changes are limited to 100 cells per action.

DOC uses LibreOffice to convert to DOCX for editing and back to DOC when saving. HWP and HWPX use rhwp with table and shape insertion support. HWP triangles and right arrows use editable, closed HWPX polygons that rhwp saves back to HWP. Legacy format conversions can change existing layout or formatting. For direct text entry, the canvas uses the font, size, and color from the preview. Unavailable fonts follow the document font substitution rules.

The desktop canvas uses bundled Rust layout for supported single-section DOCX bodies. It supports English and Korean text, direct run formatting, up to 3 pt of expanded character spacing in eligible text, basic paragraph alignment and spacing, and soft and paragraph breaks. A directly formatted **Keep with next** pair can move together when both paragraphs fit on one page. Multiline members of the pair must also use **Keep lines together**. The editor uses the same layout for the page, caret, and drag selection. Documents with tables, headers, tracked changes, or typography outside this range use the labeled LibreOffice preview. See [DOCX body layout and verification](docs/qa/docx-rust-layout.ko.md).

To change the font for one script in HWP or HWPX, select body text, open **서식 → 문자별 글꼴**, and choose the script and a font declared for it in the document. The selected range keeps its other script fonts. See the [HWP and HWPX editing inventory](docs/hangul-editor-feature-inventory.ko.md) for format coverage.

The desktop app, MCP, and CLI use the same Rust PDF editor, powered by [lopdf](https://github.com/J-F-Liu/lopdf). The macOS app bundle includes the editor, and the standard Cargo build creates it alongside the Windows app. Password-protected and signed originals cannot be edited.

Use **페이지 도구 → 페이지 순서 변경** to move the current PDF page to its final page number. The edit creates a new PDF version and keeps links and bookmarks pointing to the same page. The local MCP equivalent is `edit_revision` with `{"operation":"move","page":1,"destination":3}`. Both numbers are one-based. Moves across separate page-tree branches are unavailable.

To insert pages, enter the page number they should go before. Enter the current page count plus one to append. GitDoc records the insertion position and page count in the version history. When comparing versions, **GitDoc 편집 기록** takes priority through recorded PDF edits. **자동 판정** identifies inferred insertions from uploaded versions where no applicable record exists.

[office_oxide](https://github.com/yfedoseev/office_oxide) handles compatible Word and PowerPoint find-and-replace edits. GitDoc edits the document XML directly for individual text blocks, formatting, and spreadsheet cells. Save several text block changes together as one draft, then review the rendered comparison. The equivalent MCP workflow is `list_editable_blocks` followed by `edit_revision` with `operation: edit_blocks`.

Direct binary PPT text saves are available for installer QA with `DOCVERS_PPT_NATIVE_TEXT=1`. The pilot replaces text of the same encoded length in eligible slides. When an edit uses the conversion fallback, GitDoc reopens the binary in the viewer and text editor and checks slide text, order, and hidden state before saving a version. Default activation requires read, visual comparison, and save evidence from both macOS and Windows installers. [Binary PPT scope and verification (Korean)](docs/ppt-binary-text.ko.md)

In the DOCX or DOCM desktop viewer, open **변경 추적 검토**, select a tracked insertion or deletion, and choose **변경 수락** or **변경 거절** before saving. Supported changes are text runs in body paragraphs and table cells. Other markup, including moves and formatting revisions, stays in the file. In MCP, read the list with `list_docx_tracked_changes` and pass the listed `id` as `change_id` to `edit_revision` with `operation: resolve_docx_tracked_change` and `action: accept` or `reject`. The MCP decision saves a pending revision in the original format. Fetch the list again on the new branch head before reviewing another change.

In the HWP/HWPX **Table Layout** tab, select a table with designated header cells and enable or disable repeating the header row on subsequent pages.

For DOCX, choose **Insert** → **Table** to fit the table to the text area, size columns to their contents, or set a fixed column width. To record new inline text revisions, open **Review** in the DOCX canvas and turn on **Track Changes** for that editing session. Save the proposal to keep the insertions and deletions in the DOCX. The command accepts plain inline edits in body paragraphs and table cells.

For PDFs, **본문 수정** opens an editor for supported existing text objects on the current page. Select the highlighted text or choose it from the list. To edit a supported group of consecutive lines together, choose **문단**. Keep the original number of lines and fit each replacement into its existing space. Save the result as a new PDF version. The editor verifies the saved text and the unchanged area around the edit. Scanned pages, interactive forms, signed or encrypted files, and unsupported font encodings have limited or unavailable text editing. To recolor part of an existing PDF text run, choose **글자색**, drag across the characters on the page preview, choose a color, and save a new version. This works within one supported horizontal run of basic Latin text. The original text and positions are preserved.

In MCP, call `list_pdf_text_targets` for the source version and page. For a target with paragraph information, pass its `paragraph_index` as `index` and `paragraph_text` as `original` to `edit_revision` with `operation: replace_text_paragraph`. Separate the replacement lines with line breaks.

Open **개체 편집** on the current PDF page to insert a text box, rectangle, ellipse, triangle, or arrow. Click opposite corners of its box. Select an object created in this editor to move or delete it, or use **실행 취소** and **다시 실행** before saving. Text boxes support Korean and English when an installed font allows PDF embedding. Saving creates a PDF version with extractable text and vector paths and preserves the source version.

To place a PNG or JPEG, choose **개체 편집 → 이미지 삽입…**, pick the file, and click opposite corners of its box. GitDoc keeps the aspect ratio and PNG transparency. Each static image must be at most 8 MiB and 16 million pixels. The editor supports undo and redo before saving a new PDF version. Signed, encrypted and interactive-form PDFs are ineligible for object editing. Rewriting signed PDF bytes can invalidate a digital signature. Placing an image provides a visual mark only.

### Legacy DOC page setup, references, and fields

Run `docvers word DOCUMENT_ID VERSION_ID` to inspect a Word 97–2003 document. Supply `--edits FILE.json` to apply a batch and save a new DOC version under the desktop review policy. GitDoc uses LibreOffice to save and reopen the binary, then checks that the supported structures survived. See the [operation examples and verification record](docs/legacy-doc-structure-lane.ko.md).

## Exporting versions

Open **Save** to export the selected version. Every supported format can be saved as PDF. Extra choices depend on the source format.

| Source | Additional editable exports |
| --- | --- |
| HWP or HWPX | The other Hangul format |
| DOC | DOCX and ODT |
| DOCX | ODT and DOC |
| ODT, ODS, ODP | DOCX, XLSX, and PPTX, respectively |
| PPT or PPTX | The other PowerPoint format and ODP |
| XLS or XLSX | The other Excel format and ODS |

PDF export uses the app's print layout. ODT, ODP, and ODS exports can be opened in a compatible editor. On macOS and Windows, **Print** opens the system dialog for the selected version so you can choose a printer and page range. In a comparison, **Save** and **Print** act on the target version.

## Local working copies

Replace `/path/to/gitdoc` with this checkout's absolute path.

```sh
alias docvers='/path/to/gitdoc/.venv/bin/python /path/to/gitdoc/docvers.py'
docvers list
docvers checkout 1
docvers branch budget-review
docvers checkout 1 -b budget-review
docvers status
docvers diff
docvers commit -m 'Update budget details'
```

Edit checked-out originals in your usual editor. Branch switching protects uncommitted changes. Use review or merge to apply changes to `main`.

## MCP and the desktop skill

In **Settings → 에이전트 연결**, choose Codex or Claude Code and copy the installation prompt, or run the local preflight. Confirm the displayed argument array, skill path, and workspace before installing. The connection gives the local agent read-only tool access to that single document database. Restart the agent to load the new skill. Use the same dialog to remove the matching configuration and skill. Move the Mac app out of its disk image before registering. When the CLI is unavailable, use the copied prompt for manual setup. [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), [Claude Code MCP](https://code.claude.com/docs/en/mcp), [Claude Code skills](https://code.claude.com/docs/en/skills).

```sh
codex mcp add gitdoc -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"
```

On Windows, use the absolute paths to `.venv\Scripts\python.exe` and `mcp_server.py`. In a new Codex session, use `search_documents`, `list_branches`, `list_versions`, `read_version`, `compare_versions`, and `compare_branches` to inspect the repository. Use `register_document`, `create_document_branch`, `submit_revision`, `edit_revision`, `review_draft`, `merge_document_branches`, and `restore_document_version` to work with it. Upload tools accept an absolute local path to a user-selected file. For approving, merging, or restoring, use the applicable branch head IDs from the latest lookup.

For CSV and TSV, pass the header name as `row_key` to `compare_versions` to align reordered rows. The generated desktop links open the same alignment.

| Task | MCP tool |
| --- | --- |
| List supported edits and export formats | `get_document_capabilities` |
| Find physical pages and aligned comparison positions | `get_preview_info` |
| View a page or a side-by-side diff as a PNG attachment | `render_document_page` |
| Find numbered visual changes and footer-only changes | `list_visual_changes` |
| Read PDF notes or inspect and compare cells, formulas, styles, and merges | `get_pdf_notes`, `inspect_workbook` |
| Read an exact version's plain text or blocks, then apply a version delta | `read_document`, `read_document_delta` |
| Fetch an embedded image or PDF render evidence from an exact version | `read_document_image` |
| Save the original, PDF, or a compatible format | `export_document` |

See [the original-version MCP contract](docs/mcp-document-reading.md) for scope, replay, image references, and format coverage.

The preview tool returns its image as `image/png`. For side-by-side images, pass the target as `version_id`, the baseline as `base_version_id`, and the aligned position as `page`. Use `change` to outline a numbered change. Follow `next_offset` to continue listing positions or changes. For exports, supply an absolute local path. Set `overwrite` explicitly to replace an existing file.

Every MCP tool can also run directly through the CLI. Run `docvers tool` to list tools and argument schemas. Use `--json -` to read a JSON object from standard input or `--output -` to stream an image as PNG.

```sh
docvers tool render_document_page --json '{"document_id":1,"version_id":2,"page":1}' --output preview.png
docvers tool export_document --json '{"document_id":1,"version_id":2,"output_path":"/absolute/path/export.pdf"}'
docvers print 1 2
```

CLI printing uses CUPS `lp` on macOS and Linux or the registered PDF print handler and default printer on Windows. Use `export_document` to prepare a print-layout PDF without sending a print job.

The [desktop skill](.agents/skills/document-versions-desktop/SKILL.md) describes how to open comparisons. These commands use example document and version IDs. The window shows the version labels, such as `v1.0.1`.

```sh
.venv/bin/python docvers.py open 1 --version 2 --page 2
.venv/bin/python docvers.py open 1 --base 2 --target 5 --page 2 --change 1
.venv/bin/python docvers.py open 1 --base 2 --target 5 --sheet '산출 내역' --cell B4
```

## Development workflow

The [GitDoc development graph](dev/langgraph/README.md) coordinates design, parallel implementation in feature worktrees, independent verification, and GitHub batch releases. Open the four stages in LangSmith Studio or use the live status view to inspect worker branches, research evidence, and rework. The GitHub merge queue automatically merges selected feature PRs into main once their GitHub checks pass. A separately approved batch tracks the verified release through publication. Locally verified candidates can be handed to the configured GitHub delivery worker automatically. The [graprogramer repository](https://github.com/Jang-myoung-gyoon/graprogramer) provides the reusable graph engine.

The [DOCX preview experiment](docs/docx-writer-preview-experiment.ko.md) compares LibreOffice process reuse and coalescing of pending previews with a synthetic database.

## License

GitDoc is available under the [MIT License](LICENSE). [rhwp](https://github.com/edwardkim/rhwp) is MIT-licensed, [office_oxide](https://github.com/yfedoseev/office_oxide) is dual-licensed under MIT or Apache-2.0, and [lxml](https://github.com/lxml/lxml/blob/master/LICENSES.txt) and [pypdf](https://github.com/py-pdf/pypdf/blob/main/LICENSE) use BSD-family licenses. External tools and libraries retain their own licenses and notices.

The editor includes [Nanum Myeongjo from Google Fonts](https://github.com/google/fonts/tree/8b0a1d0f5983c89bc2b93f1b5fb55f9e252744b5/ofl/nanummyeongjo) under the [SIL Open Font License](assets/fonts/nanummyeongjo/OFL.txt) so it can match the rendered text when that font is unavailable locally.
