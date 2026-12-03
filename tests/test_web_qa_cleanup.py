from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from qa.release.web import run


class WindowsWebQaCleanupTests(unittest.TestCase):
    BEFORE = {6820: (6112, 100), 3636: (6820, 200), 5548: (3636, 300)}
    SUCCESS = (b"SUCCESS: The process with PID 3636 (child process of PID 6820) has been terminated.\r\n"
               b"SUCCESS: The process with PID 6820 (child process of PID 6112) has been terminated.\r\n")
    RACE = (b"ERROR: The process with PID 5548 (child process of PID 3636) could not be terminated.\r\n"
            b"Reason: There is no running instance of the task.\r\r\n" + SUCCESS)

    def setUp(self):
        self.process = Mock(pid=6820)
        self.process.poll.side_effect = [None, 1]
        self.log = BytesIO()
        self.env = {"SYSTEMROOT": r"C:\Windows"}

    def terminate(self, status, stdout, after):
        with patch.object(run, "windows_process_snapshot", side_effect=[self.BEFORE, after]), \
             patch.object(run.subprocess, "run",
                          return_value=subprocess.CompletedProcess("taskkill", status, stdout)) as taskkill:
            try:
                run.terminate_windows_tree(self.process, self.env, self.log)
            finally:
                taskkill.assert_called_once()
                self.assertEqual(taskkill.call_args.args[0][1:], ["/PID", "6820", "/T", "/F"])
                self.assertEqual(taskkill.call_args.kwargs["timeout"], 10)
                self.process.kill.assert_not_called()

    def test_success_records_observed_termination(self):
        self.terminate(0, self.SUCCESS, {7000: (6112, 400)})
        self.assertIn(b"6820: 100", self.log.getvalue())
        self.assertIn(b"exited=[3636, 5548, 6820]", self.log.getvalue())

    def test_already_exited_grandchild_race(self):
        self.terminate(255, self.RACE, {})
        self.assertIn(self.RACE, self.log.getvalue())
        self.assertIn(b"Confirmed taskkill race", self.log.getvalue())

    def test_race_is_rejected_if_exit_cannot_be_verified(self):
        for after, message in (
            ({3636: (6820, 200)}, b"alive=[3636]"),
            ({5548: (7654, 400)}, b"reused=[5548]"),
            ({5548: (3636, 0)}, b"unknown=[5548]"),
            ({7777: (3636, 400)}, b"new_children=[7777]"),
            (ValueError("Incomplete Windows process snapshot"), b"Incomplete Windows process snapshot"),
        ):
            with self.subTest(after=after):
                self.process.poll.side_effect = [None, 1]
                self.log.seek(0)
                self.log.truncate()
                with self.assertRaises((subprocess.CalledProcessError, ValueError)):
                    self.terminate(255, self.RACE, after)
                self.assertIn(message, self.log.getvalue())
                self.assertNotIn(b"Confirmed taskkill race", self.log.getvalue())

    def test_other_taskkill_errors_still_fail_when_all_observed_pids_exited(self):
        for stdout in (
            self.RACE + self.RACE.replace(b"There is no running instance of the task.", b"Access is denied."),
            self.RACE.replace(b"PID 5548", b"PID 9999"),
        ):
            with self.subTest(stdout=stdout):
                self.process.poll.side_effect = [None, 1]
                with self.assertRaises(subprocess.CalledProcessError):
                    self.terminate(255, stdout, {})

    def test_success_status_cannot_hide_a_live_child(self):
        with self.assertRaisesRegex(RuntimeError, "exit could not be verified"):
            self.terminate(0, self.SUCCESS, {5548: (3636, 300)})

    def test_taskkill_timeout_remains_a_failure_after_exit_check(self):
        with patch.object(run, "windows_process_snapshot", side_effect=[self.BEFORE, {}]), \
             patch.object(run.subprocess, "run", side_effect=subprocess.TimeoutExpired("taskkill", 10)):
            with self.assertRaises(subprocess.TimeoutExpired):
                run.terminate_windows_tree(self.process, self.env, self.log)
        self.assertIn(b"exited=[3636, 5548, 6820]", self.log.getvalue())

    def test_identity_check_failure_only_cleans_up_the_owned_root(self):
        self.process.poll.side_effect = [None, None]
        with patch.object(run, "windows_process_snapshot", return_value={6820: (6112, 100), 3636: (6820, 0)}), \
             patch.object(run.subprocess, "run") as taskkill:
            with self.assertRaisesRegex(ValueError, "ancestry"):
                run.terminate_windows_tree(self.process, self.env, self.log)
        taskkill.assert_not_called()
        self.process.kill.assert_called_once_with()
        self.process.wait.assert_called_once_with(timeout=5)

    @unittest.skipUnless(os.name == "nt", "requires Windows PowerShell and taskkill")
    def test_real_windows_process(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as process:
            try:
                run.terminate_windows_tree(process, {"SYSTEMROOT": os.environ["SYSTEMROOT"]}, self.log)
                process.wait(timeout=5)
                self.assertIn(f"exited=[{process.pid}]".encode(), self.log.getvalue())
            finally:
                if process.poll() is None:
                    process.kill()


if __name__ == "__main__":
    unittest.main()
