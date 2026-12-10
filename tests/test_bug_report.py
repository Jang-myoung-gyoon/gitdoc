import json
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from desktop.bug_report import DEVICE_URL, ISSUE_PATH, IssueReporter


class AttemptLedger:
    """Model only the report adapter's reservation statements."""

    def __init__(self, reservations):
        self.reservations = reservations

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, parameters=()):
        if statement == "CREATE TABLE IF NOT EXISTS attempts (digest TEXT PRIMARY KEY, issue INTEGER)":
            return None
        if statement == "INSERT OR IGNORE INTO attempts VALUES (?, NULL)":
            digest, = parameters
            fresh = digest not in self.reservations
            self.reservations.setdefault(digest, None)
            return SimpleNamespace(rowcount=int(fresh))
        if statement == "SELECT issue FROM attempts WHERE digest = ?":
            digest, = parameters
            return SimpleNamespace(fetchone=lambda: (self.reservations[digest],))
        if statement == "DELETE FROM attempts WHERE digest = ? AND issue IS NULL":
            digest, = parameters
            if self.reservations.get(digest) is None:
                self.reservations.pop(digest, None)
            return None
        if statement == "UPDATE attempts SET issue = ? WHERE digest = ?":
            number, digest = parameters
            self.reservations[digest] = number
            return None
        raise AssertionError(f"Unexpected report ledger statement: {statement}")


class BugReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.attempts = Path(temporary.name) / "attempts.sqlite3"
        self.responses = []
        self.requests = []
        self.clock = 100.0
        self.base = "https://fixture.invalid"
        self.reservations = {}

        def open_response(request, *, timeout):
            self.assertEqual(timeout, 8)
            url = urlsplit(request.full_url)
            self.assertEqual(url.netloc, "fixture.invalid")
            raw = request.data
            body = (parse_qs(raw.decode()) if request.get_header("Content-type") == "application/x-www-form-urlencoded"
                    else json.loads(raw) if raw else None)
            self.requests.append((request.get_method(), url.path, body, request.get_header("Authorization")))
            code, data = self.responses.pop(0)
            if code is None:
                raise ConnectionResetError("synthetic lost response")
            if code >= 400:
                raise HTTPError(request.full_url, code, "synthetic HTTP error", {}, None)
            response = io.BytesIO(json.dumps(data).encode())
            response.status = code
            return response

        self.enterContext(patch("desktop.bug_report.build_opener", return_value=SimpleNamespace(open=open_response)))
        self.enterContext(self.ledger())
        self.reporter = self.new_reporter()

    def ledger(self):
        def connect(path):
            self.assertEqual(path, self.attempts)
            return AttemptLedger(self.reservations)

        return patch("desktop.bug_report.sqlite3.connect", side_effect=connect)

    def new_reporter(self):
        return IssueReporter("AppIdTest", self.attempts, now=lambda: self.clock,
                             login_base=self.base + "/login", api_base=self.base)

    def start(self, reporter):
        self.responses.append((200, {"user_code": "ABCD-EFGH", "device_code": "mock-device",
                                    "interval": 5, "expires_in": 900, "verification_uri": DEVICE_URL}))
        return reporter.start()

    def login(self, reporter):
        self.start(reporter)
        self.clock += 5
        self.responses.extend([(200, {"access_token": "ghu_mock", "refresh_token": "unused"}),
                               (200, {"login": "sample-user"})])
        self.assertEqual(reporter.poll(), {"login": "sample-user"})

    def test_confirmation_and_success_do_not_send_extra_fields_or_repeat(self):
        self.assertEqual(self.reporter.status(), {"configured": True, "login": None})
        with self.assertRaisesRegex(ValueError, "확인"):
            self.reporter.submit("재현", "내용", False)
        self.assertEqual(self.requests, [])
        self.login(self.reporter)
        self.responses.append((201, {"number": 35, "html_url": "https://example.invalid/not-used"}))
        self.assertEqual(self.reporter.submit(" 재현 ", "내용", True), {"number": 35})
        self.assertEqual(self.reporter.submit("재현", "내용", True), {"number": 35})
        self.assertEqual(self.requests[-1],
                         ("POST", ISSUE_PATH, {"title": "재현", "body": "내용"}, "Bearer ghu_mock"))
        self.assertEqual(sum(r[1] == ISSUE_PATH for r in self.requests), 1)

    def test_connection_lost_after_send_is_never_retried_even_after_restart(self):
        self.login(self.reporter)
        self.responses.append((None, {}))
        self.assertIn("uncertain", self.reporter.submit("Sample", "Example", True))
        reopened = self.new_reporter()
        self.login(reopened)
        self.assertIn("uncertain", reopened.submit("Sample", "Example", True))
        self.assertEqual(sum(r[1] == ISSUE_PATH for r in self.requests), 1)

    def test_definite_auth_failure_can_retry_after_reauth(self):
        self.login(self.reporter)
        self.responses.append((401, {"message": "Do not echo server content"}))
        result = self.reporter.submit("Sample", "Example", True)
        self.assertIn("rejected", result)
        self.assertIsNone(result["login"])
        self.login(self.reporter)
        self.responses.append((201, {"number": 36}))
        self.assertEqual(self.reporter.submit("Sample", "Example", True), {"number": 36})

    def test_device_poll_throttles_and_cancel_stops_requests(self):
        self.assertEqual(self.start(self.reporter), {"code": "ABCD-EFGH", "interval": 5})
        self.assertEqual(self.reporter.poll(), {"interval": 5})
        self.assertEqual(len(self.requests), 1)
        self.responses.append((200, {"error": "authorization_pending"}))
        self.clock += 5
        self.assertEqual(self.reporter.poll(), {"interval": 5})
        self.responses.append((200, {"error": "slow_down"}))
        self.clock += 5
        self.assertEqual(self.reporter.poll(), {"interval": 10})
        self.reporter.cancel()
        with self.assertRaises(ValueError):
            self.reporter.poll()
        self.assertEqual(len(self.requests), 3)
