# macOS native Hangul canvas worker

The macOS arm64 package builds the worker inside the rhwp v0.9.0 Cargo workspace with its lockfile and the native Skia feature. `packaging/macos.sh` verifies the official source and rust-skia 0.156.0 static library archives against the pinned SHA-256 digests. It stores both archives and the worker Cargo target in `dist/cache`. Use `GITDOC_RHWP_SOURCE_ARCHIVE` and `GITDOC_SKIA_ARCHIVE` to supply local copies of the same inputs. The package carries the rhwp notices under `Contents/Resources/licenses/rhwp` and the Skia notice at `Contents/Resources/licenses/LICENSE_SKIA`.

For a standalone development build, use an extracted copy of the v0.9.0 source release. The build copies the source before adding the worker binary and cached page-geometry entry point.

```sh
sh engines/hangul-native/build.sh /path/to/rhwp-v0.9.0 /absolute/path/gitdoc-hangul-native
```

The Rust app discovers an executable named `gitdoc-hangul-native` beside it. For a development run or an isolated test, point `DOCVERS_NATIVE_HANGUL_WORKER` to the worker's absolute path. The macOS app, including development runs, does not start HWP/HWPX body editing without a working worker. Operations that the worker has no command for, such as table structure edits, still use the document converters and render their result in the worker.

Run the offscreen matrix with the synthetic `single.hwp`, `single.hwpx`, `table-shape.hwp`, and `table-shape.hwpx` in the fixture directory. Use a new SQLite database path for each run.

```sh
DOCVERS_DB=/absolute/path/new-synthetic.sqlite3 \
DOCVERS_NATIVE_HANGUL_QA_FIXTURES=/absolute/path/fixtures \
DOCVERS_NATIVE_HANGUL_QA_OUTPUT=/absolute/path/results \
DOCVERS_NATIVE_HANGUL_WORKER=/absolute/path/gitdoc-hangul-native \
cargo test --release --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop \
  native_hangul_font_dropdown_to_submitted_canvas -- --ignored --nocapture
```

The test sends only egui input events and renders with the macOS desktop Glow painter to an offscreen CGL framebuffer. It uses scalar offsets `[3, 14)` in all four fixtures, including Latin letters that distinguish the selected font families. It samples 30 selections per format and records renderer, hardware acceleration, stage times, and pixel checks in `frames.jsonl`. The format summaries include p50, p95, maximum, and the count at or below 500 ms. Supply `DOCVERS_QA_BASE_SHA` and `DOCVERS_QA_PATCH_SHA256` to identify a local build. The PNG evidence comes from the same framebuffer after submission.

Run `native_hangul_resident_edits_to_submitted_canvas` with the same environment and a fresh database to verify resident input, size, and color through the editor. Provide `resident.hwp` with three synthetic body paragraphs on one page and a bold run covering characters 3 through 5 of the second paragraph. Create `resident.hwpx` from it with `rhwp export-hwpx` so the round-trip starts with the worker's header serialization. The test captures desktop frames for each edit and reopens an exported copy after exercising Undo and Redo.

## Resident edits

The worker keeps one document in memory per session. Each edit advances the revision by exactly one. A request with a mismatched revision ends the session. The macOS app reloads the last confirmed revision in a new worker. If that fails, it reports the error and blocks further input and saving.

| Operation | Scope | Changed parts |
| --- | --- | --- |
| `font` / `format` (`font`, `size` 7–72 pt, `color` `RRGGBB`) | Scalar range in one body paragraph | HWP `DocInfo` and the target `BodyText/Section{n}`; HWPX `header.xml` and the target section |
| `sizes` | Ordered, disjoint size ranges in one unchanged HWP body paragraph | `DocInfo` and the target `BodyText/Section{n}` |
| `text` | Replace `[first, last)` of one body paragraph with single-line text (insert, delete, selection replacement) | HWP target `BodyText/Section{n}` only; HWPX target section only |
| `paragraphBreak` | Split an ordinary body paragraph at a scalar boundary and remove the selected scalars | HWP target `BodyText/Section{n}`; HWPX target section |
| `render` | One committed page or a revision-bound raster patch, with an optional `caret` range | None |
| `renderDraft` | One page with an in-memory body text replacement and selection/composition geometry | None |
| `savedPdf` | Searchable PDF from the saved version's screen trees | None |
| `checkpoint` | Export and verify the requested committed revision | Edited package on success |

