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

use std::ffi::OsString;
use std::io::{Read, Write};
use std::process::ExitCode;
use std::time::Duration;

use flate2::{Decompress, FlushDecompress, Status};
use rusqlite::types::ValueRef;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const MAX_DEPTH: i64 = 6;
const MAX_RANGES: usize = 2048;
const OP_SIZE: usize = 8;
const LITERAL: u32 = u32::MAX;
const MAX_OBJECT_SIZE: i64 = 100 * 1024 * 1024;

const VERIFY: &str = "문서 버전의 크기 또는 SHA-256이 일치하지 않습니다.";
const REFERENCE: &str = "버전의 저장 객체 참조가 올바르지 않습니다.";
const MISSING_OBJECT: &str = "버전에 연결된 저장 객체를 찾을 수 없습니다.";
const OBJECT_SIZE: &str = "저장 객체의 크기 또는 데이터가 올바르지 않습니다.";
const LINK: &str = "저장된 변경분의 연결 정보가 올바르지 않습니다.";
const UNSUPPORTED: &str = "지원되지 않는 저장 객체입니다.";
const COMPRESSED: &str = "저장된 문서의 압축 데이터가 손상되었습니다.";
const INFLATED_SIZE: &str = "저장된 압축 데이터의 크기가 올바르지 않습니다.";
const COMMANDS: &str = "저장된 변경분의 명령이 올바르지 않습니다.";
const LENGTH: &str = "저장된 변경분의 길이가 올바르지 않습니다.";
const TRUNCATED: &str = "저장된 변경분의 데이터가 잘렸습니다.";
const RANGE: &str = "저장된 변경분의 기준 범위가 올바르지 않습니다.";
const RESTORE: &str = "저장된 변경분을 복원할 수 없습니다.";

// Keep in sync with store.VERSION_FIELDS and store.ANCESTORS; tests compare both readers.
const VERSION_FIELDS: &str = "
    id, document_id, number, version_label, change_scale, change_basis, filename, extension, size, sha256, reason, status,
    base_id, restored_from, created_at, review_note, reviewed_at, extraction_note,
    branch_id, merge_parent_id, page_base_count, page_insert_before, page_insert_count, page_delete_at,
    COALESCE((SELECT source_name FROM branch_splits WHERE source_branch_id = versions.branch_id),
             (SELECT name FROM branches WHERE branches.id = versions.branch_id)) AS branch_name,
    (SELECT document_id FROM branch_splits WHERE source_branch_id = versions.branch_id) AS split_document_id,
    (SELECT number FROM versions AS source WHERE source.id = versions.restored_from) AS restored_number,
    (SELECT version_label FROM versions AS source WHERE source.id = versions.restored_from) AS restored_version_label
";
const ANCESTORS: &str = "
    WITH RECURSIVE ancestors(id) AS (
        SELECT ?
        UNION SELECT v.base_id FROM versions v JOIN ancestors a ON a.id = v.id WHERE v.base_id IS NOT NULL
        UNION SELECT v.merge_parent_id FROM versions v JOIN ancestors a ON a.id = v.id WHERE v.merge_parent_id IS NOT NULL
    )
";

