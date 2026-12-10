"""Install the product-test audit hook before importing any test or product module."""

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

LOG = Path(os.environ["GITDOC_PRODUCT_ENGINE_AUDIT"])
BOOTSTRAP = Path(__file__).resolve().parent
TOOLS = {"rhwp", "gitdoc-hangul-native", "sqlite3", "gitdoc-version-reader"}
OVERRIDES = ("DOCVERS_RHWP", "DOCVERS_NATIVE_HANGUL_WORKER", "GITDOC_VERSION_READER_BIN",
             "DOCVERS_NATIVE_HANGUL_QA_CONVERTER")
PYTHON = re.compile(r"^python(?:\d+(?:\.\d+)?)?$")
FFI_ENGINE = re.compile(r"(?i)(?:sqlite3?|rhwp)")


class EngineAttempt(BaseException):
    """Prevent converter fallback and still fail the runner if a caller catches this."""


def record(event, kind):
    entry = json.dumps({"event": event, "kind": kind, "pid": os.getpid()})
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(entry + "\n")


def reject(kind):
    record("blocked", kind)
    raise EngineAttempt(f"product tests invoked external engine boundary: {kind}")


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


def audit_process(executable, argv, env, cwd):
    env = os.environ if env is None else env
    cwd = cwd or os.getcwd()
    args = process_arguments(argv)
    executable = executable or args[0]
    resolved = executable_path(executable, env, cwd)
    overrides = engine_overrides(env, cwd)
    for word in dict.fromkeys(os.fsdecode(arg) for arg in (executable, *args) if isinstance(arg, (str, bytes))):
        target = resolved if word == os.fsdecode(executable) else executable_path(word, env, cwd)
        if name := engine_name(word, target, overrides):
            reject(name)
    if any(PYTHON.fullmatch(basename(path)) for path in (executable, resolved)):
        if (ignores_python_environment(args[1:]) or str(BOOTSTRAP) not in env.get("PYTHONPATH", "").split(os.pathsep)
                or env.get("GITDOC_PRODUCT_ENGINE_AUDIT") != str(LOG)):
            reject("unguarded-python-child")
    if basename(executable) in {"sh", "bash", "zsh", "cmd", "powershell", "pwsh"}:
        for arg in args[1:]:
            audit_shell(arg, env, cwd)


def hook(event, args):
    if event == "sqlite3.connect":
        reject("python-sqlite")
    elif event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
        executable, argv, *rest = args
        cwd = rest[0] if event == "subprocess.Popen" else None
        audit_process(executable, argv, rest[-1], cwd)
    elif event == "os.system":
        audit_shell(args[0], os.environ, os.getcwd())
    elif event in ("ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle"):
        symbol = args[-1]
        if isinstance(symbol, (str, bytes)) and (engine := FFI_ENGINE.search(os.fsdecode(symbol))):
            reject("rhwp-ffi" if engine[0].lower() == "rhwp" else "sqlite-ffi")


def audit_shell(command, env, cwd):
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
        if any(PYTHON.fullmatch(basename(path)) for path in (word, resolved)):
            reject("shell-python-child")


sys.addaudithook(hook)
record("active", "python-audit")
