//! Read-only GitDoc version reader and standalone snapshot codec.
//!
//! Mirrors `store.read_version_content`, `version_objects.read` and `store.branch_history`
//! byte-for-byte and message-for-message. It never writes, migrates or creates schema.
//!
//! Usage:
//!   gitdoc-version-reader content <database> <document_id> <version_id>   -> raw bytes on stdout
//!   gitdoc-version-reader history <database> <branch_id> <head_id|null>   -> {"columns": [...], "rows": [[...]]}
//!   gitdoc-version-reader pack-snapshot                                  -> zlib bytes from raw stdin
//!   gitdoc-version-reader sqlite-version                                  -> linked SQLite version
//!
//! Exit codes: 0 success, 3 version not in document, 4 stored data failed the integrity contract
//! (message on stderr is the Python `CorruptVersion` text), 2 anything else. Exit 2 means the caller
//! must re-run the request through the Python reader.
//!
//! Layers (checked by `tests/test_rust_boundaries.py`): `domain` holds the storage integrity rules,
//! `ports` the read boundary, `application` the read use cases, `adapters::sqlite` the rusqlite
//! store and `entrypoints::cli` the process interface.

mod adapters;
mod application;
mod domain;
mod entrypoints;
mod ports;

fn main() -> std::process::ExitCode {
    entrypoints::cli::main()
}
