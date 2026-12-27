"""Run product checks with audited Python and registered native entry points."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ENGINE_COMMANDS = ("rhwp", "gitdoc-hangul-native", "sqlite3", "gitdoc-version-reader")
GUARD_ENVIRONMENT_KEYS = ("PYTHONPATH", "GITDOC_PRODUCT_ENGINE_AUDIT", "GITDOC_PRODUCT_ENGINE_PATH")


def install_command_guards(workspace, log, env):
    directory = workspace / "bin"
    directory.mkdir()
    for engine in ENGINE_COMMANDS:
        if os.name == "nt":
            event = json.dumps({"event": "blocked", "kind": f"path-{engine}", "pid": None})
            (directory / f"{engine}.cmd").write_text(
                f'@echo off\n>>"%GITDOC_PRODUCT_ENGINE_AUDIT%" echo {event}\nexit /b 125\n',
                encoding="ascii",
            )
        else:
            script = directory / engine
            event = '{"event":"blocked","kind":"path-' + engine + '","pid":%s}'
            script.write_text(
                "#!/bin/sh\n"
                f"printf '{event}\\n' \"$$\" >> {shlex.quote(str(log))}\n"
                "exit 125\n",
                encoding="utf-8",
            )
            script.chmod(0o700)
    env["PATH"] = os.pathsep.join((str(directory), env.get("PATH", os.defpath)))


def guarded_environment(workspace):
    guard = Path(__file__).resolve().with_name("guard")
    log = workspace / "engine-audit.jsonl"
    search_path = [str(guard), *filter(None, [os.environ.get("PYTHONPATH")])]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(search_path), GITDOC_PRODUCT_ENGINE_AUDIT=str(log),
               GITDOC_PRODUCT_ENGINE_PATH=os.environ.get("PATH", os.defpath),
               DOCVERS_DB=str(workspace / "product.sqlite3"))
    install_command_guards(workspace, log, env)
    return env, log


def run_unittest():
    import unittest

    class ProductResult(unittest.TextTestResult):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.current_test = None
            self.skipped_tests = 0

        def startTest(self, test):
            self.current_test = test
            super().startTest(test)

        def stopTest(self, test):
            self.current_test = None
            super().stopTest(test)

        def addSkip(self, test, reason):
            # A skipped subtest does not imply the entire test was skipped.
            if test is self.current_test:
                self.skipped_tests += 1
            super().addSkip(test, reason)

    class ProductRunner(unittest.TextTestRunner):
        resultclass = ProductResult

    program = unittest.main(module=None, exit=False, testRunner=ProductRunner)
    if not program.result.testsRun:
        print("GitDoc product checks collected no tests", file=sys.stderr)
        return 1
    if program.result.skipped_tests == program.result.testsRun:
        print("GitDoc product checks skipped every collected test", file=sys.stderr)
        return 1
    return int(not program.result.wasSuccessful())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--command", action="store_true", help="run an outer harness with a guarded Python child")
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    arguments = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
    if args.command and not arguments:
        parser.error("--command requires a command")
    if args.command:
        # Audit the outer launch too. A native executable passed by absolute path
        # never goes through the PATH guards.
        command = [sys.executable, "-B", "-c", "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))",
                   *arguments]
    else:
        command = [sys.executable, "-B", "-c",
                   "from qa.engine_contracts.product_tests import run_unittest; raise SystemExit(run_unittest())",
                   *arguments]
    with tempfile.TemporaryDirectory(prefix="gitdoc-test-audit-") as tmp:
        workspace = Path(tmp)
        env, log = guarded_environment(workspace)
        proc = subprocess.Popen(command, env=env)
        code = proc.wait()
        events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    active_pids = {event["pid"] for event in events if event["event"] == "active"}
    # A guarded launcher alone is insufficient evidence for a child test harness.
    activated = proc.pid in active_pids and (not args.command or len(active_pids) > 1)
    blocked = [event for event in events if event["event"] == "blocked"]
    exit_field = "command_exit" if args.command else "unittest_exit"
    evidence = {exit_field: code, "guard_active": activated, "blocked_attempts": len(blocked), "events": events}
    if args.evidence:
        args.evidence.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"GitDoc product guard active={activated} blocked_attempts={len(blocked)}", file=sys.stderr)
    return 1 if code or blocked or not activated else 0


if __name__ == "__main__":
    sys.exit(main())
