"""Exercise printing through the installed web viewer using synthetic files."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from run import (
    BrowserBlocked, HERE, check_preview_host, digest, isolated_env, preview_env, terminate_windows_tree,
    require, web_server, write_json,
)


CASE = "web.viewer.print"
TESTS = HERE.parents[2] / "tests"
SEED = """
import json
from pathlib import Path
import sys

engine, tests, job = map(Path, sys.argv[1:])
sys.path[:0] = [str(engine), str(tests)]
from browser_scroll_fixtures import installed_print_fixtures
from browser_viewer import STORE_ID

print(json.dumps({"workspace": STORE_ID, **installed_print_fixtures(job)}))
"""
OUTPUTS = [f"{label}-{mode}.pdf"
           for label in ("switch-b-viewer", "pdf-b-viewer", "hwp-b-viewer", "xlsx-b-viewer",
                         "pdf-a-comparison", "pdf-b-comparison")
           for mode in ("original", "chromium", "print-dialog")]
SCROLL_RESULT = "hwp-comparison-scroll.json"


def check_outputs(directory):
    for name in (*OUTPUTS, SCROLL_RESULT):
        evidence = directory / name
        require(evidence.is_file() and evidence.stat().st_size > 0, f"Missing verified output: {name}")


def exercise(args, python, engine, directory, log):
    if args.browser_setup_error or not args.node:
        raise BrowserBlocked("browser_provisioning", args.browser_setup_error or "Node.js was not found")
    with TemporaryDirectory(prefix="gitdoc-installed-print-") as work:
        scratch = Path(work).resolve()
        env = preview_env(args, isolated_env(scratch, scratch / "documents.sqlite3"))
        if blocker := check_preview_host(python, engine, env, directory):
            raise BrowserBlocked("converter_unavailable", blocker)
        result = subprocess.run([str(python), "-E", "-s", "-B", "-c", SEED, str(engine), str(TESTS), str(scratch)],
                                cwd=scratch, env=env, stdout=subprocess.PIPE, stderr=log, timeout=60, check=True)
        config = json.loads(result.stdout)
        with web_server(python, engine, env, directory, config["workspace"]) as origin:
            manifest = scratch / "installed-print.json"
            write_json(manifest, dict(config, origin=origin))
            env.update(PYTHON=str(python), GITDOC_PRINT_ENGINE=str(engine),
                       PLAYWRIGHT_BROWSERS_PATH=str(args.browser_cache.resolve()))
            if args.node_path:
                env["NODE_PATH"] = str(args.node_path.resolve(strict=True))
            command = [str(args.node), str(TESTS / "test_browser_scroll.cjs"),
                       "--installed-print", str(manifest), str(directory)]
            with subprocess.Popen(command, cwd=scratch, env=env, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT) as process:
                try:
                    exit_code = process.wait(timeout=240)
                finally:
                    if process.poll() is None:
                        if os.name == "nt":
                            terminate_windows_tree(process, env, log)
                        else:
                            process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
            if exit_code:
                raise subprocess.CalledProcessError(exit_code, command[1])
    check_outputs(directory)


def installed_print(args, python, engine, build, output):
    directory = output / "print-driver"
    directory.mkdir()
    log_path = directory / "print.log"
    with log_path.open("wb") as log:
        try:
            require(digest(args.package) == build["package_sha256"], "Candidate installer SHA-256 differs")
            exercise(args, python, engine, directory, log)
        except (BrowserBlocked, OSError, subprocess.TimeoutExpired) as error:
            status, kind, observed = "blocked", "environment", str(error)
        except (ValueError, KeyError, subprocess.CalledProcessError) as error:
            status, kind, observed = "fail", "product", str(error)
        else:
            status, kind = "pass", None
            observed = ("The installed viewer printed the chosen versions in Chromium and downloaded the original-size PDFs. "
                        "The PDF, HWP and XLSX print dialog responses matched on page count, text and paper bounds, "
                        "and the HWP comparison scrolled through every page. See print.log for output checks. Safari system-dialog measurements use the Safari QA cases.")
        log.write(f"\n{observed}\n".encode("utf-8"))
    files = sorted(file for file in directory.iterdir() if file.is_file() and file.stat().st_size > 0)
    return dict(case_id=CASE, **{key: build[key] for key in ("target", "commit", "version", "package_sha256")},
                status=status, failure_kind=kind, observed=observed,
                recorded_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                evidence=[{"path": file.relative_to(output).as_posix(), "sha256": digest(file)} for file in files])
