# GitDoc engines

Rust document-processing workers and version tools. Python adapters start them as subprocesses
and exchange files or JSON. No engine imports a desktop, web, MCP or CLI request type.

| Folder | Binary | Started by |
| --- | --- | --- |
| `pdf-tools/` | `gitdoc-pdf`: PDF page edits and the DOCX layout renderer | `pdf_edit.py`, `preview.py` (`DOCVERS_PDF_EDITOR`, `DOCVERS_DOCX_LAYOUT`) |
| `hangul-native/` | `gitdoc-hangul-native`: rhwp HWP/HWPX JSON-lines worker | `desktop/hangul_native.py` (`DOCVERS_NATIVE_HANGUL_WORKER`) |
| `version-reader/` | `gitdoc-version-reader`: rusqlite version-history reader | `version_reader.py`, the SQLite storage adapter (`GITDOC_VERSION_READER_BIN`) |

`gitdoc-version-reader` is split into `domain` (integrity rules and codecs), `ports` (`VersionStore`),
`application` (read use cases), `adapters/sqlite.rs` and `entrypoints/cli.rs`. Its unit tests use an in-memory
store, and the SQLite adapter must pass the same contract. `tests/test_rust_boundaries.py` assigns every Rust
file in the repository to a layer and fails on outward dependencies.

The web PNG preview and the MCP `render_document_page` and `get_preview_info` tools lay out single saved
HWP/HWPX pages through the `hangul-native` worker when `DOCVERS_NATIVE_HANGUL_WORKER` is set on macOS.
They use the worker only if its page count and page size match the exported PDF. The layouts are cached by
version SHA-256 and engine policy, and every fallback reports its reason. See
`src/gitdoc/application/use_cases/layout.py`.

`gitdoc-pdf` keeps the desktop app's locked dependency set. `apps/desktop/native/Cargo.toml` builds it as the
`gitdoc-pdf` binary target from `engines/pdf-tools/src/main.rs`, so both binaries share one
`Cargo.lock` and one target folder.
