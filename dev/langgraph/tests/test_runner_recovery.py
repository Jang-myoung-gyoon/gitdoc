import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitdoc_dev_graph import github_release as gh
from gitdoc_dev_graph.stages import merge_check


class RunnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.sha = "8" * 40
        self.run = {
            "id": 12, "head_sha": self.sha, "head_branch": "main", "event": "push",
            "name": gh.REQUIRED[0], "run_attempt": 1, "status": "completed", "conclusion": "failure",
            "html_url": f"{gh.WEB}/actions/runs/12",
        }
        self.live_run = dict(self.run)
        self.job = {
            "id": 23, "run_id": 12, "head_sha": self.sha, "status": "completed",
            "conclusion": "cancelled", "runner_id": 0, "steps": [],
        }
        self.jobs = [self.job, self.job | {"id": 24, "conclusion": "success", "runner_id": 1}]
        self.annotation = gh.RUNNER_NOT_ACQUIRED + " even after multiple attempts"
        self.client = Mock()
        self.client.call.side_effect = self.github_api
        self.client.rerun_failed_jobs.return_value = True
        self.receipt = gh.progress("wait_main", "Main CI failed.",
                                   **gh.recovery("main_ci", self.sha, "failed", {"tests": self.run}))

    def github_api(self, path):
        if path.startswith("/actions/runs?"):
            self.assertIn(f"head_sha={self.sha}", path)
            self.assertIn("branch=main", path)
            return {"workflow_runs": [self.run]}
        if path == "/actions/runs/12":
            return self.live_run
        if path == "/actions/runs/12/attempts/1/jobs?per_page=100":
            return {"jobs": self.jobs, "total_count": len(self.jobs)}
        if path == "/check-runs/23/annotations?per_page=100":
            return [{"message": self.annotation}]
        self.fail(f"Unexpected GitHub request: {path}")

    def retry(self, enabled=True):
        with patch.object(gh, "owner_client", return_value=self.client) as owner:
            result = gh.retry_main_ci(Path("."), self.receipt, enabled=enabled)
            if not enabled:
                owner.assert_not_called()
            return result

    def test_delivery_refresh_reruns_only_the_affected_workflow_and_preserves_gate(self):
        with (patch.object(gh, "owner_client", return_value=self.client),
              patch.object(gh, "inspect_queue", return_value=self.receipt),
              patch("gitdoc_dev_graph.stages.steps.advise") as advise,
              patch.dict("os.environ", {"GITDOC_DEV_GITHUB_WRITES": "1"})):
            state = merge_check({"root": ".", "merge_queue": []}, Mock())
        advise.assert_not_called()
        self.client.rerun_failed_jobs.assert_called_once_with(12)
        self.assertEqual(state["status"], "github_merge_waiting")
        self.assertEqual(state["github_merge"]["phase"], "wait_main")
        self.assertEqual(state["github_merge"]["recovery"]["retried"], [gh.REQUIRED[0]])

    def test_read_only_does_not_use_credentials(self):
        self.assertEqual(self.retry(enabled=False), self.receipt)
        self.client.call.assert_not_called()

    def test_assigned_job_failure_and_unannotated_cancellation_are_not_retried(self):
        self.jobs.append(self.job | {"id": 25, "conclusion": "failure", "runner_id": 4})
        self.assertEqual(self.retry(), self.receipt)
        self.jobs.pop()
        self.annotation = "The workflow was manually cancelled."
        self.assertEqual(self.retry(), self.receipt)
        self.client.rerun_failed_jobs.assert_not_called()

    def test_new_attempt_and_exhausted_budget_are_not_retried(self):
        self.live_run.update(run_attempt=2, status="queued")
        self.assertEqual(self.retry(), self.receipt)
        self.run["run_attempt"] = gh.MAX_RUNNER_ATTEMPTS
        self.assertEqual(self.retry(), self.receipt)
        self.client.rerun_failed_jobs.assert_not_called()

    def test_scoped_regression_gate_may_fail_as_a_consequence_of_runner_abandonment(self):
        self.run["path"] = self.live_run["path"] = ".github/workflows/document-objects.yml"
        self.job["name"] = "desktop-toolbar"
        self.jobs.append(self.job | {
            "id": 25, "name": "required-regression", "conclusion": "failure", "runner_id": 7,
            "steps": [{"name": "Verify every selected regression", "conclusion": "failure"}],
        })
        self.client.download.return_value = b"2026-12-02T04:55:08.3203302Z desktop-toolbar expected=true result=abandoned\n"
        self.retry()
        self.client.rerun_failed_jobs.assert_called_once_with(12)
        self.client.download.assert_called_once_with("/actions/jobs/25/logs")

        self.client.rerun_failed_jobs.reset_mock()
        self.client.download.return_value = b"2026-12-02T04:55:08.3203302Z browser-reader expected=true result=failure\n"
        self.assertEqual(self.retry(), self.receipt)
        self.client.rerun_failed_jobs.assert_not_called()
