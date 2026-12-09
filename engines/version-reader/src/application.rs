//! Read use cases: version content through stored objects and branch history at an observed head.
//! They reach storage only through `ports::VersionStore`.

use crate::domain::{
    apply_delta, corrupt, inflated, verify, Failure, ObjectRecord, Table, LINK, MAX_DEPTH, MAX_OBJECT_SIZE,
    MISSING_OBJECT, OBJECT_SIZE, REFERENCE, UNSUPPORTED, VERIFY,
};
use crate::ports::VersionStore;

/// Expected object size: `None` skips the check, `Some(None)` is a non-integer version size.
type ExpectedSize = Option<Option<i64>>;

/// `version_objects.read`.
pub fn read_object<S: VersionStore + ?Sized>(
    store: &S,
    sha256: &str,
    expected_depth: Option<i64>,
    expected_size: ExpectedSize,
) -> Result<Vec<u8>, Failure> {
    let Some(record) = store.object(sha256)? else {
        return corrupt(MISSING_OBJECT);
    };
    let ObjectRecord { size, codec, base, depth, payload } = record;
    let size = match (size, payload.is_some()) {
        (Some(size), true)
            if (0..=MAX_OBJECT_SIZE).contains(&size)
                && expected_size.is_none_or(|expected| expected == Some(size)) =>
        {
            size
        }
        _ => return corrupt(OBJECT_SIZE),
    };
    let payload = payload.expect("checked above");
    let depth = match depth {
        Some(depth)
            if (0..=MAX_DEPTH).contains(&depth) && expected_depth.is_none_or(|expected| expected == depth) =>
        {
            depth
        }
        _ => return corrupt(LINK),
    };
    let length = size as usize;
    let data = match (codec.as_deref(), depth, base.as_deref()) {
        (Some("raw"), 0, None) => payload,
        (Some("zlib"), 0, None) => inflated(&payload, length)?,
        (Some("delta"), depth, Some(base)) if depth != 0 && !base.is_empty() => {
            let previous = read_object(store, base, Some(depth - 1), None)?;
            apply_delta(&previous, &payload, length)?
        }
        _ => return corrupt(UNSUPPORTED),
    };
    verify(&data, Some(size), Some(sha256))?;
    Ok(data)
}

/// `store.find_version(db, document_id, version_id, "content")["content"]`.
pub fn content<S: VersionStore + ?Sized>(store: &S, document_id: i64, version_id: i64) -> Result<Vec<u8>, Failure> {
    if !store.version_in_document(document_id, version_id)? {
        return Err(Failure::Missing);
    }
    let record = store.version_record(version_id)?.ok_or(Failure::Missing)?;
    match record.reference {
        None => {
            let Some(legacy) = record.legacy else {
                return corrupt(VERIFY);
            };
            verify(&legacy, record.size, record.sha256.as_deref())?;
            Ok(legacy)
        }
        Some(reference) => {
            let reference = reference.ok_or_else(|| Failure::Unavailable("content_object encoding".into()))?;
            if record.sha256.as_deref() != Some(reference.as_str())
                || record.legacy.as_ref().is_none_or(|bytes| !bytes.is_empty())
            {
                return corrupt(REFERENCE);
            }
            read_object(store, &reference, None, Some(record.size))
        }
    }
}

/// `store.branch_history(db, branch)` with the branch identified by its row ID and observed head.
pub fn history<S: VersionStore + ?Sized>(store: &S, branch_id: i64, head_id: Option<i64>) -> Result<Table, Failure> {
    if store.branch_head(branch_id)? != Some(head_id) {
        // The caller's snapshot is stale; it re-reads through Python in its own transaction.
        return Err(Failure::Unavailable("branch head changed".into()));
    }
    store.history(branch_id, head_id)
}

/// One synthetic repository and the answers every `VersionStore` must give for it.
#[cfg(test)]
pub(crate) mod contract {
    use std::collections::HashMap;

    use super::{content, history};
    use crate::domain::{
        deflate, delta_command, hex_sha256, Cell, Failure, ObjectRecord, Table, VersionRecord, LITERAL, REFERENCE,
        VERIFY,
    };
    use crate::ports::VersionStore;

    pub const BASE: &[u8] = b"hello world";
    pub const DELTA: &[u8] = b"hello!";
    pub const ZIPPED: &[u8] = b"zipped text";

    pub struct VersionRow {
        pub id: i64,
        pub document_id: i64,
        pub number: i64,
        pub branch_id: i64,
        pub base_id: Option<i64>,
        pub status: &'static str,
        pub record: VersionRecord,
    }

    fn stored(data: &[u8]) -> VersionRecord {
        VersionRecord {
            size: Some(data.len() as i64),
            sha256: Some(hex_sha256(data)),
            reference: Some(Some(hex_sha256(data))),
            legacy: Some(Vec::new()),
        }
    }

    pub fn objects() -> Vec<(String, ObjectRecord)> {
        let mut commands = Vec::new();
        commands.extend_from_slice(&delta_command(0, 5));
        commands.extend_from_slice(&delta_command(LITERAL, 1));
        commands.push(b'!');
        vec![
            (hex_sha256(BASE), ObjectRecord {
                size: Some(BASE.len() as i64), codec: Some("raw".into()), base: None, depth: Some(0),
                payload: Some(BASE.to_vec()),
            }),
            (hex_sha256(DELTA), ObjectRecord {
                size: Some(DELTA.len() as i64), codec: Some("delta".into()), base: Some(hex_sha256(BASE)),
                depth: Some(1), payload: Some(deflate(&commands)),
            }),
            (hex_sha256(ZIPPED), ObjectRecord {
                size: Some(ZIPPED.len() as i64), codec: Some("zlib".into()), base: None, depth: Some(0),
                payload: Some(deflate(ZIPPED)),
            }),
        ]
    }

