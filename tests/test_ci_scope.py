import ast
import functools
import importlib.util
import os
import re
import shutil
import subprocess
import unittest
from fnmatch import fnmatchcase
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_scope", ROOT / ".github/scripts/ci_scope.py")
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)
WORKFLOW = (ROOT / ".github/workflows/document-objects.yml").read_text(encoding="utf-8")
RELEASE_WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
HANGUL_CACHE_WORKFLOW = (ROOT / ".github/workflows/macos-hangul-worker-cache.yml").read_text(encoding="utf-8")
OFFICE_RUNNER = (ROOT / ".github/ci/run_office_tests.sh").read_text(encoding="utf-8")


def office_suite_commands():
    """Map each case arm of run_office_tests.sh to its unittest invocations."""
    arms, current = {}, None
    for line in OFFICE_RUNNER.splitlines():
        label = re.match(r"^  ([a-z-]+)\)", line)
        if label:
            current = label.group(1)
            arms[current] = []
        launch = re.search(r'\b(?:product_check \S+|isolated_check) (.+)$', line)
        if current and launch:
            command = launch[1].rstrip(" \\")
            arms[current].append(command.split("||")[0].strip())
        elif current and arms[current] and line.strip().startswith(("-k ", "qa.engine_contracts.")):
            arms[current][-1] += " " + line.split("||")[0].strip().rstrip(" \\")
    return arms


def workflow_step_script(workflow, step_name):
    lines = workflow.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {step_name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line[indent:])
    return "\n".join(body) + "\n"