enum Failure {
    Missing,
    Corrupt(&'static str),
    Unavailable(String),
}

impl From<rusqlite::Error> for Failure {
    fn from(error: rusqlite::Error) -> Self {
        Failure::Unavailable(error.to_string())
    }
}

fn corrupt<T>(message: &'static str) -> Result<T, Failure> {
    Err(Failure::Corrupt(message))
}

fn integer(value: ValueRef<'_>) -> Option<i64> {
    match value {
        ValueRef::Integer(number) => Some(number),
        _ => None,
    }
}

fn text(value: ValueRef<'_>) -> Option<String> {
    match value {
        ValueRef::Text(bytes) => std::str::from_utf8(bytes).ok().map(str::to_owned),
        _ => None,
    }
}

fn hex_sha256(data: &[u8]) -> String {
    Sha256::digest(data).iter().map(|byte| format!("{byte:02x}")).collect()
}

/// `version_objects.verify`: a non-integer size or non-text hash never matches.
fn verify(data: &[u8], size: Option<i64>, sha256: Option<&str>) -> Result<(), Failure> {
    let size_matches = size.is_some_and(|size| usize::try_from(size).is_ok_and(|size| size == data.len()));
    if !size_matches || sha256 != Some(hex_sha256(data).as_str()) {
        return corrupt(VERIFY);
    }
    Ok(())
}

/// `version_objects.inflated`: at most `limit` bytes, one complete zlib stream, no trailing input.
fn inflated(payload: &[u8], limit: usize) -> Result<Vec<u8>, Failure> {
    let mut stream = Decompress::new(true);
    let mut output = Vec::with_capacity(limit.saturating_add(1));
    loop {
        let consumed = stream.total_in() as usize;
        let produced = output.len();
        let status = stream
            .decompress_vec(&payload[consumed..], &mut output, FlushDecompress::None)
            .map_err(|_| Failure::Corrupt(COMPRESSED))?;
        if status == Status::StreamEnd {
            break;
        }
        if output.len() > limit || (stream.total_in() as usize == consumed && output.len() == produced) {
            return corrupt(INFLATED_SIZE);
        }
    }
    if output.len() > limit || stream.total_in() as usize != payload.len() {
        return corrupt(INFLATED_SIZE);
    }
    Ok(output)
}

/// `version_objects.apply_delta`, including its check order.
fn apply_delta(base: &[u8], payload: &[u8], size: usize) -> Result<Vec<u8>, Failure> {
    let commands = inflated(payload, size + OP_SIZE * (2 * MAX_RANGES + 1))?;
    let mut result = Vec::with_capacity(size);
    let mut offset = 0;
    let mut count = 0;
    while offset < commands.len() {
        count += 1;
        if count > 2 * MAX_RANGES + 1 || offset + OP_SIZE > commands.len() {
            return corrupt(COMMANDS);
        }
        let source = u32::from_be_bytes(commands[offset..offset + 4].try_into().expect("four bytes"));
        let length = u32::from_be_bytes(commands[offset + 4..offset + 8].try_into().expect("four bytes")) as usize;
        offset += OP_SIZE;
        if length == 0 || result.len() + length > size {
            return corrupt(LENGTH);
        }
        if source == LITERAL {
            if offset + length > commands.len() {
                return corrupt(TRUNCATED);
            }
            result.extend_from_slice(&commands[offset..offset + length]);
            offset += length;
        } else {
            let source = source as usize;
            if source + length > base.len() {
                return corrupt(RANGE);
            }
            result.extend_from_slice(&base[source..source + length]);
        }
    }
    if result.len() != size {
        return corrupt(RESTORE);
    }
    Ok(result)
}

/// Expected object size: `None` skips the check, `Some(None)` is a non-integer version size.
type ExpectedSize = Option<Option<i64>>;

/// `version_objects.read`.
fn read_object(db: &Connection, sha256: &str, expected_depth: Option<i64>, expected_size: ExpectedSize) -> Result<Vec<u8>, Failure> {
    let (size, codec, base, depth, payload) = {
        let mut statement =
            db.prepare_cached("SELECT size, codec, base_sha256, depth, payload FROM version_objects WHERE sha256 = ?")?;
        let mut rows = statement.query([sha256])?;
        let Some(row) = rows.next()? else {
            return corrupt(MISSING_OBJECT);
        };
        let base = match row.get_ref(2)? {
            ValueRef::Null => None,
            ValueRef::Text(_) => Some(text(row.get_ref(2)?).ok_or_else(|| Failure::Unavailable("base".into()))?),
            // Python would look up a non-text key; leave that unusual row to the Python reader.
            _ => return Err(Failure::Unavailable("non-text base_sha256".into())),
        };
        let payload = match row.get_ref(4)? {
            ValueRef::Blob(bytes) => Some(bytes.to_vec()),
            _ => None,
        };
        (integer(row.get_ref(0)?), text(row.get_ref(1)?), base, integer(row.get_ref(3)?), payload)
    };
    let size = match (size, payload.is_some()) {
        (Some(size), true) if (0..=MAX_OBJECT_SIZE).contains(&size) && expected_size.is_none_or(|expected| expected == Some(size)) => size,
        _ => return corrupt(OBJECT_SIZE),
    };
    let payload = payload.expect("checked above");
    let depth = match depth {
        Some(depth) if (0..=MAX_DEPTH).contains(&depth) && expected_depth.is_none_or(|expected| expected == depth) => depth,
        _ => return corrupt(LINK),
    };
    let length = size as usize;
    let data = match (codec.as_deref(), depth, base.as_deref()) {
        (Some("raw"), 0, None) => payload,
        (Some("zlib"), 0, None) => inflated(&payload, length)?,
        (Some("delta"), depth, Some(base)) if depth != 0 && !base.is_empty() => {
            let previous = read_object(db, base, Some(depth - 1), None)?;
            apply_delta(&previous, &payload, length)?
        }
        _ => return corrupt(UNSUPPORTED),
    };
    verify(&data, Some(size), Some(sha256))?;
    Ok(data)
}

/// `store.find_version(db, document_id, version_id, "content")["content"]`.
fn content(db: &Connection, document_id: i64, version_id: i64) -> Result<Vec<u8>, Failure> {
    let found = db
        .query_row("SELECT 1 FROM versions WHERE document_id = ? AND id = ?", params![document_id, version_id], |_| Ok(()))
        .optional()?;
    if found.is_none() {
        return Err(Failure::Missing);
    }
    // Read-only clients open pre-optimization repositories without migrating them.
    let optimized = db
        .prepare("SELECT 1 FROM pragma_table_info('versions') WHERE name = 'content_object'")?
        .exists([])?;
    let query = if optimized {
        "SELECT size, sha256, content_object, legacy_content FROM versions WHERE id = ?"
    } else {
        "SELECT size, sha256, NULL, content FROM versions WHERE id = ?"
    };
    let (size, sha256, reference, legacy) = {
        let mut statement = db.prepare(query)?;
        let mut rows = statement.query([version_id])?;
        let row = rows.next()?.ok_or(Failure::Missing)?;
        let reference = match row.get_ref(2)? {
            ValueRef::Null => None,
            ValueRef::Text(_) => Some(text(row.get_ref(2)?)),
            _ => return Err(Failure::Unavailable("non-text content_object".into())),
        };
        let legacy = match row.get_ref(3)? {
            ValueRef::Blob(bytes) => Some(bytes.to_vec()),
            _ => None,
        };
        (integer(row.get_ref(0)?), text(row.get_ref(1)?), reference, legacy)
    };
    match reference {
        None => {
            let Some(legacy) = legacy else {
                return corrupt(VERIFY);
            };
            verify(&legacy, size, sha256.as_deref())?;
            Ok(legacy)
        }
        Some(reference) => {
            let reference = reference.ok_or_else(|| Failure::Unavailable("content_object encoding".into()))?;
            if sha256.as_deref() != Some(reference.as_str()) || legacy.as_ref().is_none_or(|bytes| !bytes.is_empty()) {
                return corrupt(REFERENCE);
            }
            read_object(db, &reference, None, Some(size))
        }
    }
}

fn json_value(value: ValueRef<'_>) -> Result<Value, Failure> {
    Ok(match value {
        ValueRef::Null => Value::Null,
        ValueRef::Integer(number) => json!(number),
        ValueRef::Real(number) => serde_json::Number::from_f64(number)
            .map(Value::Number)
            .ok_or_else(|| Failure::Unavailable("non-finite real".into()))?,
        ValueRef::Text(bytes) => Value::String(
            std::str::from_utf8(bytes).map_err(|_| Failure::Unavailable("non-UTF-8 text".into()))?.to_owned(),
        ),
        ValueRef::Blob(_) => return Err(Failure::Unavailable("unexpected blob".into())),
    })
}

/// `store.branch_history(db, branch)` with the branch identified by its row ID and observed head.
fn history(db: &Connection, branch_id: i64, head_id: Option<i64>) -> Result<Value, Failure> {
    let current: Option<Option<i64>> = db
        .query_row("SELECT head_id FROM branches WHERE id = ?", [branch_id], |row| row.get(0))
        .optional()?;
    if current != Some(head_id) {
        // The caller's snapshot is stale; it re-reads through Python in its own transaction.
        return Err(Failure::Unavailable("branch head changed".into()));
    }
    let query = format!(
        "{ANCESTORS} SELECT {VERSION_FIELDS} FROM versions
         WHERE id IN (SELECT id FROM ancestors) OR (branch_id = ? AND status != 'approved')
         ORDER BY number DESC LIMIT ? OFFSET ?"
    );
    let mut statement = db.prepare(&query)?;
    let columns: Vec<String> = statement.column_names().into_iter().map(str::to_owned).collect();
    let mut rows = statement.query(params![head_id, branch_id, -1i64, 0i64])?;
    let mut output = Vec::new();
    while let Some(row) = rows.next()? {
        output.push(Value::Array(
            (0..columns.len())
                .map(|index| -> Result<Value, Failure> { json_value(row.get_ref(index)?) })
                .collect::<Result<Vec<_>, _>>()?,
        ));
    }
    Ok(json!({"columns": columns, "rows": output}))
}

fn open(path: &OsString) -> Result<Connection, Failure> {
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
    // Match store.database(timeout=15) while a Python writer holds the lock.
    db.busy_timeout(Duration::from_secs(15))?;
    Ok(db)
}

fn number(value: Option<&OsString>) -> Result<i64, Failure> {
    value
        .and_then(|value| value.to_str())
        .and_then(|value| value.parse().ok())
        .ok_or_else(|| Failure::Unavailable("invalid number argument".into()))
}

fn pack_snapshot(input: impl Read) -> Result<Vec<u8>, Failure> {
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::new(3));
    let count = std::io::copy(&mut input.take(MAX_OBJECT_SIZE as u64 + 1), &mut encoder)
        .map_err(|error| Failure::Unavailable(error.to_string()))?;
    if count > MAX_OBJECT_SIZE as u64 {
        return Err(Failure::Unavailable(
            "snapshot exceeds the object size limit".into(),
        ));
    }
    encoder
        .finish()
        .map_err(|error| Failure::Unavailable(error.to_string()))
}

