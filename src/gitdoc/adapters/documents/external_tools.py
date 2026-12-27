"""Process and profile boundary for external document converters."""

import os
import shutil
import subprocess
import sys
from hashlib import md5
from pathlib import Path
from threading import BoundedSemaphore
from xml.etree import ElementTree as ET

import render_trace


BUNDLED_BIN = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/bin/override"
WORKERS = BoundedSemaphore(2)
MAX_PREVIEW = 100 * 1024 * 1024
CONVERTER_TIMEOUT = 45
MACOS_CONVERTER_SANDBOX = "(version 1) (allow default) (deny network*)"
MACOS_OFFICE_BIND = ' (allow network-bind (local unix-socket (path-literal (param "OFFICE_SOCKET"))))'


class PreviewError(Exception):
    pass


def executable(name, env_name, alternative):
    path = os.environ.get(env_name) or shutil.which(name)
    if not path:
        bundled = alternative.with_suffix(".exe") if os.name == "nt" else alternative
        if bundled.is_file():
            path = str(bundled)
    if not path:
        options = [Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name]
        if name == "soffice":
            options.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
            if os.name == "nt":
                for key in ("ProgramFiles", "ProgramFiles(x86)"):
                    if os.environ.get(key):
                        program = Path(os.environ[key]) / "LibreOffice/program"
                        options.extend([program / "soffice.com", program / "soffice.exe"])
        path = next((str(option) for option in options if os.access(option, os.X_OK)), None)
    if not path:
        raise PreviewError(f"미리보기 도구 {name}을 찾을 수 없습니다.")
    return path


def converter_args(args, macos_socket=None):
    if sys.platform == "darwin":
        sandbox = MACOS_CONVERTER_SANDBOX
        parameters = []
        if macos_socket is not None:
            sandbox += MACOS_OFFICE_BIND
            parameters = ["-D", f"OFFICE_SOCKET={macos_socket}"]
        args = ["/usr/bin/sandbox-exec", *parameters, "-p", sandbox, *args]
    return args


def run_converter(args, cwd, env=None, *, timeout=CONVERTER_TIMEOUT, macos_socket=None):
    args = converter_args(args, macos_socket)
    try:
        return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
    except subprocess.TimeoutExpired as error:
        raise PreviewError("미리보기 변환 시간이 초과되었습니다.") from error
    except (OSError, subprocess.CalledProcessError) as error:
        raise PreviewError("문서 미리보기를 생성할 수 없습니다. 원본 파일을 확인하세요.") from error


def macos_office_socket(profile_url):
    # LibreOffice's generateOfficePipeId hashes the canonical profile URL
    # as native UTF-16 and formats each digest byte without zero padding.
    digest = md5(profile_url.encode("utf-16-le"), usedforsecurity=False).digest()
    pipe_id = "".join(format(byte, "x") for byte in digest)
    return f"/private/tmp/OSL_PIPE_{os.getuid()}_SingleOfficeIPC_{pipe_id}"


def run_office_converter(command, args, profile, cwd, env=None, *, timeout=CONVERTER_TIMEOUT):
    render_trace.record("office_converter_called", 0, converter="soffice")
    if sys.platform == "darwin":
        profile_url = profile.resolve().as_uri()
        macos_socket = macos_office_socket(profile_url)
    else:
        profile_url = profile.as_uri()
        macos_socket = None
    return run_converter([command, f"-env:UserInstallation={profile_url}", *args],
                         cwd, env, timeout=timeout, macos_socket=macos_socket)


def office_profile(folder, replacements=None, *, recalculate_xlsx=False):
    profile = folder / "profile"
    user = profile / "user"
    user.mkdir(parents=True)
    items = ET.Element("oor:items", {"xmlns:oor": "http://openoffice.org/2001/registry"})

    def prop(parent, name, value):
        entry = ET.SubElement(parent, "prop", {"oor:name": name, "oor:op": "fuse"})
        ET.SubElement(entry, "value").text = value

    security = ET.SubElement(items, "item", {"oor:path": "/org.openoffice.Office.Common/Security/Scripting"})
    prop(security, "MacroSecurityLevel", "3")
    prop(security, "DisableMacrosExecution", "true")
    prop(security, "DisableActiveContent", "true")
    for module, never in (("Writer", "2"), ("Calc", "1")):
        update = ET.SubElement(items, "item", {"oor:path": f"/org.openoffice.Office.{module}/Content/Update"})
        prop(update, "Link", never)
    if recalculate_xlsx:
        load = ET.SubElement(items, "item", {"oor:path": "/org.openoffice.Office.Calc/Formula/Load"})
        prop(load, "OOXMLRecalcMode", "0")
    if replacements:
        section = "/org.openoffice.Office.Common/Font/Substitution"
        prop(ET.SubElement(items, "item", {"oor:path": section}), "Replacement", "true")
        table = ET.SubElement(items, "item", {"oor:path": section + "/FontPairs"})
        for index, (name, replacement) in enumerate(replacements.items()):
            pair = ET.SubElement(table, "node", {"oor:name": f"GitDoc{index}", "oor:op": "replace"})
            prop(pair, "ReplaceFont", name)
            prop(pair, "SubstituteFont", replacement)
            prop(pair, "Always", "true")
            prop(pair, "OnScreenOnly", "false")
    ET.ElementTree(items).write(user / "registrymodifications.xcu", encoding="utf-8")
    return profile
