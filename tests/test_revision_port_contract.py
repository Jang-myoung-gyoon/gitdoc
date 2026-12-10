"""Use the shared SQLite contract to check the product revision double."""

import unittest
from contextlib import contextmanager

from qa.engine_contracts.memory_revisions import MemoryRevisions
from qa.engine_contracts.sqlite_cases import check_case, load_contract


class ForgetRollback(MemoryRevisions):
    @contextmanager
    def transaction(self, *, write=False):
        yield self


class RevisionPortContractTests(unittest.TestCase):
    def test_declared_cases(self):
        spec = load_contract()
        for case in spec["cases"]:
            with self.subTest(case=case):
                check_case(self, MemoryRevisions(), spec, case)

    def test_mutated_double_fails_commit_rollback_contract(self):
        with self.assertRaisesRegex(AssertionError, "write_rollback"):
            check_case(self, ForgetRollback(), load_contract(), "write_rollback")
