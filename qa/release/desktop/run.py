"""Run the installed GitDoc DOCX desktop case in a dedicated interactive session."""

import argparse
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import threading
import time
from contextlib import contextmanager

import fixture
from native import Blocked, Mac, Windows, contains_rect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from installed import record, runtime_paths
from verify import read_json, require, verify_evidence

APPLE_DEVELOPER_ID = "anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
CASE_ID = "desktop.docx.create-format-save-reopen"
RELEASE_CASE_ID = "desktop.docx.selection-save-reopen"
WORKSPACE = "gitdoc-ui-qa"


def digest(path):
    with path.open("rb") as stream:
        checksum = sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def run_command(args, log, timeout=90, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=timeout, **kwargs)
    log(f"{Path(args[0]).name} exit={result.returncode}\n{result.stdout.strip()}\n{result.stderr.strip()}")
    return result


def diagnostic_output(output, env, *paths):
    # The child only receives a fixture environment. Collapse runner-specific
    # paths and bound the text sent to the shared release report.
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    roots = set()
    for path in (*paths, Path.home(), env["HOME"], env["TMPDIR"]):
        if path:
            for variant in (Path(path).absolute(), Path(os.path.realpath(path))):
                roots.update((str(variant), variant.as_posix(), variant.as_uri()))
    for root in sorted(roots, key=len, reverse=True):
        output = re.sub(re.escape(root), "<fixture-path>", output, flags=re.IGNORECASE if os.name == "nt" else 0)
    output = "".join(c if c.isprintable() or c in "\n\t" else " " for c in output)
    if len(output) > 4096:
        output = output[:2048] + "\n<output truncated>\n" + output[-2048:]
    return output.strip() or "<empty>"


def windows_signature(path, log):
    powershell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    env = dict(os.environ, GITDOC_QA_SIGNATURE_FILE=str(path))
    probe = run_command([powershell, "-NoProfile", "-NonInteractive", "-Command",
                         "$ErrorActionPreference='Stop';"
                         "$s=Get-AuthenticodeSignature -LiteralPath $env:GITDOC_QA_SIGNATURE_FILE;"
                         "Write-Output $s.Status; if ($s.Status -ne 'Valid') {exit 2}"], log, env=env)
    if probe.returncode != 0 or probe.stdout.strip() != "Valid":
        raise Blocked("package_signature", f"Authenticode is not valid for {path.name}")


class ProcessTree:
    """Remember descendants while the root is alive and verify recorded identities at cleanup."""

    def __init__(self, args, env, out, log, name, *, streams=None):
        import psutil

        self.ps = psutil
        self.log, self.name, self.seen = log, name, {}
        self.stop = threading.Event()
        if streams is None:
            with (out / f"{name}.log").open("wb") as stream:
                self.child = subprocess.Popen(args, env=env, cwd=out, stdin=subprocess.DEVNULL,
                                              stdout=stream, stderr=subprocess.STDOUT)
        else:
            self.child = subprocess.Popen(args, env=env, cwd=out, stdin=subprocess.DEVNULL,
                                          stdout=streams[0], stderr=streams[1],
                                          start_new_session=sys.platform == "darwin")
        try:
            self.root = psutil.Process(self.child.pid)
        except psutil.NoSuchProcess:
            raise RuntimeError(f"{name} exited during startup with status {self.child.wait()}") from None
        self.observe()
        self.monitor = threading.Thread(target=self.watch, daemon=True)
        self.monitor.start()

    def observe(self):
        ps = self.ps
        running = set(self.seen.values()) | {self.root}
        for process in running:
            try:
                children = process.children(recursive=True) if process.is_running() else []
            except (ps.NoSuchProcess, ps.AccessDenied):
                children = []
            for item in (process, *children):
                if item in self.seen:
                    continue
                self.seen[item] = item
                try:
                    name = item.exe()
                except (ps.NoSuchProcess, ps.AccessDenied):
                    name = "<exited or inaccessible>"
                self.log(f"{self.name} fixture PID {item.pid} executable={name}")

    def watch(self):
        while not self.stop.wait(0.10):
            self.observe()

    def desktop_pid(self, executable, *, root_only=False, allow_exited=False):
        expected = os.path.normcase(str(executable.resolve()))
        matches = []
        for item in ((self.root,) if root_only else list(self.seen)):
            try:
                if item.is_running() and os.path.normcase(str(Path(item.exe()).resolve())) == expected:
                    matches.append(item.pid)
            except (self.ps.NoSuchProcess, self.ps.AccessDenied):
                pass
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise RuntimeError(f"Multiple fixture processes match the desktop executable: {matches}")
        if self.child.poll() is not None and not allow_exited:
            raise RuntimeError(f"Installed launcher exited with status {self.child.returncode}")
        return None

    def finish(self, graceful=None):
        try:
            if graceful is not None:
                graceful()
            self.child.wait(timeout=12)
        except (OSError, subprocess.TimeoutExpired) as error:
            self.log(f"{self.name} graceful exit: {error}")
        finally:
            self.stop.set()
            self.monitor.join()
            self.observe()
            processes = list(self.seen)
            _, alive = self.ps.wait_procs(processes, timeout=4)
            forced = bool(alive)
            for method in ("terminate", "kill"):
                if not alive:
                    break
                for item in alive:
                    try:
                        if item.is_running():
                            self.log(f"{self.name} {method} fixture PID {item.pid}")
                            getattr(item, method)()
                    except self.ps.NoSuchProcess:
                        pass
                _, alive = self.ps.wait_procs(alive, timeout=4)
            self.child.poll()
            self.log(f"{self.name} PID exit check status={self.child.returncode} "
                     f"recorded={[p.pid for p in processes]} remaining={[p.pid for p in alive]}")
            if alive:
                raise RuntimeError(f"Fixture processes still alive: {[p.pid for p in alive]}")
            if forced:
                raise RuntimeError("Fixture required forced termination. See the PID exit log.")


