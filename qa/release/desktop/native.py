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


@dataclass
class Control:
    role: str
    labels: tuple
    value: str
    bounds: tuple
    enabled: bool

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
        matches = [win for win in windows if self.attr(win, "AXTitle") == "GitDoc"]
        return matches[0] if len(matches) == 1 else None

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
            value = value if isinstance(value, str) else ""
            labels = tuple(filter(None, (self.attr(node, "AXTitle", ""), self.attr(node, "AXDescription", ""))))
            if role == "AXStaticText" and value:
                labels += (value,)
            yield Control(role, labels, value, self.bounds(node), self.attr(node, "AXEnabled", True))

    def focused(self, pid):
        app = self.appkit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return app is not None and app.processIdentifier() == pid

    def activate(self, pid, window):
        app = self.appkit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(self.appkit.NSApplicationActivateIgnoringOtherApps)
            self.ax.AXUIElementPerformAction(window, "AXRaise")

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

    def close(self, window):
        button = self.attr(window, "AXCloseButton")
        if button is not None:
            self.ax.AXUIElementPerformAction(button, "AXPress")


class Windows:
    def __init__(self, log):
        from ctypes import wintypes as wt

        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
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
        from pywinauto import Desktop, keyboard, mouse

        self.ui = Desktop(backend="uia")
        self.keyboard, self.mouse = keyboard, mouse
        self.wt = wt

    def window(self, pid):
        matches = self.ui.windows(process=pid, title="GitDoc", visible_only=True)
        return matches[0] if len(matches) == 1 else None

    def bounds(self, window):
        rect = window.rectangle()
        return rect.left, rect.top, rect.right, rect.bottom

    def controls(self, window):
        from pywinauto.uia_defines import NoPatternInterfaceError

        for node in window.descendants():
            value = ""
            if node.element_info.control_type in ("Edit", "Document"):
                try:
                    value = node.iface_value.CurrentValue
                except NoPatternInterfaceError:
                    try:
                        value = node.iface_text.DocumentRange.GetText(-1)
                    except NoPatternInterfaceError:
                        pass
            yield Control(node.element_info.control_type, (node.window_text(),), value,
                          self.bounds(node), node.is_enabled() and node.is_visible())

    def focused(self, pid):
        owner = self.wt.DWORD()
        self.user32.GetWindowThreadProcessId(self.user32.GetForegroundWindow(), ctypes.byref(owner))
        return owner.value == pid

    def activate(self, pid, window):
        window.set_focus()

    def click(self, x, y):
        self.mouse.click(coords=(round(x), round(y)))

    def key(self, name, shift=False):
        thread = self.user32.GetWindowThreadProcessId(self.user32.GetForegroundWindow(), None)
        layout = self.user32.GetKeyboardLayout(thread)
        if not layout or layout & 0xffff != 0x0409:
            raise Blocked("keyboard_layout", "Select the US keyboard layout in the fixture session")
        token = {"left": "{LEFT}", "right": "{RIGHT}"}.get(name, name)
        self.keyboard.send_keys(("+" if shift else "") + token, with_spaces=True, vk_packet=False)

    def capture(self, pid, window, path):
        from PIL import ImageGrab

        bounds = self.bounds(window)
        ImageGrab.grab(bbox=bounds, all_screens=True).save(path)
        return bounds

    def close(self, window):
        if not self.user32.PostMessageW(window.handle, 0x0010, 0, 0):  # WM_CLOSE
            raise OSError(ctypes.get_last_error(), "Could not close the fixture window")
