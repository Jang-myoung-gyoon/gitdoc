"""Install the product-test audit hook before importing any test or product module."""

import json
from functools import lru_cache
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

LOG = Path(os.environ["GITDOC_PRODUCT_ENGINE_AUDIT"])
BOOTSTRAP = Path(__file__).resolve().parent
TOOLS = {"rhwp", "gitdoc-hangul-native", "sqlite3", "gitdoc-version-reader"}
OVERRIDES = ("DOCVERS_RHWP", "DOCVERS_NATIVE_HANGUL_WORKER", "GITDOC_VERSION_READER_BIN",
             "DOCVERS_NATIVE_HANGUL_QA_CONVERTER")
PYTHON = re.compile(r"^(?:python(?:\d+(?:\.\d+)?)?w?|pyw?)$")
FFI_ENGINE = re.compile(r"(?i)(?:sqlite3?|rhwp)")
FFI_PROCESS = re.compile(r"(?i)^(?:_?w?(?:system|popen)|(?:posix_)?spawn\w*|exec[lv]\w*|"
                         r"fork|CreateProcess[AW]?|ShellExecute(?:Ex)?[AW]?|dlopen|LoadLibrary(?:Ex)?[AW]?)$")
SHELLS = {"sh", "bash", "dash", "ksh", "zsh", "cmd", "powershell", "pwsh"}
ROOT = BOOTSTRAP.parents[2]
LIBREOFFICE_LAUNCHER = re.compile(r"/(?:usr/lib/libreoffice|opt/libreoffice[\d.]*)/program/soffice")
BUNDLED_CONVERTERS = (
    Path.home().resolve() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/bin/override"
)
QA_SCRIPTS = {
    ROOT / ".github" / "ci" / "run_office_tests.sh",
    ROOT / "qa" / "release" / "install-libreoffice-macos.sh",
}
CONVERTERS = {"soffice", "pdftoppm", "pdftotext", "pdfinfo", "textutil"}
SYSTEM_TOOLS = {"file", "nm", "otool", "objdump", "true", "taskkill", "codesign", "uname"}
HELPER_TARGETS = {
    "gitdoc-local-web": ROOT / "apps/local-web/target",
    "gitdoc-pdf": ROOT / "apps/desktop/native/target",
}
PYTHON_EXECUTABLE = os.path.realpath(sys.executable)
LAUNCHERS = {"env", "sandbox-exec", "bash", "sh", "node", "cargo", "git"}
INITIAL_PATH = os.environ["GITDOC_PRODUCT_ENGINE_PATH"]
TRUSTED_TOOLS = {
    name: os.path.realpath(path)
    for name in SYSTEM_TOOLS | CONVERTERS | LAUNCHERS
    if (path := shutil.which(name, path=INITIAL_PATH))
}
TRUSTED_TOOLS.update({name: f"/usr/bin/{name}" for name in ("env", "sandbox-exec", "true")
                      if Path(f"/usr/bin/{name}").is_file()})
PDFIUM = {"libpdfium.dylib", "libpdfium.so", "pdfium.dll"}
WINDOWS_LIBRARIES = {"kernel32", "shell32", "user32", "dwmapi", "ole32", "advapi32", "msvcrt"}


class EngineAttempt(BaseException):
    """Prevent converter fallback and still fail the runner if a caller catches this."""


def record(event, kind, **fields):
    entry = json.dumps({"event": event, "kind": kind, "pid": os.getpid(), **fields})
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(entry + "\n")


def reject(kind, *, program=None):
    record("blocked", kind, **({"program": program} if program else {}))
    label = f"{kind} ({program})" if program else kind
    raise EngineAttempt(f"product tests invoked external engine boundary: {label}")


def basename(value):
    name = os.path.basename(os.fsdecode(value)).lower()
    stem, suffix = os.path.splitext(name)
    return stem if suffix in {".exe", ".cmd", ".bat"} else name


def executable_path(value, env, cwd):
    word = os.fsdecode(value)
    cwd = os.fsdecode(cwd)
    if os.path.dirname(word):
        return os.path.realpath(os.path.join(cwd, word))
    directories = (os.path.join(cwd, path) for path in os.get_exec_path(env))
    resolved = shutil.which(word, path=os.pathsep.join(directories))
    return os.path.realpath(resolved) if resolved else word


def engine_overrides(child_env, cwd):
    overrides = {}
    for name in OVERRIDES:
        for env in (child_env, os.environ):
            if override := env.get(name):
                overrides[override] = name
                overrides[executable_path(override, env, cwd)] = name
    return overrides


def engine_name(word, resolved, overrides):
    for candidate in (word, resolved):
        if (name := basename(candidate)) in TOOLS:
            return name
    return overrides.get(word) or overrides.get(resolved)


def ignores_python_environment(arguments):
    options = iter(os.fsdecode(arg) for arg in arguments)
    for option in options:
        if option in {"-", "--"} or not option.startswith("-"):
            break
        if option.startswith("--"):
            if option == "--check-hash-based-pycs":
                next(options, None)
            continue
        for index, flag in enumerate(option[1:], start=1):
            if flag in "EIS":
                return True
            if flag in "cm":
                return False
            if flag in "WX":
                if index == len(option) - 1:
                    next(options, None)
                break
    return False