@contextmanager
def installed(args, package, out, env, log):
    root = out / "Applications"
    root.mkdir()
    if args.target == "macos":
        if run_command(["/usr/bin/codesign", "--verify", "--strict",
                        f"-R={APPLE_DEVELOPER_ID}", str(package)], log).returncode:
            raise Blocked("package_signature", "The candidate DMG requires an Apple Developer ID signature")
        mount = out / "image"
        mount.mkdir()
        result = run_command(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint",
                              str(mount), str(package)], log, timeout=180)
        if result.returncode:
            raise RuntimeError("Could not mount the candidate DMG")
        bundle = root / "GitDoc.app"
        try:
            if run_command(["/usr/bin/ditto", str(mount / "GitDoc.app"), str(bundle)], log,
                           timeout=180).returncode:
                raise RuntimeError("Could not copy GitDoc.app out of the candidate DMG")
        finally:
            if run_command(["/usr/bin/hdiutil", "detach", str(mount)], log).returncode:
                raise RuntimeError("Could not detach the fixture DMG")
        commands = (
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
            ["/usr/bin/codesign", "-dv", "--verbose=2", str(bundle)],
            ["/usr/sbin/spctl", "--assess", "--type", "execute", "--verbose=2", str(bundle)],
        )
        for command in commands:
            result = run_command(command, log)
            if result.returncode or "Signature=adhoc" in result.stderr:
                raise Blocked("package_signature", "A trusted signed macOS app is required")
        contents = bundle / "Contents"
        with (contents / "Info.plist").open("rb") as stream:
            metadata = plistlib.load(stream)
        if any(metadata.get(key) != args.version for key in ("CFBundleShortVersionString", "CFBundleVersion")):
            raise ValueError("Installed macOS bundle version does not match the candidate")
        engine = contents / "Resources/app"
        launch = contents / "MacOS/GitDoc"
        native = contents / "MacOS/gitdoc-desktop"
    else:
        location = root / "GitDoc"
        setup = ProcessTree([str(package), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                             "/SP-", f"/DIR={location}", "/TASKS=", f"/LOG={out / 'setup.log'}"],
                            env, out, log, "installer")
        try:
            if setup.child.wait(timeout=240):
                raise RuntimeError(f"Windows setup exited with status {setup.child.returncode}")
        finally:
            setup.finish()
        engine = location / "app"
        launch = native = location / "gitdoc-desktop.exe"
        windows_signature(native, log)
    if (engine / "PACKAGED").read_text(encoding="utf-8-sig").strip() != args.version:
        raise ValueError("Installed engine version does not match the candidate")
    log(f"Installed version={args.version} launcher={launch} native={native}")
    yield launch, native


class WaitTimeout(RuntimeError):
    pass


class StartupFocusBlocked(Blocked):
    def __init__(self, message):
        super().__init__("fixture_focus_lost", message)


def wait_for(description, probe, timeout=35):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = probe()
        if value:
            return value
        time.sleep(0.15)
    raise WaitTimeout(f"Timed out waiting for {description}")


def paper_point(path, bounds, toolbar_bottom, *, rendered_text=False):
    """Locate the white DOCX canvas or the fixture's rendered first line."""
    from PIL import Image

    with Image.open(path) as source:
        image = source.convert("RGB")
        if source.info.get("icc_profile"):
            from io import BytesIO
            from PIL import ImageCms

            image = ImageCms.profileToProfile(image, BytesIO(source.info["icc_profile"]),
                                               ImageCms.createProfile("sRGB"))
    pixels = image.load()
    width, height = image.size
    left, top, right, bottom = bounds
    scale_x, scale_y = width / (right - left), height / (bottom - top)
    start = max(0, round((toolbar_bottom - top) * scale_y))
    step = max(2, round(4 * scale_x))
    depth = round(45 * scale_y)
    def matches(color, expected):
        return all(abs(channel - target) <= 5 for channel, target in zip(color, expected))

    white, canvas = (255, 255, 255), (232, 236, 242)
    for y in range(start, height - 2 * depth, step):
        begin = None
        for x in range(step, width - step, step):
            color = pixels[x, y]
            if matches(color, white):
                if begin is None:
                    begin = x
                continue
            if begin is None:
                continue
            if (x - begin >= width * 0.25
                    and matches(pixels[min(width - 1, x + 2 * step), y], canvas)
                    and matches(pixels[max(0, begin - 3 * step), y], canvas)):
                center = (begin + x) // 2
                if all(matches(pixels[center, y + offset], white) for offset in (depth, 2 * depth)):
                    if rendered_text:
                        # In the saved fixture, clicks need to hit the first
                        # paragraph. The blank page accepts clicks across the canvas.
                        ink = first_line_ink(pixels, height, begin, x, y, depth)
                        if ink is None:
                            return None
                        ink_x, ink_y = ink
                        return left + ink_x / scale_x, top + ink_y / scale_y
                    return left + center / scale_x, top + (y + 2 * depth) / scale_y
            begin = None
    return None


