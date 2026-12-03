"""Targeted checks for evidence and storage assertions without an interactive desktop."""

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import fixture
import run
import installed
import native
import preview
import store
from native import Control
from verify import verify_evidence


class WindowsWindowTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(native.Windows)
        self.api.log = Mock()
        self.api.last_candidates = None
        self.api.native_windows = Mock(return_value=[
            (40, "GitDoc", False, False), (41, "GitDoc", True, True), (42, "GitDoc", True, False),
        ])
        self.api.owner_pid = Mock(return_value=123)
        self.api.uia_error = RuntimeError
        self.info = SimpleNamespace(handle=42, process_id=123, control_type="Window",
                                    element=SimpleNamespace(CurrentProviderDescription="Fixture provider"))
        self.wrapper = SimpleNamespace(element_info=self.info)
        self.api.window_from_handle = Mock(return_value=self.wrapper)

    def test_connects_uia_by_unique_visible_unowned_fixture_hwnd(self):
        self.assertIs(self.api.window(123), self.wrapper)
        self.api.native_windows.assert_called_once_with(123)
        self.api.window_from_handle.assert_called_once_with(42)
        self.assertIn("Fixture provider", self.api.log.call_args.args[0])

    def test_rejects_ambiguous_windows_without_uia_lookup(self):
        self.api.native_windows.return_value.append((43, "GitDoc", True, False))
        self.assertIsNone(self.api.window(123))
        self.api.window_from_handle.assert_not_called()

    def test_rejects_wrong_provider_pid_and_reused_native_handle(self):
        self.info.process_id = 456
        self.assertIsNone(self.api.window(123))
        self.info.process_id = 123
        self.api.owner_pid.return_value = 456
        self.assertIsNone(self.api.window(123))

    def test_retries_when_uia_cannot_resolve_the_fixture_handle(self):
        self.api.window_from_handle.side_effect = [RuntimeError("provider initializing"), self.wrapper]
        self.assertIsNone(self.api.window(123))
        self.assertIn("RuntimeError", self.api.log.call_args.args[0])
        self.assertIs(self.api.window(123), self.wrapper)

    def test_foreground_must_be_the_verified_hwnd_even_for_the_right_pid(self):
        self.assertIs(self.api.window(123), self.wrapper)
        self.api.user32 = Mock()
        self.api.user32.GetForegroundWindow.return_value = 41
        self.assertFalse(self.api.focused(123))
        self.api.user32.GetForegroundWindow.return_value = 42
        self.assertTrue(self.api.focused(123))


class ConverterSandboxTests(unittest.TestCase):
    def test_macos_requires_network_deny_wrapper_even_when_unavailable(self):
        with patch.object(preview.sys, "platform", "darwin"), patch.object(
            preview.subprocess, "run", side_effect=FileNotFoundError
        ) as spawn:
            with self.assertRaises(preview.PreviewError):
                preview.run_converter(["soffice", "--headless"], Path("/tmp"))
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], [
            "/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)", "soffice", "--headless",
        ])

    def test_macos_office_policy_allows_only_the_profile_socket_bind(self):
        with tempfile.TemporaryDirectory() as folder:
            cwd = Path(folder)
            profile = cwd / "office profile"
            expected_url = profile.resolve().as_uri()
            with patch.object(preview.sys, "platform", "darwin"), patch.object(
                preview.os, "getuid", return_value=501, create=True
            ), patch.object(preview.subprocess, "run") as spawn:
                preview.run_office_converter("soffice", ["--headless"], profile, cwd)
                expected_socket = preview.macos_office_socket(expected_url)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0], [
            "/usr/bin/sandbox-exec", "-D", f"OFFICE_SOCKET={expected_socket}",
            "-p", '(version 1) (allow default) (deny network*)'
            ' (allow network-bind (local unix-socket (path-literal (param "OFFICE_SOCKET"))))',
            "soffice", f"-env:UserInstallation={expected_url}", "--headless",
        ])

    def test_socket_name_uses_libreoffice_unpadded_utf16_digest(self):
        with patch.object(preview.os, "getuid", return_value=501, create=True):
            self.assertEqual(preview.macos_office_socket("file:///private/tmp/profile"),
                             "/private/tmp/OSL_PIPE_501_SingleOfficeIPC_22b386dabc25f78e1d164b34b6b32a")


def docx(*runs):
    output = BytesIO()
    body = "".join(f'<w:r><w:rPr>{bold}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'
                   for text, bold in runs)
    with ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{fixture.W[1:-1]}">'
                         f"<w:body><w:p>{body}</w:p></w:body></w:document>")
    return output.getvalue()