def process_arguments(argv):
    if isinstance(argv, (tuple, list)):
        return argv
    if os.name != "nt":
        return [argv]

    # Windows emits a command line and can omit the executable in the Popen audit event.
    import ctypes

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(ctypes.c_wchar_p)
    free = ctypes.windll.kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    arguments = split(os.fsdecode(argv), ctypes.byref(count))
    if not arguments:
        reject("uninspectable-process-command")
    try:
        return arguments[:count.value]
    finally:
        free(arguments)


def is_python(word, resolved):
    return any(PYTHON.fullmatch(basename(path)) for path in (word, resolved))


def script_path(path):
    path = Path(path)
    if path.suffix.lower() in {".sh", ".bat", ".cmd", ".ps1"}:
        return True
    try:
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            return stream.read(2) == b"#!"
    except OSError:
        return False


def trusted_tool(word, resolved, name):
    return basename(word) == name and TRUSTED_TOOLS.get(name) == resolved


def qa_shell_commands():
    # The CI tests execute these exact workflow blocks against synthetic inputs.
    steps = (
        ("document-objects.yml", "Verify every selected regression"),
        ("document-objects.yml", "Record successful Word group completion"),
        ("release.yml", "Require both package builds, both QA jobs and the candidate updater regression"),
    )
    for workflow, step in steps:
        lines = (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8").splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {step}")
        run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
        indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
        body = []
        for line in lines[run + 1:]:
            if line.strip() and len(line) - len(line.lstrip()) < indent:
                break
            body.append(line[indent:])
        yield "\n".join(body) + "\n"


@lru_cache(maxsize=16)
def inspect_native_helper(path, identity):
    from qa.engine_contracts.native_link_guard import inspect
    inspect(path)


def checked_native_helper(resolved, name):
    if name not in HELPER_TARGETS:
        return False
    target = Path(os.environ.get("CARGO_TARGET_DIR") or HELPER_TARGETS[name])
    expected = ROOT / target / "debug" / (name + (".exe" if os.name == "nt" else ""))
    if Path(resolved) != expected.resolve() or expected.is_symlink():
        return False
    # These are product artifacts. Check actual linkage, including locally
    # defined symbols in a bundled SQLite build. A replaced file is checked again.
    try:
        stat = expected.stat()
        inspect_native_helper(Path(resolved), (stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns))
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        reject("native-helper-linkage")
    return True


