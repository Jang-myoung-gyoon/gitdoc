# macOS native Hangul canvas worker

The worker builds inside the rhwp v0.9.0 Cargo workspace with its lockfile and the native Skia feature. Use a local copy of the v0.9.0 source release. The build copies the source before adding the worker binary and cached page-geometry entry point.

```sh
sh desktop/hangul-native/build.sh /path/to/rhwp-v0.9.0 /absolute/path/gitdoc-hangul-native
GITDOC_HANGUL_NATIVE=/absolute/path/gitdoc-hangul-native sh packaging/macos.sh --assemble-only
```

The Rust app discovers an executable named `gitdoc-hangul-native` beside it. For a development run or an isolated test, point `DOCVERS_NATIVE_HANGUL_WORKER` to the worker's absolute path. The legacy canvas also needs its usual document converters for fallback operations.

Run the offscreen matrix with the synthetic `single.hwp`, `single.hwpx`, `table-shape.hwp`, and `table-shape.hwpx` in the fixture directory. Use a new SQLite database path for each run.

```sh
DOCVERS_DB=/absolute/path/new-synthetic.sqlite3 \
DOCVERS_NATIVE_HANGUL_QA_FIXTURES=/absolute/path/fixtures \
DOCVERS_NATIVE_HANGUL_QA_OUTPUT=/absolute/path/results \
DOCVERS_NATIVE_HANGUL_WORKER=/absolute/path/gitdoc-hangul-native \
cargo test --release --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop \
  native_hangul_font_dropdown_to_submitted_canvas -- --ignored --nocapture
```

The test sends only egui input events and renders with the macOS desktop Glow painter to an offscreen CGL framebuffer. It uses scalar offsets `[3, 14)` in all four fixtures, including Latin letters that distinguish the selected font families. Each iteration records submission time, readback time, renderer name, and pixel checks in `frames.jsonl`. The PNG evidence comes from the same framebuffer after submission.

## Candidate validation

The offscreen run from base `6e2700e0f981a1d9804e75d4af246baf1b9e190b` used the Apple Software Renderer. All 36 edits changed the selected pixels and passed the per-frame revision, formatting, and structure checks. Every frame exceeded 500 ms. The median paint time for the changed frame alone was 412–478 ms. Requesting an accelerated CGL pixel format returned error 10002 with zero formats. The measured build used release optimization, retained font resources, and partial texture uploads.

| Synthetic input | First (ms) | p50 (ms) | p95 (ms) | Max (ms) | ≤500 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| single.hwp | 1302.5 | 974.0 | 1302.5 | 1302.5 | 0/9 |
| single.hwpx | 995.6 | 858.2 | 998.8 | 998.8 | 0/9 |
| table-shape.hwp | 860.0 | 831.3 | 860.0 | 860.0 | 0/9 |
| table-shape.hwpx | 842.5 | 887.1 | 952.6 | 952.6 | 0/9 |

Font-only saves reopened with matching pixels, faces, and glyph coordinates for all four inputs. Each file also passed scroll, undo and redo, stale font request rejection, and follow-up IME input with local undo. Saving the follow-up text still calls the existing converter, whose nested sandbox failed in this environment. HWP fallback also depends on that converter. The performance and persistence gates remain open. The run retains `frames.jsonl` and its before/after images outside the source tree.
