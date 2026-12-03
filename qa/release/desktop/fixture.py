"""Read synthetic workspace bytes independently of the desktop UI driver."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sqlite3
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from store import read_version_content

TITLE = "gitdoc desktop qa"
LEFT, OLD, NEW, RIGHT = "left ", "old", "new", " right"
BEFORE = LEFT + OLD + RIGHT
AFTER = LEFT + NEW + RIGHT
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@dataclass(frozen=True)
class Version:
    document_id: int
    version_id: int
    base_id: int | None
    label: str
    content: bytes

    @property
    def digest(self):
        return sha256(self.content).hexdigest()


def versions(database, *, allow_empty=False):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        documents = db.execute("SELECT id, title, current_id FROM documents").fetchall()
        count = db.execute("SELECT COUNT(*) FROM versions").fetchone()[0]
        if allow_empty and not documents and count == 0:
            return []
        if len(documents) != 1 or documents[0][1] != TITLE:
            raise ValueError("Expected exactly one document with the synthetic title")
        document_id, _, current_id = documents[0]
        rows = db.execute("""
            SELECT v.id, v.base_id, v.version_label FROM versions v
            JOIN branches b ON b.id = v.branch_id
            WHERE v.document_id = ? AND b.name = 'main' AND v.status = 'approved'
              AND v.extension = 'docx' AND v.filename = ? ORDER BY v.number
        """, (document_id, TITLE + ".docx")).fetchall()
        if not rows or rows[-1][0] != current_id or len(rows) != count:
            raise ValueError("Unexpected branch, filename, version status or current version")
        return [Version(document_id, version, base, label, read_version_content(db, version))
                for version, base, label in rows]


def characters(content):
    with ZipFile(BytesIO(content)) as archive:
        body = ET.fromstring(archive.read("word/document.xml")).find(W + "body")
    paragraphs = []
    for paragraph in body.iter(W + "p"):
        chars = []
        for run in paragraph.findall(W + "r"):
            bold = run.find(W + "rPr/" + W + "b")
            enabled = bold is not None and bold.get(W + "val", "true") in ("1", "true", "on")
            for node in run.findall(W + "t"):
                chars.extend((char, enabled) for char in node.text or "")
        paragraphs.append(chars)
    return paragraphs


def blank_paragraphs(original):
    initial = characters(original.content)
    if not initial or any(initial):
        raise ValueError("The new DOCX original was not blank")
    return initial


def verify(original, saved):
    if len(saved) != 2 or saved[0] != original:
        raise ValueError("The original version changed or an unexpected version was saved")
    revised = saved[1]
    if revised.base_id != original.version_id or revised.digest == original.digest:
        raise ValueError("Expected a distinct revision of the initial DOCX")
    initial = blank_paragraphs(original)
    expected = [(char, bold) for text, bold in ((LEFT, False), (NEW, True), (RIGHT, False))
                for char in text]
    if characters(revised.content) != [expected, *initial[1:]]:
        raise ValueError("Saved DOCX must contain the updated bold marker and both plain adjacent strings")
    return revised


def handoff(database, original, revised):
    return {
        "database": database.name,
        "document_id": original.document_id,
        "base_version_id": original.version_id,
        "target_version_id": revised.version_id,
        "base_sha256": original.digest,
        "target_sha256": revised.digest,
        "branch": "main",
        "expected_text": AFTER,
        "verification": "read-only SQLite and OOXML assertions after desktop GUI actions",
    }