    pub fn versions() -> Vec<VersionRow> {
        let legacy = VersionRecord {
            size: Some(6), sha256: Some(hex_sha256(b"legacy")), reference: None, legacy: Some(b"legacy".to_vec()),
        };
        let tampered = VersionRecord {
            size: Some(6), sha256: Some(hex_sha256(b"other!")), reference: None, legacy: Some(b"tamper".to_vec()),
        };
        let misdirected = VersionRecord { reference: Some(Some(hex_sha256(b"elsewhere"))), ..stored(DELTA) };
        let row = |id, number, branch_id, base_id, status, record| VersionRow {
            id, document_id: 1, number, branch_id, base_id, status, record,
        };
        vec![
            row(10, 1, 1, None, "approved", legacy),
            row(11, 2, 1, Some(10), "approved", stored(DELTA)),
            row(12, 3, 2, Some(11), "approved", tampered),
            row(13, 4, 1, Some(11), "pending", stored(ZIPPED)),
            row(14, 5, 2, None, "approved", misdirected),
        ]
    }

    pub fn branches() -> Vec<(i64, &'static str, Option<i64>)> {
        vec![(1, "main", Some(11)), (2, "draft", Some(12))]
    }

    fn ids(table: &Table) -> Vec<i64> {
        let column = table.columns.iter().position(|name| name == "id").expect("id column");
        table
            .rows
            .iter()
            .map(|row| match &row[column] {
                Cell::Integer(id) => *id,
                other => panic!("unexpected id {other:?}"),
            })
            .collect()
    }

    pub fn check<S: VersionStore + ?Sized>(store: &S) {
        assert_eq!(content(store, 1, 10), Ok(b"legacy".to_vec()));
        assert_eq!(content(store, 1, 11), Ok(DELTA.to_vec()));
        assert_eq!(content(store, 1, 13), Ok(ZIPPED.to_vec()));
        assert_eq!(content(store, 1, 12), Err(Failure::Corrupt(VERIFY)));
        assert_eq!(content(store, 1, 14), Err(Failure::Corrupt(REFERENCE)));
        assert_eq!(content(store, 2, 10), Err(Failure::Missing));
        assert_eq!(content(store, 1, 99), Err(Failure::Missing));
        let stale = Err(Failure::Unavailable("branch head changed".into()));
        assert_eq!(history(store, 1, Some(10)), stale);
        assert_eq!(history(store, 99, None), stale);
        assert_eq!(history(store, 1, Some(11)).map(|table| ids(&table)), Ok(vec![13, 11, 10]));
    }

    /// In-memory double: no database, files, processes or network.
    pub struct Memory {
        pub versions: Vec<VersionRow>,
        pub objects: HashMap<String, ObjectRecord>,
        pub branches: Vec<(i64, &'static str, Option<i64>)>,
    }

    impl Memory {
        pub fn new() -> Self {
            Self { versions: versions(), objects: objects().into_iter().collect(), branches: branches() }
        }
    }

    impl VersionStore for Memory {
        fn version_in_document(&self, document_id: i64, version_id: i64) -> Result<bool, Failure> {
            Ok(self.versions.iter().any(|row| row.id == version_id && row.document_id == document_id))
        }

        fn version_record(&self, version_id: i64) -> Result<Option<VersionRecord>, Failure> {
            Ok(self.versions.iter().find(|row| row.id == version_id).map(|row| row.record.clone()))
        }

        fn object(&self, sha256: &str) -> Result<Option<ObjectRecord>, Failure> {
            Ok(self.objects.get(sha256).cloned())
        }

        fn branch_head(&self, branch_id: i64) -> Result<Option<Option<i64>>, Failure> {
            Ok(self.branches.iter().find(|branch| branch.0 == branch_id).map(|branch| branch.2))
        }

        fn history(&self, branch_id: i64, head_id: Option<i64>) -> Result<Table, Failure> {
            let mut ancestors = Vec::new();
            let mut next = head_id;
            while let Some(id) = next {
                ancestors.push(id);
                next = self.versions.iter().find(|row| row.id == id).and_then(|row| row.base_id);
            }
            let mut rows: Vec<&VersionRow> = self
                .versions
                .iter()
                .filter(|row| ancestors.contains(&row.id) || (row.branch_id == branch_id && row.status != "approved"))
                .collect();
            rows.sort_by(|a, b| b.number.cmp(&a.number));
            Ok(Table {
                columns: vec!["id".into(), "number".into()],
                rows: rows.iter().map(|row| vec![Cell::Integer(row.id), Cell::Integer(row.number)]).collect(),
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::contract::{check, Memory, BASE};
    use super::*;
    use crate::domain::hex_sha256;

    #[test]
    fn use_cases_follow_the_storage_contract_with_an_in_memory_store() {
        check(&Memory::new());
    }

    #[test]
    fn object_links_are_checked_before_replay() {
        let mut store = Memory::new();
        let base = hex_sha256(BASE);
        store.objects.get_mut(&base).expect("base object").depth = Some(1);
        assert_eq!(content(&store, 1, 11), Err(Failure::Corrupt(LINK)));
        store.objects.remove(&base);
        assert_eq!(content(&store, 1, 11), Err(Failure::Corrupt(MISSING_OBJECT)));
    }

    #[test]
    fn object_size_must_match_the_version() {
        let mut store = Memory::new();
        store.versions[1].record.size = Some(7);
        assert_eq!(content(&store, 1, 11), Err(Failure::Corrupt(OBJECT_SIZE)));
    }
}
