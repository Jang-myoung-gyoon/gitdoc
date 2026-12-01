import hashlib
import hmac
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from starlette.testclient import TestClient

from gitdoc_dev_graph import github_release as github
from gitdoc_dev_graph.github_events import _received
from gitdoc_dev_graph.progress import app


class CompletionWebhookTests(unittest.TestCase):
    def setUp(self):
        secret = patch.dict(os.environ, {
            "GITDOC_DEV_ACTIONS_WEBHOOK_SECRET": "synthetic-webhook-secret",
            "GITDOC_DEV_AGENT_URL": "http://127.0.0.1:2029",
        })
        secret.start()
        self.addCleanup(secret.stop)
        _received.clear()
        self.addCleanup(_received.clear)
        self.sha = "a" * 40
        self.payload = {
            "action": "completed",
            "repository": {"full_name": github.REPO},
            "workflow_run": {"name": github.REQUIRED[0], "status": "completed",
                             "id": 101, "run_attempt": 1, "head_sha": self.sha},
        }

    def post(self, payload, signature=None):
        body = json.dumps(payload).encode()
        if signature is None:
            signature = "sha256=" + hmac.new(
                b"synthetic-webhook-secret", body, hashlib.sha256).hexdigest()
        return TestClient(app).post("/gitdoc-actions-completed", content=body, headers={
            "x-hub-signature-256": signature, "x-github-event": "workflow_run",
        })

    def test_signed_event_resumes_only_matching_delivery_and_deduplicates(self):
        def checkpoint(sha):
            return {"tasks": [{"name": "Release Preparation", "state": {
                "next": ["github_merge_gate"], "values": {
                    "github_merge": {"phase": "wait", "blockers": [{"phase": "wait_main", "merge_sha": sha}]},
                },
            }}]}
        client = SimpleNamespace(threads=SimpleNamespace(
            search=AsyncMock(return_value=[{"thread_id": "matched"}, {"thread_id": "unrelated"}]),
            get_state=AsyncMock(side_effect=[checkpoint(self.sha), checkpoint("b" * 40)]),
        ), runs=SimpleNamespace(create=AsyncMock()))
        with patch("gitdoc_dev_graph.github_events.get_client", return_value=client):
            self.assertEqual(self.post(self.payload).json(), {"status": "accepted", "resumed": 1})
            self.assertEqual(self.post(self.payload).json(), {"status": "duplicate"})
        client.runs.create.assert_awaited_once_with(
            "matched", "gitdoc_workflow", command={"resume": {"action": "refresh"}},
            multitask_strategy="reject")

    def test_bad_signature_and_unrelated_repo_never_read_thread_state(self):
        with patch("gitdoc_dev_graph.github_events.get_client") as client:
            self.assertEqual(self.post(self.payload, "sha256=bad").status_code, 401)
            response = self.post(self.payload | {"repository": {"full_name": "other/target"}})
            self.assertEqual(response.json(), {"status": "ignored"})
        client.assert_not_called()
