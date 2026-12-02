# Desktop PDF editing coverage

The reference is ONLYOFFICE Desktop Editors 10.0.0 for Windows, macOS, and Linux as listed by the vendor on 2026-11-28. The help center covers both web and desktop. Cloud storage, live collaboration and connected services need separate desktop evidence. GitDoc uses its own interface and existing PDFium and lopdf packages.

- [Desktop builds and versions](https://www.onlyoffice.com/download-desktop)
- [PDF editor tabs and reference screens](https://helpcenter.onlyoffice.com/docs/userguides/pdf-editor)
- [Editing text and objects](https://helpcenter.onlyoffice.com/docs/userguides/pdf-editor/basic-operations/edit-pdf)
- [PDF Insert tab](https://helpcenter.onlyoffice.com/docs/userguides/pdf-editor/program-interface/insert-tab)

| Reference area | GitDoc state | Acceptance check |
| --- | --- | --- |
| Home · Edit Text | Partial. One visible top-level text object with an axis-aligned text matrix and a replacement that fits the original bounds. Supports selecting the object on a page preview or by keyboard in the object list. Automated save, re-extract and render verified for standard-font text and rotated pages. | Test duplicates, neighboring objects, crop boxes, rotated individual text, Korean and embedded/subset fonts. For unsupported input, verify that the app rejects the edit without creating a version. |
| Home · text color | Partial. **본문 수정 → 글자색** recolors the dragged characters in one supported horizontal, opaque basic Latin text run. Korean text, unsupported fonts and multi-object selections remain outside this slice. | Native widget tests exercise dragging on the preview and color input. The desktop bridge saves a new PDF and reopens a selected span in a duplicate text run. pypdf inspects the saved text operators and PDFium checks glyph positions and surrounding rendered pixels. Installed macOS and Windows click-through remains unverified. |
| Home · font, size, case, highlighting, lists, indents, spacing, alignment, direction, columns | Missing. Color across multiple objects remains open. | Inspect saved font and text matrices and validate that only the chosen range changes after reopening. |
| Insert · Text box, basic shapes | Partial. **개체 편집** on the current PDF page adds text boxes and vector rectangles, ellipses, triangles and arrows. Select, move and delete objects added in this editor, with undo and redo before saving. | Verify PDF content streams, Korean extraction with an embeddable font, rotated and cropped pages, duplicate selections, neighboring content, and source-preserving save and reopen. |
| Insert · Images, tables, links, watermarks, Text Art and other page objects | Missing | Verify image placement, links and actual page content after reopening. |
| Pages · Add, rotate, remove, reorder and manage pages | Partial. Existing blank/external page insertion, deletion, rotation and same-parent page reordering have automated coverage. The desktop can export selected pages as one PDF or a PDF per selected page. Cross-branch reordering and crop remain open. | Checked mixed page sizes, inherited resources and geometry, annotations, internal links and bookmarks with pypdf and PDFium after reopening. The [PDF Expert reference](https://pdfexpert.com/how-to-rearrange-pages) documents moving pages by thumbnail; direct editing was gated by sign-in in the installed reference app. |
| Comment · Notes, text callouts, replies, ink, highlights, underline and strikeout | Partial. Existing text-note insertion has automated coverage. The desktop can save a UTF-8 TXT, HTML or Markdown summary of supported notes and markup. | Check annotation geometry, text, reply relation, author, edit and removal in a second viewer. |
| Forms · fields and values | Missing | Use text, check box, radio, list and dropdown fixtures. Confirm appearance and field values after reopening. |
| Redact · selection, application, hidden metadata and attachments | Missing | Independently extract and inspect content streams, attachments and metadata after applying permanent removal. Include failure cases for signed and protected files. |
| File and View · page navigation, search, settings, zoom, print, export and page panels | Partial. GitDoc has current preview, navigation, page search and print paths. PDF supports saving embedded text as TXT and choosing an embedded raster image resource on the current page to save as PNG. | Check shortcuts, focus, page positions and same-format output using desktop fixtures. |
| Collaboration, signatures and plug-ins | Review existing GitDoc version diffs as a separate document workflow. Desktop support for each vendor-only command needs independent confirmation. | Determine local vs hosted behavior. Verify any adopted signature handling using signed fixtures and a separate validator. |

The first slice uses PDFium to update the existing object and regenerate page content, then checks text extraction with PDFium and pypdf and compares rendered pixels outside the affected area. PDF encryption, signatures and interactive forms block this slice. The automation verifies the bridge and saved original-format version. A separate local macOS fixture embedded a subset of AppleGothic and replaced Korean text using characters present in the subset. pypdf re-extracted the new text and preserved the neighboring paragraph. A replacement requiring missing glyphs was rejected. Click-through on macOS, Windows, and the reference editor remain distinct test activities.

The object slice saves separate Form XObjects with real text or vector path operators. Automated coverage includes the desktop bridge, PDFium rendering, independent pypdf inspection, same-format review save and reopen, a rotated crop, duplicate shapes, and existing page rotation and text replacement after insertion. The native canvas test exercises object hit-testing and edit history. Manual macOS and Windows click-through are tracked separately.

Next, add PDF image insertion and verify placement, movement and deletion in saved versions. Resize, styling, editing the contents of a previously saved text box, selecting objects authored by other editors, and additional reference Insert commands remain open.

## PDF Expert for Mac extraction

The [extraction worktree report](pdf-extraction-worktree-report.md) records the historical reference, the comparison with GitDoc main, and the verification commands for this recovery.

| Workflow | GitDoc coverage | Remaining |
| --- | --- | --- |
| Extract selected pages | Save non-contiguous pages to one PDF or one file per selected page. Retains page geometry, content and resources, and supported annotations. Blocks encrypted, signed and import-unsafe inputs. | Extend safe import to links and interactive constructs. |
| Export an embedded image | Choose a resource from the current page and export a PNG. Verified original dimensions and a soft alpha mask. | Identify images visually on the page. Verify inline images, nested forms, and specialized color profiles and masks. |
| Export text | Save the selected PDF revision's embedded text in a single UTF-8 TXT. OCR remains a separate command for scanned pages. | Verify reading order on complex multi-column pages and challenging fonts. |
| Recognize Text and Scan & OCR | Searchable-PDF edit for single or multiple selected scan pages, plus transient OCR for preview copying. | Installed recognizer and language verification on each platform, plus scanner integration. |
| Export Annotations as | UTF-8 TXT, HTML and Markdown summaries with page number, annotation type, author, comment and recoverable text markup. | Threaded layout and broader coverage of marked text geometry. |
