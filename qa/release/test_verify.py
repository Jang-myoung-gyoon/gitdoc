from copy import deepcopy
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from verify import CATALOG, expected_build, read_json, required_cases, sha256, verify_report, write_json


class ReportTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="gitdoc-qa-contract-")
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.now = datetime(2026, 12, 3, tzinfo=UTC)
        self.catalog = read_json(CATALOG)
        self.package = self.folder / "GitDoc-0.1.9-macos-arm64.dmg"
        self.package.write_bytes(b"verifier test fixture, deliberately not an installer")
        self.workflow = {
            "repository": "test/gitdoc",
            "workflow_ref": "test/gitdoc/.github/workflows/release.yml@refs/tags/v0.1.9",
            "workflow_sha": "1" * 40, "commit": "1" * 40, "run_id": "7", "run_attempt": "2",
        }
        self.build = expected_build("macos", "candidate", "0.1.9", self.package, "8", self.workflow)
        self.report = self.fixture_report(self.build)

    def fixture_report(self, build):
        by_id = {case["id"]: case for case in self.catalog["cases"]}
        cases = []
        for case in sorted(required_cases(self.catalog, build["target"])):
            evidence = []
            for allowed in by_id[case]["pass_evidence_suffixes"]:
                path = self.folder / f"contract-{case}{allowed[0]}"
                path.write_text("Synthetic verifier fixture, not installed execution.\n", encoding="utf-8")
                evidence.append({"path": path.name, "sha256": sha256(path)})
            cases.append({
                "case_id": case, **{key: build[key] for key in ("target", "commit", "version", "package_sha256")},
                "status": "pass", "failure_kind": None, "observed": "Verifier fixture observation",
                "recorded_at": self.timestamp(self.now), "evidence": evidence,
            })
        return {"schema_version": 1, "build": build.copy(), "cases": cases}

    @staticmethod
    def timestamp(moment):
        return moment.isoformat().replace("+00:00", "Z")

    def verify(self, report=None, build=None):
        path = self.folder / "report.json"
        write_json(path, self.report if report is None else report)
        verify_report(self.build if build is None else build, path, self.catalog, now=self.now)

    def test_complete_current_report(self):
        self.verify()

    def test_negative_fixture_blocks_release_gate(self):
        blocked = read_json(CATALOG.with_name("fixtures") / "blocked-case.json")
        self.report["cases"][0].update(blocked)
        with self.assertRaisesRegex(ValueError, r"blocked \(environment\).*Deliberate negative fixture"):
            self.verify()

    def test_failed_missing_duplicate_stale_or_mismatched_case_blocks_gate(self):
        changes = (
            ("fail", {"status": "fail", "failure_kind": "product"}, "fail"),
            ("stale", {"recorded_at": self.timestamp(self.now - timedelta(days=2))}, "stale"),
            ("platform", {"target": "windows"}, "target"),
            ("commit", {"commit": "2" * 40}, "commit"),
            ("version", {"version": "0.1.8"}, "version"),
            ("hash", {"package_sha256": "3" * 64}, "package_sha256"),
            ("missing evidence", {"evidence": []}, "evidence"),
            ("escaped evidence", {"evidence": [{"path": "../secret", "sha256": "x"}]}, "unsafe"),
            ("changed evidence", {"evidence": [{**self.report["cases"][0]["evidence"][0], "sha256": "x"}]}, "digest"),
            ("missing screenshot", {"evidence": self.report["cases"][0]["evidence"][1:]}, "evidence type"),
        )
        for scenario, changeset, error in changes:
            with self.subTest(scenario=scenario), self.assertRaisesRegex(ValueError, error):
                report = deepcopy(self.report)
                report["cases"][0].update(changeset)
                self.verify(report)
        with self.assertRaisesRegex(ValueError, "missing required"):
            self.verify({**self.report, "cases": self.report["cases"][1:]})
        with self.assertRaisesRegex(ValueError, "duplicate required"):
            self.verify({**self.report, "cases": [*self.report["cases"], self.report["cases"][0]]})

    def test_workflow_and_artifact_identity(self):
        for field, value in (("run_attempt", "3"), ("artifact_id", "9"), ("run_id", "37"),
                             ("workflow_sha", "4" * 40), ("mode", "rehearsal"), ("signing", "ad-hoc")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "build identity"):
                self.verify(build={**self.build, field: value})
        self.package.write_bytes(b"changed installer")
        with self.assertRaisesRegex(ValueError, "build identity"):
            self.verify(build=expected_build("macos", "candidate", "0.1.9", self.package, "8", self.workflow))

    def test_duplicate_json_members_are_rejected(self):
        path = self.folder / "duplicate.json"
        path.write_text('{"status":"blocked","status":"pass"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON member"):
            read_json(path)

    def test_gate_command_exits_nonzero_for_the_deliberately_blocked_platform(self):
        self.now = datetime.now(UTC)
        packages = {"macos": self.package, "windows": self.folder / "GitDoc-0.1.9-windows-x64-setup.exe"}
        packages["windows"].write_bytes(b"Windows verifier fixture, not an executable")
        args = [sys.executable, "-B", str(CATALOG.with_name("verify.py")),
                "--mode", "candidate", "--version", "0.1.9"]
        for target, package in packages.items():
            build = expected_build(target, "candidate", "0.1.9", package, "8", self.workflow)
            receipt = self.folder / f"{target}-build.json"
            report_path = self.folder / f"{target}-report.json"
            write_json(receipt, build)
            report = self.fixture_report(build)
            if target == "windows":
                report["cases"][0].update(read_json(CATALOG.with_name("fixtures") / "blocked-case.json"))
            write_json(report_path, report)
            args.extend([f"--{target}-package", str(package), f"--{target}-artifact-id", "8",
                         f"--{target}-build", str(receipt), f"--{target}-report", str(report_path)])
        env = {**os.environ, **{f"GITHUB_{key.upper()}": value for key, value in self.workflow.items()},
               "GITHUB_SHA": self.workflow["commit"]}
        failed = subprocess.run(args, env=env, capture_output=True, text=True, check=False, timeout=10)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertIn("windows: desktop.docx.selection-save-reopen: blocked (environment)", failed.stderr)
        self.assertNotIn("macos:", failed.stderr)
