"""Targeted checks for evidence and storage assertions without an interactive desktop."""

from contextlib import contextmanager
from ctypes import wintypes
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fixture
import run
import installed
import native
import preview
from gitdoc.application.use_cases import revisions
from native import Control
from qa.engine_contracts.memory_revisions import MemoryRevisions
from qa.engine_contracts.release_handoff_cases import docx, handoff_cases, upload
from verify import verify_evidence


def probe_frames(description, locate, timeout=35):
    for _ in range(3):
        node = locate()
        if node:
            return node
    raise run.WaitTimeout(f"Timed out waiting for {description}")


class MacActivationTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(native.Mac)
        self.api.appkit = Mock()
        self.api.ax = Mock()
        self.api.log = Mock()
        self.app = self.api.appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_.return_value
        self.app.processIdentifier.return_value = 123
        self.app.isTerminated.return_value = False
        self.app.isFinishedLaunching.return_value = True
        self.front = self.api.appkit.NSWorkspace.sharedWorkspace.return_value.frontmostApplication
        self.front.return_value.processIdentifier.return_value = 456
        self.api.ax.AXUIElementGetPid.return_value = (0, 123)
        self.window = object()

    def test_delayed_readiness_and_foreground_retries(self):
        self.app.isFinishedLaunching.side_effect = [False, True, True]
        self.front.return_value.processIdentifier.side_effect = [456, 456, 456, 123]
        self.assertFalse(self.api.activate(123, self.window))
        self.app.activateWithOptions_.assert_not_called()
        self.assertFalse(self.api.activate(123, self.window))
        self.assertTrue(self.api.activate(123, self.window))
        self.assertEqual(self.app.activateWithOptions_.call_count, 2)
        self.assertEqual(self.api.ax.AXUIElementPerformAction.call_count, 2)
        self.api.ax.AXUIElementPerformAction.assert_called_with(self.window, "AXRaise")

    def test_mismatched_application_or_ax_owner_never_activates(self):
        self.app.processIdentifier.return_value = 456
        self.assertFalse(self.api.activate(123, self.window))
        self.app.processIdentifier.return_value = 123
        for status in ((0, 456), (-25202, 123)):
            self.api.ax.AXUIElementGetPid.return_value = status
            self.assertFalse(self.api.activate(123, self.window))
        self.app.activateWithOptions_.assert_not_called()
        self.api.ax.AXUIElementPerformAction.assert_not_called()

    def test_ax_owner_is_rechecked_before_raising(self):
        self.api.ax.AXUIElementGetPid.side_effect = [(0, 123), (0, 456)]
        self.assertFalse(self.api.activate(123, self.window))
        self.app.activateWithOptions_.assert_called_once()
        self.api.ax.AXUIElementPerformAction.assert_not_called()

    def test_foreground_mismatch_prevents_input_and_capture(self):
        driver = run.DesktopCase(self.api, 123, self.window, Path("."), Mock())
        with patch.object(self.api, "click") as click, patch.object(self.api, "key") as key, \
                patch.object(self.api, "capture") as capture:
            for action in (lambda: driver.click((50, 50)), lambda: driver.keys("a"),
                           lambda: driver.shot("wrong.png")):
                with self.assertRaisesRegex(run.Blocked, "foreground"):
                    action()
            click.assert_not_called()
            key.assert_not_called()
            capture.assert_not_called()

    def test_startup_timeout_requires_normal_exit_before_retry(self):
        self.api.window = Mock(return_value=self.window)
        self.api.activate = Mock(return_value=False)
        self.api.close = Mock()
        process = Mock(desktop_pid=Mock(return_value=123))
        process.child.poll.return_value = None

        def wait(description, locate, timeout=35):
            for _ in range(3):
                if value := locate():
                    return value
            raise run.WaitTimeout(description)

        def finish(close):
            close()
            if forced:
                raise RuntimeError("Fixture required forced termination")

        process.finish.side_effect = finish
        for forced in (False, True):
            with self.subTest(forced=forced), patch.object(run, "ProcessTree", return_value=process), \
                    patch.object(run, "wait_for", wait):
                used_pids = {122}
                with self.assertRaises(run.Blocked) as caught, run.desktop_process(
                        self.api, "launcher", "native", {}, None, Mock(), "reopen", None, used_pids):
                    self.fail("Unfocused fixture yielded a desktop case")
                self.assertEqual(used_pids, {122, 123})
                self.assertEqual(caught.exception.kind, "fixture_cleanup" if forced else "fixture_focus_lost")
                self.api.close.assert_called_with(123, self.window)
                self.assertIsInstance(caught.exception, run.StartupFocusBlocked if not forced else run.Blocked)


class WindowsWindowTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(native.Windows)
        self.api.log = Mock()
        self.api.last_candidates = None
        self.api.fixture_hwnd = self.api.fixture_pid = self.api.fixture_monitor = None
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


