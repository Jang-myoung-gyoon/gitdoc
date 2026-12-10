//! Read-only storage boundary. The SQLite adapter and in-memory test doubles implement it.

use crate::domain::{Failure, ObjectRecord, Table, VersionRecord};

pub trait VersionStore {
    /// Whether `version_id` belongs to `document_id`.
    fn version_in_document(&self, document_id: i64, version_id: i64) -> Result<bool, Failure>;
    /// The content columns of a version, or `None` if the row disappeared.
    fn version_record(&self, version_id: i64) -> Result<Option<VersionRecord>, Failure>;
    /// A stored object by its SHA-256, or `None` if it is missing.
    fn object(&self, sha256: &str) -> Result<Option<ObjectRecord>, Failure>;
    /// `None`: no such branch. `Some(head)`: the branch head, which may be empty.
    fn branch_head(&self, branch_id: i64) -> Result<Option<Option<i64>>, Failure>;
    /// `store.branch_history` rows for the branch at the observed head.
    fn history(&self, branch_id: i64, head_id: Option<i64>) -> Result<Table, Failure>;
}