def upload(data, text):
    return fixture.TITLE + ".docx", "docx", len(data), sha256(data).hexdigest(), "", text, data


class FormatPickerTest(unittest.TestCase):
    def test_explicit_docx_selection_from_ax_and_uia_snapshots(self):
        # Minimal extracts of the failed first-launch captures. Popup rows are
        # simulated using the selectable button roles used by the native UI.
        cases = (
            ("macOS",
             Control("AXStaticText", ["파일 형식"], "파일 형식", (317, 384, 365.25, 400), True),
             Control("AXPopUpButton", [], "DOCX", (317, 403, 417, 421), True),
             "AXCheckBox"),
            ("Windows",
             Control("Text", ["파일 형식"], "", (455, 550, 510, 567), True),
             Control("ComboBox", [""], "", (455, 570, 555, 589), True),
             "Button"),
        )
        for platform, label, picker, option_role in cases:
            with self.subTest(platform=platform):
                left, top, right, bottom = picker.bounds
                unrelated = Control(picker.role, [], "", (left - 200, top, right - 200, bottom), True)
                option = Control(option_role, ["DOCX · 문서"], "", (left, bottom + 4, right, bottom + 22), True)

                class Popup:
                    def __init__(self):
                        self.clicks = []

                    def focused(self, pid):
                        return pid == 1

                    def bounds(self, window):
                        return (0, 25, 1024, 706)

                    def controls(self, window):
                        if self.clicks == [picker.center]:
                            return [label, picker, option]
                        return [label, unrelated, picker]

                    def click(self, x, y):
                        self.clicks.append((x, y))

                popup = Popup()
                driver = run.DesktopCase(popup, 1, None, None, lambda _: None)
                # Probe each frame once so a failed locator fails immediately.
                def probe(description, locate):
                    result = locate()
                    self.assertTrue(result, description)
                    return result

                with patch.object(run, "wait_for", side_effect=probe), patch.object(run.time, "sleep"):
                    driver.select_docx()
                self.assertEqual(popup.clicks, [picker.center, option.center])