The worker advertises resident revisions on open. Supported body edits advance the revision with `deferExport` and use the existing geometry and raster path at the new revision. The editor retains the source checkpoint and edit commands for Undo/Redo and worker recovery. Saving validates an explicit `checkpoint` response at the requested revision. Compatibility editing operations materialize the current revision before operating on package bytes. HWPX text edits involving existing soft breaks retain the package-aware formatting preservation path. The desktop canvas displays the last accepted native page while a draft is in flight. The pixels and body coordinates are installed together after checking the session, page, revision, target, and input generation.

The draft protocol and resident renderer originated in `330912216b794234d75bea0e664b2ae029304cf9`. The canvas integration includes that dependency and the continuous page code from `71ff6cbddd99ad4aa894e3e7710b031b8b03e5d0`, which landed after the assigned `73987dc12e607d66053bdb098ffcfd22b966fc42` baseline.

`render` returns caret or selection rectangles from the same layout as the pixels with the frame's revision. It also reports `timings` (`layoutMs`, `glyphMs`, `rasterMs`, `rasterPixels`, `catalogMs`, `catalogExports`). Edit replies report `editMs`, `exports`, `typesetPages` and the layout path. The editor adds the round-trip time and per-session request counts to `native_frame` and reports the backend in `format_backend`, `font_backend`, or `text_backend`. For an HWP opening catalog frame, the worker exports one HWPX copy for the editor's paragraph and shape catalogs.

The worker reuses placements for eligible short body replacements, color changes with unchanged text runs, and metric edits with unchanged stored rows. These paths can clip Skia replay to the old and new ink bounds at the existing page origin. The editor applies the patch to pixels from the identified base revision only when page, dimensions, and zoom agree. If the damage extends outside the visible area, the worker returns a complete page so that later scrolling has current pixels. Changes to line flow use section layout. Registration of a font that changes the font environment can trigger document layout.

The frame also carries the page count, requested caret destination, and candidate source ranges for partial body paragraphs. The bridge checks ranges without glyph rows against the source and the frame's visible body runs. For example, a verified text fragment in a table host can appear on the page while the host still uses its existing editing path. An unresolved caret or fragment uses the existing compatibility path. `native_frame.geometry_fallback` records the cause, and `GITDOC_RENDER_TRACE` records each `hangul_cli` invocation and its elapsed time.

Enter can split a supported body paragraph in the loaded worker. GitDoc checks the surviving text and character styles, retains eligible stored rows and baselines, and saves the adjusted layout in the original package. The canvas keeps its last page raster while the split is pending, then paints the new page and caret together. In a plain one-column section, explicit page breaks can bound reflow even when the source stores cumulative vertical positions. The worker preserves earlier layout, pixels, and coordinates. It keeps the rows beyond the next independent break and adjusts the saved paragraph addresses and page numbers if Enter adds a page. Sections with tables, notes, or other cross-page dependencies use full section layout.

Use `GITDOC_RENDER_TRACE` to correlate `hangul_native_break`, `hangul_break_render`, `shell_decode`, and `hangul_enter_next_frame` by request and revision. `hangul_enter_revision` records the editing and rendering backends for that revision. The last frame event measures from accepted editor input to the next egui frame after the new caret was drawn within the visible canvas. Capture the VM framebuffer to verify presentation. The edit response records `typesetPages` and `reusedPrefixPages`. A cached raster reports zero `rasterPixels`, and `treeBuilds` counts render tree builds. Use `RHWP_2424_PROFILE=1` for the engine's pagination and dirty-section timings on stderr.

## Draft frame contract

For an active native body paragraph, `TextEdit` handles keyboard and IME input while the canvas draws the rhwp/Skia draft and uses its body rows for caret placement, selection and hit-testing. While a request is in flight, the last accepted raster and its geometry stay on screen. Passive scroll previews render the committed document and keep the active draft available for confirmation. The fallback editor still uses its existing layout for documents and edits outside the native contract.

The desktop bridge offers `deck_hangul_draft` for a body object with `native_body: true`. The request uses the committed `number` and `revision` from the editor page, a session-wide increasing `draft_generation`, the `target` object, and its entire visible draft `text`. Supply a sorted `selection` pair and a separate `focus` scalar offset. Supply a `composition` pair in the same offsets while the IME is composing. The default `follow_caret: true` returns the page that contains the focus. Restoring the original visible text cancels the draft. To preserve the insertion point among repeated glyphs, send the base fragment’s exact changed range in `replacement`. Pass that same range in `text_edit.hangul_replacement` when confirming the edit. The bridge collapses adjacent queued generations at the same base revision and preserves commit, navigation, and save commands in order.

