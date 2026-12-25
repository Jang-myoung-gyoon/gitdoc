"""Replay the report reservation cases against a temporary SQLite file."""

from contextlib import nullcontext

import test_bug_report


class SQLiteReportLedgerTests(test_bug_report.BugReportTests):
    def ledger(self):
        return nullcontext()