def first_line_ink(pixels, height, left, right, top, depth):
    # Scan inside the page margins, away from its border and the ruler.
    margin = (right - left) // 20
    start, end = left + margin, right - margin
    bottom = min(height, top + max(2 * depth, (right - left) // 4))
    for y in range(top + depth // 4, bottom):
        if min(*pixels[start, y], *pixels[end, y]) < 250:
            break
        dark = [x for x in range(start + 1, end) if max(pixels[x, y]) < 128]
        if len(dark) >= 3:
            return dark[len(dark) // 2], y
    return None


class DesktopCase:
    STATIC_TEXT = ("AXStaticText", "AXHeading", "Text")
    FIELD = ("AXTextField", "Edit")
    EDIT = (*FIELD, "AXTextArea", "Document")
    PUSH_BUTTON = ("AXButton", "Button")
    BUTTON = (*PUSH_BUTTON, "AXCheckBox", "CheckBox")
    FORMAT_PICKER = ("AXPopUpButton", "ComboBox")

    def __init__(self, api, pid, window, out, log):
        self.api, self.pid, self.window, self.out, self.log = api, pid, window, out, log

    def guard(self):
        if not self.api.focused(self.pid):
            raise Blocked("fixture_focus_lost", "Fixture window lost foreground focus")

    def find_in_tree(self, description, select):
        def locate():
            self.guard()
            return select(self.api.controls(self.window))
        node = wait_for(description, locate)
        self.log(f"AX/UIA {description}: {node.role} {node.bounds}")
        return node

    def find(self, description, predicate):
        return self.find_in_tree(description, lambda controls: self.unique(controls, predicate))

    @staticmethod
    def unique(controls, predicate):
        matches = [node for node in controls if predicate(node)]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def labeled(node, label):
        return label in node.labels

    @classmethod
    def usable(cls, node, roles, label):
        left, top, right, bottom = node.bounds
        return (node.role in roles and node.enabled and cls.labeled(node, label)
                and right > left and bottom > top)

    def label(self, label):
        return self.find(label, lambda node: self.labeled(node, label))

    def button(self, label):
        return self.find(label, lambda node: self.usable(node, self.BUTTON, label))

    def select_docx(self):
        label = self.label("파일 형식")
        left, top, _, bottom = label.bounds
        tolerance = max(1, bottom - top)

        def below_label(node):
            x, y, right, lower = node.bounds
            return (node.role in self.FORMAT_PICKER and node.enabled
                    and abs(x - left) < tolerance and 0 <= y - bottom < tolerance
                    and right > x and lower > y)

        self.click(self.find("document format picker below 파일 형식", below_label).center)
        # egui selectable buttons can be exposed as checkboxes on macOS.
        option = "DOCX · 문서"
        self.click(self.button(option).center)

        def popup_closed():
            self.guard()
            return not any(self.labeled(node, option) for node in self.api.controls(self.window))

        wait_for("document format popup to close", popup_closed)

    def submit_save_modal(self):
        def select(controls):
            # egui exposes the contents without a named dialog in the macOS
            # capture. Its heading and reason field anchor the submit row.
            nodes = list(controls)
            heading = self.unique(nodes, lambda node: self.usable(
                node, self.STATIC_TEXT, "수정안 저장"))
            reason = self.unique(nodes, lambda node: self.usable(
                node, self.FIELD, "변경 사유 (선택)"))
            if heading is None or reason is None:
                return None
            left, top, right, bottom = reason.bounds
            spacing = bottom - top
            if abs(left - heading.bounds[0]) >= spacing or not 0 <= top - heading.bounds[3] < 3 * spacing:
                return None

            def in_submit_row(node):
                x, y, r, _ = node.bounds
                return left - 1 <= x < r <= right + 1 and 0 <= y - bottom < spacing

            submit = self.unique(nodes, lambda node: in_submit_row(node)
                                 and self.usable(node, self.PUSH_BUTTON, "저장"))
            cancel = self.unique(nodes, lambda node: in_submit_row(node)
                                 and self.usable(node, self.PUSH_BUTTON, "취소"))
            if submit and cancel and submit.bounds[2] <= cancel.bounds[0]:
                return submit
            return None

        submit = self.find_in_tree("save modal submit button", select)
        bounds = self.shot("03-save-dialog.png")
        if not contains_rect(bounds, submit.bounds):
            raise Blocked("fixture_geometry", "Save control is outside the fixture capture")
        self.click(submit.center)

    def click(self, point):
        self.guard()
        left, top, right, bottom = self.api.bounds(self.window)
        x, y = point
        if not (left < x < right and top < y < bottom):
            raise RuntimeError("Refusing to click outside the fixture window")
        self.log(f"Click {round(x)},{round(y)}")
        self.guard()
        self.api.click(x, y)
        time.sleep(0.18)

    def keys(self, keys, shift=False):
        self.log(f"Keys {list(keys)!r} shift={shift}")
        for key in keys:
            self.guard()
            self.api.key(key, shift)
            time.sleep(0.055)

    def text(self, text):
        return self.find(f"editor value {text!r}", lambda node: node.role in self.EDIT and node.value == text)

    def shot(self, filename):
        self.guard()
        self.log(f"Screenshot {filename}")
        return self.api.capture(self.pid, self.window, self.out / filename)

    def workspace(self, version, database):
        self.label(f"GitDoc v{version}")
        self.find("isolated workspace", lambda node: any(label.startswith(database.stem + " · ")
                                                         for label in node.labels))

    def locate_paper(self, screenshot="02-blank-docx.png", *, rendered_text=False):
        def select(controls):
            node = self.unique(controls, lambda node: self.labeled(node, "진하게"))
            if node is None or node.role not in self.BUTTON:
                return None
            left, top, right, bottom = node.bounds
            if all(map(isfinite, node.bounds)) and right > left and bottom > top:
                return node
            return None

        # The blank editor can disable Bold until the body is focused.
        toolbar = self.find_in_tree("진하게 ribbon anchor", select)
        bounds = self.shot(screenshot)
        if not contains_rect(bounds, toolbar.bounds):
            raise Blocked("fixture_geometry", "DOCX toolbar is outside the fixture capture")
        return paper_point(self.out / screenshot, bounds, toolbar.bounds[3], rendered_text=rendered_text)

    def stable_saved_body_point(self):
        with TemporaryDirectory(dir=self.out) as scratch:
            screenshot = Path(Path(scratch).name) / "paper.png"
            previous = None

            def stable_paper():
                nonlocal previous
                point = self.locate_paper(screenshot, rendered_text=True)
                stable = point == previous
                previous = point
                return point if stable else None

            return wait_for("stable rendered saved DOCX body coordinates", stable_paper)

    def verify_windows_saved_body(self):
        def focused_body():
            self.guard()
            body = self.unique(self.api.controls(self.window), lambda node:
                               self.usable(node, ("Edit",), "") and node.keyboard_focused)
            return body if body is not None and body.value == fixture.AFTER else None

        description = f"focused saved DOCX UIA Edit value {fixture.AFTER!r}"
        for attempt in range(2):
            self.click(self.stable_saved_body_point())
            try:
                body = wait_for(description, focused_body, timeout=5)
                self.log(f"UIA {description}: {body.bounds}")
                return
            except WaitTimeout as error:
                if attempt:
                    raise
                self.log(f"{error}. Recapturing the current rendered page before retrying once.")

    def windows_creation_controls(self, hwnd):
        def guard():
            if (self.api.fixture_pid, self.api.fixture_hwnd) != (self.pid, hwnd):
                raise Blocked("fixture_focus_lost", "New document fixture PID or HWND changed")
            self.guard()

        guard()
        nodes = self.api.controls(self.window)
        visible = self.api.visible_bounds()
        guard()
        return nodes, visible

    def windows_creation_fields(self, nodes, visible):
        heading, label, format_label = [
            self.unique(nodes, lambda node: self.usable(node, ("Text",), name)
                        and contains_rect(visible, node.bounds))
            for name in ("새 문서", "문서 제목", "파일 형식")
        ]
        if heading is None or label is None or format_label is None:
            return None

        # The egui provider exposes an unnamed Edit between the two labels.
        left, top, _, bottom = label.bounds
        spacing = bottom - top
        if (abs(heading.bounds[0] - left) > 1 or abs(format_label.bounds[0] - left) > 1
                or not 0 <= top - heading.bounds[3] < spacing):
            return None
        field = self.unique(nodes, lambda node: self.usable(node, ("Edit",), "")
                            and abs(node.bounds[0] - left) <= 1
                            and 0 <= node.bounds[1] - bottom < spacing
                            and 0 <= format_label.bounds[1] - node.bounds[3] < spacing)
        if field is not None and contains_rect(visible, field.bounds):
            return heading, label, field, format_label
        return None

    def windows_title_input(self):
        hwnd = self.window.element_info.handle

        def locate():
            fields = self.windows_creation_fields(*self.windows_creation_controls(hwnd))
            if fields is not None:
                _, label, field, _ = fields
                return label, field

        description = "unique visible 새 문서 modal Edit below 문서 제목"
        self.log(f"Windows new document title: UIA modal branch PID={self.pid} HWND={hwnd}")
        for attempt in range(1, 3):
            label, field = wait_for(description, locate)
            if field.value != "":
                raise RuntimeError("Expected an empty new document modal title before typing")
            self.log(f"UIA new document title click {attempt}/2: label={label.bounds} Edit={field.bounds}")
            self.click(field.center)
            reason = "no fresh modal snapshot"

            def focused():
                nonlocal reason
                modal = locate()
                if modal is None:
                    reason = "unique visible modal title Edit missing"
                    return None
                current_label, current_field = modal
                if (current_label.bounds, current_field.bounds) != (label.bounds, field.bounds):
                    reason = "modal title label or Edit moved since click"
                    return None
                if current_field.value != "":
                    raise RuntimeError("New document modal title changed before typing")
                if not current_field.keyboard_focused:
                    reason = "modal title Edit keyboard_focused=false"
                    return None
                return current_field

            try:
                wait_for("focused new document modal title Edit", focused, timeout=2)
            except WaitTimeout:
                self.log(f"UIA new document title click {attempt}/2 failed: {reason}")
                if attempt == 2:
                    raise
            else:
                break

        def typed_title():
            modal = locate()
            return modal is not None and modal[1].value == fixture.TITLE

        self.log("UIA new document modal title Edit keyboard_focused=true")
        self.keys(fixture.TITLE)
        wait_for(f"new document modal title Edit value {fixture.TITLE!r}", typed_title)
        self.log(f"UIA new document modal title Edit value verified: {fixture.TITLE!r}")

    def enter_new_document_title(self):
        if isinstance(self.api, Windows):
            self.windows_title_input()
            return
        self.log("macOS new document title: AX modal branch")
        title = self.label("문서 제목")
        field = self.find("new document title input", lambda node: node.role in self.EDIT and node.enabled
                          and abs(node.bounds[1] - title.bounds[3]) < max(16, title.bounds[3] - title.bounds[1]))
        self.click(field.center)
        self.keys(fixture.TITLE)
        self.text(fixture.TITLE)

    def windows_create_target(self, nodes, visible):
        fields = self.windows_creation_fields(nodes, visible)
        if fields is None or any(
                self.labeled(node, label) for node in nodes
                for label in ("DOCX · 문서", "수정안을 저장하는 중…")):
            return None
        heading, _, field, format_label = fields
        left, top, _, bottom = format_label.bounds
        spacing = bottom - top
        picker = self.unique(nodes, lambda node: self.usable(node, ("ComboBox",), "")
                             and abs(node.bounds[0] - left) <= 1
                             and 0 <= node.bounds[1] - bottom < spacing
                             and contains_rect(visible, node.bounds))
        if field.value != fixture.TITLE or picker is None or picker.value != "DOCX":
            return None

        def submit_row(label):
            return self.unique(nodes, lambda node: self.usable(node, ("Button",), label)
                               and 0 <= node.bounds[1] - picker.bounds[3] < spacing
                               and field.bounds[0] <= node.bounds[0] < node.bounds[2] <= field.bounds[2]
                               and contains_rect(visible, node.bounds))

        submit, cancel = submit_row("만들기"), submit_row("취소")
        if submit is None or cancel is None or submit.bounds[2] > cancel.bounds[0]:
            return None
        # The provider flattens the modal. Compare the anchored controls and
        # visible text so an error below the row also disqualifies a retry.
        controls = tuple((node.runtime_id, node.bounds, node.value)
                         for node in (*fields, picker, submit, cancel))
        labels = tuple(sorted((node.labels, node.bounds) for node in nodes
                              if node.role == "Text" and contains_rect(visible, node.bounds)))
        return submit, (controls, labels), bool(heading.runtime_id and submit.runtime_id)

    def windows_create_docx(self, database):
        hwnd = self.window.element_info.handle

        def initial_version():
            versions = fixture.versions(database, allow_empty=True)
            if len(versions) > 1:
                raise ValueError("Expected one initial DOCX version after creation")
            return versions[0] if versions else None

        submit, original_target, identifiable = wait_for(
            "active Windows new document modal with the synthetic title and DOCX",
            lambda: self.windows_create_target(*self.windows_creation_controls(hwnd)))
        if initial_version() is not None:
            raise ValueError("Expected an empty isolated DB before clicking 만들기")
        self.log(f"Windows 만들기 click 1/2: PID={self.pid} HWND={hwnd} button={submit.bounds}")
        self.click(submit.center)

        retry_eligible = identifiable
        retry_button = None

        def created_editor():
            nonlocal retry_eligible, retry_button
            version = initial_version()
            nodes, visible = self.windows_creation_controls(hwnd)
            target = self.windows_create_target(nodes, visible)
            if version is not None or target is None or target[1] != original_target:
                retry_eligible = False
            retry_button = target[0] if retry_eligible else None
            if version is None or any(self.labeled(node, "새 문서") for node in nodes):
                return None
            required = ((self.PUSH_BUTTON, "편집 종료"), (self.STATIC_TEXT, fixture.TITLE),
                        (self.STATIC_TEXT, "DOCX"), (self.STATIC_TEXT, f"main  ·  {version.label}"))
            if all(self.unique(nodes, lambda node: self.usable(node, roles, label)
                               and contains_rect(visible, node.bounds)) for roles, label in required):
                return version if initial_version() == version else None
            return None

        description = "one initial DOCX in the isolated DB and its ready Windows editor"
        try:
            return wait_for(description, created_editor, timeout=5)
        except WaitTimeout:
            # Refresh both observations at the retry boundary. Once the DB or
            # modal has shown any transition, keep waiting for the first click.
            version = created_editor()
            if version is not None:
                return version
            if retry_button is not None and initial_version() is None:
                self.log(f"Windows 만들기 click 2/2: unchanged idle DOCX modal and empty DB; "
                         f"PID={self.pid} HWND={hwnd} button={retry_button.bounds}")
                self.click(retry_button.center)
            else:
                self.log("Windows 만들기 retry skipped: original idle modal or empty DB could not be confirmed")
        return wait_for(description, created_editor, timeout=30)

    def bold_state(self, enabled):
        return self.find(f"진하게 toggle {'on' if enabled else 'off'}", lambda node:
                         self.usable(node, self.BUTTON, "진하게") and node.toggled == int(enabled))

    def exercise(self, version, database):
        self.workspace(version, database)
        self.shot("01-installed-workspace.png")
        self.click(self.button("＋ 새 문서").center)
        self.enter_new_document_title()
        self.select_docx()
        if isinstance(self.api, Windows):
            original = self.windows_create_docx(database)
        else:
            self.click(self.button("만들기").center)
            self.button("편집 종료")
            created = wait_for("new DOCX in the isolated DB",
                               lambda: fixture.versions(database) if database.is_file() else None)
            original, = created
        fixture.blank_paragraphs(original)
        self.log(f"Created blank OOXML DOCX version {original.version_id} ({original.digest})")

        self.click(wait_for("rendered blank DOCX page", self.locate_paper))
        self.keys(fixture.BEFORE)
        self.text(fixture.BEFORE)
        self.keys(["left"] * len(fixture.RIGHT))
        self.keys(["left"] * len(fixture.OLD), shift=True)
        self.keys(fixture.NEW)
        self.text(fixture.AFTER)
        self.keys(["left"] * len(fixture.NEW), shift=True)
        bold = self.bold_state(False)
        self.shot("03-marker-selection.png")
        self.click(bold.center)
        bold = self.bold_state(True)
        self.shot("03-bold-applied.png")
        self.click(bold.center)
        bold = self.bold_state(False)
        self.shot("03-bold-removed.png")
        self.click(bold.center)
        self.bold_state(True)
        self.click(self.button("수정안 저장").center)
        self.submit_save_modal()
        self.button("본문 편집")
        saved = fixture.verify(original, fixture.versions(database))
        self.open_saved_editor(saved, "04-saved-version.png")
        if fixture.verify(original, fixture.versions(database)) != saved:
            raise ValueError("Saved revision changed while reopening in the same session")
        self.log(f"Same-session reopen preserved original and saved DOCX version {saved.version_id} "
                 f"({saved.digest}), with only {fixture.NEW!r} bold")
        return original, saved

    def reopen(self, version, database, saved):
        self.workspace(version, database)
        self.click(self.button(f"{fixture.TITLE}  {saved.label}").center)
        self.open_saved_editor(saved, "05-reopened-docx.png")

    def open_saved_editor(self, saved, screenshot):
        self.click(self.button("본문 편집").center)
        header = f"main  ·  {saved.label}"
        self.find("saved editor version", lambda node: self.usable(node, self.STATIC_TEXT, header))
        if isinstance(self.api, Windows):
            self.verify_windows_saved_body()
            self.shot(screenshot)
        else:
            self.click(self.button("찾기·바꾸기").center)
            search = self.find("find input", lambda node: self.usable(node, self.FIELD, "찾을 문구"))
            self.click(search.center)
            self.keys(fixture.NEW)
            self.click(self.button("다음 찾기").center)
            self.text(fixture.AFTER)
            self.shot(screenshot)
            self.click(self.button("닫기").center)
        self.click(self.button("편집 종료").center)


def fixture_env(out, database):
    system_variables = {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERNAME",
        "USERDOMAIN", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
        "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "PUBLIC", "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL", "LC_CTYPE", "__CF_USER_TEXT_ENCODING",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in system_variables}
    profile = out / "profile"
    for name, path in {
        "HOME": profile, "USERPROFILE": profile, "APPDATA": profile / "Roaming",
        "LOCALAPPDATA": profile / "Local", "XDG_DATA_HOME": profile / "data",
        "TMPDIR": out / "temp", "TMP": out / "temp", "TEMP": out / "temp",
    }.items():
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env["DOCVERS_DB"] = str(database)
    env["PATH"] = os.pathsep.join([str(Path(os.environ["SystemRoot"]) / "System32"), os.environ["SystemRoot"]]
                                if os.name == "nt" else ["/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    return env


@contextmanager
def desktop(api, launch, native, env, out, log, name, used_pids):
    with TemporaryFile(dir=env["TMPDIR"]) as stdout, TemporaryFile(dir=env["TMPDIR"]) as stderr:
        try:
            with desktop_process(api, launch, native, env, out, log, name, (stdout, stderr), used_pids) as case:
                yield case
        finally:
            for label, stream in (("stdout", stdout), ("stderr", stderr)):
                stream.seek(0)
                log(f"{name} {label}: {diagnostic_output(stream.read(8192), env, native.parent, out)}")


@contextmanager
def desktop_process(api, launch, native, env, out, log, name, streams, used_pids):
    process = ProcessTree([str(launch)], env, out, log, name, streams=streams)
    pid, window = None, None
    try:
        def native_pid():
            return process.desktop_pid(native, root_only=(launch == native))

        pid = wait_for("native desktop fixture PID", native_pid)
        if pid in used_pids:
            raise Blocked("fixture_process_identity", f"Native PID {pid} was already used by this run")
        used_pids.add(pid)

        def foreground_window():
            nonlocal window
            status = process.child.poll()
            if status is not None and (pid == process.child.pid or status != 0):
                raise RuntimeError(f"GitDoc launcher PID {process.child.pid} exited with status {status}")
            if native_pid() != pid:
                raise Blocked("fixture_process_identity", f"Native fixture PID {pid} changed during startup")
            if window is None or isinstance(api, Mac):
                window = api.window(pid)
            if window is not None and api.activate(pid, window):
                return window

        try:
            window = wait_for(f"ready foreground GitDoc window for PID {pid}", foreground_window, timeout=20)
        except WaitTimeout as error:
            raise StartupFocusBlocked(str(error)) from error
        log(f"{name} verified foreground window for native PID {pid}")
        case = DesktopCase(api, pid, window, out, log)
        try:
            yield case
        except Exception:
            if api.focused(pid):
                try:
                    case.shot(f"{name}-failure.png")
                    controls = [vars(node) for node in api.controls(window)]
                    write_json(out / f"{name}-accessibility.json", controls)
                except Exception as error:
                    log(f"Could not collect fixture window diagnostics: {error}")
            raise
    finally:
        original_error = sys.exc_info()[1]

        def close_fixture():
            if process.desktop_pid(native, root_only=(launch == native), allow_exited=True) == pid:
                api.close(pid, window)

        try:
            process.finish(close_fixture if pid is not None and (window is not None or isinstance(api, Mac)) else None)
        except Exception as error:
            if isinstance(original_error, StartupFocusBlocked):
                raise Blocked("fixture_cleanup", f"{name} could not exit normally before retry: {error}") from error
            if original_error is None:
                raise
            log(f"{name} cleanup also failed: {error}")


def desktop_api(target, log):
    try:
        import PIL
        import psutil

        return Mac(log) if target == "macos" else Windows(log)
    except ImportError as error:
        raise Blocked("runner_dependencies", f"Install the desktop QA requirements: {error}") from error


def save_and_reopen(api, launch, native, version, database, env, out, log):
    used_pids = set()
    with desktop(api, launch, native, env, out, log, "first-launch", used_pids) as case:
        original, saved = case.exercise(version, database)
    try:
        with desktop(api, launch, native, env, out, log, "reopen", used_pids) as case:
            case.reopen(version, database, saved)
    except StartupFocusBlocked:
        if not isinstance(api, Mac):
            raise
        log("macOS reopen activation timed out and the fixture exited normally. Retrying once.")
        with desktop(api, launch, native, env, out, log, "reopen-retry", used_pids) as case:
            case.reopen(version, database, saved)
    if fixture.verify(original, fixture.versions(database)) != saved:
        raise ValueError("Saved revision changed while reopening")
    handoff = fixture.handoff(database, original, saved)
    log("Post-restart read-only SQLite and OOXML verification " + json.dumps(handoff))
    return handoff


def execute(args, out, log, result):
    log(f"Host OS {platform.platform()} architecture={platform.machine()}")
    log(f"Case {CASE_ID} target={args.target} commit={args.commit} version={args.version} "
        f"expected_package_sha256={args.package_sha256} isolated_session_declared={args.isolated_session}")
    if args.package is None or not args.package.is_file():
        raise Blocked("package_missing", f"Candidate installer unavailable: {args.package}")
    result["package_sha256"] = digest(args.package)
    log(f"Candidate {args.package.name} observed_package_sha256={result['package_sha256']}")
    if args.package_sha256 is None:
        raise Blocked("package_identity_missing", "A trusted candidate SHA-256 is required before installation")
    if result["package_sha256"] != args.package_sha256:
        raise ValueError("Candidate installer SHA-256 differs from the supplied release identity")
    expected_suffix = ".dmg" if args.target == "macos" else ".exe"
    if args.package.suffix.lower() != expected_suffix:
        raise ValueError(f"Expected a candidate {expected_suffix} installer")
    host = {"darwin": "macos", "win32": "windows"}.get(sys.platform)
    if host != args.target or not args.isolated_session:
        raise Blocked("interactive_session", "An explicitly reserved isolated session on the target OS is required")
    staging = out / "candidate"
    staging.mkdir()
    package = staging / args.package.name
    shutil.copyfile(args.package, package)
    if digest(package) != args.package_sha256:
        raise ValueError("Staged installer SHA-256 differs from the supplied release identity")
    if args.target == "windows":
        windows_signature(package, log)
    api = desktop_api(args.target, log)

    database = out / (WORKSPACE + ".sqlite3")
    env = fixture_env(out, database)
    log(f"Synthetic database {database}")
    with installed(args, package, out, env, log) as (launch, native):
        handoff = save_and_reopen(api, launch, native, args.version, database, env, out, log)
    if digest(package) != args.package_sha256 or digest(args.package) != args.package_sha256:
        raise ValueError("Installer digest changed during QA")
    write_json(out / "web-handoff.json", handoff)


def context_path(context, key, *, exists=True):
    path = Path(context[key])
    require(path.is_absolute(), f"Controller {key} must be an absolute path")
    return path.resolve(strict=exists)


def controller_fixture(context, context_file):
    build = context["build"]
    target = build["target"]
    host = {"darwin": "macos", "win32": "windows"}.get(sys.platform)
    if target != host or os.environ.get("GITHUB_ACTIONS") != "true":
        raise Blocked("interactive_session", "An isolated Actions desktop on the target OS is required")

    work = context_path(context, "workspace")
    scratch = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    require(work.parent == scratch and work.name.startswith("gitdoc-installed-")
            and context_file.resolve(strict=True).parent == work,
            "Expected the controller's disposable Actions workspace")
    root = context_path(context, "install_root")
    require(root == work / ("GitDoc.app" if target == "macos" else "GitDoc") and root.is_dir(),
            "Installed root differs from the controller's fixture installation")
    *expected, native = runtime_paths(root, target)
    app, python, launch = (context_path(context, key) for key in ("app", "python", "executable"))
    require((app, python, launch) == tuple(path.resolve(strict=True) for path in expected)
            and all(root in path.parents for path in (app, python, launch))
            and app.is_dir() and python.is_file() and launch.is_file()
            and native.is_file() and native.resolve().is_relative_to(root),
            "Desktop executable or engine paths differ from the candidate installation")
    require((app / "PACKAGED").read_text(encoding="ascii").strip() == build["version"],
            "Installed engine version differs from the candidate")
    package = context_path(context, "package")
    require(package.name == build["package_name"] and digest(package) == build["package_sha256"],
            "Candidate package name or SHA-256 differs from the controller build")

    database, handoff = (context_path(context, key, exists=False) for key in ("database", "handoff"))
    for key, path in (("database", database), ("handoff", handoff)):
        require(path.parent == work and not path.exists() and not Path(context[key]).is_symlink(),
                f"Controller {key} must be a fresh path in the synthetic workspace")
    sidecars = [database.with_name(database.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    require(handoff not in (database, *sidecars) and not any(path.exists() or path.is_symlink() for path in sidecars),
            "Synthetic database or its SQLite sidecars overlap the handoff or already exist")
    require(Path(os.environ["DOCVERS_DB"]).resolve() == database,
            "Inherited DOCVERS_DB differs from the synthetic database")
    env = fixture_env(work, database)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        path = Path(os.environ[key]).resolve(strict=True)
        require(path.is_dir() and work in path.parents, f"Inherited {key} is outside the synthetic workspace")
        env[key] = str(path)
    return package, app, python, launch, native, database, handoff, env


def check_office(context, python, app, env, log):
    setup = context.get("office_setup")
    log(f"LibreOffice preparation outcome={setup}")
    if setup != "success":
        raise Blocked("office_dependency", f"LibreOffice setup did not succeed (setup={setup}). "
                      "See the platform's LibreOffice preparation step for the original error.")
    office = Path(context.get("soffice") or "")
    if not office.is_absolute() or not office.is_file():
        raise Blocked("office_dependency", f"Prepared LibreOffice executable is unavailable: {office}")
    env["DOCVERS_SOFFICE"] = str(office)
    probe = """
import os
from pathlib import Path
import subprocess
import sys

from office_oxide import create_from_markdown
from pypdf import PdfReader
from preview import (BUNDLED_BIN, PreviewError, convert, executable, macos_office_socket,
                     run_converter, run_office_converter)

def sandbox_probe(label, args, folder):
    try:
        output = run_converter(args, folder, timeout=5)
    except PreviewError as error:
        cause = error.__cause__
        status = getattr(cause, "returncode", type(cause).__name__)
        data = getattr(cause, "stderr", None) or getattr(cause, "stdout", None) or b""
    else:
        status, data = 0, output
    detail = data[:512].decode("utf-8", "replace").strip()
    print(f"macOS sandbox {label} exit={status}: {detail or '<empty>'}", flush=True)

def macos_diagnostics(converter, folder):
    try:
        signature = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--strict", converter], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"macOS converter signature check unavailable: {type(error).__name__}", flush=True)
    else:
        data = signature.stderr[:512].decode("utf-8", "replace").strip()
        print(f"macOS converter signature exit={signature.returncode}: {data or '<empty>'}", flush=True)
    profile = folder / "profile"
    try:
        version = run_office_converter(converter, ["--version"], profile, folder, timeout=5)
    except PreviewError as error:
        cause = error.__cause__
        print(f"macOS soffice --version failed: {getattr(cause, 'returncode', type(cause).__name__)}", flush=True)
    else:
        print(f"macOS soffice version: {version[:128].decode('utf-8', 'replace').strip()}", flush=True)
    check = '''
import os, sys, tempfile
for path in (os.environ["HOME"], os.environ["TMPDIR"], sys.argv[1]):
    with tempfile.TemporaryFile(dir=path):
        pass
'''
    sandbox_probe("HOME/TMPDIR/profile writes",
                  [sys.executable, "-I", "-B", "-c", check, str(profile / "user")], folder)

def check_macos_network_policy(folder):
    # Keep this check on the real converter launcher and exercise only bind.
    # Neither the IPv4 probe nor the AF_UNIX probes transmit data.
    socket_path = macos_office_socket((folder / "policy-profile").resolve().as_uri())
    check = '''
import socket, sys
from pathlib import Path

path = Path(sys.argv[1])
with socket.socket(socket.AF_UNIX) as local:
    local.bind(str(path))
    try:
        local.listen(1)
    finally:
        path.unlink()

unrelated = path.with_name(path.name + "-denied")
for family, address in ((socket.AF_UNIX, str(unrelated)), (socket.AF_INET, ("127.0.0.1", 0))):
    with socket.socket(family) as candidate:
        try:
            candidate.bind(address)
        except PermissionError:
            continue
        if family == socket.AF_UNIX:
            unrelated.unlink()
        raise RuntimeError(f"Sandbox allowed an unexpected bind for {family.name}")
'''
    run_converter([sys.executable, "-I", "-B", "-c", check, socket_path], folder, timeout=5,
                  macos_socket=socket_path)
    print("macOS sandbox: Office socket bind passed; unrelated AF_UNIX and IPv4 binds denied", flush=True)

folder = Path(sys.argv[1])
source, pdf = folder / "sample.docx", folder / "sample.pdf"
marker = "GitDoc synthetic converter preflight"
converter = None
stage = "soffice"
try:
    converter = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    print(f"LibreOffice executable={os.access(converter, os.X_OK)} "
          f"macOS_sandbox={sys.platform == 'darwin'}", flush=True)
    for key in ("HOME", "TMPDIR"):
        path = Path(os.environ[key])
        print(f"{key} directory={path.is_dir()} writable={os.access(path, os.W_OK)}", flush=True)
    create_from_markdown(marker, "docx", str(source))
    convert(source, pdf, "docx")
    if not pdf.is_file():
        raise PreviewError("LibreOffice exited without producing a PDF")
    pages = PdfReader(pdf).pages
    if len(pages) != 1 or marker not in pages[0].extract_text():
        raise PreviewError("LibreOffice did not preserve the synthetic marker on one PDF page")
    print("LibreOffice exit=0; extracted the synthetic PDF marker", flush=True)
    if sys.platform == "darwin":
        stage = "macOS network policy probe"
        check_macos_network_policy(folder)
except PreviewError as error:
    cause = error.__cause__
    profile = folder / "profile" / "user"
    print(f"profile directory={profile.is_dir()} writable={os.access(profile, os.W_OK)} "
          f"registry={(profile / 'registrymodifications.xcu').is_file()}", flush=True)
    if isinstance(cause, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
        status = getattr(cause, "returncode", "timeout")
        for label in ("stdout", "stderr"):
            data = getattr(cause, label, None) or b""
            print(f"{stage} {label}: {data[:2048].decode('utf-8', 'replace').strip() or '<empty>'}",
                  file=sys.stderr, flush=True)
        if stage == "soffice" and converter and sys.platform == "darwin" and not isinstance(cause, subprocess.TimeoutExpired):
            macos_diagnostics(converter, folder)
            try:
                check_macos_network_policy(folder)
            except PreviewError as policy_error:
                policy_cause = policy_error.__cause__
                detail = (getattr(policy_cause, "stderr", None) or b"")[:512].decode("utf-8", "replace").strip()
                print(f"macOS network policy probe exit={getattr(policy_cause, 'returncode', type(policy_cause).__name__)}: "
                      f"{detail or '<empty>'}", flush=True)
        sys.exit(f"{stage} command exit={status}")
    sys.exit(str(cause or error))
"""
    try:
        with TemporaryDirectory(prefix="office-probe-", dir=env["TMPDIR"]) as folder:
            probe_env = dict(env, SAL_LOG="+WARN.sal.osl.pipe+WARN.desktop.app")
            result = subprocess.run([str(python), "-E", "-s", "-B", "-c", probe, folder],
                                    capture_output=True, timeout=75, cwd=app, env=probe_env, stdin=subprocess.DEVNULL)
    except OSError as error:
        raise Blocked("office_dependency", f"LibreOffice probe failed (setup={setup}): {error.strerror}") from None
    except subprocess.TimeoutExpired as error:
        result = subprocess.CompletedProcess([], "timeout", error.stdout or b"", error.stderr or b"")
    paths = (app, office, python, Path(env["DOCVERS_DB"]).parent)
    stdout = diagnostic_output(result.stdout, env, *paths)
    stderr = diagnostic_output(result.stderr, env, *paths)
    log(f"LibreOffice preflight exit={result.returncode}\nstdout: {stdout}\nstderr: {stderr}")
    if result.returncode:
        detail = "installed Python timed out" if result.returncode == "timeout" else stderr.splitlines()[-1]
        raise Blocked("office_dependency", f"LibreOffice probe failed (setup={setup}): {detail}")


def controller_main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    args = parser.parse_args(argv)
    context = read_json(args.context)
    build = context["build"]
    output = context_path(context, "output")
    work = context_path(context, "workspace")
    require(not (work.is_relative_to(output) or output.is_relative_to(work)),
            "Evidence directory must be separate from the install and synthetic workspace")
    result = args.result.resolve()
    require(result.parent == output and not result.exists() and not args.result.is_symlink(),
            "Controller result must be a new file in the evidence directory")
    out = output / "desktop-driver"
    out.mkdir()
    actions = out / "actions.log"
    status, kind = "pass", None
    captures = []
    with actions.open("w", encoding="utf-8") as stream:
        lock = threading.Lock()

        def log(message):
            with lock:
                print(message, file=stream, flush=True)

        try:
            log(f"Installed desktop QA target={build['target']} commit={build['commit']} "
                f"version={build['version']} package_sha256={build['package_sha256']}")
            package, app, python, launch, native, database, handoff, env = controller_fixture(context, args.context)
            check_office(context, python, app, env, log)
            api = desktop_api(build["target"], log)
            manifest = save_and_reopen(api, launch, native, build["version"], database, env, out, log)
            require(digest(package) == build["package_sha256"], "Installer digest changed during desktop QA")
            from PIL import Image

            for name in ("02-blank-docx.png", "03-marker-selection.png", "03-bold-applied.png",
                         "03-bold-removed.png", "03-save-dialog.png", "04-saved-version.png", "05-reopened-docx.png"):
                shot = out / name
                try:
                    require(shot.resolve(strict=True).is_relative_to(out), "screenshot escapes evidence directory")
                    with Image.open(shot, formats=["PNG"]) as image:
                        image.verify()
                    captures.append({"path": shot.relative_to(output).as_posix(), "sha256": digest(shot)})
                except (OSError, ValueError, SyntaxError) as error:
                    raise Blocked("desktop_evidence", f"{name}: {error}") from error
            observed = ("Observed bold off, on, off, and on through accessibility, then saved and reopened "
                        "the DOCX with only the selected marker bold.")
        except (Exception, KeyboardInterrupt) as error:
            import traceback

            status, kind = ("blocked", "environment") if isinstance(error, (Blocked, KeyboardInterrupt)) else (
                "fail", "product")
            reason = error.kind if isinstance(error, Blocked) else type(error).__name__
            observed = f"{reason}: {error}"
            log(traceback.format_exc())

    case = record(build, RELEASE_CASE_ID, status, kind, observed, actions, output)
    if status == "pass":
        case["evidence"].extend(captures)
        verify_evidence(output, case["evidence"], RELEASE_CASE_ID)
    write_json(result, [case])
    if status == "pass":
        try:
            write_json(handoff, {**manifest, "synthetic": True, **{
                key: build[key] for key in ("commit", "version", "package_sha256")
            }})
        except OSError as error:
            with actions.open("a", encoding="utf-8") as stream:
                print(f"Could not write desktop handoff: {error}", file=stream)
            write_json(result, [record(build, RELEASE_CASE_ID, "blocked", "environment",
                                       f"Could not write desktop handoff: {error}", actions, output)])
    return 0


def local_main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=("macos", "windows"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--package", type=Path)
    parser.add_argument("--package-sha256")
    parser.add_argument("--output", required=True, type=Path, help="New evidence directory")
    parser.add_argument("--isolated-session", action="store_true",
                        help="Confirm this is an exclusively reserved, disposable interactive desktop")
    args = parser.parse_args(argv)
    for field, pattern in (("commit", r"[0-9a-f]{40}"), ("version", r"\d+\.\d+\.\d+"),
                           ("package_sha256", r"[0-9a-f]{64}")):
        value = getattr(args, field)
        if value is not None and not re.fullmatch(pattern, value):
            parser.error(f"invalid {field}")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = {"case_id": CASE_ID, "target": args.target, "status": "pass", "commit": args.commit,
              "version": args.version, "package_sha256": None, "evidence": [], "failure_kind": None}

    with (out / "actions.log").open("w", encoding="utf-8") as stream:
        lock = threading.Lock()

        def log(message):
            with lock:
                print(message, file=stream, flush=True)

        try:
            execute(args, out, log, result)
        except Blocked as error:
            result.update(status="blocked", failure_kind=error.kind)
            log(str(error))
        except (Exception, KeyboardInterrupt) as error:
            import traceback

            result.update(status="fail", failure_kind=type(error).__name__)
            log(traceback.format_exc())
    result["evidence"] = sorted(file.name for file in out.iterdir()
                                if file.is_file() and not file.name.endswith(".tmp"))
    write_json(out / "result.json", result)
    print(json.dumps(result))
    return {"pass": 0, "fail": 1, "blocked": 2}[result["status"]]


def main():
    def interrupted(signum, _frame):
        raise KeyboardInterrupt(f"Received signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    argv = sys.argv[1:]
    if any(arg.split("=", 1)[0] in {"--context", "--result"} for arg in argv):
        return controller_main(argv)
    return local_main(argv)


if __name__ == "__main__":
    sys.exit(main())
