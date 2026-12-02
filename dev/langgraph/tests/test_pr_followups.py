import os
import unittest
from unittest.mock import Mock, patch

from gitdoc_dev_graph import github_release as github
from gitdoc_dev_graph import pr_followups


class FollowupTests(unittest.TestCase):
    def pull(self, head, mergeability="dirty"):
        return {"number": 33, "state": "open", "mergeable_state": mergeability,
                "base": {"ref": "main", "repo": {"full_name": github.REPO}},
                "head": {"ref": "codex/example", "sha": head, "repo": {"full_name": github.REPO}}}

    def test_only_descendant_of_pinned_same_repo_pr_replaces_the_queue_head(self):
        old, new = "a" * 40, "b" * 40
        entry = {"pull_request": 33, "head_sha": old}
        receipt = {"blockers": [{"pull_request":33, "actual_sha":new}]}
        c = Mock()
        c.call.return_value = self.pull(new)
        with patch.object(github, "compare", return_value=True) as check:
            queue, changes = pr_followups.repin_queue(c, [entry], receipt)
            check.assert_called_once_with(c, old, new)
        self.assertEqual(queue, [entry | {"head_sha": new}])
        self.assertEqual(changes[0]["previous"], old)
        with patch.object(github, "compare", return_value=False):
            self.assertEqual(pr_followups.repin_queue(c, [entry], receipt), ([entry], []))
        c.call.return_value["head"]["repo"]["full_name"] = "someone/else"
        with patch.object(github, "compare", return_value=True):
            self.assertEqual(pr_followups.repin_queue(c, [entry], receipt), ([entry], []))

    def test_dispatched_conflict_does_not_wake_implementation_again(self):
        head, main = "a" * 40, "b" * 40
        delivery = "http://127.0.0.1:2045"
        env = {"GITDOC_DEV_IMPLEMENTATION_URL": "http://127.0.0.1:2046"}
        with (patch.dict(os.environ, env), patch.object(pr_followups, "connect") as connect,
              patch.object(pr_followups, "wake") as wake):
            connect.return_value.__enter__.return_value.store.get_item.return_value = {"value": {"pr": 33}}
            result = pr_followups.enqueue_repair(None, delivery, Mock(), self.pull(head),
                                               {"pull_request": 33, "head_sha": head}, main)
        self.assertFalse(result)
        wake.assert_not_called()

    def test_release_batch_wait_never_spawns_a_feature_repair(self):
        nested = {"next": ["github_merge_gate"], "values": {"release_batch": {"tag": "v1.0.0"}}}
        state = {"tasks":[{"name":"Release Preparation", "state":nested}]}
        self.assertEqual(list(pr_followups.blocked_operations(None, "delivery", Mock(), "delivery", state)), [])
