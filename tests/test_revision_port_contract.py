"""Use the shared SQLite contract to check the product revision double."""

import json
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
                observed = check_case(self, MemoryRevisions(), spec, case)
                print(json.dumps({"case": case, "backend": "double", "observed": observed}), flush=True)

    def test_mutated_double_fails_commit_rollback_contract(self):
        with self.assertRaisesRegex(AssertionError, "write_rollback"):
            check_case(self, ForgetRollback(), load_contract(), "write_rollback")
        print(json.dumps({"case": "write_rollback", "backend": "double",
                          "mutation": "omit rollback", "result": "rejected"}), flush=True)
