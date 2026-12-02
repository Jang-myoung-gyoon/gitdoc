"""Run the installed GitDoc DOCX desktop case in a dedicated interactive session."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

import fixture
from native import Blocked, Mac, Windows

APPLE_DEVELOPER_ID = "anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
CASE_ID = "desktop.docx.create-format-save-reopen"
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

    def __init__(self, args, env, out, log, name):
        import psutil

        self.ps = psutil
        self.log, self.name, self.seen = log, name, {}
        self.stop = threading.Event()
        with (out / f"{name}.log").open("wb") as stream:
            self.child = subprocess.Popen(args, env=env, cwd=out, stdin=subprocess.DEVNULL,
                                          stdout=stream, stderr=subprocess.STDOUT,
                                          start_new_session=sys.platform == "darwin")
        self.root = psutil.Process(self.child.pid)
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

    def desktop_pid(self, executable):
        expected = os.path.normcase(str(executable.resolve()))
        for item in list(self.seen):
            try:
                if item.is_running() and os.path.normcase(str(Path(item.exe()).resolve())) == expected:
                    return item.pid
            except (self.ps.NoSuchProcess, self.ps.AccessDenied):
                pass
        if self.child.poll() is not None:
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
            self.log(f"{self.name} PID exit check recorded={[p.pid for p in processes]} remaining={[p.pid for p in alive]}")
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


def wait_for(description, probe, timeout=35):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = probe()
        if value:
            return value
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {description}")


def paper_point(path, bounds, toolbar_bottom):
    """Locate the white DOCX canvas against its blue-grey background in the fixture capture."""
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
                    return left + center / scale_x, top + (y + 2 * depth) / scale_y
            begin = None
    return None


class DesktopCase:
    EDIT = ("AXTextField", "AXTextArea", "Edit", "Document")
    BUTTON = ("AXButton", "AXCheckBox", "Button", "CheckBox")

    def __init__(self, api, pid, window, out, log):
        self.api, self.pid, self.window, self.out, self.log = api, pid, window, out, log

    def guard(self):
        if not self.api.focused(self.pid):
            raise Blocked("fixture_focus_lost", "Fixture window lost foreground focus")

    def find(self, description, predicate):
        def locate():
            self.guard()
            controls = list(self.api.controls(self.window))
            matches = [node for node in controls if predicate(node)]
            return matches[0] if len(matches) == 1 else None
        node = wait_for(description, locate)
        self.log(f"AX/UIA {description}: {node.role} {node.bounds}")
        return node

    @staticmethod
    def labeled(node, label):
        return label in node.labels

    def label(self, label):
        return self.find(label, lambda node: self.labeled(node, label))

    def button(self, label):
        return self.find(label, lambda node: node.role in self.BUTTON and node.enabled
                         and self.labeled(node, label))

    def click(self, point):
        self.guard()
        left, top, right, bottom = self.api.bounds(self.window)
        x, y = point
        if not (left < x < right and top < y < bottom):
            raise RuntimeError("Refusing to click outside the fixture window")
        self.log(f"Click {round(x)},{round(y)}")
        self.api.click(x, y)
        time.sleep(0.18)

    def keys(self, keys, shift=False):
        self.log(f"Keys {list(keys)!r} shift={shift}")
        for key in keys:
            self.guard()
            self.api.key(key, shift)
            time.sleep(0.055)

    def text(self, text):
        return self.find(f"editor value {text!r}",
                         lambda node: node.role in self.EDIT and node.value == text)

    def shot(self, filename):
        self.guard()
        self.log(f"Screenshot {filename}")
        return self.api.capture(self.pid, self.window, self.out / filename)

    def exercise(self, version, database):
        self.label(f"GitDoc v{version}")
        self.find("isolated workspace", lambda node: any(label.startswith(WORKSPACE + " · ")
                                                         for label in node.labels))
        self.shot("01-installed-workspace.png")
        self.click(self.button("＋ 새 문서").center)
        title = self.label("문서 제목")
        field = self.find("new document title input", lambda node: node.role in self.EDIT and node.enabled
                          and abs(node.bounds[1] - title.bounds[3]) < max(16, title.bounds[3] - title.bounds[1]))
        self.click(field.center)
        self.keys(fixture.TITLE)
        self.text(fixture.TITLE)
        self.label("DOCX")
        self.click(self.button("만들기").center)
        self.button("편집 종료")
        original = wait_for("new DOCX in the isolated DB",
                            lambda: fixture.versions(database) if database.is_file() else None)[0]

        def locate_paper():
            toolbar = self.label("B")
            bounds = self.shot("02-blank-docx.png")
            return paper_point(self.out / "02-blank-docx.png", bounds, toolbar.bounds[3])

        self.click(wait_for("rendered blank DOCX page", locate_paper))
        self.keys(fixture.BEFORE)
        self.text(fixture.BEFORE)
        self.keys(["left"] * len(fixture.RIGHT))
        self.keys(["left"] * len(fixture.OLD), shift=True)
        self.keys(fixture.NEW)
        self.text(fixture.AFTER)
        self.keys(["left"] * len(fixture.NEW), shift=True)
        self.shot("03-marker-selection.png")
        self.click(self.button("B").center)
        self.click(self.button("수정안 저장").center)
        self.label("변경 사유 (선택)")
        self.click(self.button("저장").center)
        self.button("본문 편집")
        saved = fixture.verify(original, fixture.versions(database))
        self.shot("04-saved-version.png")
        return original, saved

    def reopen(self, version, saved):
        self.label(f"GitDoc v{version}")
        self.find("isolated workspace", lambda node: any(label.startswith(WORKSPACE + " · ")
                                                         for label in node.labels))
        self.click(self.button(f"{fixture.TITLE}  {saved.label}").center)
        self.click(self.button("본문 편집").center)
        self.click(self.button("찾기·바꾸기").center)
        search = self.find("find input", lambda node: node.role in self.EDIT and node.enabled
                           and self.labeled(node, "찾을 문구"))
        self.click(search.center)
        self.keys(fixture.NEW)
        self.click(self.button("다음 찾기").center)
        self.text(fixture.AFTER)
        self.shot("05-reopened-docx.png")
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
def desktop(api, launch, native, env, out, log, name):
    process = ProcessTree([str(launch)], env, out, log, name)
    window = None
    try:
        pid = wait_for("native desktop fixture PID", lambda: process.desktop_pid(native))
        window = wait_for("the GitDoc accessibility window", lambda: api.window(pid))
        api.activate(pid, window)
        wait_for("fixture foreground", lambda: api.focused(pid), timeout=5)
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
        process.finish((lambda: api.close(window)) if window is not None else None)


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
    try:
        api = Mac(log) if args.target == "macos" else Windows(log)
        import PIL
        import psutil
    except ImportError as error:
        raise Blocked("runner_dependencies", f"Install the desktop QA requirements: {error}") from error

    database = out / (WORKSPACE + ".sqlite3")
    env = fixture_env(out, database)
    log(f"Synthetic database {database}")
    with installed(args, package, out, env, log) as (launch, native):
        with desktop(api, launch, native, env, out, log, "first-launch") as case:
            original, saved = case.exercise(args.version, database)
        with desktop(api, launch, native, env, out, log, "reopen") as case:
            case.reopen(args.version, saved)
        if fixture.verify(original, fixture.versions(database)) != saved:
            raise ValueError("Saved revision changed while reopening")
    if digest(package) != args.package_sha256 or digest(args.package) != args.package_sha256:
        raise ValueError("Installer digest changed during QA")
    handoff = fixture.handoff(database, original, saved)
    log("Read-only SQLite and OOXML verification " + json.dumps(handoff))
    write_json(out / "web-handoff.json", handoff)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=("macos", "windows"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--package", type=Path)
    parser.add_argument("--package-sha256")
    parser.add_argument("--output", required=True, type=Path, help="New evidence directory")
    parser.add_argument("--isolated-session", action="store_true",
                        help="Confirm this is an exclusively reserved, disposable interactive desktop")
    args = parser.parse_args()
    for field, pattern in (("commit", r"[0-9a-f]{40}"), ("version", r"\d+\.\d+\.\d+"),
                           ("package_sha256", r"[0-9a-f]{64}")):
        value = getattr(args, field)
        if value is not None and not re.fullmatch(pattern, value):
            parser.error(f"invalid {field}")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = {"case_id": CASE_ID, "target": args.target, "status": "pass", "commit": args.commit,
              "version": args.version, "package_sha256": None, "evidence": [], "failure_kind": None}

    def interrupted(signum, _frame):
        raise KeyboardInterrupt(f"Received signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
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


if __name__ == "__main__":
    sys.exit(main())