fn run(args: &[OsString]) -> Result<Vec<u8>, Failure> {
    let command = args.first().and_then(|value| value.to_str()).unwrap_or("");
    if command == "sqlite-version" && args.len() == 1 {
        return Ok(rusqlite::version().as_bytes().to_vec());
    }
    if command == "pack-snapshot" && args.len() == 1 {
        return pack_snapshot(std::io::stdin().lock());
    }
    if args.len() != 4 {
        return Err(Failure::Unavailable("usage".into()));
    }
    let db = open(&args[1])?;
    // One read snapshot per request, like `store.database()`.
    db.execute_batch("BEGIN")?;
    let result = match command {
        "content" => content(&db, number(args.get(2))?, number(args.get(3))?),
        "history" => {
            let head = match args[3].to_str() {
                Some("null") => None,
                _ => Some(number(args.get(3))?),
            };
            history(&db, number(args.get(2))?, head).map(|value| value.to_string().into_bytes())
        }
        _ => Err(Failure::Unavailable("unknown command".into())),
    };
    let _ = db.execute_batch("ROLLBACK");
    result
}

fn main() -> ExitCode {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    match run(&args) {
        Ok(bytes) => {
            let mut stdout = std::io::stdout().lock();
            if stdout.write_all(&bytes).and_then(|_| stdout.flush()).is_err() {
                return ExitCode::from(2);
            }
            ExitCode::SUCCESS
        }
        Err(Failure::Missing) => ExitCode::from(3),
        Err(Failure::Corrupt(message)) => {
            eprint!("{message}");
            ExitCode::from(4)
        }
        Err(Failure::Unavailable(message)) => {
            eprint!("{message}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delta_and_inflate_errors_match_python_messages() {
        assert!(matches!(inflated(b"", 4), Err(Failure::Corrupt(INFLATED_SIZE))));
        assert!(matches!(inflated(b"not zlib", 4), Err(Failure::Corrupt(COMPRESSED))));
        let mut zero_length = Vec::new();
        zero_length.extend_from_slice(&0u32.to_be_bytes());
        zero_length.extend_from_slice(&4u32.to_be_bytes());
        zero_length.extend_from_slice(&0u32.to_be_bytes());
        zero_length.extend_from_slice(&0u32.to_be_bytes());
        let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::new(3));
        encoder.write_all(&zero_length).unwrap();
        let payload = encoder.finish().unwrap();
        assert!(matches!(apply_delta(b"abcd", &payload, 4), Err(Failure::Corrupt(LENGTH))));
    }

    #[test]
    fn snapshot_is_readable_by_the_existing_inflater() {
        for data in [b"".as_slice(), b"a synthetic document"] {
            let Ok(packed) = pack_snapshot(data) else {
                panic!("snapshot compression failed");
            };
            let Ok(restored) = inflated(&packed, data.len()) else {
                panic!("snapshot inflation failed");
            };
            assert_eq!(restored, data);
        }
    }

    #[test]
    fn verify_requires_integer_size_and_hash() {
        let digest = hex_sha256(b"abc");
        assert!(verify(b"abc", Some(3), Some(&digest)).is_ok());
        assert!(matches!(verify(b"abc", None, Some(&digest)), Err(Failure::Corrupt(VERIFY))));
        assert!(matches!(verify(b"abc", Some(3), None), Err(Failure::Corrupt(VERIFY))));
    }
}