class FixtureTest(unittest.TestCase):
    def test_synthetic_storage_handoff_and_regressions(self):
        scenarios = (
            ("valid", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '', False),
            ("stale marker", fixture.LEFT, fixture.OLD, fixture.RIGHT, '<w:b/>', '', False),
            ("changed adjacent text", "altered ", fixture.NEW, fixture.RIGHT, '<w:b/>', '', False),
            ("formatting spilled", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '<w:b/>', False),
            ("formatting disabled", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b w:val="0"/>', '', False),
            ("changed original", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '', True),
        )
        for name, left, marker, right, bold, plain, change_base in scenarios:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                database = Path(directory) / "gitdoc-ui-qa.sqlite3"
                with patch.object(store, "DATABASE", database):
                    store.initialize()
                    with store.database(write=True) as db:
                        document = store.create_document(db, fixture.TITLE, upload(docx(), ""))
                    original, = fixture.versions(database)
                    with store.database(write=True) as db:
                        revised = store.append_version(db, store.find_branch(db, document, "main"),
                                                       upload(docx((left, plain), (marker, bold),
                                                                   (right, '')), left + marker + right), "QA")
                        if change_base:
                            replacement = docx(("tamper", ''))
                            replacement_hash = sha256(replacement).hexdigest()
                            db.execute("UPDATE versions SET sha256=?, size=?, content_object=NULL, legacy_content=? WHERE id=?",
                                       (replacement_hash, len(replacement), replacement, original.version_id))
                    versions = fixture.versions(database)
                    if name == "valid":
                        target = fixture.verify(original, versions)
                        handoff = fixture.handoff(database, original, target)
                        self.assertEqual(handoff["database"], database.name)
                        self.assertEqual(handoff["document_id"], document)
                        self.assertEqual(handoff["base_version_id"], original.version_id)
                        self.assertEqual(handoff["target_version_id"], revised)
                        self.assertEqual(handoff["target_sha256"], versions[1].digest)
                    else:
                        with self.assertRaises(ValueError):
                            fixture.verify(original, versions)

    def test_detect_blank_page_inside_window_at_scaled_coordinates(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "window.png"
            image = Image.new("RGB", (1600, 1200), (232, 236, 242))
            draw = ImageDraw.Draw(image)
            draw.rectangle((0, 0, 1599, 199), fill=(255, 255, 255))
            image.save(path)
            bounds = (100, 50, 900, 650)
            self.assertIsNone(run.paper_point(path, bounds, 150))
            draw.rectangle((440, 240, 1439, 1100), fill=(255, 255, 255))
            image.save(path)
            x, y = run.paper_point(path, bounds, 150)
            self.assertAlmostEqual(x, 570, delta=4)
            self.assertTrue(170 < y < 600)


class EvidenceTest(unittest.TestCase):
    def test_missing_package_wrong_digest_and_absent_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "fixture.dmg"
            payload = b"synthetic bytes, never mount or execute"
            package.write_bytes(payload)
            checksum = sha256(payload).hexdigest()
            for label, path, expected, code, status, kind, observed in (
                ("missing", None, checksum, 2, "blocked", "package_missing", None),
                ("mismatch", package, "0" * 64, 1, "fail", "ValueError", checksum),
                ("no-session", package, checksum, 2, "blocked", "interactive_session", checksum),
            ):
                with self.subTest(label=label):
                    out = root / label
                    args = [sys.executable, "-B", str(Path(run.__file__)), "--target", "macos",
                            "--commit", "a" * 40, "--version", "0.1.8", "--package-sha256", expected,
                            "--output", str(out)]
                    if path:
                        args += ["--package", str(path)]
                    process = subprocess.run(args, capture_output=True, text=True, timeout=10)
                    data = json.loads((out / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual(process.returncode, code, process.stderr)
                    self.assertEqual(data, json.loads(process.stdout))
                    self.assertEqual(data["package_sha256"], observed)
                    self.assertEqual((data["status"], data["failure_kind"]), (status, kind))
                    self.assertEqual(data["evidence"], ["actions.log"])

    @patch.object(run, "run_command")
    def test_unsigned_windows_probe_blocks_before_install(self, command):
        command.return_value = subprocess.CompletedProcess([], 2, stdout="NotSigned\n", stderr="")
        with tempfile.TemporaryDirectory() as directory, patch.object(run.sys, "platform", "win32"):
            with patch.dict(run.os.environ, SystemRoot=directory), patch.object(run, "installed") as install:
                root = Path(directory)
                package = root / "fixture.exe"
                package.write_bytes(b"unsigned fixture")
                args = run.argparse.Namespace(package=package, package_sha256=run.digest(package), target="windows",
                                              commit="a" * 40, version="0.1.8", isolated_session=True)
                with self.assertRaises(run.Blocked) as error:
                    run.execute(args, root, lambda _: None, {})
                self.assertEqual(error.exception.kind, "package_signature")
                install.assert_not_called()


class ControllerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.context_file = self.root / "gitdoc-installed-test/context.json"
        self.work = self.context_file.parent
        self.work.mkdir()
        self.output = self.root / "evidence"
        self.output.mkdir()
        self.database = self.work / "gitdoc-release-qa.sqlite3"
        self.handoff = self.work / "desktop-handoff.json"
        self.result = self.output / "desktop.json"
        home = self.work / "home"
        home.mkdir()
        self.env = dict(os.environ, GITHUB_ACTIONS="true", RUNNER_TEMP=str(self.root),
                        DOCVERS_DB=str(self.database), HOME=str(home), USERPROFILE=str(home),
                        APPDATA=str(home), LOCALAPPDATA=str(home))

    def context(self, target):
        mac = target == "macos"
        root = self.work / ("GitDoc.app" if mac else "GitDoc")
        paths = ("Contents/Resources/app", "Contents/Resources/python/bin/python3",
                 "Contents/MacOS/GitDoc", "Contents/MacOS/gitdoc-desktop") if mac else (
                     "app", "python/python.exe", "gitdoc-desktop.exe", "gitdoc-desktop.exe")
        self.app, self.python, self.launch, self.native = (root / part for part in paths)
        for file in (self.app / "PACKAGED", self.python, self.launch, self.native):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("0.1.9", encoding="ascii")
        self.package = self.root / ("GitDoc-0.1.9.dmg" if mac else "GitDoc-0.1.9.exe")
        self.package.write_bytes(b"synthetic installer bytes")
        self.build = dict(target=target, commit="a" * 40, version="0.1.9",
                          package_name=self.package.name, package_sha256=run.digest(self.package))
        run.write_json(self.context_file, dict(
            build=self.build, office_setup="success", **{
                key: str(path) for key, path in dict(
                    package=self.package, install_root=root, app=self.app, python=self.python,
                    executable=self.launch, database=self.database, workspace=self.work,
                    output=self.output, handoff=self.handoff,
                ).items()
            }))
        self.platform = "darwin" if mac else "win32"

    def test_controller_cli_reports_the_environment_block_to_installed(self):
        self.context("macos")
        rows = installed.drive("desktop", installed.DRIVERS["desktop"], self.context_file, self.output,
                               dict(self.env, GITHUB_ACTIONS="false"), self.build)
        self.assertEqual(rows, run.read_json(self.result))
        case, = rows
        self.assertEqual((case["status"], case["failure_kind"]), ("blocked", "environment"))
        self.assertIn("interactive_session: An isolated Actions desktop", case["observed"])
        self.assertEqual(verify_evidence(self.output, case["evidence"], "desktop"), {".log"})
        self.assertFalse(self.handoff.exists())

    def run_controller(self, failure=None):
        from PIL import Image

        stages = []
        test = self

        class SyntheticDesktop:
            def exercise(self, version, database):
                test.assertEqual((version, database), ("0.1.9", test.database))
                store.initialize()
                with store.database(write=True) as db:
                    document = store.create_document(db, fixture.TITLE, upload(docx(), ""))
                original, = fixture.versions(database)
                revised = docx((fixture.LEFT, ""), (fixture.NEW, "<w:b/>"), (fixture.RIGHT, ""))
                with store.database(write=True) as db:
                    store.append_version(db, store.find_branch(db, document, "main"),
                                         upload(revised, fixture.AFTER), "QA")
                return original, fixture.verify(original, fixture.versions(database))

            def reopen(self, version, database, saved):
                test.assertEqual((version, database), ("0.1.9", test.database))
                test.assertFalse(test.handoff.exists())
                test.assertEqual(fixture.versions(database)[1], saved)
                if failure == "reopen":
                    raise RuntimeError("reopen did not show the saved marker")
                if failure == "permission":
                    raise run.Blocked("fixture_focus_lost", "Fixture window lost foreground focus")
                if failure == "modified":
                    with store.database(write=True) as db:
                        db.execute("UPDATE versions SET version_label='v9.9.9' WHERE id=?", (saved.version_id,))

        @contextmanager
        def desktop(api, launch, native, env, evidence, log, name):
            self.assertEqual((launch, native), (self.launch, self.native))
            self.assertEqual(env["DOCVERS_DB"], str(self.database))
            self.assertEqual(env["HOME"], self.env["HOME"])
            self.assertFalse(self.handoff.exists())
            stages.append(name)
            yield SyntheticDesktop()
            if name == "first-launch" or failure != "missing screenshot":
                shot = "04-saved-version.png" if name == "first-launch" else "05-reopened-docx.png"
                Image.new("RGB", (8, 8)).save(evidence / shot)

        with patch.object(run.sys, "platform", self.platform), patch.dict(os.environ, self.env), \
                patch.object(store, "DATABASE", self.database), patch.object(run, "desktop", desktop), \
                patch.object(run, "desktop_api"), patch.object(run, "check_office"), \
                patch.object(run, "installed") as installer:
            self.assertEqual(run.controller_main(["--context", str(self.context_file),
                                                  "--result", str(self.result)]), 0)
            installer.assert_not_called()
        case, = run.read_json(self.result)
        self.assertEqual(case["case_id"], installed.DRIVERS["desktop"][0])
        for key in ("target", "commit", "version", "package_sha256"):
            self.assertEqual(case[key], self.build[key])
        verify_evidence(self.output, case["evidence"], "desktop")
        return stages, case

    def test_macos_handoff_is_consumed_by_web_comparison(self):
        self.context("macos")
        stages, case = self.run_controller()
        self.assertEqual((stages, case["status"], case["failure_kind"]), (["first-launch", "reopen"], "pass", None))
        self.assertEqual(len(case["evidence"]), 3)
        web_db = self.work / "web-copy.sqlite3"
        result = subprocess.run(
            [sys.executable, "-B", "-c", """
import json
from pathlib import Path
import sys
from release_driver import desktop_fixture

context = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps(desktop_fixture(context, context["build"], Path(sys.argv[2]))))
""", str(self.context_file), str(web_db)],
            cwd=Path(run.__file__).resolve().parents[1] / "web",
            capture_output=True, text=True, check=True, timeout=10)
        web = json.loads(result.stdout)
        original, saved = fixture.versions(web_db)
        self.assertEqual(web["document_id"], original.document_id)
        self.assertEqual(web["original_version_id"], original.version_id)
        self.assertEqual(web["saved_version_id"], saved.version_id)
        self.assertEqual(web["saved_sha256"], saved.digest)

    def test_windows_uses_the_controller_executable_and_report_contract(self):
        self.context("windows")
        stages, case = self.run_controller()
        self.assertEqual((stages, case["status"]), (["first-launch", "reopen"], "pass"))
        self.assertTrue(self.handoff.is_file())

    def test_reopen_failure_preserves_reason_and_prevents_handoff(self):
        self.assert_blocked_handoff("reopen", "fail", "product", "reopen did not show the saved marker")

    def test_modified_saved_version_prevents_handoff(self):
        self.assert_blocked_handoff("modified", "fail", "product", "Saved revision changed while reopening")

    def test_missing_evidence_prevents_handoff(self):
        self.assert_blocked_handoff("missing screenshot", "blocked", "environment", "05-reopened-docx.png")

    def test_lost_focus_prevents_handoff(self):
        self.assert_blocked_handoff("permission", "blocked", "environment", "fixture_focus_lost")

    def assert_blocked_handoff(self, failure, status, kind, reason):
        self.context("macos")
        stages, case = self.run_controller(failure)
        self.assertEqual(stages, ["first-launch", "reopen"])
        self.assertEqual((case["status"], case["failure_kind"]), (status, kind))
        self.assertIn(reason, case["observed"])
        self.assertFalse(self.handoff.exists())

    def test_package_digest_must_match_before_desktop_launch(self):
        self.context("macos")
        self.package.write_bytes(b"different installer")
        stages, case = self.run_controller()
        self.assertEqual(stages, [])
        self.assertEqual(case["status"], "fail")
        self.assertIn("SHA-256 differs", case["observed"])
        self.assertFalse(self.handoff.exists())

    def test_existing_database_is_rejected_before_desktop_launch(self):
        self.context("macos")
        self.database.touch()
        stages, case = self.run_controller()
        self.assertEqual(stages, [])
        self.assertEqual(case["status"], "fail")
        self.assertIn("database must be a fresh path", case["observed"])
        self.assertFalse(self.handoff.exists())

    def test_converter_preflight_uses_the_installed_python_and_reports_failure(self):
        self.context("macos")
        office = self.work / "LibreOffice.app" / "soffice"
        office.parent.mkdir()
        office.touch()
        env = run.fixture_env(self.work, self.database)
        messages = []
        with patch.object(run.subprocess, "run") as command:
            command.return_value = subprocess.CompletedProcess(
                [], 1, stdout=b"profile writable=True",
                stderr=f"soffice stderr: could not load {office}\nsoffice command exit=1".encode(),
            )
            with self.assertRaisesRegex(run.Blocked, "soffice command exit=1") as error:
                run.check_office({"office_setup": "success", "soffice": str(office)},
                                 self.python, self.app, env, messages.append)
        self.assertEqual(error.exception.kind, "office_dependency")
        self.assertEqual(command.call_args.args[0][:5], [str(self.python), "-E", "-s", "-B", "-c"])
        compile(command.call_args.args[0][5], "<installed office probe>", "exec")
        self.assertEqual(command.call_args.kwargs["env"]["DOCVERS_DB"], str(self.database))
        self.assertEqual(command.call_args.kwargs["env"]["DOCVERS_SOFFICE"], str(office))
        self.assertNotIn("SAL_LOG", env)
        self.assertIn("soffice stderr: could not load <fixture-path>", messages[-1])
        self.assertNotIn(str(office), messages[-1])

    def test_converter_timeout_retains_sanitized_partial_output(self):
        self.context("macos")
        office = self.work / "soffice"
        office.touch()
        env = run.fixture_env(self.work, self.database)
        messages = []
        error = subprocess.TimeoutExpired([], 75, output=b"preflight started",
                                          stderr=self.database.as_uri().encode())
        with patch.object(run.subprocess, "run", side_effect=error):
            with self.assertRaises(run.Blocked):
                run.check_office({"office_setup": "success", "soffice": str(office)},
                                 self.python, self.app, env, messages.append)
        self.assertIn("exit=timeout", messages[-1])
        self.assertIn("stdout: preflight started", messages[-1])
        self.assertIn("stderr: <fixture-path>", messages[-1])
        self.assertNotIn(self.database.as_uri(), messages[-1])

    def test_failed_setup_cannot_fall_back_to_another_converter(self):
        self.context("windows")
        with patch.object(run.subprocess, "run") as command:
            with self.assertRaisesRegex(run.Blocked, "setup=failure") as error:
                run.check_office({"office_setup": "failure"}, self.python, self.app, self.env, lambda _: None)
        self.assertEqual(error.exception.kind, "office_dependency")
        command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
