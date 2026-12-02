import unittest

from gitdoc_dev_graph.github_release import REQUIRED, WEB, waiting_checks
from gitdoc_dev_graph.progress_workers import summarize


class WaitingTests(unittest.TestCase):
    def interrupted(self, receipt, blockers=()):
        state = {"tasks": [{"name": "Release Preparation", "state": {"values": {"github_merge": receipt | {"blockers": list(blockers)}},
                                    "next": ["github_merge_gate"]}}]}
        return summarize({"status": "interrupted"}, state, {})["waiting_for"]

    def test_main_only_shows_unfinished_check_and_commit(self):
        names = waiting_checks({REQUIRED[0]: {"conclusion": "success"}})
        main = {"phase": "wait_main", "merge_sha": "a" * 40, "waiting_checks": names,
                "urls": [f"{WEB}/actions/runs/45"]}
        self.assertEqual(self.interrupted(main), [{
            "text": "main `aaaaaaaaaaaa` 데스크톱 업데이터 회귀 검사 통과", "urls": main["urls"]}])

    def test_current_legacy_queue_lists_all_pr_dependencies_and_removes_duplicates(self):
        stale = {"phase": "wait", "pull_request": 32, "sha": "d" * 40,
                 "detail": "PR #32 does not match the approved GitDoc repository and head.",
                 "urls": [f"{WEB}/pull/32"]}
        conflict = {"phase": "wait", "pull_request": 33,
                    "detail": "PR #33 CI: passed. GitHub mergeability: dirty."}
        rows = self.interrupted(stale, (stale, conflict))
        self.assertEqual([r["text"] for r in rows], [
            "PR #32의 현재 HEAD를 확인하고 대기열 커밋 `dddddddddddd` 갱신",
            "PR #33의 main 병합 충돌 해소와 새 커밋 검사 통과"])

    def test_parent_and_owner_have_distinct_completion_conditions(self):
        parent = {"parent_pr": 24, "pull_request": 31}
        self.assertEqual(self.interrupted(parent), [{"text": "선행 PR #24의 main 병합과 병합 후 검사 통과",
                                                     "urls": [f"{WEB}/pull/24"]}])
        state = {"values": {"status":"awaiting_owner_decision", "decisions":{"ui":{"question":"동작 선택"}}}}
        rows = summarize({"status":"interrupted"}, state, {})["waiting_for"]
        self.assertEqual(rows[0]["text"], "ui · 동작 선택")
