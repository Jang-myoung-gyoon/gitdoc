"""Exercise the installed release handoff's physical SQLite read and backup."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import store
from qa.engine_contracts.release_handoff_cases import docx, handoff_cases, upload
from qa.release.desktop import fixture
from qa.release.web.run import backup_database


class ReleaseHandoffSQLiteTests(unittest.TestCase):
    def test_snapshot_reopens_the_same_versions_and_rejects_mutations(self):
        for name, data, text, change_base in handoff_cases():
            with self.subTest(case=name), TemporaryDirectory() as directory:
                source = Path(directory) / "desktop.sqlite3"
                snapshot = source.with_name("web.sqlite3")
                with patch.object(store, "DATABASE", source):
                    store.initialize()
                    self.assertEqual(fixture.versions(source, allow_empty=True), [])
                    with store.database(write=True) as db:
                        document = store.create_document(db, fixture.TITLE, upload(docx(), ""))
                    original, = fixture.versions(source)
                    with store.database(write=True) as db:
                        target = store.append_version(db, store.find_branch(db, document, "main"), upload(data, text), "QA")
                        if change_base:
                            replacement = docx(("tamper", ""))
                            db.execute(
                                "UPDATE versions SET sha256=?, size=?, content_object=NULL, legacy_content=? WHERE id=?",
                                (sha256(replacement).hexdigest(), len(replacement), replacement, original.version_id),
                            )
                backup_database(source, snapshot)
                versions = fixture.versions(snapshot)
                self.assertEqual(versions, fixture.versions(source))
                if name == "valid":
                    saved = fixture.verify(original, versions)
                    self.assertEqual(saved.version_id, target)
                    self.assertEqual(saved.content, data)
                else:
                    with self.assertRaises(ValueError):
                        fixture.verify(original, versions)
