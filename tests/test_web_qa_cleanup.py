from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import ANY, Mock, call, patch

from qa.release.web import run


class WindowsWebQaCleanupTests(unittest.TestCase):
    RUNNER_PID = 6112
    BEFORE = {6820: (RUNNER_PID, 100), 3636: (6820, 200), 5548: (3636, 300),
              7000: (RUNNER_PID, 400)}
    SUCCESS = (b"SUCCESS: The process with PID 3636 (child process of PID 6820) has been terminated.\r\n"
               b"SUCCESS: The process with PID 6820 (child process of PID 6112) has been terminated.\r\n")
    RACE = (b"ERROR: The process with PID 5548 (child process of PID 3636) could not be terminated.\r\n"
            b"Reason: There is no running instance of the task.\r\r\n" + SUCCESS)

    def setUp(self):
        self.process = Mock(pid=6820)
        self.process.poll.side_effect = [None, 1]
        self.process.wait.return_value = 1
        self.elapsed = 0.0
        self.log = BytesIO()
        self.env = {"SYSTEMROOT": r"C:\Windows"}

    def snapshots(self, *snapshots):
        self.snapshot = snapshots[0]
        snapshots_to_query = iter(snapshots)

        def parents():
            self.snapshot = next(snapshots_to_query, self.snapshot)
            if isinstance(self.snapshot, Exception):
                raise self.snapshot
            return {pid: parent for pid, (parent, _) in self.snapshot.items()}

        native = Mock(spec=run.WindowsProcesses)
        native.parents.side_effect = parents
        native.creation_time.side_effect = lambda pid: self.snapshot[pid][1]
        return native

    def advance_clock(self, seconds):
        self.elapsed += seconds

    def terminate(self, status, stdout, *after):
        native = self.snapshots(self.BEFORE, *after)
        events = Mock()
        events.attach_mock(native.parents, "snapshot")
        events.attach_mock(self.process.wait, "wait")
        with patch.object(run.os, "getpid", return_value=self.RUNNER_PID), \
             patch.object(run, "WindowsProcesses", return_value=native), \
             patch.object(run, "time", monotonic=lambda: self.elapsed, sleep=self.advance_clock), \
             patch.object(run.subprocess, "run",
                          return_value=subprocess.CompletedProcess("taskkill", status, stdout)) as taskkill:
            events.attach_mock(taskkill, "taskkill")
            try:
                run.terminate_windows_tree(self.process, self.env, self.log)
            finally:
                self.assertEqual(events.mock_calls[:3],
                                 [call.snapshot(), call.taskkill(ANY, stdout=ANY, stderr=ANY, timeout=10),
                                  call.wait(timeout=5)])
                taskkill.assert_called_once()
                self.assertEqual(taskkill.call_args.args[0][1:], ["/PID", "6820", "/T", "/F"])
                self.assertEqual(taskkill.call_args.kwargs["timeout"], 10)
                self.process.kill.assert_not_called()
                self.assertNotIn(call(7000), native.creation_time.call_args_list)

    def test_success_records_observed_termination(self):
        self.terminate(0, self.SUCCESS, {7000: (self.RUNNER_PID, 400)})
        self.assertIn(b"6820: 100", self.log.getvalue())
        self.assertIn(b"exited=[3636, 5548, 6820]", self.log.getvalue())

    def test_taskkill_success_waits_for_original_root_handle_and_lagging_child(self):
        def signal_handle(*, timeout):
            self.advance_clock(0.25)
            return 1

        self.process.wait.side_effect = signal_handle
        self.terminate(0, self.SUCCESS, {3636: (6820, 200)}, {})
        log = self.log.getvalue()
        self.assertIn(b"handle signaled after 0.250s (exit status: 1)", log)
        self.assertIn(b"after 0.250s: exited=[5548, 6820] alive=[3636]", log)
        self.assertIn(b"after 0.350s: exited=[3636, 5548, 6820] alive=[]", log)

    def test_already_exited_grandchild_race(self):
        self.terminate(255, self.RACE, {})
        self.assertIn(self.RACE, self.log.getvalue())
        self.assertIn(b"Confirmed taskkill race", self.log.getvalue())

    def test_race_is_rejected_if_exit_cannot_be_verified(self):
        for after, message in (
            ({6820: (self.RUNNER_PID, 100)}, b"alive=[6820]"),
            ({5548: (7654, 400)}, b"reused=[5548]"),
            ({5548: (3636, 0)}, b"unknown=[5548]"),
            ({7777: (3636, 400)}, b"new_children=[7777]"),
            (ValueError("Incomplete Windows process snapshot"), b"Incomplete Windows process snapshot"),
            (PermissionError("Access is denied"), b"Access is denied"),
        ):
            with self.subTest(after=after):
                self.process.poll.side_effect = [None, 1]
                self.log.seek(0)
                self.log.truncate()
                with self.assertRaises((subprocess.CalledProcessError, ValueError, PermissionError)):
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
        with self.assertRaisesRegex(RuntimeError, "verification timed out"):
            self.terminate(0, self.SUCCESS, {5548: (3636, 300)})
        self.assertEqual(self.elapsed, 5)
        self.assertIn(b"alive=[5548]", self.log.getvalue())

    def test_handle_timeout_cannot_pass_even_if_a_snapshot_would_show_all_pids_exited(self):
        self.process.wait.side_effect = subprocess.TimeoutExpired("web server", 5)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.terminate(0, self.SUCCESS, {})
        self.assertIn(b"handle wait failed", self.log.getvalue())
        self.assertNotIn(b"exit check", self.log.getvalue())

    def test_handle_wait_and_final_snapshot_share_one_deadline(self):
        def signal_handle(*, timeout):
            self.advance_clock(timeout)
            return 1

        self.process.wait.side_effect = signal_handle
        with self.assertRaisesRegex(RuntimeError, "verification timed out"):
            self.terminate(0, self.SUCCESS, {})
        self.assertEqual(self.elapsed, 5)
        self.assertNotIn(b"exit check", self.log.getvalue())

    def test_taskkill_timeout_remains_a_failure_after_exit_check(self):
        with patch.object(run.os, "getpid", return_value=self.RUNNER_PID), \
             patch.object(run, "WindowsProcesses", return_value=self.snapshots(self.BEFORE, {})), \
             patch.object(run.subprocess, "run", side_effect=subprocess.TimeoutExpired("taskkill", 10)):
            with self.assertRaises(subprocess.TimeoutExpired):
                run.terminate_windows_tree(self.process, self.env, self.log)
        self.assertIn(b"exited=[3636, 5548, 6820]", self.log.getvalue())

    def test_identity_check_failure_only_cleans_up_the_owned_root(self):
        for created in (0, 99):
            with self.subTest(created=created):
                self.process.reset_mock()
                self.process.poll.return_value = None
                self.process.poll.side_effect = None
                native = self.snapshots({6820: (self.RUNNER_PID, 100), 3636: (6820, created)}, {})
                with patch.object(run.os, "getpid", return_value=self.RUNNER_PID), \
                     patch.object(run, "WindowsProcesses", return_value=native), \
                     patch.object(run.subprocess, "run") as taskkill:
                    with self.assertRaisesRegex(ValueError, "ancestry"):
                        run.terminate_windows_tree(self.process, self.env, self.log)
                taskkill.assert_not_called()
                self.process.kill.assert_called_once_with()
                self.process.wait.assert_called_once_with(timeout=5)

    @unittest.skipUnless(os.name == "nt", "requires Win32 process APIs and taskkill")
    def test_real_windows_tree_preserves_unrelated_process(self):
        wait_for_eof = "import sys; sys.stdin.buffer.read()"
        root_program = """
import subprocess
import sys
from pathlib import Path

with subprocess.Popen([sys.executable, "-c", sys.argv[2]], stdin=subprocess.PIPE) as child:
    ready = Path(sys.argv[1])
    pending = ready.with_suffix(".tmp")
    pending.write_text(str(child.pid), encoding="ascii")
    pending.rename(ready)
    sys.stdin.buffer.read()
    child.stdin.close()
"""
        with tempfile.TemporaryDirectory() as scratch:
            ready = Path(scratch) / "child.pid"
            with subprocess.Popen([sys.executable, "-c", wait_for_eof], stdin=subprocess.PIPE) as sibling, \
                 subprocess.Popen([sys.executable, "-c", root_program, str(ready), wait_for_eof],
                                  stdin=subprocess.PIPE) as process:
                try:
                    deadline = time.monotonic() + 5
                    while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(ready.exists(), "Windows cleanup fixture did not start")
                    child_pid = int(ready.read_text(encoding="ascii"))
                    native = run.WindowsProcesses()
                    started = time.monotonic()
                    parents = native.parents()
                    tree = run.windows_tree_identities(parents, process.pid, native.creation_time)
                    self.assertLess(time.monotonic() - started, 5)
                    self.assertEqual(set(tree), {process.pid, child_pid})
                    self.assertGreaterEqual(tree[child_pid], tree[process.pid])
                    self.assertGreater(tree[process.pid], 0)
                    sibling_creation = native.creation_time(sibling.pid)
                    self.assertGreater(sibling_creation, 0)
                    with patch.object(run.subprocess, "run", wraps=subprocess.run) as command:
                        run.terminate_windows_tree(process, {"SYSTEMROOT": os.environ["SYSTEMROOT"]}, self.log)
                    command.assert_called_once()
                    self.assertEqual(Path(command.call_args.args[0][0]).name.lower(), "taskkill.exe")
                    process.wait(timeout=5)
                    self.assertIn(f"exited={sorted(tree)}".encode(), self.log.getvalue())
                    self.assertIn(f"{child_pid}: {tree[child_pid]}".encode(), self.log.getvalue())
                    self.assertIsNone(sibling.poll())
                    self.assertEqual(native.creation_time(sibling.pid), sibling_creation)
                finally:
                    process.stdin.close()
                    sibling.stdin.close()
                    for fixture in (process, sibling):
                        try:
                            fixture.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            fixture.kill()
                            fixture.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