class WindowsGeometryTests(unittest.TestCase):
    # 150% secondary monitor above and left of the primary, with a bottom taskbar.
    screen = (-1800, -900, 0, 300)
    work = (-1800, -900, 0, 240)
    outer = (-1812, -912, 12, 252)

    def setUp(self):
        self.api = object.__new__(native.Windows)
        self.api.log = Mock()
        self.api.wt = wintypes
        self.api.user32 = Mock()
        self.api.dwm = Mock()
        self.api.configure_geometry(wintypes)
        self.api.fixture_pid, self.api.fixture_hwnd = 123, 42
        self.api.fixture_monitor = self.api.last_geometry = None
        self.api.owner_pid = Mock(return_value=123)
        u32 = self.api.user32
        u32.AreDpiAwarenessContextsEqual.return_value = True
        u32.MonitorFromWindow.return_value = 7
        u32.GetMonitorInfoW.side_effect = self.monitor_info
        u32.GetWindowRect.side_effect = self.window_rect
        self.api.dwm.DwmGetWindowAttribute.side_effect = self.frame_rect
        u32.GetForegroundWindow.return_value = 42
        u32.WindowFromPoint.return_value = 43
        u32.GetAncestor.return_value = 42
        self.api.mouse = Mock()
        self.wrapper = Mock(element_info=SimpleNamespace(handle=42, process_id=123))
        self.api.window_from_handle = Mock(return_value=self.wrapper)
        self.api.bounds = Mock(return_value=self.outer)
        self.frame = self.work

    def monitor_info(self, monitor, info):
        info._obj.rcMonitor = wintypes.RECT(*self.screen)
        info._obj.rcWork = wintypes.RECT(*self.work)
        return True

    def window_rect(self, hwnd, rect):
        return self.write_rect(rect, self.outer)

    def frame_rect(self, hwnd, attribute, rect, size):
        self.write_rect(rect, self.frame)
        return 0

    @staticmethod
    def write_rect(rect, bounds):
        rect._obj.left, rect._obj.top, rect._obj.right, rect._obj.bottom = bounds
        return True

    def test_maximizes_once_and_crops_in_physical_work_area_coordinates(self):
        from PIL import Image

        self.api.user32.IsZoomed.side_effect = [False, True, True, True, True]
        self.assertFalse(self.api.activate(123, self.wrapper))
        self.assertTrue(self.api.activate(123, self.wrapper))
        self.api.user32.ShowWindowAsync.assert_called_once_with(42, 3)
        with tempfile.TemporaryDirectory() as directory, patch("PIL.ImageGrab.grab") as grab:
            path = Path(directory) / "window.png"
            grab.return_value = Image.new("RGB", (1800, 1140), "white")
            self.assertEqual(self.api.capture(123, self.wrapper, path), self.work)
            grab.assert_called_once_with(bbox=self.work, all_screens=True)
            with Image.open(path) as saved:
                self.assertEqual(saved.size, (1800, 1140))

    def test_wrong_screen_dpi_frame_or_uia_prevents_capture_and_click(self):
        self.assertTrue(self.api.activate(123, self.wrapper))
        for member, value in (
            (self.api.user32.MonitorFromWindow, 8),
            (self.api.user32.AreDpiAwarenessContextsEqual, False),
            (self.api.bounds, (0, 0, 1800, 1200)),
        ):
            with self.subTest(value=value), patch.object(member, "return_value", value), \
                    patch("PIL.ImageGrab.grab") as grab:
                with self.assertRaises(native.Blocked):
                    self.api.capture(123, self.wrapper, Path("invalid.png"))
                with self.assertRaises(native.Blocked):
                    self.api.click(-100, 100)
                grab.assert_not_called()
        self.frame = (-1800, -900, 0, 250)  # overlaps the taskbar
        with self.assertRaises(native.Blocked):
            self.api.click(-100, 100)
        self.api.mouse.click.assert_not_called()

    def test_rounded_click_outside_work_area_or_on_another_window_is_blocked(self):
        self.assertTrue(self.api.activate(123, self.wrapper))
        with self.assertRaises(native.Blocked):
            self.api.click(-100, 239.9)
        self.api.user32.GetAncestor.return_value = 44
        with self.assertRaises(native.Blocked):
            self.api.click(-100, 100)
        self.api.mouse.click.assert_not_called()
        self.api.user32.GetAncestor.return_value = 42
        self.api.click(-100, 100)
        self.api.mouse.click.assert_called_once_with(coords=(-100, 100))

    def test_wrong_hwnd_or_owner_never_maximizes(self):
        self.wrapper.element_info.handle = 44
        with self.assertRaises(native.Blocked):
            self.api.activate(123, self.wrapper)
        self.wrapper.element_info.handle = 42
        self.api.owner_pid.return_value = 456
        with self.assertRaises(native.Blocked):
            self.api.activate(123, self.wrapper)
        self.api.user32.ShowWindowAsync.assert_not_called()


class FakeCOMError(RuntimeError):
    def __init__(self, hresult):
        super().__init__(f"COM HRESULT {hresult & 0xFFFFFFFF:#010x}")
        self.hresult = hresult