def approved_native(executable, resolved, args, cwd):
    name = basename(executable)
    if name in SYSTEM_TOOLS and trusted_tool(executable, resolved, name):
        return True
    if trusted_tool(executable, resolved, "git"):
        command = args[2:] if args[:1] == ["-C"] else args
        if command[:2] == ["diff", "--name-only"]:
            return "--ext-diff" not in command
        return bool(command and command[0] in {"ls-files", "init", "config", "add", "commit",
                                                "checkout", "mv", "rev-parse"})
    if name in CONVERTERS:
        target = Path(resolved)
        if trusted_tool(executable, resolved, name) or target == BUNDLED_CONVERTERS / name:
            return True
        if name == "soffice":
            if (LIBREOFFICE_LAUNCHER.fullmatch(resolved)
                    or resolved == "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
                return True
    if name == "soffice.com" or (os.name == "nt" and name == "soffice"):
        return any(Path(resolved) == Path(root) / "LibreOffice/program" / Path(resolved).name
                   for key in ("ProgramFiles", "ProgramFiles(x86)") if (root := os.environ.get(key)))
    if trusted_tool(executable, resolved, "cargo"):
        return args == ["build", "--locked", "--manifest-path",
                        str(ROOT / "apps/desktop/native/Cargo.toml"), "--bin", "gitdoc-pdf"]
    if trusted_tool(executable, resolved, "node"):
        return (len(args) == 1
                and Path(cwd, args[0]).resolve() == ROOT / "tests/test_browser_scroll.cjs")
    return checked_native_helper(resolved, name)


def approved_ffi(library):
    path = Path(library)
    if os.name == "nt" and len(path.parts) == 1 and path.stem.lower() in WINDOWS_LIBRARIES:
        return True
    if path.name in PDFIUM and path.parent.name == "pypdfium2_raw":
        # PDFium renders the PDF fixtures. Only its installed wheel may load it.
        return any(path.resolve() == Path(directory, "pypdfium2_raw", path.name).resolve()
                   for directory in sys.path if Path(directory).name == "site-packages")
    return False


def audit_env_wrapper(arguments, env, cwd):
    # Audit the effective environment, including a new PATH and removed guard variables.
    child = dict(env)
    arguments = iter(os.fsdecode(arg) for arg in arguments)
    for word in arguments:
        if word in {"-i", "-", "--ignore-environment"}:
            child.clear()
        elif word in {"-u", "--unset"}:
            child.pop(next(arguments, ""), None)
        elif word.startswith("--unset="):
            child.pop(word.partition("=")[2], None)
        elif word == "--":
            break
        elif word.startswith("-"):
            reject("uninspected-env-wrapper")
        else:
            arguments = iter((word, *arguments))
            break
    for word in arguments:
        key, equals, value = word.partition("=")
        if not equals:
            audit_process(word, (word, *arguments), child, cwd)
            return
        child[key] = value


def audit_sandbox_wrapper(arguments, env, cwd):
    arguments = iter(os.fsdecode(arg) for arg in arguments)
    for word in arguments:
        if word in {"-D", "-f", "-n", "-p"}:
            next(arguments, None)
        elif word.startswith("-"):
            reject("uninspected-sandbox-wrapper")
        else:
            audit_process(word, (word, *arguments), env, cwd)
            return


def audit_process(executable, argv, env, cwd):
    env = os.environ if env is None else {os.fsdecode(key): os.fsdecode(value) for key, value in env.items()}
    cwd = os.fsdecode(cwd or os.getcwd())
    args = process_arguments(argv)
    executable = executable or args[0]
    resolved = executable_path(executable, env, cwd)
    overrides = engine_overrides(env, cwd)
    for word in dict.fromkeys(os.fsdecode(arg) for arg in (executable, *args) if isinstance(arg, (str, bytes))):
        target = resolved if word == os.fsdecode(executable) else executable_path(word, env, cwd)
        if name := engine_name(word, target, overrides):
            reject(name)
    tail = [os.fsdecode(arg) for arg in args[1:]]
    if is_python(executable, resolved):
        if script_path(resolved):
            reject("uninspected-script-wrapper")
        first_path = env.get("PYTHONPATH", "").partition(os.pathsep)[0]
        if (resolved != PYTHON_EXECUTABLE or ignores_python_environment(tail) or first_path != str(BOOTSTRAP)
                or env.get("GITDOC_PRODUCT_ENGINE_AUDIT") != str(LOG)
                or env.get("GITDOC_PRODUCT_ENGINE_PATH") != INITIAL_PATH):
            reject("unguarded-python-child")
        return
    if trusted_tool(executable, resolved, "env"):
        audit_env_wrapper(tail, env, cwd)
    elif trusted_tool(executable, resolved, "sandbox-exec"):
        audit_sandbox_wrapper(tail, env, cwd)
    elif basename(executable) in SHELLS:
        for arg in tail:
            audit_shell_words(arg, env, cwd)
        if not any(trusted_tool(executable, resolved, shell) for shell in ("sh", "bash")):
            reject("uninspected-shell-input")
        if tail[:1] == ["-e"]:
            tail = tail[1:]
        if tail[:1] == ["-c"]:
            if len(tail) != 2 or tail[1] not in qa_shell_commands():
                reject("uninspected-shell-input")
        elif not tail or Path(cwd, tail[0]).resolve() not in QA_SCRIPTS:
            reject("uninspected-shell-input")
    elif not approved_native(executable, resolved, tail, cwd):
        reject("uninspected-script-wrapper" if script_path(resolved) else "uninspected-native-launcher",
               program=basename(executable))
    record("approved", basename(executable))


def hook(event, args):
    if event == "sqlite3.connect":
        reject("python-sqlite")
    elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
        executable, argv, *rest = args
        cwd = rest[0] if event == "subprocess.Popen" else None
        audit_process(executable, argv, rest[-1], cwd)
    elif event == "os.system":
        audit_shell_words(args[0], os.environ, os.getcwd())
        reject("uninspected-shell-input")
    elif event in ("os.startfile", "os.startfile/2"):
        reject("uninspected-native-launcher")
    elif event in ("ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle"):
        symbol = args[-1]
        if isinstance(symbol, (str, bytes)) and (engine := FFI_ENGINE.search(os.fsdecode(symbol))):
            reject("rhwp-ffi" if engine[0].lower() == "rhwp" else "sqlite-ffi")
        if event == "ctypes.dlopen" and isinstance(symbol, (str, bytes)) and not approved_ffi(os.fsdecode(symbol)):
            reject("uninspected-native-library", program=basename(symbol))
        if event != "ctypes.dlopen" and isinstance(symbol, (str, bytes)) and FFI_PROCESS.fullmatch(os.fsdecode(symbol)):
            reject("process-ffi")


def audit_shell_words(command, env, cwd):
    try:
        lexer = shlex.shlex(os.fsdecode(command), posix=os.name != "nt", punctuation_chars=True)
        lexer.whitespace_split = True
        args = list(lexer)
    except ValueError:
        reject("uninspectable-shell-command")
    overrides = engine_overrides(env, cwd)
    for word in args:
        if os.name == "nt":
            word = word.strip('"')
        resolved = executable_path(word, env, cwd)
        if name := engine_name(word, resolved, overrides):
            reject(name)
        if is_python(word, resolved):
            reject("shell-python-child")
        if script_path(resolved) and Path(resolved) not in QA_SCRIPTS:
            reject("uninspected-script-wrapper")


sys.addaudithook(hook)
record("active", "python-audit")
