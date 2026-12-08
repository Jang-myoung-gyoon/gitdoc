# GitDoc engines

Rust document-processing workers and version tools. Python adapters start them as subprocesses
and exchange files or JSON. No engine imports a desktop, web, MCP or CLI request type.

| Folder | Binary | Started by |
| --- | --- | --- |
| `pdf-tools/` | `gitdoc-pdf`: PDF page edits and the DOCX layout renderer | `pdf_edit.py`, `preview.py` (`DOCVERS_PDF_EDITOR`, `DOCVERS_DOCX_LAYOUT`) |
| `hangul-native/` | `gitdoc-hangul-native`: rhwp HWP/HWPX JSON-lines worker | `desktop/hangul_native.py` (`DOCVERS_NATIVE_HANGUL_WORKER`) |
| `version-reader/` | `gitdoc-version-reader`: rusqlite version-history reader | `version_reader.py`, the SQLite storage adapter (`GITDOC_VERSION_READER_BIN`) |

`gitdoc-pdf` keeps the desktop app's locked dependency set. `apps/desktop/native/Cargo.toml` builds it as the
`gitdoc-pdf` binary target from `engines/pdf-tools/src/main.rs`, so both binaries share one
`Cargo.lock` and one target folder.
