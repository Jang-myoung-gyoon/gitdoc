//! Read-only SQLite implementation of `ports::VersionStore`. It never writes, migrates or creates schema.

use std::ffi::OsStr;
use std::time::Duration;

use rusqlite::types::ValueRef;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension};

use crate::domain::{Cell, Failure, ObjectRecord, Table, VersionRecord};
use crate::ports::VersionStore;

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

impl From<rusqlite::Error> for Failure {
    fn from(error: rusqlite::Error) -> Self {
        Failure::Unavailable(error.to_string())
    }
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

fn cell(value: ValueRef<'_>) -> Result<Cell, Failure> {
    Ok(match value {
        ValueRef::Null => Cell::Null,
        ValueRef::Integer(number) => Cell::Integer(number),
        ValueRef::Real(number) if number.is_finite() => Cell::Real(number),
        ValueRef::Real(_) => return Err(Failure::Unavailable("non-finite real".into())),
        ValueRef::Text(bytes) => Cell::Text(
            std::str::from_utf8(bytes).map_err(|_| Failure::Unavailable("non-UTF-8 text".into()))?.to_owned(),
        ),
        ValueRef::Blob(_) => return Err(Failure::Unavailable("unexpected blob".into())),
    })
}

/// The linked SQLite library version.
pub fn library_version() -> &'static str {
    rusqlite::version()
}

pub struct SqliteStore {
    db: Connection,
}

impl SqliteStore {
    pub fn open(path: &OsStr) -> Result<Self, Failure> {
        let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX)?;
        // Match store.database(timeout=15) while a Python writer holds the lock.
        db.busy_timeout(Duration::from_secs(15))?;
        Ok(Self { db })
    }

    /// One read snapshot per request, like `store.database()`.
    pub fn begin(&self) -> Result<(), Failure> {
        self.db.execute_batch("BEGIN")?;
        Ok(())
    }

    pub fn rollback(&self) {
        let _ = self.db.execute_batch("ROLLBACK");
    }
}

impl VersionStore for SqliteStore {
    fn version_in_document(&self, document_id: i64, version_id: i64) -> Result<bool, Failure> {
        let found = self
            .db
            .query_row(
                "SELECT 1 FROM versions WHERE document_id = ? AND id = ?",
                params![document_id, version_id],
                |_| Ok(()),
            )
            .optional()?;
        Ok(found.is_some())
    }

    fn version_record(&self, version_id: i64) -> Result<Option<VersionRecord>, Failure> {
        // Read-only clients open pre-optimization repositories without migrating them.
        let optimized = self
            .db
            .prepare("SELECT 1 FROM pragma_table_info('versions') WHERE name = 'content_object'")?
            .exists([])?;
        let query = if optimized {
            "SELECT size, sha256, content_object, legacy_content FROM versions WHERE id = ?"
        } else {
            "SELECT size, sha256, NULL, content FROM versions WHERE id = ?"
        };
        let mut statement = self.db.prepare(query)?;
        let mut rows = statement.query([version_id])?;
        let Some(row) = rows.next()? else {
            return Ok(None);
        };
        let reference = match row.get_ref(2)? {
            ValueRef::Null => None,
            ValueRef::Text(_) => Some(text(row.get_ref(2)?)),
            _ => return Err(Failure::Unavailable("non-text content_object".into())),
        };
        let legacy = match row.get_ref(3)? {
            ValueRef::Blob(bytes) => Some(bytes.to_vec()),
            _ => None,
        };
        let size = integer(row.get_ref(0)?);
        let sha256 = text(row.get_ref(1)?);
        let record = VersionRecord { size, sha256, reference, legacy };
        Ok(Some(record))
    }

