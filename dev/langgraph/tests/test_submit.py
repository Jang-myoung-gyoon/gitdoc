import unittest
from unittest.mock import patch

from gitdoc_dev_graph.__main__ import submit


class SubmitTests(unittest.TestCase):
    def test_delivery_inputs_use_the_reserved_worker(self):
        tasks = (
            {"merge_queue": [{"pull_request": 42}]},
            {"discover_merge_queue": True},
            {"release_batch": {"pull_request": 43}},
        )
        for task in tasks:
            with self.subTest(task=task):
                self.assert_submission(task, "delivery", 2029)

    def test_feature_and_local_packaging_use_the_implementation_worker(self):
        self.assert_submission({"task": "Fixture", "package_macos": True}, "implementation", 2030)

    def test_shared_worker_is_rejected_before_creating_a_thread(self):
        env = {"GITDOC_DEV_DELIVERY_URL": "http://127.0.0.1:2029/"}
        env["GITDOC_DEV_IMPLEMENTATION_URL"] = "http://127.0.0.1:2029"
        with patch.dict("os.environ", env, clear=True), patch("gitdoc_dev_graph.__main__.get_sync_client") as connect:
            with self.assertRaises(ValueError):
                submit({"discover_merge_queue": True})
            connect.assert_not_called()

    def assert_submission(self, task, queue, port):
        url = f"http://127.0.0.1:{port}"
        with patch.dict("os.environ", clear=True), patch("gitdoc_dev_graph.__main__.get_sync_client") as connect:
            client = connect.return_value.__enter__.return_value
            client.threads.create.return_value = {"thread_id": "thread"}
            client.runs.create.return_value = {"run_id": "run"}
            receipt = submit(task)
        connect.assert_called_once_with(url=url)
        client.threads.create.assert_called_once_with(metadata={"gitdoc_queue": queue})
        client.runs.create.assert_called_once_with("thread", "gitdoc_workflow", input=task)
        self.assertEqual(receipt["progress"], f"{url}/gitdoc-progress?thread=thread")
