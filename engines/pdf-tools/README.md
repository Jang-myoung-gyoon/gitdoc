# gitdoc-pdf

`src/main.rs` dispatches PDF page edits, and `src/docx_layout.rs` renders DOCX layout frames.
`src/docx_layout/sheet.rs` uses the same shaping and PDF writer for CSV and TSV print pages.
`apps/desktop/native/Cargo.toml` builds this binary target with its locked dependencies:

```sh
cargo build --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-pdf
```

Python callers locate the binary in `apps/desktop/native/target` (or `CARGO_TARGET_DIR`),
`DOCVERS_PDF_EDITOR` / `DOCVERS_DOCX_LAYOUT`, or beside the packaged desktop executable.
