import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gitdoc_dev_graph import github_release as gh
from gitdoc_dev_graph.stages import delivery_reader, merge_check


class DeliveryReaderTests(unittest.TestCase):
    def test_live_refresh_reads_queue_as_the_verified_owner(self):
        queue, client = [], Mock()
        with (patch.dict("os.environ", {"GITDOC_DEV_GITHUB_WRITES": "1"}),
              patch.object(gh, "owner_client", return_value=client) as owner,
              patch.object(gh, "inspect_queue", return_value=gh.progress("wait", "fixture")) as inspect):
            merge_check({"root": "/gitdoc", "merge_queue": queue}, None)
        owner.assert_called_once_with(Path("/gitdoc"))
        inspect.assert_called_once_with(client, queue)

    def test_read_only_preview_does_not_use_owner_credentials(self):
        with (patch.dict("os.environ", {"GITDOC_DEV_GITHUB_WRITES": "0"}),
              patch.object(gh, "owner_client") as owner):
            self.assertIsInstance(delivery_reader(None, Path(".")), gh.GitHub)
        owner.assert_not_called()

    def test_live_owner_verification_failure_cannot_fall_back_to_public_reads(self):
        with (patch.dict("os.environ", {"GITDOC_DEV_GITHUB_WRITES": "1"}),
              patch.object(gh, "owner_client", side_effect=gh.ReleaseError("owner unavailable")),
              patch.object(gh, "GitHub") as public):
            receipt = merge_check({"root": "/gitdoc", "merge_queue": []}, None)
        public.assert_not_called()
        self.assertEqual(receipt["github_merge"]["detail"], "owner unavailable")
