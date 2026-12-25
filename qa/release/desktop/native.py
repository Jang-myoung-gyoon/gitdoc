"""OS accessibility locators, guarded native input and window-only screenshots."""

from dataclasses import dataclass
import ctypes
import os
import subprocess
import time


class Blocked(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def contains_rect(outer, inner):
    left, top, right, bottom = inner
    return outer[0] <= left < right <= outer[2] and outer[1] <= top < bottom <= outer[3]


@dataclass
class Control:
    role: str
    labels: tuple
    value: str
    bounds: tuple
    enabled: bool
    selected_text: str = ""
    keyboard_focused: bool = False
    runtime_id: tuple = ()
    toggled: int | None = None

    @property
    def center(self):
        l, t, r, b = self.bounds
        return (l + r) / 2, (t + b) / 2


class Mac:
    def __init__(self, log):
        import AppKit
        import ApplicationServices as ax
        import Quartz as q

        self.appkit, self.ax, self.q = AppKit, ax, q
        self.log = log
        session = q.CGSessionCopyCurrentDictionary() or {}
        console = bool(session.get("kCGSSessionOnConsoleKey"))
        logged_in = bool(session.get("kCGSSessionLoginDoneKey") or session.get("kCGSessionLoginDoneKey"))
        unlocked = not bool(session.get("CGSSessionScreenIsLocked"))
        display = q.CGDisplayIsActive(q.CGMainDisplayID())
        try:
            same_user = os.stat("/dev/console").st_uid == os.getuid() != 0
        except OSError:
            same_user = False
        log(f"macOS desktop probes on_console={console} login_done={logged_in} unlocked={unlocked} "
            f"display_active={bool(display)} console_uid_matches={same_user}")
        if not (console and logged_in and unlocked and display and same_user):
            raise Blocked("interactive_session", "A logged-in macOS fixture console is required")
        trusted = ax.AXIsProcessTrusted()
        capture = q.CGPreflightScreenCaptureAccess()
        log(f"macOS permission probes accessibility={trusted} screen_capture={capture}")
        if not trusted or not capture:
            raise Blocked("desktop_permissions", "Accessibility and Screen Recording are required in the fixture session")

    def attr(self, node, key, default=None):
        error, value = self.ax.AXUIElementCopyAttributeValue(node, key, None)
        return value if error == 0 and value is not None else default

    def window(self, pid):
        app = self.ax.AXUIElementCreateApplication(pid)
        self.ax.AXUIElementSetMessagingTimeout(app, 1.0)
        windows = self.attr(app, "AXWindows", [])
        matches = [win for win in windows if self.owns_window(pid, win) and self.attr(win, "AXTitle") == "GitDoc"]
        return matches[0] if len(matches) == 1 else None

    def owns_window(self, pid, window):
        status, owner = self.ax.AXUIElementGetPid(window, None)
        return status == 0 and owner == pid

    def running_app(self, pid):
        app = self.appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None and app.processIdentifier() == pid and not app.isTerminated():
            return app
        return None

    def bounds(self, obj):
        position, size = self.attr(obj, "AXPosition"), self.attr(obj, "AXSize")
        if position is None or size is None:
            return (0, 0, 0, 0)
        ok_pos, point = self.ax.AXValueGetValue(position, self.ax.kAXValueCGPointType, None)
        ok_size, extent = self.ax.AXValueGetValue(size, self.ax.kAXValueCGSizeType, None)
        if not (ok_pos and ok_size):
            return (0, 0, 0, 0)
        return point.x, point.y, point.x + extent.width, point.y + extent.height

    def controls(self, window):
        stack = [window]
        for _ in range(2500):
            if not stack:
                break
            node = stack.pop()
            stack.extend(reversed(self.attr(node, "AXChildren", [])))
            role = self.attr(node, "AXRole", "")
            value = self.attr(node, "AXValue", "")
            toggled = int(value) if role == "AXCheckBox" and value in (0, 1, 2) else None
            value = value if isinstance(value, str) else ""
            labels = tuple(filter(None, (self.attr(node, "AXTitle", ""), self.attr(node, "AXDescription", ""))))
            if role == "AXStaticText" and value:
                labels += (value,)
            yield Control(role, labels, value, self.bounds(node), self.attr(node, "AXEnabled", True),
                          toggled=toggled)

    def focused(self, pid):
        app = self.appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return app is not None and app.processIdentifier() == pid

    def activate(self, pid, window):
        # AppKit updates running application state on the main run loop.
        self.appkit.NSRunLoop.currentRunLoop().runUntilDate_(
            self.appkit.NSDate.dateWithTimeIntervalSinceNow_(0.25))
        app = self.running_app(pid)
        ready = app is not None and app.isFinishedLaunching()
        owned = self.owns_window(pid, window)
        if not (ready and owned):
            self.log(f"macOS fixture PID {pid} activation pending ready={ready} AX_owned={owned}")
            return False
        if not self.focused(pid):
            activated = app.activateWithOptions_(self.appkit.NSApplicationActivateIgnoringOtherApps)
            if not self.owns_window(pid, window):
                return False
            raised = self.ax.AXUIElementPerformAction(window, "AXRaise")
            self.log(f"macOS fixture PID {pid} activate={bool(activated)} AXRaise={raised}")
        return self.focused(pid) and self.owns_window(pid, window)

    def click(self, x, y):
        q = self.q
        for event in (q.kCGEventMouseMoved, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp):
            q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateMouseEvent(None, event, (x, y), q.kCGMouseButtonLeft))
            time.sleep(0.04)

    def key(self, name, shift=False):
        # ANSI virtual keycodes. The isolated fixture uses the US input source.
        layout = {"a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6,
                  "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
                  "r": 15, "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35,
                  "l": 37, "j": 38, "k": 40, "n": 45, "m": 46, " ": 49,
                  "left": 123, "right": 124}
        for down in (True, False):
            event = self.q.CGEventCreateKeyboardEvent(None, layout[name], down)
            self.q.CGEventSetFlags(event, self.q.kCGEventFlagMaskShift if shift else 0)
            self.q.CGEventPost(self.q.kCGHIDEventTap, event)

    def capture(self, pid, window, path):
        q = self.q
        windows = q.CGWindowListCopyWindowInfo(q.kCGWindowListOptionOnScreenOnly, q.kCGNullWindowID)
        bounds = self.bounds(window)
        matches = []
        for row in windows or []:
            if row["kCGWindowOwnerPID"] != pid or row["kCGWindowLayer"] != 0:
                continue
            area = row["kCGWindowBounds"]
            rect = (area["X"], area["Y"], area["X"] + area["Width"], area["Y"] + area["Height"])
            if all(abs(left - right) <= 2 for left, right in zip(rect, bounds)):
                matches.append(row["kCGWindowNumber"])
        if len(matches) != 1:
            raise RuntimeError("Could not identify a unique on-screen fixture window for capture")
        subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", str(matches[0]), str(path)],
                       check=True, timeout=10)
        return bounds

    def close(self, pid, window):
        if window is not None and self.owns_window(pid, window):
            button = self.attr(window, "AXCloseButton")
            if button is not None and self.owns_window(pid, button):
                if self.ax.AXUIElementPerformAction(button, "AXPress") == 0:
                    return
        app = self.running_app(pid)
        if app is not None:
            self.log(f"macOS fixture PID {pid} normal terminate={bool(app.terminate())}")


