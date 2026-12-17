"""Real SQLite reference checks. Run independently of product unittest discovery."""

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qa.engine_contracts.sqlite_cases import check_case, load_contract
from gitdoc.adapters.storage import sqlite_repository as store


class SQLiteBackend:
    transaction = staticmethod(store.revision_transaction)
    constraint_error = sqlite3.IntegrityError

    @staticmethod
    def constraint_code(error):
        return {
            "SQLITE_CONSTRAINT_CHECK": "status",
            "SQLITE_CONSTRAINT_UNIQUE": "unique",
            "SQLITE_CONSTRAINT_FOREIGNKEY": "foreign_key",
        }[error.sqlite_errorname]

    @staticmethod
    def inspect(repo, document_id):
        return {
            "document_head": store.find_document(repo.db, document_id)["current_id"],
            "version_count": repo.db.execute("SELECT count(*) FROM versions").fetchone()[0],
            "object_count": repo.db.execute("SELECT count(*) FROM version_objects").fetchone()[0],
        }


class SQLiteContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = load_contract()
        with tempfile.TemporaryDirectory() as directory:
            connection = sqlite3.connect(Path(directory) / "identity.sqlite3")
            try:
                version, source_id = connection.execute("SELECT sqlite_version(), sqlite_source_id()").fetchone()
            finally:
                connection.close()
        if {"version": version, "source_id": source_id} != cls.spec["engine"]:
            raise AssertionError(f"SQLite version/source SHA mismatch: {version} {source_id}")
        print(json.dumps({"backend": "sqlite", "version": version, "source_id": source_id}), flush=True)

    def backend(self, directory):
        self.enterContext(patch.object(store, "DATABASE", directory / "synthetic.sqlite3"))
        self.enterContext(patch.dict(os.environ, {"GITDOC_SNAPSHOT_CODEC": "python"}))
        store.initialize()
        with store.database(readonly=True) as db:
            schema = [tuple(row) for row in db.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name")]
        digest = hashlib.sha256(json.dumps(schema, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(digest, self.spec["schema_sha256"])
        return SQLiteBackend()

    def test_declared_cases(self):
        for case in self.spec["cases"]:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                observed = check_case(self, self.backend(Path(directory)), self.spec, case)
                print(json.dumps({"case": case, "backend": "sqlite", "schema_sha256": self.spec["schema_sha256"],
                                  "inputs": self.spec["input_sha256"], "observed": observed}), flush=True)
                self.doCleanups()

    def test_mutated_expectation_fails_against_real_sqlite(self):
        spec = load_contract()
        spec["cases"]["review_commit"]["after"]["branch_head"] = 999
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(AssertionError, "review_commit"):
                check_case(self, self.backend(Path(directory)), spec, "review_commit")
        print(json.dumps({"case": "review_commit", "backend": "sqlite",
                          "mutation": "branch_head=999", "result": "rejected"}), flush=True)