class WindowsControlTests(unittest.TestCase):
    def setUp(self):
        self.api = object.__new__(native.Windows)
        self.api.uia_error = FakeCOMError
        self.api.log = Mock()
        self.api.fixture_hwnd = 42
        self.api.fixture_pid = 123
        self.api.user32 = Mock()
        self.api.user32.GetForegroundWindow.return_value = 42
        self.api.owner_pid = Mock(return_value=123)
        self.api.click = Mock()
        self.initial = self.window(self.button())
        self.api.window_from_handle = Mock(return_value=self.initial)
        self.driver = run.DesktopCase(self.api, 123, self.initial, None, self.api.log)
        self.stale = self.button()
        self.stale.rectangle.side_effect = FakeCOMError(-2147220991)
        modules = {"pywinauto.uia_defines": SimpleNamespace(NoPatternInterfaceError=LookupError)}
        for patcher in (patch.dict(sys.modules, modules), patch.object(run, "wait_for", probe_frames),
                        patch.object(run.time, "sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def button(bounds=(30, 40, 80, 60)):
        left, top, right, bottom = bounds
        return Mock(element_info=SimpleNamespace(control_type="Button"),
                    rectangle=Mock(return_value=SimpleNamespace(left=left, top=top, right=right, bottom=bottom)),
                    window_text=Mock(return_value="편집 종료"), is_enabled=Mock(return_value=True),
                    is_visible=Mock(return_value=True))

    @staticmethod
    def window(*nodes):
        window = WindowsControlTests.button((0, 0, 200, 200))
        window.element_info = SimpleNamespace(handle=42, process_id=123)
        window.descendants.return_value = nodes
        return window

    def click_editor_exit(self):
        self.driver.click(self.driver.button("편집 종료").center)

    def test_clicks_only_the_fresh_match_after_stale_child(self):
        self.initial.descendants.return_value += (self.stale,)
        refreshed = self.window(self.button((50, 80, 100, 100)))
        self.api.window_from_handle.side_effect = [self.initial, refreshed]
        self.click_editor_exit()
        self.assertEqual([call.args for call in self.api.window_from_handle.call_args_list], [(42,), (42,)])
        refreshed.descendants.assert_called_once()
        self.api.click.assert_called_once_with(75, 90)

    def test_persistent_stale_child_fails_after_two_refreshes(self):
        self.initial.descendants.return_value += (self.stale,)
        self.api.window_from_handle.side_effect = [self.initial, self.window(self.stale), self.window(self.stale)]
        with self.assertRaisesRegex(FakeCOMError, "0x80040201"):
            self.click_editor_exit()
        self.assertEqual(self.api.window_from_handle.call_count, 3)
        self.api.click.assert_not_called()

    def test_duplicate_matches_after_refresh_never_click(self):
        duplicate = self.window(self.button(), self.button())
        self.initial.descendants.return_value = (self.stale,)
        self.api.window_from_handle.side_effect = [self.initial, duplicate, duplicate, duplicate]
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            self.click_editor_exit()
        self.api.click.assert_not_called()

    def test_unexpected_com_errors_propagate_without_clicking_or_refreshing(self):
        for member, hresult in (("rectangle", -2147467259), ("window_text", -2147220991)):
            with self.subTest(member=member):
                button = self.button()
                failure = FakeCOMError(hresult)
                getattr(button, member).side_effect = failure
                self.initial.descendants.return_value = [button]
                with self.assertRaises(FakeCOMError) as error:
                    self.click_editor_exit()
                self.assertIs(error.exception, failure)
        self.assertEqual(self.api.window_from_handle.call_count, 2)
        self.api.click.assert_not_called()

    def test_focus_loss_during_refresh_prevents_reattaching_or_clicking(self):
        self.initial.descendants.return_value = (self.stale,)
        self.api.user32.GetForegroundWindow.side_effect = [42, 42, 42, 43]
        with self.assertRaises(run.Blocked):
            self.click_editor_exit()
        self.api.window_from_handle.assert_called_once_with(42)
        self.api.click.assert_not_called()

    def test_selected_body_range_is_read_from_uia(self):
        body = self.button()
        body.element_info.control_type = "Edit"
        body.element_info.element = SimpleNamespace(CurrentHasKeyboardFocus=True)
        body.iface_value.CurrentValue = fixture.AFTER
        ranges = body.iface_text.GetSelection.return_value
        ranges.Length = 1
        ranges.GetElement.return_value.GetText.return_value = fixture.NEW
        self.initial.descendants.return_value = [body]
        result, = self.api.controls(self.initial)
        self.assertEqual((result.value, result.selected_text), (fixture.AFTER, fixture.NEW))
        self.assertTrue(result.keyboard_focused)
        ranges.GetElement.assert_called_once_with(0)

    def test_creation_controls_read_uia_identity_and_selected_format(self):
        button = self.button()
        button.window_text.return_value = "만들기"
        button.element_info.element = Mock()
        button.element_info.element.GetRuntimeId.return_value = [42, 10]
        picker = self.button()
        picker.window_text.return_value = ""
        picker.element_info.control_type = "ComboBox"
        picker.iface_value.CurrentValue = "DOCX"
        self.initial.descendants.return_value = [button, picker]
        submit, selected_format = self.api.controls(self.initial)
        self.assertEqual(submit.runtime_id, (42, 10))
        self.assertEqual(selected_format.value, "DOCX")


class PaperLocatorTests(unittest.TestCase):
    def setUp(self):
        # Windows installed QA 47041633939, after opening the blank DOCX.
        self.bold = Control("Button", ("진하게",), "", (849, 373, 866, 396), False)
        self.controls = [self.bold]
        self.bounds = (0, 0, 1200, 950)
        self.api = Mock(focused=Mock(return_value=True), capture=Mock(return_value=self.bounds),
                        controls=Mock(side_effect=lambda _: iter(self.controls)))
        self.driver = run.DesktopCase(self.api, 1, None, Path("."), Mock())
        patcher = patch.object(run, "wait_for", probe_frames)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_disabled_bold_anchors_paper_but_cannot_be_clicked(self):
        with patch.object(run, "paper_point", return_value=(740, 510)) as paper:
            self.assertEqual(self.driver.locate_paper(), (740, 510))
        paper.assert_called_once_with(Path("02-blank-docx.png"), self.bounds, 396, rendered_text=False)
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            self.driver.button("진하게")
        self.api.click.assert_not_called()
        self.bold.enabled = True
        self.assertIs(self.driver.button("진하게"), self.bold)

    def test_bold_state_requires_the_current_accessibility_toggle_value(self):
        self.bold.enabled = True
        for toggled, enabled in ((0, False), (1, True)):
            self.bold.toggled = toggled
            self.assertIs(self.driver.bold_state(enabled), self.bold)
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                self.driver.bold_state(not enabled)

    def test_rejects_duplicate_bold_labels_and_invalid_roles_or_bounds(self):
        for controls in (
            [self.bold, Control("Button", ("진하게",), "", (875, 373, 892, 396), True)],
            [Control("Text", ("진하게",), "", self.bold.bounds, True)],
            [Control("Button", ("진하게",), "", (849, 373, 849, 396), True)],
            [Control("Button", ("진하게",), "", (849, 396, 866, 373), True)],
            [Control("Button", ("진하게",), "", (849, 373, 866, float("inf")), True)],
        ):
            with self.subTest(controls=controls):
                self.controls = controls
                with self.assertRaisesRegex(RuntimeError, "Timed out"):
                    self.driver.locate_paper()
        self.api.capture.assert_not_called()


class SaveModalTests(unittest.TestCase):
    def setUp(self):
        # Control geometry from the macOS 0.1.9 save-modal capture.
        control = native.Control
        self.submit = control("AXButton", ("저장",), "", (332, 404, 362.25, 422), True)
        self.controls = [
            control("AXButton", ("수정안 저장",), "", (872.5, 110, 939.75, 128), True),
            control("AXButton", ("저장",), "", (840, 110, 870, 128), True),
            control("AXStaticText", ("수정안 저장",), "수정안 저장", (332, 337, 414.56, 359), True),
            control("AXStaticText", ("변경 사유 (선택)",), "변경 사유 (선택)", (332, 362, 414.125, 378), True),
            control("AXTextField", ("변경 사유 (선택)",), "", (332, 381, 680, 401), True),
            control("AXButton", ("취소",), "", (370.25, 404, 400.5, 422), True),
            self.submit,
        ]
        self.api = Mock(focused=Mock(return_value=True), bounds=Mock(return_value=(0, 25, 1024, 706)),
                        capture=Mock(return_value=(0, 25, 1024, 706)),
                        controls=Mock(side_effect=lambda _: iter(self.controls)))
        self.driver = run.DesktopCase(self.api, 1, None, Path("."), Mock())
        for patcher in (patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_duplicate_reason_label_and_background_save_click_only_modal_submit(self):
        self.driver.submit_save_modal()
        self.api.capture.assert_called_once_with(1, None, Path("03-save-dialog.png"))
        self.api.click.assert_called_once_with(*self.submit.center)

    def test_save_control_clipped_by_capture_is_not_clicked(self):
        self.api.capture.return_value = (0, 25, 1024, 410)
        with self.assertRaisesRegex(run.Blocked, "Save control is outside"):
            self.driver.submit_save_modal()
        self.api.click.assert_not_called()

    def test_ambiguous_modal_submit_never_clicks(self):
        self.controls.append(native.Control("AXButton", ("저장",), "", (333, 404, 363, 422), True))
        with self.assertRaisesRegex(RuntimeError, "save modal submit button"):
            self.driver.submit_save_modal()
        self.api.click.assert_not_called()

    def test_disabled_or_missing_modal_submit_never_clicks_background(self):
        self.submit.enabled = False
        with self.assertRaisesRegex(RuntimeError, "save modal submit button"):
            self.driver.submit_save_modal()
        self.api.click.assert_not_called()


class ReopenLocatorTests(unittest.TestCase):
    def test_macos_saved_version_and_find_input(self):
        def control(role, label, y, value=""):
            return Control(role, (label,), value, (20, y, 120, y + 10), True)

        opening = control("AXButton", "본문 편집", 20)
        find = control("AXButton", "찾기·바꾸기", 60)
        query = control("AXTextField", "찾을 문구", 90)
        find_next = control("AXButton", "다음 찾기", 110)
        close = control("AXButton", "닫기", 130)
        exit_editor = control("AXButton", "편집 종료", 150)
        api = Mock(bounds=Mock(return_value=(0, 0, 200, 200)))
        api.controls.side_effect = [
            [opening],
            [control("AXStaticText", "main  ·  v1.0.1", 40)],
            [find],
            [control("AXStaticText", "찾을 문구", 75), query],
            [find_next],
            [control("AXTextArea", "", 170, fixture.AFTER)],
            [close],
            [exit_editor],
        ]
        driver = run.DesktopCase(api, 1, None, Path("."), Mock())
        with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
            driver.open_saved_editor(SimpleNamespace(label="v1.0.1"), "reopen.png")
        self.assertEqual([call.args for call in api.click.call_args_list], [
            node.center for node in (opening, find, query, find_next, close, exit_editor)
        ])
        self.assertEqual([call.args[0] for call in api.key.call_args_list], list(fixture.NEW))
        api.capture.assert_called_once_with(1, None, Path("reopen.png"))

    def test_windows_uses_stable_rendered_body_and_requires_exact_focused_edit(self):
        from PIL import Image, ImageDraw

        # Synthetic frames use ribbon and page placement from Windows QA 47047809924.
        bounds = (0, 0, 1024, 720)
        opening = Control("Button", ("본문 편집",), "", (730, 106, 793, 125), True)
        header = Control("Text", ("main  ·  v1.0.1",), "", (660, 85, 738, 102), True)
        find = Control("Button", ("찾기·바꾸기",), "", (482, 126, 559, 149), True)
        bold = Control("Button", ("진하게",), "", (685, 209, 702, 232), False)
        exit_editor = Control("Button", ("편집 종료",), "", (941, 80, 1004, 99), True)
        for result in ("first click", "retry", "unfocused", "wrong value", "wrong version"):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as root:
                # The first frame has no paragraph ink. A missed click shifts the
                # page so the retry has to derive its new target from fresh frames.
                ink_rows = iter([None, 420, 420, 444, 444])
                events = []
                body = Control("Edit", ("",), fixture.AFTER, (485, 416, 915, 456), True)

                def capture(pid, window, path):
                    if path.name != "paper.png":
                        events.append(path.name)
                        return bounds
                    y = next(ink_rows)
                    events.append(("capture", y))
                    image = Image.new("RGB", (1024, 720), (232, 236, 242))
                    draw = ImageDraw.Draw(image)
                    draw.rectangle((414, 347, 1003, 631), fill="white")
                    if y is not None:
                        for x in range(486, 545, 4):
                            draw.rectangle((x, y, x + 1, y + 6), fill="black")
                    image.save(path)
                    return bounds

                def controls(_):
                    if not events:
                        return [opening]
                    version = header if result != "wrong version" else Control(
                        "Text", ("main  ·  v1.0.0",), "", header.bounds, True)
                    if events[-1] == opening.center:
                        return [version, find, bold, exit_editor]
                    return [version, find, bold, exit_editor, body]

                def click(x, y):
                    events.append((x, y))
                    if y in (420, 444):
                        body.keyboard_focused = result != "unfocused" and (result != "retry" or y == 444)
                        body.value = fixture.BEFORE if result == "wrong value" else fixture.AFTER

                api = Mock(spec=native.Windows)
                api.bounds.return_value = bounds
                api.controls.side_effect = controls
                api.capture.side_effect = capture
                api.click.side_effect = click
                driver = run.DesktopCase(api, 1, None, Path(root), Mock())
                with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
                    if result in ("first click", "retry"):
                        driver.open_saved_editor(SimpleNamespace(label="v1.0.1"), "reopen.png")
                    else:
                        reason = "saved editor version" if result == "wrong version" else "focused saved DOCX UIA Edit"
                        with self.assertRaisesRegex(run.WaitTimeout, reason):
                            driver.open_saved_editor(SimpleNamespace(label="v1.0.1"), "reopen.png")

                expected = [opening.center]
                if result != "wrong version":
                    expected += [("capture", None), ("capture", 420), ("capture", 420), (515, 420)]
                    if result != "first click":
                        expected += [("capture", 444), ("capture", 444), (515, 444)]
                    if result in ("first click", "retry"):
                        expected += ["reopen.png", exit_editor.center]
                self.assertEqual(events, expected)
                api.key.assert_not_called()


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


class ReleaseStore:
    def __init__(self, path):
        self.path = path
        self.repo = MemoryRevisions()

    def create(self):
        self.path.write_bytes(b"synthetic release fixture")
        return revisions.register(self.repo, fixture.TITLE, upload(docx(), ""))

    def append(self, document, data, text):
        return revisions.append(self.repo, self.repo.branch(document, "main"), upload(data, text), "QA")

    def versions(self, database, *, allow_empty=False):
        if database != self.path:
            raise AssertionError("Controller read outside the synthetic fixture")
        with self.repo.transaction():
            if allow_empty and not self.repo.documents:
                return []
            if len(self.repo.documents) != 1:
                raise ValueError("Expected exactly one document with the synthetic title")
            return [fixture.Version(row["document_id"], row["id"], row["base_id"], row["version_label"],
                                    self.repo.content(row["document_id"], row["id"]))
                    for row in self.repo.versions.values()]


class NewDocumentTitleTests(unittest.TestCase):
    def setUp(self):
        self.visible = (0, 0, 1024, 720)
        self.window = SimpleNamespace(element_info=SimpleNamespace(handle=42))
        self.api = Mock(spec=native.Windows)
        self.api.fixture_pid, self.api.fixture_hwnd = 123, 42
        self.api.focused.return_value = True
        self.api.bounds.return_value = self.api.visible_bounds.return_value = self.visible
        self.log = Mock()
        self.driver = run.DesktopCase(self.api, 123, self.window, None, self.log)
        self.typed = []

    def frame(self, offset=0, *, focused=False, modal="새 문서"):
        # UIA geometry from the first-launch failure in 47056229265.
        def control(role, label, bounds):
            left, top, right, bottom = bounds
            return Control(role, (label,), "", (left, top + offset, right, bottom + offset), True)

        search = Control("Edit", ("",), fixture.TITLE, (8, 115, 282, 136), True,
                         keyboard_focused=not focused)
        field = control("Edit", "", (317, 352, 605, 373))
        field.value = "".join(self.typed)
        field.keyboard_focused = focused
        return [search, control("Text", modal, (317, 305, 376, 329)),
                control("Text", "문서 제목", (317, 332, 372, 349)), field,
                control("Text", "파일 형식", (317, 376, 372, 393))]

    def test_recovers_missed_click_using_redrawn_modal_and_types_once(self):
        clicks = []
        self.api.click.side_effect = lambda x, y: clicks.append((x, y))

        def controls(_):
            return self.frame(8 if clicks else 0, focused=len(clicks) == 2)

        def key(character, shift):
            self.assertEqual(clicks, [(461, 362.5), (461, 370.5)])
            self.assertFalse(shift)
            self.typed.append(character)

        self.api.controls.side_effect = controls
        self.api.key.side_effect = key
        with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
            self.driver.enter_new_document_title()
        self.assertEqual(self.typed, list(fixture.TITLE))
        self.assertIn("moved since click", str(self.log.call_args_list))

    def test_sustained_unfocused_title_sends_no_keys(self):
        self.api.controls.side_effect = lambda _: self.frame()
        with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
            with self.assertRaisesRegex(run.WaitTimeout, "focused new document modal title Edit"):
                self.driver.enter_new_document_title()
        self.assertEqual(self.api.click.call_count, 2)
        self.api.key.assert_not_called()
        self.assertIn("keyboard_focused=false", str(self.log.call_args_list))

    def test_rejects_wrong_modal_ambiguous_field_and_clipped_field(self):
        wrong_modal = self.frame(modal="문서 등록")
        ambiguous = self.frame()
        ambiguous.append(Control("Edit", ("",), "", (317, 353, 600, 374), True))
        clipped = self.frame()
        clipped[3].bounds = (317, 352, 1025, 373)
        for frame in (wrong_modal, ambiguous, clipped):
            with self.subTest(frame=frame):
                self.api.controls.return_value = frame
                with patch.object(run, "wait_for", probe_frames):
                    with self.assertRaisesRegex(run.WaitTimeout, "unique visible"):
                        self.driver.enter_new_document_title()
                self.api.click.assert_not_called()
                self.api.key.assert_not_called()

    def test_fixture_identity_or_foreground_change_after_click_sends_no_keys(self):
        for change in ("PID", "HWND", "foreground"):
            with self.subTest(change=change):
                self.setUp()
                self.api.controls.side_effect = lambda _: self.frame(focused=True)

                def click(*_):
                    if change == "PID":
                        self.api.fixture_pid = 124
                    elif change == "HWND":
                        self.api.fixture_hwnd = 43
                    else:
                        self.api.focused.return_value = False

                self.api.click.side_effect = click
                with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
                    with self.assertRaises(run.Blocked) as error:
                        self.driver.enter_new_document_title()
                self.assertEqual(error.exception.kind, "fixture_focus_lost")
                self.api.click.assert_called_once()
                self.api.key.assert_not_called()

    def test_exact_value_must_come_from_the_modal_edit(self):
        # The background search already exposes the expected title. A missing
        # character in the actual title must still fail without retyping.
        self.api.controls.side_effect = lambda _: self.frame(focused=self.api.click.called)
        self.api.key.side_effect = lambda character, _: self.typed.append(character) if character != "a" else None
        with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
            with self.assertRaisesRegex(run.WaitTimeout, "modal title Edit value"):
                self.driver.enter_new_document_title()
        self.api.click.assert_called_once()
        self.assertEqual([call.args[0] for call in self.api.key.call_args_list], list(fixture.TITLE))

    def test_macos_retains_ax_title_entry(self):
        api = Mock(spec=native.Mac)
        api.bounds.return_value = self.visible
        title = Control("AXStaticText", ("문서 제목",), "", (317, 332, 372, 349), True)
        field = Control("AXTextField", (), "", (317, 352, 605, 373), True)
        api.controls.side_effect = [[title], [field], [
            Control("AXTextField", (), fixture.TITLE, field.bounds, True),
        ]]
        driver = run.DesktopCase(api, 123, self.window, None, self.log)
        with patch.object(run, "wait_for", probe_frames), patch.object(run.time, "sleep"):
            driver.enter_new_document_title()
        api.click.assert_called_once_with(*field.center)
        self.assertEqual([call.args[0] for call in api.key.call_args_list], list(fixture.TITLE))


class WindowsCreateTests(unittest.TestCase):
    def setUp(self):
        visible = (0, 0, 1024, 720)
        self.api = Mock(spec=native.Windows)
        self.api.fixture_pid, self.api.fixture_hwnd = 123, 42
        self.api.focused.return_value = True
        self.api.bounds.return_value = self.api.visible_bounds.return_value = visible
        self.log = Mock()
        window = SimpleNamespace(element_info=SimpleNamespace(handle=42))
        self.driver = run.DesktopCase(self.api, 123, window, None, self.log)
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(scratch) / "gitdoc-ui-qa.sqlite3"
        self.storage = ReleaseStore(self.database)
        self.enterContext(patch.object(fixture, "versions", self.storage.versions))
        self.enterContext(patch.object(run, "wait_for", probe_frames))
        self.enterContext(patch.object(run.time, "sleep"))
        self.initial = None

    def create(self):
        self.storage.create()
        if self.initial is None:
            self.initial, = fixture.versions(self.database)

    @staticmethod
    def modal():
        return [
            Control("Text", ("새 문서",), "", (317, 305, 376, 329), True, runtime_id=(42, 1)),
            Control("Text", ("문서 제목",), "", (317, 332, 372, 349), True),
            Control("Edit", ("",), fixture.TITLE, (317, 352, 605, 373), True),
            Control("Text", ("파일 형식",), "", (317, 376, 372, 393), True),
            Control("ComboBox", ("",), "DOCX", (317, 396, 417, 415), True),
            Control("Button", ("만들기",), "", (317, 418, 364, 437), True, runtime_id=(42, 2)),
            Control("Button", ("취소",), "", (372, 418, 406, 437), True),
        ]

    def editor(self, *, label=None):
        return [
            Control("Button", ("편집 종료",), "", (900, 50, 980, 70), True),
            Control("Text", (fixture.TITLE,), "", (310, 50, 500, 70), True),
            Control("Text", ("DOCX",), "", (510, 50, 560, 70), True),
            Control("Text", (f"main  ·  {label or self.initial.label}",), "", (580, 50, 740, 70), True),
        ]

    def test_missed_click_recovers_once_when_original_modal_and_db_are_unchanged(self):
        def click(*_):
            if self.api.click.call_count == 2:
                self.create()

        self.api.click.side_effect = click
        self.api.controls.side_effect = lambda _: self.editor() if self.initial else self.modal()
        self.assertEqual(self.driver.windows_create_docx(self.database), self.initial)
        self.assertEqual([call.args for call in self.api.click.call_args_list], [(340.5, 427.5)] * 2)
        self.assertEqual(fixture.versions(self.database), [self.initial])

    def test_pending_request_prevents_retry_even_if_idle_frame_returns_before_commit(self):
        busy = self.modal()
        busy[-2].enabled = False
        busy.append(Control("Text", ("수정안을 저장하는 중…",), "", (340, 440, 505, 459), True))

        def eventually_ready():
            if self.initial is None:
                self.create()
            return self.editor()

        frames = iter([self.modal(), busy, busy, self.modal(), self.modal()])
        self.api.controls.side_effect = lambda _: next(frames, None) or eventually_ready()
        self.assertEqual(self.driver.windows_create_docx(self.database), self.initial)
        self.api.click.assert_called_once()

    def test_registered_document_blocks_retry_until_matching_editor_is_ready(self):
        self.api.click.side_effect = lambda *_: self.create()

        def controls(_):
            if self.api.controls.call_count <= 5:
                return self.modal()
            if self.api.controls.call_count == 6:
                return self.editor(label="v9.9.9")
            return self.editor()

        self.api.controls.side_effect = controls
        self.assertEqual(self.driver.windows_create_docx(self.database), self.initial)
        self.assertEqual(self.api.controls.call_count, 7)
        self.api.click.assert_called_once()

    def test_changed_modal_button_title_or_format_never_retriggers_creation(self):
        for index, prop, value in ((0, "runtime_id", (42, 10)), (5, "runtime_id", (42, 20)),
                                   (2, "value", "different title"), (4, "value", "PDF")):
            with self.subTest(index=index, prop=prop):
                changed = self.modal()
                setattr(changed[index], prop, value)
                self.api.click.reset_mock()
                self.api.controls.side_effect = [self.modal(), *([changed] * 7)]
                with self.assertRaises(run.WaitTimeout):
                    self.driver.windows_create_docx(self.database)
                self.api.click.assert_called_once()
                self.assertEqual(fixture.versions(self.database, allow_empty=True), [])

    def test_commit_between_retry_snapshot_and_final_db_check_prevents_retry(self):
        def controls(_):
            if self.api.controls.call_count == 5:
                self.create()
                return self.modal()
            return self.editor() if self.initial else self.modal()

        self.api.controls.side_effect = controls
        self.assertEqual(self.driver.windows_create_docx(self.database), self.initial)
        self.api.click.assert_called_once()

    def test_same_pid_with_different_hwnd_blocks_retry(self):
        def click(*_):
            self.api.fixture_hwnd = 43

        self.api.click.side_effect = click
        self.api.controls.return_value = self.modal()
        with self.assertRaisesRegex(run.Blocked, "PID or HWND changed"):
            self.driver.windows_create_docx(self.database)
        self.api.click.assert_called_once()

    def test_duplicate_at_retry_fails_before_reading_another_ui_snapshot(self):
        snapshots_at_retry = []

        def click(*_):
            if self.api.click.call_count == 2:
                snapshots_at_retry.append(self.api.controls.call_count)
                self.create()
                self.create()

        self.api.click.side_effect = click
        self.api.controls.return_value = self.modal()
        with self.assertRaisesRegex(ValueError, "exactly one document"):
            self.driver.windows_create_docx(self.database)
        self.assertEqual(self.api.click.call_count, 2)
        self.assertEqual(snapshots_at_retry, [self.api.controls.call_count])

    def test_second_missed_click_times_out_without_more_input(self):
        self.api.controls.return_value = self.modal()
        with self.assertRaisesRegex(run.WaitTimeout, "ready Windows editor"):
            self.driver.windows_create_docx(self.database)
        self.assertEqual(self.api.click.call_count, 2)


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
        for name, revised_data, text, change_base in handoff_cases():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                database = Path(directory) / "gitdoc-ui-qa.sqlite3"
                storage = ReleaseStore(database)
                document = storage.create()
                original, = storage.versions(database)
                revised = storage.append(document, revised_data, text)
                if change_base:
                    replacement = docx(("tamper", ''))
                    replacement_hash = sha256(replacement).hexdigest()
                    storage.repo.objects[replacement_hash] = replacement
                    storage.repo.versions[original.version_id].update(sha256=replacement_hash, size=len(replacement))
                versions = storage.versions(database)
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
        self.storage = ReleaseStore(self.database)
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
                document = test.storage.create()
                original, = fixture.versions(database)
                revised = docx((fixture.LEFT, ""), (fixture.NEW, "<w:b/>"), (fixture.RIGHT, ""))
                test.storage.append(document, revised, fixture.AFTER)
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
                    test.storage.repo.versions[saved.version_id]["version_label"] = "v9.9.9"

        @contextmanager
        def desktop(api, launch, native, env, evidence, log, name, used_pids):
            self.assertEqual((launch, native), (self.launch, self.native))
            self.assertEqual(env["DOCVERS_DB"], str(self.database))
            self.assertEqual(env["HOME"], self.env["HOME"])
            self.assertFalse(self.handoff.exists())
            stages.append(name)
            if failure == "startup timeout" and name == "reopen":
                raise run.StartupFocusBlocked("Timed out waiting for foreground")
            yield SyntheticDesktop()
            if name == "first-launch":
                shots = ("02-blank-docx.png", "03-marker-selection.png", "03-bold-applied.png",
                         "03-bold-removed.png", "03-save-dialog.png", "04-saved-version.png")
            else:
                shots = () if failure == "missing screenshot" else ("05-reopened-docx.png",)
            for shot in shots:
                Image.new("RGB", (8, 8)).save(evidence / shot)

        api = object.__new__(native.Mac if self.platform == "darwin" else native.Windows)
        with patch.object(run.sys, "platform", self.platform), patch.dict(os.environ, self.env), \
                patch.object(fixture, "versions", self.storage.versions), patch.object(run, "desktop", desktop), \
                patch.object(run, "desktop_api", return_value=api), patch.object(run, "check_office"), \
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

    def assert_web_consumes_handoff(self):
        web_db = self.work / "web-copy.sqlite3"
        result = subprocess.run(
            [sys.executable, "-B", "-c", """
import json
from pathlib import Path
from shutil import copyfile
import sys
from unittest.mock import patch
from release_driver import desktop_fixture

context = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
destination = Path(sys.argv[2])
with patch("release_driver.backup_database", side_effect=copyfile) as backup:
    print(json.dumps(desktop_fixture(context, context["build"], destination)))
backup.assert_called_once_with(Path(context["database"]).resolve(), destination)
""", str(self.context_file), str(web_db)],
            cwd=Path(run.__file__).resolve().parents[1] / "web",
            capture_output=True, text=True, check=True, timeout=10)
        web = json.loads(result.stdout)
        original, saved = self.storage.versions(self.database)
        self.assertEqual(web["document_id"], original.document_id)
        self.assertEqual(web["original_version_id"], original.version_id)
        self.assertEqual(web["saved_version_id"], saved.version_id)
        self.assertEqual(web["original_sha256"], original.digest)
        self.assertEqual(web["saved_sha256"], saved.digest)
        self.assertEqual(web_db.read_bytes(), self.database.read_bytes())
        self.assertEqual(fixture.verify(original, [original, saved]), saved)

    def test_macos_handoff_is_consumed_by_web_comparison(self):
        self.context("macos")
        stages, case = self.run_controller()
        self.assertEqual((stages, case["status"], case["failure_kind"]), (["first-launch", "reopen"], "pass", None))
        self.assertEqual([entry["path"] for entry in case["evidence"]], [
            "desktop-driver/actions.log",
            "desktop-driver/02-blank-docx.png",
            "desktop-driver/03-marker-selection.png",
            "desktop-driver/03-bold-applied.png",
            "desktop-driver/03-bold-removed.png",
            "desktop-driver/03-save-dialog.png",
            "desktop-driver/04-saved-version.png",
            "desktop-driver/05-reopened-docx.png",
        ])
        self.assert_web_consumes_handoff()

    def test_macos_startup_timeout_retries_only_reopen_and_preserves_handoff(self):
        self.context("macos")
        stages, case = self.run_controller("startup timeout")
        self.assertEqual(stages, ["first-launch", "reopen", "reopen-retry"])
        self.assertEqual(case["status"], "pass")
        self.assert_web_consumes_handoff()

    def test_windows_uses_the_controller_executable_and_report_contract(self):
        self.context("windows")
        stages, case = self.run_controller()
        self.assertEqual((stages, case["status"]), (["first-launch", "reopen"], "pass"))
        self.assertTrue(self.handoff.is_file())
        self.assert_web_consumes_handoff()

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
