"""SQLite document repository, schema migration and storage maintenance.

The installed engine folder (or the source checkout) is four levels above this file:
``<root>/src/gitdoc/adapters/storage/sqlite_repository.py``.
"""

import os
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from gitdoc.application.use_cases import branches, history, revisions
from gitdoc.domain.versioning import classify_change, next_label

from . import version_objects

ROOT = Path(__file__).resolve().parents[4]
# Release packages mark their engine folder so user data stays outside the installed app.
PACKAGED = (ROOT / "PACKAGED").is_file()


def user_data():
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "GitDoc"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/GitDoc"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "GitDoc"


def packaged_tool(name):
    if not PACKAGED:
        return None
    path = ROOT.parent / f"{name}.exe" if os.name == "nt" else ROOT.parents[1] / "MacOS" / name
    return path if path.is_file() else None


def version_tool_binary():
    name = "gitdoc-version-reader"
    configured = os.environ.get("GITDOC_VERSION_READER_BIN")
    if configured:
        return Path(configured)
    return packaged_tool(name) or ROOT / "desktop/version_reader/target/release" / (
        name + (".exe" if os.name == "nt" else "")
    )


def rust_snapshot(data):
    """Try the experimental stateless codec in the existing version tool."""
    path = version_tool_binary()
    if not path.is_file():
        return None
    try:
        result = subprocess.run([str(path), "pack-snapshot"], input=data, capture_output=True,
                                timeout=60, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


DATA = user_data() if PACKAGED else ROOT / "data"
DEFAULT_DATABASE = (DATA / "documents.sqlite3").resolve()
DATABASE = Path(os.environ.get("DOCVERS_DB") or DEFAULT_DATABASE).resolve()
VERSION_FIELDS = """
    id, document_id, number, version_label, change_scale, change_basis, filename, extension, size, sha256, reason, status,
    base_id, restored_from, created_at, review_note, reviewed_at, extraction_note,
    branch_id, merge_parent_id, page_base_count, page_insert_before, page_insert_count, page_delete_at,
    COALESCE((SELECT source_name FROM branch_splits WHERE source_branch_id = versions.branch_id),
             (SELECT name FROM branches WHERE branches.id = versions.branch_id)) AS branch_name,
    (SELECT document_id FROM branch_splits WHERE source_branch_id = versions.branch_id) AS split_document_id,
    (SELECT number FROM versions AS source WHERE source.id = versions.restored_from) AS restored_number,
    (SELECT version_label FROM versions AS source WHERE source.id = versions.restored_from) AS restored_version_label
"""
UPLOAD_FIELDS = "filename, extension, size, sha256, extraction_note, extracted, content"
CONTENT_FIELD = re.compile(r"(^|,\s*)content(?=\s*(?:,|$))")


@contextmanager
def database(write=False, readonly=False):
    address = DATABASE.resolve().as_uri() + "?mode=ro" if readonly else str(DATABASE)
    db = sqlite3.connect(address, uri=readonly, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def initialize():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DATABASE), timeout=15)
    try:
        db.execute("PRAGMA journal_mode = WAL")
    finally:
        db.close()
    with database(write=True) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, current_id INTEGER REFERENCES versions(id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS versions (
                id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
                number INTEGER NOT NULL, filename TEXT NOT NULL, extension TEXT NOT NULL,
                size INTEGER NOT NULL, sha256 TEXT NOT NULL, reason TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('approved', 'pending', 'rejected')),
                base_id INTEGER REFERENCES versions(id), restored_from INTEGER REFERENCES versions(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, review_note TEXT,
                reviewed_at TEXT, extraction_note TEXT NOT NULL, extracted TEXT NOT NULL,
                legacy_content BLOB NOT NULL, UNIQUE(document_id, number)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS branches (
                id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
                name TEXT NOT NULL COLLATE NOCASE, head_id INTEGER REFERENCES versions(id),
                UNIQUE (document_id, name)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS branch_splits (
                document_id INTEGER PRIMARY KEY REFERENCES documents(id),
                source_branch_id INTEGER NOT NULL UNIQUE REFERENCES branches(id),
                source_name TEXT NOT NULL COLLATE NOCASE,
                source_head_id INTEGER NOT NULL REFERENCES versions(id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS workspace_settings (
                key TEXT PRIMARY KEY, value INTEGER NOT NULL
            )
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(versions)")}
        version_objects.initialize(db)
        if "content" in columns:
            db.execute("ALTER TABLE versions RENAME COLUMN content TO legacy_content")
        if "content_object" not in columns:
            db.execute("ALTER TABLE versions ADD COLUMN content_object TEXT REFERENCES version_objects(sha256)")
        if "branch_id" not in columns:
            db.execute("ALTER TABLE versions ADD COLUMN branch_id INTEGER REFERENCES branches(id)")
            db.execute("ALTER TABLE versions ADD COLUMN merge_parent_id INTEGER REFERENCES versions(id)")
            db.execute("INSERT INTO branches (document_id, name, head_id) SELECT id, 'main', current_id FROM documents")
            db.execute("UPDATE versions SET branch_id = (SELECT id FROM branches WHERE document_id = versions.document_id)")
        if "version_label" not in columns:
            for field in ("version_label", "change_scale", "change_basis"):
                db.execute(f"ALTER TABLE versions ADD COLUMN {field} TEXT")
            label_existing_versions(db)
        for field in ("page_base_count", "page_insert_before", "page_insert_count", "page_delete_at"):
            if field not in columns:
                db.execute(f"ALTER TABLE versions ADD COLUMN {field} INTEGER")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS version_label_unique ON versions(document_id, version_label)")
        db.execute("CREATE INDEX IF NOT EXISTS version_branch ON versions(branch_id, status)")
        db.execute("""CREATE INDEX IF NOT EXISTS version_pack_candidates
                      ON versions(branch_id, extension, id DESC) WHERE content_object IS NOT NULL""")
        db.execute("""CREATE INDEX IF NOT EXISTS versions_legacy
                      ON versions(id) WHERE content_object IS NULL""")


def desktop_review_enabled(db):
    row = db.execute("SELECT value FROM workspace_settings WHERE key = 'desktop_review'").fetchone()
    return bool(row and row["value"])


def set_desktop_review(enabled):
    if type(enabled) is not bool:
        raise ValueError("검토 설정 값을 확인하세요.")
    with database(write=True) as db:
        db.execute("""INSERT INTO workspace_settings(key, value) VALUES ('desktop_review', ?)
                      ON CONFLICT(key) DO UPDATE SET value = excluded.value""", (enabled,))
    return enabled


def label_existing_versions(db):
    rows = db.execute("""
        SELECT v.id, v.document_id, v.extension, v.extracted, v.sha256,
               parent.extracted AS parent_text, parent.sha256 AS parent_hash
        FROM versions v LEFT JOIN versions parent ON v.base_id = parent.id
        ORDER BY v.document_id, v.number
    """)
    document_id, previous = None, None
    for row in rows:
        if row["document_id"] != document_id:
            document_id, previous = row["document_id"], None
        scale, basis = ("initial", "initial") if previous is None else classify_change(
            row["extension"], row["parent_text"], row["extracted"], identical=row["parent_hash"] == row["sha256"])
        previous = next_label(previous, scale)
        db.execute("UPDATE versions SET version_label = ?, change_scale = ?, change_basis = ? WHERE id = ?",
                   (previous, scale, basis, row["id"]))


def create_document(db, title, upload):
    """Register within the caller's open transaction (legacy store API)."""
    return revisions.register(SQLiteRevisions(db), title, upload)


def search_documents(db, query, limit=-1, offset=0):
    return db.execute("""
        SELECT d.*, v.filename, v.number, v.version_label, v.extension, v.created_at,
            (SELECT COUNT(*) FROM versions p WHERE p.document_id = d.id AND p.status = 'pending') pending
        FROM documents d JOIN versions v ON v.id = d.current_id
        WHERE instr(lower(d.title), lower(?)) OR instr(lower(v.filename), lower(?))
        ORDER BY v.id DESC LIMIT ? OFFSET ?
    """, (query, query, limit, offset)).fetchall()


def find_document(db, document_id):
    return db.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()


def find_version(db, document_id, version_id, fields=VERSION_FIELDS):
    # Preserve the callers' column order and only reconstruct bytes when requested.
    select, has_content = CONTENT_FIELD.subn(r"\1NULL AS content", fields)
    cursor = db.execute(f"SELECT {select} FROM versions WHERE document_id = ? AND id = ?",
                        (document_id, version_id))
    if has_content:
        index = next(i for i, column in enumerate(cursor.description) if column[0] == "content")

        def unpack(statement, values):
            data = read_version_content(db, version_id)
            values = (*values[:index], data, *values[index + 1:])
            return sqlite3.Row(statement, values)

        cursor.row_factory = unpack
    return cursor.fetchone()


def read_version_content(db, version_id):
    try:
        size, sha256, reference, legacy = db.execute("""
            SELECT size, sha256, content_object, legacy_content FROM versions WHERE id = ?
        """, (version_id,)).fetchone()
    except sqlite3.OperationalError as error:
        # Read-only clients can open a pre-optimization repository without writing its schema.
        if str(error) != "no such column: content_object":
            raise
        size, sha256, legacy = db.execute("""
            SELECT size, sha256, content FROM versions WHERE id = ?
        """, (version_id,)).fetchone()
        reference = None
    if reference is None:
        version_objects.verify(legacy, size, sha256)
        return legacy
    if reference != sha256 or legacy != b"":
        raise version_objects.CorruptVersion("버전의 저장 객체 참조가 올바르지 않습니다.")
    return version_objects.read(db, reference, expected_size=size)


def store_content(db, branch_id, extension, data, sha256, *, before_id=None, head_id=None):
    cutoff = "AND id < ?" if before_id is not None else ""
    params = (branch_id, extension, before_id) if before_id is not None else (branch_id, extension)
    row = db.execute(f"""
        SELECT content_object FROM versions
        WHERE branch_id = ? AND extension = ? AND content_object IS NOT NULL {cutoff}
        ORDER BY id DESC LIMIT 1
    """, params).fetchone()
    if row is None and head_id is not None:
        row = db.execute("SELECT content_object FROM versions WHERE id = ? AND extension = ?",
                         (head_id, extension)).fetchone()
    compressor = rust_snapshot if os.environ.get("GITDOC_SNAPSHOT_CODEC") == "rust" else None
    return version_objects.put(db, data, sha256, row[0] if row else None, compress_snapshot=compressor)


def storage_stats():
    with database(readonly=True) as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(versions)")}
        if "content_object" in columns:
            total, logical, legacy = db.execute("""
                SELECT count(*), coalesce(sum(size),0),
                       coalesce(sum(CASE WHEN content_object IS NULL THEN length(legacy_content) ELSE 0 END),0)
                FROM versions
            """).fetchone()
            objects, encoded, deltas = db.execute("""
                SELECT count(*), coalesce(sum(length(payload)),0), coalesce(sum(codec = 'delta'),0)
                FROM version_objects
            """).fetchone()
        else:
            total, logical, legacy = db.execute("""
                SELECT count(*), coalesce(sum(size),0), coalesce(sum(length(content)),0) FROM versions
            """).fetchone()
            objects, encoded, deltas = 0, 0, 0
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        return dict(versions=total, logical_bytes=logical, stored_bytes=legacy+encoded, legacy_bytes=legacy,
                    objects=objects, deltas=deltas, database_bytes=db.execute("PRAGMA page_count").fetchone()[0]*page_size,
                    reusable_bytes=db.execute("PRAGMA freelist_count").fetchone()[0]*page_size)


def pack_legacy_version(db, identifier):
    branch, extension, sha256, reference = db.execute("""
        SELECT branch_id, extension, sha256, content_object FROM versions WHERE id = ?
    """, (identifier,)).fetchone()
    data = read_version_content(db, identifier)
    if reference is None:
        reference = store_content(db, branch, extension, data, sha256, before_id=identifier)
        if version_objects.read(db, reference, expected_size=len(data)) != data:
            raise version_objects.CorruptVersion(f"기존 버전 {identifier}의 파일 복원 결과가 일치하지 않습니다.")
        db.execute("UPDATE versions SET content_object = ?, legacy_content = X'' WHERE id = ?",
                   (reference, identifier))


def optimize_storage():
    """Convert old inline blobs transactionally in small, restartable batches."""
    migrated = 0
    while True:
        with database(write=True) as db:
            ids = [row[0] for row in db.execute("""
                SELECT id FROM versions WHERE content_object IS NULL ORDER BY id LIMIT 8
            """)]
            if not ids:
                return migrated
            for identifier in ids:
                pack_legacy_version(db, identifier)
        migrated += len(ids)


def reclaim_storage():
    # VACUUM runs outside the version transaction; concurrent readers may delay WAL truncation.
    db = sqlite3.connect(str(DATABASE), timeout=15)
    try:
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("다른 GitDoc 연결이 사용 중이어서 공간을 반환할 수 없습니다.")
        db.execute("VACUUM")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("정리된 SQLite 로그를 닫으려면 다른 GitDoc 연결을 닫고 다시 시도하세요.")
    finally:
        db.close()


def find_branch(db, document_id, name):
    return db.execute("""
        SELECT b.*, v.version_label FROM branches b LEFT JOIN versions v ON v.id = b.head_id
        WHERE b.document_id = ? AND b.name = ?
          AND NOT EXISTS (SELECT 1 FROM branch_splits WHERE source_branch_id = b.id)
    """,
                      (document_id, name)).fetchone()


def branch_list(db, document_id):
    return db.execute("""
        SELECT b.*, v.number, v.version_label, (SELECT COUNT(*) FROM versions p
                               WHERE p.branch_id = b.id AND p.status = 'pending') AS pending
        FROM branches b JOIN versions v ON v.id = b.head_id WHERE b.document_id = ?
          AND NOT EXISTS (SELECT 1 FROM branch_splits WHERE source_branch_id = b.id)
        ORDER BY b.name != 'main', b.name
    """, (document_id,)).fetchall()


def new_branch(db, document_id, name, start_id):
    return branches.create_branch(SQLiteRevisions(db), document_id, name, start_id)


ANCESTORS = """
    WITH RECURSIVE ancestors(id) AS (
        SELECT ?
        UNION SELECT v.base_id FROM versions v JOIN ancestors a ON a.id = v.id WHERE v.base_id IS NOT NULL
        UNION SELECT v.merge_parent_id FROM versions v JOIN ancestors a ON a.id = v.id WHERE v.merge_parent_id IS NOT NULL
    )
"""


def branch_history(db, branch, limit=-1, offset=0):
    return history.read_history(SQLiteRevisions(db), branch, limit, offset)


def first_parent_ids(db, head):
    return [row[0] for row in db.execute("""
        WITH RECURSIVE chain(id) AS (
            SELECT ? UNION ALL
            SELECT v.base_id FROM versions v JOIN chain c ON c.id = v.id WHERE v.base_id IS NOT NULL
        )
        SELECT id FROM chain
    """, (head,))]


def move_head(db, branch, version_id):
    db.execute("UPDATE branches SET head_id = ? WHERE id = ?", (version_id, branch["id"]))
    if branch["name"] == "main":
        db.execute("UPDATE documents SET current_id = ? WHERE id = ?", (version_id, branch["document_id"]))


def append_version(db, branch, upload, reason, status="approved", restored_from=None, merge_parent_id=None, *,
                   page_edit=None):
    """Append within the caller's open transaction (legacy store API used by merge and restore)."""
    return revisions.append(SQLiteRevisions(db), branch, upload, reason, status,
                            restored_from, merge_parent_id, page_edit=page_edit)


class SQLiteRevisions:
    """Revision and branch repository ports bound to the caller's SQLite transaction."""

    def __init__(self, db):
        self.db = db

    def create(self, title):
        document_id = self.db.execute("INSERT INTO documents (title) VALUES (?)", (title,)).lastrowid
        self.db.execute("INSERT INTO branches (document_id, name) VALUES (?, 'main')", (document_id,))
        return document_id

    def branch(self, document_id, name):
        return find_branch(self.db, document_id, name)

    def version(self, document_id, version_id, *, content=False):
        return find_version(self.db, document_id, version_id, VERSION_FIELDS + ", content" if content else VERSION_FIELDS)

    def content(self, document_id, version_id):
        row = find_version(self.db, document_id, version_id, "content")
        return None if row is None else row["content"]

    def history(self, branch, limit=-1, offset=0):
        return self.db.execute(ANCESTORS + f"""
            SELECT {VERSION_FIELDS} FROM versions
            WHERE id IN (SELECT id FROM ancestors) OR (branch_id = ? AND status != 'approved')
            ORDER BY number DESC LIMIT ? OFFSET ?
        """, (branch["head_id"], branch["id"], limit, offset)).fetchall()

    def comparison_version(self, document_id, version_id, *, content=False):
        fields = VERSION_FIELDS + ", extracted"
        return find_version(self.db, document_id, version_id, fields + ", content" if content else fields)

    def detached_branch(self, document_id, name):
        return detached_branch_document(self.db, document_id, name)

    def first_parents(self, head):
        return first_parent_ids(self.db, head)

    def ancestors(self, head):
        return {row[0] for row in self.db.execute(ANCESTORS + "SELECT id FROM ancestors", (head,))}

    def version_links(self, document_id):
        return self.db.execute("""
            SELECT id, base_id, merge_parent_id FROM versions WHERE document_id = ?
        """, (document_id,))

    def upload(self, document_id, version_id):
        return tuple(find_version(self.db, document_id, version_id, UPLOAD_FIELDS))

    def insert_branch(self, document_id, name, start_id):
        self.db.execute("INSERT INTO branches (document_id, name, head_id) VALUES (?, ?, ?)",
                        (document_id, name, start_id))

    def reassign_unapproved(self, branch, recovery, head):
        self.db.execute(ANCESTORS + """
            UPDATE versions SET branch_id = ? WHERE branch_id = ? AND status != 'approved'
            AND base_id NOT IN (SELECT id FROM ancestors)
        """, (head, recovery["id"], branch["id"]))

    def split_versions(self, document_id):
        return self.db.execute("""
            SELECT id, branch_id, base_id, merge_parent_id, restored_from, number, status,
                   change_scale, change_basis, reason FROM versions WHERE document_id = ?
        """, (document_id,)).fetchall()

    def has_dependent_branch(self, branch):
        return self.db.execute("""
            SELECT 1 FROM branches b JOIN versions v ON v.id = b.head_id
            WHERE b.document_id = ? AND b.id != ? AND v.branch_id = ?
              AND NOT EXISTS (SELECT 1 FROM branch_splits WHERE source_branch_id = b.id)
        """, (branch["document_id"], branch["id"], branch["id"])).fetchone() is not None

    def copy_version(self, origin_id, destination, number, reason, *, base_id, merge_parent_id, restored_from):
        pack_legacy_version(self.db, origin_id)
        initial = base_id is None
        return self.db.execute("""
            INSERT INTO versions (document_id, branch_id, number, version_label, change_scale,
                change_basis, base_id, merge_parent_id, restored_from, reason, status, created_at,
                review_note, reviewed_at, filename, extension, size, sha256, extraction_note, extracted,
                legacy_content, content_object, page_base_count, page_insert_before, page_insert_count, page_delete_at)
            SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, status, created_at, review_note, reviewed_at,
                filename, extension, size, sha256, extraction_note, extracted, X'', content_object,
                CASE WHEN ? THEN NULL ELSE page_base_count END,
                CASE WHEN ? THEN NULL ELSE page_insert_before END,
                CASE WHEN ? THEN NULL ELSE page_insert_count END,
                CASE WHEN ? THEN NULL ELSE page_delete_at END
            FROM versions WHERE id = ?
        """, (destination["document_id"], destination["id"], number.number, number.label, number.scale, number.basis,
              base_id, merge_parent_id, restored_from, reason, initial, initial, initial, initial, origin_id)).lastrowid

    def archive_branch(self, branch, destination_id):
        self.db.execute("""
            INSERT INTO branch_splits (document_id, source_branch_id, source_name, source_head_id)
            VALUES (?, ?, ?, ?)
        """, (destination_id, branch["id"], branch["name"], branch["head_id"]))
        # Archived versions retain their owner and ID. Release the live branch name.
        self.db.execute("UPDATE branches SET name = ? WHERE id = ?", (f"~split-{branch['id']}", branch["id"]))

    def split_origin(self, document_id):
        return split_origin(self.db, document_id)

    def review_enabled(self):
        return desktop_review_enabled(self.db)

    def last_version(self, document_id):
        return self.db.execute("""
            SELECT number, version_label FROM versions WHERE document_id = ? ORDER BY number DESC LIMIT 1
        """, (document_id,)).fetchone()

    def parent_summary(self, document_id, version_id):
        return find_version(self.db, document_id, version_id, "sha256, extracted")

    def insert_version(self, branch, upload, number, reason, status, *, restored_from, merge_parent_id, page_edit):
        reference = store_content(self.db, branch["id"], upload[1], upload[6], upload[3], head_id=branch["head_id"])
        return self.db.execute("""
            INSERT INTO versions (document_id, number, version_label, change_scale, change_basis,
                reason, status, base_id, restored_from, branch_id, merge_parent_id, filename, extension,
                size, sha256, extraction_note, extracted, legacy_content, content_object, page_base_count,
                page_insert_before, page_insert_count, page_delete_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, X'', ?, ?, ?, ?, ?)
        """, (branch["document_id"], number.number, number.label, number.scale, number.basis,
              reason, status, branch["head_id"], restored_from, branch["id"], merge_parent_id,
              *upload[:6], reference, *(page_edit or (None, None, None, None)))).lastrowid

    def record_review(self, version_id, status, note, reviewed_at):
        self.db.execute("""UPDATE versions SET status = ?, review_note = ?, reviewed_at = ? WHERE id = ?""",
                        (status, note, reviewed_at, version_id))

    def move_head(self, branch, version_id):
        move_head(self.db, branch, version_id)


@contextmanager
def revision_transaction(*, write=False):
    """Transaction port: one SQLite transaction exposed as a RevisionRepository session."""
    with database(write=write) as db:
        yield SQLiteRevisions(db)


def merge_state(db, target, source):
    return history.compare_branches(SQLiteRevisions(db), target, source)


def text_diff(original, updated, limit=600, max_chars=120000):
    return history.compare_text(original, updated, limit, max_chars)


def split_origin(db, document_id):
    return db.execute("""
        SELECT b.document_id AS source_document_id, d.title AS source_title,
               s.source_name AS source_branch, s.source_head_id, v.version_label AS source_version_label
        FROM branch_splits s JOIN branches b ON b.id = s.source_branch_id
        JOIN documents d ON d.id = b.document_id JOIN versions v ON v.id = s.source_head_id
        WHERE s.document_id = ?
    """, (document_id,)).fetchone()


def detached_branch_document(db, document_id, name):
    return db.execute("""
        SELECT s.document_id, s.source_head_id FROM branch_splits s JOIN branches b ON b.id = s.source_branch_id
        WHERE b.document_id = ? AND s.source_name = ? ORDER BY s.source_branch_id DESC LIMIT 1
    """, (document_id, name)).fetchone()


def view_branch(db, document_id, name=None, version=None):
    return history.view_branch(SQLiteRevisions(db), document_id, name, version)