class Windows:
    STALE_RECTANGLE_HRESULT = 0x80040201
    CONTROL_SNAPSHOT_ATTEMPTS = 3

    def __init__(self, log):
        from ctypes import wintypes as wt

        self.log = log
        self.last_candidates = None
        self.fixture_hwnd = None
        self.fixture_pid = None
        self.fixture_monitor = None
        self.last_geometry = None
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi")
        self.configure_geometry(wt)
        self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        if not self.physical_coordinates():
            raise Blocked("fixture_geometry", "Per-monitor DPI awareness v2 is required for fixture coordinates")
        self.user32.OpenInputDesktop.restype = wt.HANDLE
        self.user32.CloseDesktop.argtypes = [wt.HANDLE]
        self.user32.GetUserObjectInformationW.argtypes = [
            wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
        ]
        self.user32.GetForegroundWindow.restype = wt.HWND
        self.user32.GetKeyboardLayout.argtypes = [wt.DWORD]
        self.user32.GetKeyboardLayout.restype = wt.HANDLE
        self.user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        self.user32.GetWindowThreadProcessId.restype = wt.DWORD
        self.enum_callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.user32.EnumWindows.argtypes = [self.enum_callback, wt.LPARAM]
        self.user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        self.user32.IsWindowVisible.argtypes = [wt.HWND]
        self.user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
        self.user32.GetWindow.restype = wt.HWND
        self.user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        session = wt.DWORD()
        got_session = kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
        desktop = self.user32.OpenInputDesktop(0, False, 0x0001)
        name = ctypes.create_unicode_buffer(256)
        size = wt.DWORD()
        if desktop:
            self.user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(size))
            self.user32.CloseDesktop(desktop)
        log(f"Windows desktop probes session={session.value} input_desktop={name.value!r} "
            f"input_desktop_accessible={bool(desktop)}")
        if not got_session or not session.value or name.value != "Default" or not self.user32.GetForegroundWindow():
            raise Blocked("interactive_session", "An unlocked interactive Windows fixture desktop is required")
        from comtypes import COMError
        from pywinauto import keyboard, mouse
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_element_info import UIAElementInfo

        def window_from_handle(hwnd):
            return UIAWrapper(UIAElementInfo(hwnd))

        self.window_from_handle = window_from_handle
        self.uia_error = COMError
        self.keyboard, self.mouse = keyboard, mouse
        self.wt = wt

    def configure_geometry(self, wt):
        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT),
                        ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

        self.monitor_info = MonitorInfo
        for function, args, result in (
            ("SetProcessDpiAwarenessContext", [wt.HANDLE], wt.BOOL),
            ("GetThreadDpiAwarenessContext", [], wt.HANDLE),
            ("AreDpiAwarenessContextsEqual", [wt.HANDLE, wt.HANDLE], wt.BOOL),
            ("MonitorFromWindow", [wt.HWND, wt.DWORD], wt.HMONITOR),
            ("GetMonitorInfoW", [wt.HMONITOR, ctypes.POINTER(MonitorInfo)], wt.BOOL),
            ("GetWindowRect", [wt.HWND, ctypes.POINTER(wt.RECT)], wt.BOOL),
            ("ShowWindowAsync", [wt.HWND, ctypes.c_int], wt.BOOL),
            ("SetForegroundWindow", [wt.HWND], wt.BOOL),
            ("IsZoomed", [wt.HWND], wt.BOOL),
            ("WindowFromPoint", [wt.POINT], wt.HWND),
            ("GetAncestor", [wt.HWND, wt.UINT], wt.HWND),
        ):
            call = getattr(self.user32, function)
            call.argtypes, call.restype = args, result
        self.dwm.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = wt.LONG

    def physical_coordinates(self):
        return self.user32.AreDpiAwarenessContextsEqual(
            self.user32.GetThreadDpiAwarenessContext(), ctypes.c_void_p(-4))

    def window(self, pid):
        candidates = self.native_windows(pid)
        matches = [hwnd for hwnd, title, visible, owned in candidates if title == "GitDoc" and visible and not owned]
        window, provider = None, None
        if len(matches) == 1:
            hwnd = matches[0]
            try:
                candidate = self.window_from_handle(hwnd)
                info = candidate.element_info
                handle, owner = info.handle, info.process_id
                if handle == hwnd and owner == pid and self.owner_pid(hwnd) == pid:
                    window = candidate
                    if (pid, hwnd) != (self.fixture_pid, self.fixture_hwnd):
                        self.fixture_monitor = self.last_geometry = None
                    self.fixture_hwnd = hwnd
                    self.fixture_pid = pid
                # Provider metadata is diagnostic. Identity comes from the
                # native owner and the UIA element's handle and process ID.
                provider = (handle, owner, info.control_type, info.element.CurrentProviderDescription)
            except self.uia_error as error:
                provider = type(error).__name__, getattr(error, "hresult", None)
        snapshot = pid, candidates, provider
        if snapshot != self.last_candidates:
            self.last_candidates = snapshot
            self.log(f"Windows fixture PID {pid} HWND/title/visible/owned={candidates!r} "
                     f"UIA HWND/PID/type/provider={provider!r}")
        return window

    def native_windows(self, pid):
        candidates = []

        @self.enum_callback
        def visit(hwnd, _):
            if self.owner_pid(hwnd) == pid:
                title = ctypes.create_unicode_buffer(256)
                self.user32.GetWindowTextW(hwnd, title, len(title))
                candidates.append((hwnd, title.value, bool(self.user32.IsWindowVisible(hwnd)),
                                   bool(self.user32.GetWindow(hwnd, 4))))  # GW_OWNER
            return True

        if not self.user32.EnumWindows(visit, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return sorted(candidates)

    def owner_pid(self, hwnd):
        owner = self.wt.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        return owner.value

    def bounds(self, window):
        rect = window.rectangle()
        return rect.left, rect.top, rect.right, rect.bottom

    def controls(self, _window):
        # A partial tree could hide a second matching control. Retry the
        # snapshot from the verified foreground HWND before exposing any rows.
        for attempt in range(self.CONTROL_SNAPSHOT_ATTEMPTS):
            window = self.fresh_focused_window()
            controls = []
            stale = self.collect_controls(window, controls)
            if stale is None:
                return controls
            if attempt + 1 == self.CONTROL_SNAPSHOT_ATTEMPTS:
                raise stale
            self.log(f"Windows child rectangle became stale (0x80040201); refreshing UIA tree "
                     f"({attempt + 1}/{self.CONTROL_SNAPSHOT_ATTEMPTS - 1})")
            time.sleep(0.15)

    def fresh_focused_window(self):
        pid, hwnd = self.fixture_pid, self.fixture_hwnd
        if not self.focused(pid):
            raise Blocked("fixture_focus_lost", "Fixture window lost foreground focus during UIA refresh")
        window = self.window_from_handle(hwnd)
        info = window.element_info
        if info.handle != hwnd or info.process_id != pid or not self.focused(pid):
            raise Blocked("fixture_focus_lost", "Refreshed UIA window does not match the foreground fixture")
        return window

    def collect_controls(self, window, controls):
        from pywinauto.uia_defines import NoPatternInterfaceError

        for node in window.descendants():
            try:
                bounds = self.bounds(node)
            except self.uia_error as error:
                if error.hresult & 0xFFFFFFFF != self.STALE_RECTANGLE_HRESULT:
                    raise
                return error
            info = node.element_info
            role = info.control_type
            label = node.window_text()
            value = ""
            selected_text = ""
            keyboard_focused = False
            runtime_id = ()
            toggled = None
            try:
                if (role, label) in (("Text", "새 문서"), ("Button", "만들기")):
                    runtime_id = tuple(info.element.GetRuntimeId() or ())
                if role in ("Button", "CheckBox") and label == "진하게":
                    try:
                        toggled = int(node.iface_toggle.CurrentToggleState)
                    except NoPatternInterfaceError:
                        pass
                if role == "ComboBox":
                    try:
                        value = node.iface_value.CurrentValue
                    except NoPatternInterfaceError:
                        pass
            except self.uia_error as error:
                if error.hresult & 0xFFFFFFFF != self.STALE_RECTANGLE_HRESULT:
                    raise
                return error
            if role in ("Edit", "Document"):
                try:
                    value = node.iface_value.CurrentValue
                except NoPatternInterfaceError:
                    try:
                        value = node.iface_text.DocumentRange.GetText(-1)
                    except NoPatternInterfaceError:
                        pass
                try:
                    keyboard_focused = bool(info.element.CurrentHasKeyboardFocus)
                    ranges = node.iface_text.GetSelection()
                    if ranges and ranges.Length == 1:
                        selected_text = ranges.GetElement(0).GetText(-1)
                except NoPatternInterfaceError:
                    pass
                except self.uia_error as error:
                    if error.hresult & 0xFFFFFFFF != self.STALE_RECTANGLE_HRESULT:
                        raise
                    return error
            controls.append(Control(role, (label,), value, bounds,
                                    node.is_enabled() and node.is_visible(), selected_text, keyboard_focused,
                                    runtime_id, toggled))

    def focused(self, pid):
        hwnd = self.user32.GetForegroundWindow()
        return bool(hwnd and hwnd == self.fixture_hwnd and self.owner_pid(hwnd) == pid)

    def activate(self, pid, window):
        hwnd = self.fixture_hwnd
        if (window.element_info.handle != hwnd or window.element_info.process_id != pid
                or self.fixture_pid != pid or self.owner_pid(hwnd) != pid):
            raise Blocked("fixture_focus_lost", "GitDoc fixture window changed identity before activation")
        if self.fixture_monitor is None:
            monitor = self.user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            if not monitor or self.owner_pid(hwnd) != pid or not self.user32.ShowWindowAsync(hwnd, 3):  # SW_MAXIMIZE
                raise Blocked("fixture_geometry", "Could not maximize the native fixture window")
            self.fixture_monitor = monitor
        if not self.user32.IsZoomed(hwnd):
            return False
        if not self.focused(pid):
            if self.owner_pid(hwnd) != pid:
                raise Blocked("fixture_focus_lost", "GitDoc fixture window changed owner after maximize")
            self.user32.SetForegroundWindow(hwnd)
        if not self.focused(pid):
            return False
        try:
            self.visible_bounds()
        except Blocked as error:
            if error.kind != "fixture_geometry":
                raise
            self.log(str(error))
            return False
        return True

    def window_geometry(self, hwnd):
        monitor = self.user32.MonitorFromWindow(hwnd, 0)  # MONITOR_DEFAULTTONULL
        info = self.monitor_info(cbSize=ctypes.sizeof(self.monitor_info))
        outer, frame = self.wt.RECT(), self.wt.RECT()
        if (not self.physical_coordinates() or not self.user32.IsZoomed(hwnd)
                or not monitor or monitor != self.fixture_monitor
                or not self.user32.GetMonitorInfoW(monitor, ctypes.byref(info))
                or not self.user32.GetWindowRect(hwnd, ctypes.byref(outer))
                or self.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) != 0):
            raise Blocked("fixture_geometry", "Could not verify maximized fixture geometry on its original monitor")
        return tuple((rect.left, rect.top, rect.right, rect.bottom)
                     for rect in (info.rcMonitor, info.rcWork, outer, frame))

    def visible_bounds(self):
        window = self.fresh_focused_window()
        hwnd = self.fixture_hwnd
        screen, work, outer, frame = self.window_geometry(hwnd)
        uia = self.bounds(window)
        geometry = screen, work, outer, frame, uia
        if geometry != self.last_geometry:
            self.log(f"Windows fixture HWND {hwnd} physical screen/work/window/visible/UIA={geometry!r}")
            self.last_geometry = geometry
        # GetWindowRect and UIA may include invisible resize borders. DWM
        # supplies the visible frame in physical pixels for the capture.
        if not (contains_rect(screen, work) and contains_rect(work, frame)
                and contains_rect(outer, uia) and contains_rect(uia, frame)):
            raise Blocked("fixture_geometry", "Fixture frame, UIA window and monitor work area disagree")
        if not self.focused(self.fixture_pid):
            raise Blocked("fixture_focus_lost", "Fixture lost foreground focus during geometry validation")
        return frame

    def click(self, x, y):
        x, y = round(x), round(y)
        l, t, r, b = self.visible_bounds()
        if not (l <= x < r and t <= y < b):
            raise Blocked("fixture_geometry", "Click is outside the visible fixture window")
        hit = self.user32.WindowFromPoint(self.wt.POINT(x, y))
        if (not hit or self.owner_pid(hit) != self.fixture_pid
                or self.user32.GetAncestor(hit, 2) != self.fixture_hwnd  # GA_ROOT
                or not self.focused(self.fixture_pid)):
            raise Blocked("fixture_geometry", "Click does not target the visible foreground fixture window")
        self.mouse.click(coords=(x, y))

    def key(self, name, shift=False):
        self.visible_bounds()
        thread = self.user32.GetWindowThreadProcessId(self.fixture_hwnd, None)
        layout = self.user32.GetKeyboardLayout(thread)
        if not layout or layout & 0xffff != 0x0409:
            raise Blocked("keyboard_layout", "Select the US keyboard layout in the fixture session")
        token = {"left": "{LEFT}", "right": "{RIGHT}"}.get(name, name)
        if not self.focused(self.fixture_pid):
            raise Blocked("fixture_focus_lost", "Fixture lost foreground focus before keyboard input")
        self.keyboard.send_keys(("+" if shift else "") + token, with_spaces=True, vk_packet=False)

    def capture(self, pid, window, path):
        from PIL import ImageGrab

        if pid != self.fixture_pid or window.element_info.handle != self.fixture_hwnd:
            raise Blocked("fixture_focus_lost", "Capture requested for a different fixture window")
        bounds = self.visible_bounds()
        l, t, r, b = bounds
        with ImageGrab.grab(bbox=bounds, all_screens=True) as image:
            if image.size != (r - l, b - t) or self.visible_bounds() != bounds:
                raise Blocked("fixture_geometry", "Fixture capture geometry changed during screen capture")
            image.save(path)
        return bounds

    def close(self, pid, window):
        hwnd = self.fixture_hwnd
        if window is None or window.element_info.handle != hwnd or self.owner_pid(hwnd) != pid:
            return
        if not self.user32.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE
            raise OSError(ctypes.get_last_error(), "Could not close the fixture window")