class CIScopeTests(unittest.TestCase):
    def test_changed_areas_select_their_checks(self):
        for paths, checks in (
            ({"README.md", "docs/browser-viewport.md"}, set()),
            ({"src/gitdoc/entrypoints/web/templates/viewer.html", "src/gitdoc/entrypoints/web/static/app.css"}, {"browser"}),
            ({"app.py"}, {"browser"}),
            (set(scope.BROWSER_IMAGE_ONLY_FILES), {"browser"}),
            ({"apps/desktop/native/src/screen.rs"}, {"desktop"}),
            ({"engines/pdf-tools/src/main.rs"}, {"native_pdf"}),
            ({"apps/local-web/src/main.rs"}, {"browser"}),
            ({"desktop/bug_report.py"}, {"core"}),
            ({"desktop/hangul_cells.py"}, {"hangul"}),
            ({"tests/test_docx_tracked_changes.py"}, {"office"}),
            ({"tests/test_document_read_boundaries.py"}, {"pdf", "office"}),
            ({"tests/test_legacy_ppt.py"}, {"office"}),
            ({"tests/test_paged_editor_rendering.py"}, {"office", "native_pdf"}),
            ({"desktop/document_objects.py"}, {"office", "hangul"}),
            ({"pdf_objects.py"}, {"pdf", "native_pdf"}),
            ({"requirements.txt"}, set(scope.CHECKS)),
            ({"store.py"}, set(scope.CHECKS)),
            ({"mcp_server.py"}, set(scope.CHECKS)),
            ({"dev/langgraph/langgraph.json"}, {"graph"}),
            ({"dev/langgraph/project.toml"}, {"graph"}),
            ({"apps/desktop/native/src/updates.rs", "desktop/update_windows.py", "tests/test_desktop_updates.py"}, set()),
            ({".github/workflows/document-objects.yml"}, set(scope.CHECKS)),
            ({"src/gitdoc/entrypoints/web/static/viewer.js", "apps/desktop/native/src/screen.rs"}, {"browser", "desktop"}),
            ({"new-shared-tool.sh"}, set(scope.CHECKS)),
            (None, set(scope.CHECKS)),
        ):
            with self.subTest(paths=paths):
                self.assertEqual({key for key, enabled in scope.select(paths).items() if enabled}, checks)

    def test_engine_inputs_select_isolated_contracts(self):
        workflow = (ROOT / ".github/workflows/engine-contracts.yml").read_text(encoding="utf-8")
        fixtures = (
            "engines/version-reader/Cargo.lock",
            "engines/hangul-native/src/adapters/draft.rs",
            "packaging/bundle-rhwp.py",
            ".github/actions/macos-hangul-worker/action.yml",
            ".github/scripts/install_converter_packages.sh",
            "src/gitdoc/adapters/storage/sqlite_repository.py",
            "src/gitdoc/adapters/documents/rhwp.py",
            "apps/desktop/native/src/bridge.rs",
            "hub/sqlite-d1.mjs",
            "qa/engine_contracts/sqlite-v1.json",
            "qa/engine_contracts/rhwp-v1.json",
            "src/gitdoc/adapters/documents/structure_pdf.py",
            "qa/engine_contracts/pdf-decoder-v1.json",
            "qa/engine_contracts/office-converter-v1.json",
            "qa/engine_contracts/pdf-raster-v1.json",
        )
        for event in ("pull_request", "push"):
            block = re.search(rf"^  {event}:\n((?:    .+\n)+)", workflow, re.MULTILINE)
            self.assertIsNotNone(block, event)
            patterns = re.findall(r"^      - '([^']+)'$", block[1], re.MULTILINE)
            for path in fixtures:
                with self.subTest(event=event, path=path):
                    self.assertTrue(any(fnmatchcase(path, pattern) for pattern in patterns))
            self.assertFalse(any(fnmatchcase("dev/langgraph/project.toml", pattern) for pattern in patterns))
        self.assertIn("qa.engine_contracts.test_sqlite", workflow_step_script(
            workflow, "Run the SQLite reference, mutation and guard probes"))
        self.assertIn("qa.engine_contracts.test_rhwp", workflow_step_script(workflow, "Run the pinned rhwp contract"))
        self.assertIn("qa.engine_contracts.test_pdf_decoder", workflow_step_script(
            workflow, "Run the PDF decoder child contract against its product double"))
        self.assertIn("${{ runner.temp }}/pdf-decoder-contract.log", workflow)
        office = workflow_step_script(workflow, "Run the LibreOffice converter contract and isolated Office regressions")
        self.assertNotIn("product_tests", office)
        self.assertIn('PYTHONPATH="$PWD/tests"', office)
        for module in sorted((ROOT / "qa/engine_contracts/office_regressions").glob("test_*.py")):
            with self.subTest(module=module.stem):
                self.assertIn(f"qa.engine_contracts.office_regressions.{module.stem}", office)
        for engine, double_test in (("SQLite", "test_revision_port_contract.py"),
                                    ("rhwp", "test_hangul_port_contract.py")):
            with self.subTest(engine=engine):
                key = engine.lower()
                double = workflow_step_script(workflow, f"Run the guarded {engine} contract double")
                self.assertIn("-m qa.engine_contracts.product_tests", double)
                self.assertIn(double_test, double)
                self.assertIn(f'--evidence "$RUNNER_TEMP/{key}-double-audit.json"', double)
                for artifact in ("reference.jsonl", "reference.log", "double.jsonl", "double-audit.json"):
                    self.assertIn(f"${{{{ runner.temp }}}}/{key}-{artifact}", workflow)
        self.assertLess(workflow.index("- name: Run the guarded rhwp contract double"),
                        workflow.index("name: Prepare the pinned rhwp"))
        windows_probe = workflow.split("  windows-guard:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("runs-on: windows-latest", windows_probe)
        self.assertIn("-m unittest qa.engine_contracts.test_product_guard", windows_probe)

    def test_format_replay_uses_a_prebuilt_pdf_editor(self):
        workflow = (ROOT / ".github/workflows/engine-contracts.yml").read_text(encoding="utf-8")
        job = workflow.split("  rhwp:\n", 1)[1].split("\n  measure_product:", 1)[0]
        build_step = "Build the PDF editor for the format replay"
        replay_step = "Replay physical format conversions on synthetic files"
        build = workflow_step_script(job, build_step)
        self.assertIn("cargo build --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-pdf", build)
        self.assertIn('--target-dir "$RUNNER_TEMP/pdf-editor"', build)
        replay = workflow_step_script(job, replay_step)
        self.assertIn('export DOCVERS_PDF_EDITOR="$RUNNER_TEMP/pdf-editor/debug/gitdoc-pdf"', replay)
        self.assertIn("qa.engine_contracts.format_regressions.test_format_replay", replay)
        self.assertLess(job.index(f"- name: {build_step}"), job.index(f"- name: {replay_step}"))

    def test_every_python_product_check_runs_under_the_guard(self):
        workflow = (ROOT / ".github/workflows/engine-contracts.yml").read_text(encoding="utf-8")
        job = workflow.split("\n  product-guard:\n", 1)[1]
        self.assertNotIn("\n    if:", job)
        self.assertEqual(workflow.count("      - 'tests/**'\n"), 2)
        self.assertEqual(workflow.count("      - 'qa/perf/*.py'\n"), 2)
        command = workflow_step_script(job, "Run every Python product check without external engines")
        self.assertIn("set -o pipefail", command)
        self.assertIn("-m qa.engine_contracts.product_tests", command)
        # A file or name filter would leave newly added checks outside the guard.
        self.assertIn("-- discover -s tests -v 2>&1", command)
        self.assertIn('--evidence "$RUNNER_TEMP/product-discovery-audit.json"', command)
        self.assertIn("${{ runner.temp }}/product-discovery-audit.json", job)

    def test_native_hangul_adapter_runs_before_tag_installation(self):
        workflow = (ROOT / ".github/workflows/engine-contracts.yml").read_text(encoding="utf-8")
        job = workflow.split("  native-hangul:\n", 1)[1].split("\n  hub-sqlite:", 1)[0]
        self.assertIn("runs-on: macos-15", job)
        self.assertIn("uses: ./.github/actions/macos-hangul-worker", job)
        stage = workflow_step_script(job, "Stage the verified rhwp for the native Hangul contract")
        self.assertIn("packaging/bundle-rhwp.py macos-arm64", stage)
        self.assertIn('"DOCVERS_DB=$RUNNER_TEMP/native-hangul-contract.sqlite3"', stage)
        run = workflow_step_script(job, "Run the isolated native Hangul adapter checks")
        self.assertIn("DOCVERS_REQUIRE_NATIVE_HANGUL=1", run)
        self.assertIn("NativeEntrypointParityTests.test_native_worker_contract", run)
        self.assertIn("qa.engine_contracts.hangul_regressions.test_hangul_native_draft", run)
        self.assertIn("qa.engine_contracts.hangul_regressions.test_hangul_paragraph_roundtrip", run)
        self.assertIn("path: ${{ runner.temp }}/native-hangul-evidence/", job)

    def test_full_product_timing_is_opt_in_and_keeps_separate_evidence(self):
        workflow = (ROOT / ".github/workflows/engine-contracts.yml").read_text(encoding="utf-8")
        dispatch = workflow.split("  workflow_dispatch:\n", 1)[1].split("  pull_request:", 1)[0]
        self.assertIn("measure_product:", dispatch)
        self.assertIn("default: false", dispatch)
        rhwp = workflow.split("  rhwp:\n", 1)[1].split("\n  measure_product:", 1)[0]
        job = workflow.split("  measure_product:\n", 1)[1].split("\n  native-hangul:", 1)[0]
        self.assertIn("if: ${{ github.event_name == 'workflow_dispatch' && inputs.measure_product }}", job)
        self.assertNotIn("needs:", job)
        self.assertNotIn("inputs.measure_product", rhwp)
        self.assertNotIn("product-discovery-timing", rhwp)
        for step in ("setup-python", "install-python-dependencies", "prepare-pinned-rhwp", "install-converters"):
            with self.subTest(step=step):
                self.assertIn(f"- &{step}\n", rhwp)
                self.assertIn(f"- *{step}\n", job)
        self.assertIn("fetch-depth: 0", job)
        timing_step = "Measure full Python product discovery before and after separation"
        timing = job.split(f"      - name: {timing_step}\n", 1)[1].split("      - name:", 1)[0]
        self.assertIn("id: product-timing", timing)
        timing_command = workflow_step_script(job, timing_step)
        self.assertIn("qa/perf/measure_engine_separation.py --prepare-pdf-helper", timing_command)
        self.assertIn('--repeats 9 --output "$evidence/timings.json"', timing_command)
        self.assertIn("if: ${{ always() && steps.product-timing.outcome != 'skipped' }}", job)
        self.assertIn("name: product-discovery-timing", job)
        self.assertIn("path: ${{ runner.temp }}/product-timing/", job)

    def test_graph_project_checks_follow_the_moved_layout(self):
        import tomllib

        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "dev/langgraph/project.toml").read_text())
        checks = {entry["name"]: entry for entry in project["checks"]}
        desktop = checks["Desktop Rust"]
        manifest = desktop["command"][desktop["command"].index("--manifest-path") + 1]
        self.assertEqual(manifest, "apps/desktop/native/Cargo.toml")
        self.assertTrue((root / manifest).is_file())
        self.assertIn("apps/desktop/native/*", desktop["paths"])
        for entry in project["checks"]:
            for pattern in entry["paths"]:
                prefix = pattern.split("*", 1)[0].rstrip("/")
                with self.subTest(check=entry["name"], pattern=pattern):
                    self.assertTrue(not prefix or (root / prefix).exists() or any(root.glob(pattern)))

    def test_release_version_and_package_cache_inputs_follow_the_moved_manifest(self):
        # The former graph release inspector and package cache read the desktop version
        # and Cargo.lock beside the moved manifest; the release workflow now owns that.
        import tomllib

        manifest = ROOT / "apps/desktop/native/Cargo.toml"
        package = tomllib.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(package["package"]["name"], "gitdoc-desktop")
        self.assertRegex(package["package"]["version"], r"^\d+\.\d+\.\d+$")
        self.assertTrue(manifest.with_name("Cargo.lock").is_file())
        self.assertTrue((manifest.parent / "src/main.rs").is_file())
        pdf = next(entry for entry in package["bin"] if entry["name"] == "gitdoc-pdf")
        self.assertTrue((manifest.parent / pdf["path"]).resolve().is_file())
        self.assertFalse((ROOT / "desktop/native/Cargo.toml").exists())
        self.assertNotRegex(RELEASE_WORKFLOW, r"(?<!apps/)desktop/native/Cargo\.toml")
        self.assertGreaterEqual(RELEASE_WORKFLOW.count("apps/desktop/native/Cargo.toml"), 4)

    def test_office_matrix_runs_each_selected_family_in_a_separate_job(self):
        self.assertEqual(scope.document_matrix(["core", "office"], ["word", "slides", "spreadsheet"]), {
            "include": [
                {"suite": "core", "group": "", "cache_writer": False},
                {"suite": "office", "group": "word-objects-tables-shapes", "cache_writer": True},
                {"suite": "office", "group": "word-objects-bridge", "cache_writer": False},
                {"suite": "office", "group": "word-docx", "cache_writer": False},
                {"suite": "office", "group": "word-formats", "cache_writer": False},
                {"suite": "office", "group": "word-pixels", "cache_writer": False},
                {"suite": "office", "group": "slides", "cache_writer": False},
                {"suite": "office", "group": "spreadsheet", "cache_writer": False},
            ],
        })
        self.assertEqual(scope.document_matrix([], []), {"include": []})

    def test_office_matrix_keeps_all_word_jobs_in_scope_and_has_one_cache_writer(self):
        word_jobs = (
            "word-objects-tables-shapes", "word-objects-bridge", "word-docx", "word-formats", "word-pixels",
        )
        for paths, expected_jobs in (
            ({"tests/test_docx_tracked_changes.py"}, word_jobs),
            ({"tests/test_office_blocks.py", "desktop/presentation.py"}, (*word_jobs, "slides")),
            ({"desktop/presentation.py"}, ("slides",)),
            ({"workbook.py"}, ("spreadsheet", "shared")),
            ({"tests/test_hangul_cells.py"}, ()),
            ({"desktop/document_objects.py"}, (*word_jobs, "slides", "spreadsheet", "shared")),
            ({"tests/test_document_objects.py"}, (*word_jobs, "slides", "spreadsheet", "shared")),
            ({".github/ci/run_office_tests.sh"}, (*word_jobs, "slides", "spreadsheet", "shared")),
            ({".github/workflows/release.yml"}, (*word_jobs, "slides", "spreadsheet", "shared")),
            (None, (*word_jobs, "slides", "spreadsheet", "shared")),
        ):
            with self.subTest(paths=paths):
                suites = [suite for suite in scope.SUITES if scope.select(paths)[suite]]
                matrix = scope.document_matrix(suites, scope.office_groups(paths))["include"]
                self.assertEqual(tuple(row["group"] for row in matrix if row["suite"] == "office"), expected_jobs)
                self.assertEqual(tuple(row["group"] for row in matrix if row["cache_writer"]), expected_jobs[:1])

    @unittest.skipUnless(shutil.which("bash"), "bash is required to execute the Office runner")
    def test_word_jobs_run_each_former_word_case_exactly_once(self):
        arms = office_suite_commands()
        self.assertEqual(tuple(arm for arm in arms if arm.startswith("word-")), scope.WORD_GROUPS)
        object_groups = [group for group in scope.WORD_GROUPS if group.startswith("word-objects-")]
        self.assertEqual(len(object_groups), 2)
        module = ast.parse((ROOT / "tests/test_document_objects.py").read_text(encoding="utf-8"))
        classes = {node.name: node for node in module.body if isinstance(node, ast.ClassDef)}
        word_class = classes["WordDocumentObjectChecks"]
        sources = [classes[base.id] for base in word_class.bases if isinstance(base, ast.Name)]
        rendering = "qa.engine_contracts.office_regressions.test_word_and_slide_rendering"
        expected_cases = [
            f"{rendering}.WordDocumentObjectTests.{method.name}"
            for cls in [word_class, *sources] for method in cls.body
            if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
        ]
        self.assertEqual(len(expected_cases), 8)
        actual_cases = []
        with TemporaryDirectory() as folder:
            recorder = Path(folder) / "python"
            recorder.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit \"${RECORDER_EXIT:-0}\"\n", encoding="utf-8",
            )
            recorder.chmod(0o700)
            env = {
                **os.environ,
                "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
                "DOCVERS_SOFFICE": str(recorder),
                "GITDOC_ENGINE_AUDIT_DIR": folder,
                "RECORDER_EXIT": "0",
            }
            for group in object_groups:
                with self.subTest(group=group):
                    command = ["bash", ".github/ci/run_office_tests.sh", group]
                    missing_converter = subprocess.run(
                        command, cwd=ROOT, env={**env, "DOCVERS_SOFFICE": str(Path(folder) / "missing")},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(missing_converter.returncode, 1)
                    self.assertIn("requires LibreOffice", missing_converter.stderr)
                    failed_tests = subprocess.run(
                        command, cwd=ROOT, env={**env, "RECORDER_EXIT": "23"}, capture_output=True, text=True,
                    )
                    self.assertEqual(failed_tests.returncode, 23)
                    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=True)
                    arguments = result.stdout.splitlines()
                    # These cases start LibreOffice, so they must not run under the product guard.
                    self.assertEqual(arguments[:4], ["-B", "-m", "unittest", "-v"])
                    cases = arguments[4:]
                    self.assertTrue(cases)
                    actual_cases.extend(cases)
        self.assertCountEqual(actual_cases, expected_cases)

        word = [command for group in scope.WORD_GROUPS if group not in object_groups for command in arms[group]]
        # Keep the separate DOCX, Office formats and rendered pixel checks.
        expected = [
            "discover -s tests -p 'test_docx_*.py' -v",
            "discover -s tests -p 'test_office_*.py' -v",
            "discover -s tests -p test_office_text_edit_style_ranges.py "
            "-k '*WordRangePreservationTests.*rendered_and_reopened' -v",
            "discover -s tests -p test_docx_editor_selection.py "
            "-k test_multiblock_font_and_size_save_and_render_reopened_docx -v",
            f"-v {rendering}.TrackedCanvasTests.test_canvas_records_new_revisions_and_reopens_the_same_docx "
            f"{rendering}.DocxBridgeRendererTests",
            f"-v {rendering}.WordFormattingTests",
        ]
        self.assertCountEqual(word, expected)
        self.assertEqual(len(word), len(set(word)))
        # Rendering checks run only in the pixel job; the remaining Word jobs keep their default conditions.
        pixel_arm = OFFICE_RUNNER.split("word-pixels)", 1)[1].split(";;", 1)[0]
        self.assertIn("DOCVERS_QA_RENDER_WORD=1", pixel_arm)
        self.assertEqual(OFFICE_RUNNER.count("DOCVERS_QA_RENDER_WORD"), 1)
        self.assertIn("exit \"$failed\"", pixel_arm)
        for group in ("slides", "spreadsheet", "shared"):
            self.assertTrue(arms[group])
            self.assertFalse(any("test_docx_" in command or "Word" in command for command in arms[group]))
        self.assertIn("discover -s tests -p test_legacy_ppt.py -v", arms["slides"])
        self.assertIn(f"-v {rendering}.SlideLifecycleRenderingTests", arms["slides"])
        self.assertIn(f"-v {rendering}.BlankRenderingTests", arms["shared"])
        self.assertIn("-v qa.engine_contracts.office_regressions.test_office_formats.RealOfficeConverterContractTests."
                      "test_binary_workbook_reads_saved_values_and_merges", arms["spreadsheet"])

    def test_word_jobs_keep_isolation_unique_artifacts_and_single_cache_writer(self):
        self.assertIn("fail-fast: false", WORKFLOW.split("  document-objects:\n", 1)[1].split("    steps:", 1)[0])
        self.assertIn("name: document-objects (${{ matrix.group || matrix.suite }})", WORKFLOW)
        self.assertIn("docker run --rm --network none", WORKFLOW.split("id: office-regression", 1)[1].split("- name:", 1)[0])
        self.assertIn("name: document-text-pixels-${{ matrix.group || matrix.suite }}-${{ github.sha }}", WORKFLOW)
        self.assertIn("name: converter-install-office-${{ matrix.group }}", WORKFLOW)
        writers = [line for line in WORKFLOW.splitlines() if "matrix.cache_writer" in line]
        self.assertEqual(len(writers), 2)
        self.assertTrue(all("refs/heads/main" in line and "cache-hit != 'true'" in line for line in writers))
        self.assertEqual(WORKFLOW.count("uses: actions/cache/restore@v4"), 2)
        completion = WORKFLOW.split("id: word-complete", 1)[1].split("run: |", 1)[0]
        self.assertIn("steps.office-regression.outcome == 'success'", completion)
        for group in scope.WORD_GROUPS:
            key = group.replace("-", "_")
            self.assertIn(f"{key}: ${{{{ steps.word-complete.outputs.{key} }}}}", WORKFLOW)
            self.assertIn(f"${{{{ needs.document-objects.outputs.{key} }}}}", WORKFLOW)
            self.assertIn(f'"${{{key.upper()}:-skipped}}" {group}', WORKFLOW)

    @unittest.skipUnless(shutil.which("bash"), "bash is required to execute the merge gate")
    def test_required_gate_blocks_a_failed_or_missing_word_job(self):
        script = workflow_step_script(WORKFLOW, "Verify every selected regression")
        completion = workflow_step_script(WORKFLOW, "Record successful Word group completion")
        word_results = {}
        with TemporaryDirectory() as folder:
            for group in scope.WORD_GROUPS:
                with self.subTest(group=group):
                    output = Path(folder) / group
                    subprocess.run(
                        ["bash", "-e", "-c", completion], check=True,
                        env={**os.environ, "OFFICE_GROUP": group, "GITHUB_OUTPUT": str(output)},
                    )
                    key, value = output.read_text(encoding="utf-8").strip().split("=")
                    self.assertEqual((key, value), (group.replace("-", "_"), "success"))
                    word_results[key.upper()] = value
        word_keys = list(word_results)
        passing = {
            "SCOPE_RESULT": "success", "ENGINE": "true", "ENGINE_RESULT": "success", "WORD": "true",
            "RELEASE_CATALOG_RESULT": "success", "WINDOWS_QA_RESULT": "success",
            **word_results,
            "DESKTOP": "false", "DESKTOP_RESULT": "skipped", "BROWSER": "false", "BROWSER_RESULT": "skipped",
            "GRAPH": "false", "GRAPH_RESULT": "skipped",
        }

        def gate(**changes):
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **passing, **changes}
            return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)

        self.assertEqual(gate().returncode, 0, gate().stderr)
        self.assertEqual(gate(WORD="false", **dict.fromkeys(word_keys, "")).returncode, 0)
        for setting in ("RELEASE_CATALOG_RESULT", "WINDOWS_QA_RESULT"):
            with self.subTest(setting=setting):
                self.assertNotEqual(gate(**{setting: "failure"}).returncode, 0)
                self.assertNotEqual(gate(**{setting: "skipped"}).returncode, 0)
        for key, group in zip(word_keys, scope.WORD_GROUPS):
            with self.subTest(group=group, case="failed"):
                result = gate(ENGINE_RESULT="failure", **{key: ""})
                self.assertNotEqual(result.returncode, 0)
                result = gate(**{key: "failure"})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{group} expected=true result=failure", result.stderr)
            with self.subTest(group=group, case="missing"):
                # The matrix may succeed overall while one selected Word job never reported completion.
                result = gate(**{key: ""})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{group} expected=true result=skipped", result.stderr)
            with self.subTest(group=group, case="unexpected"):
                unexpected = {**dict.fromkeys(word_keys, ""), key: "success"}
                self.assertNotEqual(gate(WORD="false", **unexpected).returncode, 0)

    def test_release_packages_are_tag_only_and_prs_keep_read_only_checks(self):
        self.assertEqual(RELEASE_WORKFLOW.split("\non:\n", 1)[1].split("\npermissions:", 1)[0].strip(),
                         'push:\n    tags: ["v*"]')
        for workflow in (RELEASE_WORKFLOW, WORKFLOW):
            self.assertEqual(workflow.split("\npermissions:\n", 1)[1].split("\njobs:", 1)[0].strip(),
                             "contents: read")
        self.assertNotIn("installed_qa_rehearsal", RELEASE_WORKFLOW)
        self.assertIn("uses: ./.github/workflows/desktop-updates.yml", RELEASE_WORKFLOW)
        self.assertIn("needs: [macos, windows]\n", RELEASE_WORKFLOW)
        self.assertIn("needs: [macos, windows, desktop-updates, installed-qa]", RELEASE_WORKFLOW)
        self.assertIn('test "$UPDATER_RESULT" = success', RELEASE_WORKFLOW)
        self.assertIn("python qa/release/verify.py --mode candidate", RELEASE_WORKFLOW)
        self.assertIn("\n  pull_request:\n", WORKFLOW)
        self.assertIn('sh -n "$script"', WORKFLOW)
        self.assertIn("System.Management.Automation.Language.Parser]::ParseFile", WORKFLOW)

    @unittest.skipUnless(shutil.which("bash"), "bash is required to execute the release gate")
    def test_release_gate_requires_all_tag_jobs_and_package_identities(self):
        script = workflow_step_script(
            RELEASE_WORKFLOW, "Require both package builds, both QA jobs and the candidate updater regression",
        )
        passing = {
            **dict.fromkeys(("MACOS_RESULT", "WINDOWS_RESULT", "UPDATER_RESULT", "QA_RESULT"), "success"),
            "MACOS_ID": "123",
            "WINDOWS_ID": "456",
        }

        def gate(**changes):
            result = subprocess.run(
                ["bash", "-c", script], env={**passing, **changes}, capture_output=True, text=True,
            )
            return result.returncode

        self.assertEqual(gate(), 0)
        for key in passing:
            with self.subTest(missing=key):
                self.assertNotEqual(gate(**{key: ""}), 0)
            if key.endswith("_RESULT"):
                with self.subTest(failed=key):
                    self.assertNotEqual(gate(**{key: "failure"}), 0)

    def test_main_and_manual_hangul_cache_warming_share_the_release_worker(self):
        action = "uses: ./.github/actions/macos-hangul-worker"
        self.assertIn(action, RELEASE_WORKFLOW)
        self.assertIn(action, HANGUL_CACHE_WORKFLOW)
        self.assertIn("GITDOC_HANGUL_WORKER_DIR:", RELEASE_WORKFLOW)
        events = HANGUL_CACHE_WORKFLOW.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(re.findall(r"^  ([a-z_]+):", events, re.MULTILINE), ["push", "workflow_dispatch"])
        self.assertIn("branches: [main]", events)
        self.assertIn("if: github.ref == 'refs/heads/main'", HANGUL_CACHE_WORKFLOW)
        jobs = HANGUL_CACHE_WORKFLOW.split("\njobs:\n", 1)[1]
        self.assertEqual(re.findall(r"^  ([a-z-]+):", jobs, re.MULTILINE), ["warm-hangul-worker"])
        self.assertEqual(re.findall(r"^      - uses: (.+)$", jobs, re.MULTILINE), [
            "actions/checkout@v4", "./.github/actions/macos-hangul-worker",
        ])

    def test_office_groups_preserve_shared_consumers(self):
        for paths, expected in (
            ({"desktop/presentation.py"}, ("slides",)),
            ({"tests/test_legacy_ppt.py"}, ("slides",)),
            ({"tests/test_paged_editor_rendering.py"}, ("word",)),
            ({"tests/test_document_read_boundaries.py"}, scope.OFFICE_GROUPS),
            ({"tests/test_docx_tracked_changes.py", "desktop/presentation.py", "README.md"}, ("word", "slides")),
            ({"workbook.py", "src/gitdoc/entrypoints/web/static/viewer.js"}, ("spreadsheet", "shared")),
            ({"tests/test_hangul_cells.py"}, ()),
            ({"pdf_text_edit.py"}, ()),
            ({"desktop/document_objects.py", "desktop/presentation.py"}, scope.OFFICE_GROUPS),
            ({"editing.py"}, scope.OFFICE_GROUPS),
            ({"desktop/bridge.py"}, scope.OFFICE_GROUPS),
            (None, scope.OFFICE_GROUPS),
        ):
            with self.subTest(paths=paths):
                self.assertEqual(scope.office_groups(paths), expected)

    def test_pull_request_uses_merge_base_and_push_uses_before_range(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()

            def commit(name):
                (root / name).write_text(name)
                git("add", name)
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")

            git("init", "-q")
            git("config", "user.name", "GitDoc CI fixture")
            git("config", "user.email", "ci@example.invalid")
            base = commit("baseline.md")
            changed_main = commit("concurrent main change.py")
            git("checkout", "-q", "--detach", base)
            intermediate = commit("removed by rename.md")
            git("mv", "removed by rename.md", "renamed.md")
            git("commit", "-qm", "rename")
            head = git("rev-parse", "HEAD")
            run = functools.partial(subprocess.check_output, cwd=root)
            with patch.object(scope.subprocess, "check_output", side_effect=run):
                pr = {"pull_request": {"base": {"sha": changed_main}, "head": {"sha": head}}}
                self.assertEqual(scope.changed_paths("pull_request", pr), ["renamed.md"])
                push = {"before": intermediate, "after": head}
                self.assertCountEqual(scope.changed_paths("push", push), ["removed by rename.md", "renamed.md"])
                self.assertIsNone(scope.changed_paths("push", {"before": "1" * 40, "after": head}))

    def test_invalid_events_request_conservative_fallback(self):
        self.assertIsNone(scope.changed_paths("push", {"before": "0" * 40, "after": "1" * 40}))
        self.assertIsNone(scope.changed_paths("pull_request", {}))
        self.assertIsNone(scope.changed_paths("workflow_dispatch", {}))