    fn object(&self, sha256: &str) -> Result<Option<ObjectRecord>, Failure> {
        let mut statement =
            self.db.prepare_cached("SELECT size, codec, base_sha256, depth, payload FROM version_objects WHERE sha256 = ?")?;
        let mut rows = statement.query([sha256])?;
        let Some(row) = rows.next()? else {
            return Ok(None);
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
        let size = integer(row.get_ref(0)?);
        let codec = text(row.get_ref(1)?);
        let depth = integer(row.get_ref(3)?);
        let record = ObjectRecord { size, codec, base, depth, payload };
        Ok(Some(record))
    }

    fn branch_head(&self, branch_id: i64) -> Result<Option<Option<i64>>, Failure> {
        let head: Option<Option<i64>> = self
            .db
            .query_row("SELECT head_id FROM branches WHERE id = ?", [branch_id], |row| row.get(0))
            .optional()?;
        Ok(head)
    }

    fn history(&self, branch_id: i64, head_id: Option<i64>) -> Result<Table, Failure> {
        let query = format!(
            "{ANCESTORS} SELECT {VERSION_FIELDS} FROM versions
             WHERE id IN (SELECT id FROM ancestors) OR (branch_id = ? AND status != 'approved')
             ORDER BY number DESC LIMIT ? OFFSET ?"
        );
        let mut statement = self.db.prepare(&query)?;
        let columns: Vec<String> = statement.column_names().into_iter().map(str::to_owned).collect();
        let mut rows = statement.query(params![head_id, branch_id, -1i64, 0i64])?;
        let mut output = Vec::new();
        while let Some(row) = rows.next()? {
            let mut cells = Vec::with_capacity(columns.len());
            for index in 0..columns.len() {
                let value = cell(row.get_ref(index)?)?;
                cells.push(value);
            }
            output.push(cells);
        }
        let table = Table { columns, rows: output };
        Ok(table)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::contract::{branches, check, objects, versions};

    const SCHEMA: &str = "
        CREATE TABLE versions (
            id INTEGER PRIMARY KEY, document_id INTEGER, number INTEGER, version_label TEXT, change_scale TEXT,
            change_basis TEXT, filename TEXT, extension TEXT, size INTEGER, sha256 TEXT, reason TEXT, status TEXT,
            base_id INTEGER, restored_from INTEGER, created_at TEXT, review_note TEXT, reviewed_at TEXT,
            extraction_note TEXT, branch_id INTEGER, merge_parent_id INTEGER, page_base_count INTEGER,
            page_insert_before INTEGER, page_insert_count INTEGER, page_delete_at INTEGER,
            content_object TEXT, legacy_content BLOB
        );
        CREATE TABLE branches (id INTEGER PRIMARY KEY, name TEXT, head_id INTEGER);
        CREATE TABLE branch_splits (source_branch_id INTEGER, source_name TEXT, document_id INTEGER);
        CREATE TABLE version_objects (
            sha256 TEXT PRIMARY KEY, size INTEGER, codec TEXT, base_sha256 TEXT, depth INTEGER, payload BLOB
        );
    ";

    fn fixture() -> SqliteStore {
        let db = Connection::open_in_memory().expect("in-memory database");
        db.execute_batch(SCHEMA).expect("schema");
        for (sha256, object) in objects() {
            db.execute(
                "INSERT INTO version_objects (sha256, size, codec, base_sha256, depth, payload) VALUES (?, ?, ?, ?, ?, ?)",
                params![sha256, object.size, object.codec, object.base, object.depth, object.payload],
            )
            .expect("object row");
        }
        for row in versions() {
            let reference = row.record.reference.clone().flatten();
            db.execute(
                "INSERT INTO versions (id, document_id, number, branch_id, base_id, status, size, sha256,
                                       content_object, legacy_content)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                params![
                    row.id, row.document_id, row.number, row.branch_id, row.base_id, row.status,
                    row.record.size, row.record.sha256, reference, row.record.legacy
                ],
            )
            .expect("version row");
        }
        for (id, name, head) in branches() {
            db.execute("INSERT INTO branches (id, name, head_id) VALUES (?, ?, ?)", params![id, name, head])
                .expect("branch row");
        }
        SqliteStore { db }
    }

    #[test]
    fn sqlite_adapter_matches_the_in_memory_contract() {
        let store = fixture();
        store.begin().expect("read snapshot");
        check(&store);
        store.rollback();
    }

    #[test]
    fn history_rows_keep_the_python_column_order() {
        let store = fixture();
        let table = store.history(1, Some(11)).expect("history");
        assert_eq!(&table.columns[..4], ["id", "document_id", "number", "version_label"]);
        assert_eq!(table.columns.last().map(String::as_str), Some("restored_version_label"));
        assert!(table.rows.iter().all(|row| row.len() == table.columns.len()));
    }
}