The reply uses the committed digest in `edit_digest` and `native_frame.revision`. Read `draft_generation` on both the reply and the frame. Publish the pixels, page, and overlay geometry together only if the base digest and generation still match the current editor input. `native_frame.focus`, `caret`, and `composition` supply normalized geometry from the page layout. The `body` objects use paragraph-global scalar offsets in their visible `fragment`, hit-test rows, and glyph boxes. `damage` gives 1-based pages to refresh relative to the committed base, or the first page to invalidate through the end when pagination or line flow changes. The worker renders one raster per request. `draft_rejected` replies carry no pixels. Keep the last exact frame until the current request produces valid pixels and coordinates.

Draft commands hold one in-memory snapshot for rollback. A matching authoritative text edit promotes the current layout into the resident revision. Cancellation, a different draft, or a committed read restores the base when needed. rhwp rebuilds derived layout during snapshot restoration. Only explicit authoritative edits enter editor history. Only saving writes a document version. Draft metrics include `draftMs`, layout, glyph geometry, Skia raster and round-trip time, with zero catalog or checkpoint exports.

The path uses the macOS native worker and its scalar-coordinate support. Inline-control affinity, table-cell drafts, multi-line control insertion, protected documents, and documents outside the worker limits require their existing paths. Windows uses the existing converter. Font fidelity depends on the renderer and available font faces. The draft bridge is the engine entry point for the native editor integration.

With the built worker and rhwp v0.9.0 on the environment, run the synthetic buffer, checkpoint, and persistence check.

```sh
DOCVERS_DB=/absolute/path/new-synthetic.sqlite3 \
DOCVERS_RHWP=/absolute/path/rhwp \
DOCVERS_NATIVE_HANGUL_WORKER=/absolute/path/gitdoc-hangul-native \
DOCVERS_NATIVE_HANGUL_QA_OUTPUT=/absolute/path/results \
python -m unittest discover -s tests -p 'test_hangul_native_*.py'
```

The test retains before, draft, confirmed, and diff PNGs with layout and timing JSON when the output path is set. These are rhwp/Skia worker pixels. Actual editing input, IME events, zoom, scroll, and window paint are separate desktop checks.

Run `native_hangul_input_draft_uses_one_canvas` with a fresh synthetic database for each format. Set `DOCVERS_QA_FORMAT` to `hwp` or `hwpx`, and `DOCVERS_QA_ARTIFACTS` to the directory containing the four-page `mixed.hwp` or `mixed.hwpx` fixture. Page 1 has the mixed-format `가B1` paragraph from the lower-line pixel probe. The test saves framebuffer PNGs and checks that inserting `X` changes the input region and leaves the protected lower crop identical. It also exercises IME, paste, stale replies, hit-testing, and undo/redo.

Run `native_hangul_input_draft_after_existing_break` with the same fixture and a fresh database. The target paragraph needs an existing explicit line break and the following `후속 S90` paragraph. The test starts at the first caret after the break and compares the following paragraph's pixels through typing, IME, and save and reopen.

## Candidate validation

The offscreen run from base `6e2700e0f981a1d9804e75d4af246baf1b9e190b` used the Apple Software Renderer. All 36 edits changed the selected pixels and passed the per-frame revision, formatting, and structure checks. Every frame exceeded 500 ms. The median paint time for the changed frame alone was 412–478 ms. Requesting an accelerated CGL pixel format returned error 10002 with zero formats. The measured build used release optimization, retained font resources, and partial texture uploads.

| Synthetic input | First (ms) | p50 (ms) | p95 (ms) | Max (ms) | ≤500 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| single.hwp | 1302.5 | 974.0 | 1302.5 | 1302.5 | 0/9 |
| single.hwpx | 995.6 | 858.2 | 998.8 | 998.8 | 0/9 |
| table-shape.hwp | 860.0 | 831.3 | 860.0 | 860.0 | 0/9 |
| table-shape.hwpx | 842.5 | 887.1 | 952.6 | 952.6 | 0/9 |

Font-only saves reopened with matching pixels, faces, and glyph coordinates for all four inputs. Each file also passed scroll, undo and redo, stale font request rejection, and follow-up IME input with local undo. Saving the follow-up text still calls the existing converter, whose nested sandbox failed in this environment. HWP fallback also depends on that converter. The performance and persistence gates remain open. The run retains `frames.jsonl` and its before/after images outside the source tree.
