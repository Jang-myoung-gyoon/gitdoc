"""Run the installed GitDoc browser and stdio release QA slice against synthetic data."""

import argparse
import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
from shutil import which
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

HERE = Path(__file__).resolve().parent
WEB = ("web.docx.compare", "web.docx.preview", "web.docx.responsive")
BROWSER_EVIDENCE = {
    WEB[0]: {"compare-desktop.png", "compare-version-links.png", "reader-original.png", "reader-saved.png",
             "reader-history-original.png", "reader-history-saved.png"},
    WEB[1]: {"compare-preview.png"},
    WEB[2]: {"compare-390.png", "compare-320.png", "compare-menu-390.png", "compare-menu-320.png"},
}
MCP = ("mcp.stdio.tools", "mcp.docx.roundtrip", "mcp.docx.reject")
MCP_CSV = (MCP[0], "mcp.csv.roundtrip", "mcp.csv.reject")
PLATFORM = {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
GAPS = [
    "Browser coverage is one DOCX comparison in Chromium at 1440, 390 and 320px.",
    "MCP covers the full tool profile and one DOCX editing flow. Read-only configuration and other tool behavior remain unverified.",
    "Hub and external integrations, web writes, other formats, other browsers and real mobile devices are outside this slice.",
    "The release controller supplies installer-to-install provenance, signature verification and the candidate commit.",
]


class BrowserBlocked(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def shape(path):
    """Read explicit bold states at character granularity, independent of run splitting."""
    with ZipFile(path) as package:
        body = ET.fromstring(package.read("word/document.xml")).find(WORD + "body")
    require(body is not None, "DOCX body is missing")
    paragraphs = []
    for paragraph in body.findall(WORD + "p"):
        chars = []
        for run in paragraph.findall(WORD + "r"):
            bold = run.find(f"{WORD}rPr/{WORD}b")
            enabled = bold is not None and bold.get(WORD + "val") not in {"0", "false", "off"}
            for node in run.findall(WORD + "t"):
                chars.extend((char, enabled) for char in node.text or "")
        paragraphs.append(chars)
    parsed = sum(len(paragraph) for paragraph in paragraphs)
    require(parsed == sum(len(node.text or "") for node in body.iter(WORD + "t")),
            "The plain-text fixture has text outside body paragraph runs")
    for kind in ("tab", "br", "cr"):
        require(next(body.iter(WORD + kind), None) is None, f"Unexpected DOCX {kind} in plain-text fixture")
    return paragraphs


def check_downloads(scratch, fixture, spec):
    before, after = (scratch / name for name in ("original.docx", "saved.docx"))
    require(digest(before) == fixture["original"]["sha256"] == spec["original_sha256"],
            "Browser original differs from the desktop pre-edit digest")
    require(digest(after) == fixture["saved"]["sha256"], "Browser save differs from the stored version")
    parts = [spec[key] for key in ("prefix", "selection", "suffix")]
    text = "".join(parts)
    original = shape(before)
    saved = shape(after)
    if spec.get("blank_original"):
        require(original and not any(original), "The original desktop DOCX is not blank")
    else:
        require(original == [[(char, False) for char in text]], "Unexpected original text or formatting")
    expected = [(char, i == 1) for i, part in enumerate(parts) for char in part]
    require(saved == [expected, *original[1:]],
            "The saved DOCX changed the text or bold outside the selected range")


def snapshot(handoff, provenance, database):
    spec = read_json(handoff)
    require(isinstance(spec, dict), "Desktop handoff must be a JSON object")
    require(spec["synthetic"] is True, "The desktop handoff must attest that the database is synthetic")
    for key in ("commit", "version", "package_sha256"):
        require(spec[key] == provenance[key], f"Desktop handoff {key} differs from candidate")
    for key in ("document_id", "original_version_id", "saved_version_id"):
        require(type(spec[key]) is int and spec[key] > 0, f"Invalid desktop handoff {key}")
    for key in ("title", "prefix", "selection", "suffix", "database", "original_sha256"):
        require(isinstance(spec[key], str) and spec[key], f"Invalid desktop handoff {key}")
    require(re.fullmatch(r"[0-9a-f]{64}", spec["original_sha256"]), "Invalid pre-edit digest")
    require(spec["original_version_id"] != spec["saved_version_id"], "Desktop versions must differ")
    source = (handoff.parent / spec["database"]).resolve(strict=True)
    require(handoff.parent.resolve() in source.parents and source.is_file(),
            "Desktop DB must be inside the handoff directory")
    backup_database(source, database)
    return spec


def backup_database(source, database):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as incoming:
        with closing(sqlite3.connect(database)) as copy:
            incoming.backup(copy)


def make_docx(path, runs):
    # A minimal, self-contained Office Open XML fixture.
    paragraph = ET.Element(WORD + "document")
    body = ET.SubElement(paragraph, WORD + "body")
    content = ET.SubElement(body, WORD + "p")
    for text, bold in runs:
        run = ET.SubElement(content, WORD + "r")
        if bold:
            ET.SubElement(ET.SubElement(run, WORD + "rPr"), WORD + "b")
        ET.SubElement(run, WORD + "t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}).text = text
    with ZipFile(path, "w") as document:
        document.writestr("word/document.xml", ET.tostring(paragraph, encoding="utf-8"))
        document.writestr("[Content_Types].xml",
                          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                          '</Types>')
        document.writestr("_rels/.rels",
                          '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                          '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"'
                          ' Target="word/document.xml"/></Relationships>')


def isolated_env(scratch, database):
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                                           "ProgramFiles", "ProgramFiles(x86)") if key in os.environ}
    system = [str(Path(env["SYSTEMROOT"]) / "System32"), env["SYSTEMROOT"]] if os.name == "nt" else [
        "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env["PATH"] = os.pathsep.join(system)
    for key, name in {"HOME": "home", "USERPROFILE": "home", "APPDATA": "roaming",
                      "LOCALAPPDATA": "local", "XDG_CACHE_HOME": "cache", "XDG_CONFIG_HOME": "config",
                      "XDG_DATA_HOME": "data", "TMP": "tmp", "TEMP": "tmp", "TMPDIR": "tmp"}.items():
        folder = scratch / name
        folder.mkdir(exist_ok=True)
        env[key] = str(folder)
    env.update(DOCVERS_DB=str(database), RHWP_WEBFONT_OFFLINE="1", NO_PROXY="127.0.0.1,localhost")
    return env


def package_paths(args):
    install = args.installed.resolve(strict=True)
    require(PLATFORM in {"macos", "windows"}, "This runner expects a macOS or Windows install")
    resources = install / "Contents/Resources" if PLATFORM == "macos" else install
    python = resources / ("python/bin/python3" if PLATFORM == "macos" else "python/python.exe")
    engine = resources / "app"
    require(install in python.resolve(strict=True).parents and install in engine.resolve().parents,
            "Engine and Python must be inside the installed package")
    require((engine / "PACKAGED").read_text(encoding="ascii").strip() == args.version,
            "Installed engine version differs from candidate")
    require(args.package.suffix.lower() == (".dmg" if PLATFORM == "macos" else ".exe"),
            "Installer file extension does not match the host platform")
    require(all((engine / name).is_file() for name in ("app.py", "mcp_server.py")), "Installed engine is incomplete")
    return python, engine


@asynccontextmanager
async def mcp_session(python, engine, env, scratch, log):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    options = StdioServerParameters(command=str(python), args=["-E", "-s", "-B", str(engine / "mcp_server.py")],
                                    env=env, cwd=str(scratch))
    async with stdio_client(options, errlog=log) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await asyncio.wait_for(session.initialize(), 20)
            require(initialized.serverInfo.name == "document-versions" and initialized.capabilities.tools is not None,
                    "Unexpected server identity or missing MCP tool capability")
            yield session, initialized


async def request(session, tool, **arguments):
    return await asyncio.wait_for(session.call_tool(tool, arguments), 30)


async def call(session, tool, **arguments):
    result = await request(session, tool, **arguments)
    require(not result.isError and isinstance(result.structuredContent, dict),
            f"{tool} failed: {result.content}")
    return result.structuredContent


async def list_tools(session):
    names = []
    cursor = None
    seen = set()
    while True:
        result = await asyncio.wait_for(session.list_tools(cursor=cursor), 20)
        for tool in result.tools:
            require(tool.inputSchema.get("type") == "object", f"Invalid input schema for {tool.name}")
            names.append(tool.name)
        cursor = result.nextCursor
        if not cursor:
            return sorted(names)
        require(cursor not in seen, "MCP tools/list pagination repeated a cursor")
        seen.add(cursor)


async def seed_web(session, scratch):
    spec = {"title": "GitDoc QA Range", "prefix": "Before ", "selection": "Selected", "suffix": " after"}
    runs = [(spec[key], key == "selection") for key in ("prefix", "selection", "suffix")]
    before, after = scratch / "fixture-base.docx", scratch / "fixture-save.docx"
    make_docx(before, [(text, False) for text, _ in runs])
    make_docx(after, runs)
    original = (await call(session, "register_document", file_path=str(before), title=spec["title"]))["version"]
    saved = (await call(session, "submit_revision", document_id=original["document_id"],
                        base_version_id=original["id"], file_path=str(after), reason="Synthetic bold range"))["version"]
    return dict(spec, document_id=original["document_id"], original_version_id=original["id"],
                saved_version_id=saved["id"], original_sha256=digest(before))


async def read_web_fixture(session, spec):
    doc = spec["document_id"]
    original, saved = [(await call(session, "read_version", document_id=doc, version_id=spec[key]))["version"]
                       for key in ("original_version_id", "saved_version_id")]
    require((original["id"], saved["id"]) == (spec["original_version_id"], spec["saved_version_id"])
            and all(v["document_id"] == doc and v["extension"] == "docx" for v in (original, saved))
            and saved["base_id"] == original["id"]
            and saved["status"] in {"approved", "pending"},
            "Desktop handoff IDs do not describe an original and its saved DOCX revision")
    require(original["sha256"] == spec["original_sha256"], "Desktop original changed after the edit")
    if "saved_sha256" in spec:
        require(saved["sha256"] == spec["saved_sha256"], "Saved version differs from the desktop digest")
        require(saved["branch_name"] == spec["branch"], "Saved version differs from the desktop branch")
    info = await call(session, "get_document_capabilities")
    return dict(document_id=doc, title=spec["title"], original=original, saved=saved,
                workspace=info["workspace_id"])


async def docx_mcp_fixture(session, scratch):
    sample = scratch / "mcp-document.docx"
    before, after = "MCP original content", "MCP edited content"
    make_docx(sample, [(before, False)])
    original = await register_mcp(session, sample, before)
    doc, base = original["document_id"], original["id"]
    blocks = (await call(session, "list_editable_blocks", document_id=doc, version_id=base))["blocks"]
    require(len(blocks) == 1 and blocks[0]["text"] == before, "Wrong DOCX block returned")
    return original, {"operation": "edit_blocks", "changes": [{"id": blocks[0]["id"], "text": after}]}, (before, after)


async def csv_mcp_fixture(session, scratch):
    sample = scratch / "mcp-document.csv"
    sample.write_bytes(b"left,old,right\nkeep,other,unchanged\n")
    before = "데이터!A1  'left'\n데이터!B1  'old'\n데이터!C1  'right'\n" \
             "데이터!A2  'keep'\n데이터!B2  'other'\n데이터!C2  'unchanged'"
    after = before.replace("'old'", "'new'")
    original = await register_mcp(session, sample, before)
    edit = {"operation": "edit_cell", "sheet": "데이터", "cell": "B1", "value_kind": "text", "value": "new"}
    return original, edit, (before, after)


async def register_mcp(session, sample, text):
    original = (await call(session, "register_document", file_path=str(sample), title="GitDoc QA MCP"))["version"]
    reopened = await call(session, "read_version", document_id=original["document_id"], version_id=original["id"])
    require(reopened["version"] == original and original["sha256"] == digest(sample) and reopened["text"] == text,
            "MCP registration did not preserve the originating document")
    return original


async def edit_mcp(session, scratch, fixture_factory):
    original, edit, texts = await fixture_factory(session, scratch)
    doc, base = original["document_id"], original["id"]
    saved = (await call(session, "edit_revision", document_id=doc, base_version_id=base,
                        edit=edit, reason="QA roundtrip"))["version"]
    require(saved["id"] != base and saved["base_id"] == base and saved["status"] == "pending"
            and saved["sha256"] != original["sha256"], "Unexpected MCP draft identity")
    return doc, original, saved, texts


async def reopen_mcp(session, doc, original, saved, texts):
    history = await call(session, "list_versions", document_id=doc)
    require({v["id"]: v for v in history["versions"]} == {v["id"]: v for v in (original, saved)},
            "MCP history differs after restarting the installed stdio server")
    for version, expected in zip((original, saved), texts, strict=True):
        reopened = await call(session, "read_version", document_id=doc, version_id=version["id"])
        require(reopened["version"] == version and reopened["text"] == expected, "MCP reopen differs")
    return history


async def reject_mcp(session, doc, original, history):
    branches = await call(session, "list_branches", document_id=doc)
    result = await request(session, "edit_revision", document_id=doc, base_version_id=original["id"],
                           edit={"operation": "invalid_qa_operation"}, reason="QA rejection")
    messages = [item.text for item in result.content if item.type == "text"]
    require(result.isError and any("invalid_qa_operation" in message for message in messages),
            "MCP did not report the invalid operation")
    require(await call(session, "list_versions", document_id=doc) == history
            and await call(session, "list_branches", document_id=doc) == branches,
            "The rejected MCP operation changed versions or branch state")
    return messages


def verify_download_case(cases, case, scratch, fixture, spec, evidence):
    try:
        check_downloads(scratch, fixture, spec)
    except (OSError, ValueError, TypeError, KeyError, ET.ParseError, BadZipFile) as error:
        cases[case] = dict(status="fail", evidence=dict(evidence, error=str(error)), failure_kind="docx_integrity")
    else:
        cases[case] = dict(status="pass", evidence=evidence, failure_kind=None)


async def load_browser_fixture(python, engine, env, scratch, output, spec, cases, *, rehearsal):
    log_name = "web-fixture-mcp-stderr.log"
    with (output / log_name).open("w", encoding="utf-8") as log:
        try:
            async with mcp_session(python, engine, env, scratch, log) as (session, _):
                if rehearsal:
                    spec = await seed_web(session, scratch)
                return await read_web_fixture(session, spec), spec
        except Exception as error:
            block(cases, WEB, "fixture", str(error))
            for case in WEB:
                cases[case]["evidence"]["stderr"] = log_name


async def exercise_mcp(python, engine, env, scratch, output, cases, *, csv_fixture=False):
    tool_case, edit_case, reject_case = MCP_CSV if csv_fixture else MCP
    fixture_factory = csv_mcp_fixture if csv_fixture else docx_mcp_fixture
    tool_log = "mcp-stderr.log"
    stage = tool_case
    with (output / tool_log).open("w", encoding="utf-8") as log:
        try:
            async with mcp_session(python, engine, env, scratch, log) as (session, initialized):
                names = await list_tools(session)
                expected = read_json(HERE / "mcp-tools.json")
                evidence = dict(protocol=initialized.protocolVersion, server=initialized.serverInfo.name,
                                tools=names, missing=sorted(set(expected) - set(names)),
                                unexpected=sorted(set(names) - set(expected)), stderr=tool_log)
                matches = names == expected
                if not matches:
                    evidence["error"] = (f"MCP tool inventory differs (missing: {evidence['missing']}, "
                                         f"unexpected: {evidence['unexpected']}, duplicates: {len(names) - len(set(names))})")
                write_json(output / "mcp-tools-observed.json", evidence)
                cases[tool_case] = dict(status="pass" if matches else "fail",
                                        evidence={"tool_list": "mcp-tools-observed.json", **evidence},
                                        failure_kind=None if matches else "tool_inventory")
                stage = edit_case
                doc, original, saved, texts = await edit_mcp(session, scratch, fixture_factory)
            async with mcp_session(python, engine, env, scratch, log) as (session, _):
                history = await reopen_mcp(session, doc, original, saved, texts)
                evidence = dict(document_id=doc, original_version_id=original["id"],
                                saved_version_id=saved["id"], versions=history["versions"],
                                original_text=texts[0], saved_text=texts[1], stderr=tool_log)
                cases[edit_case] = dict(status="pass", failure_kind=None, evidence=evidence)
                stage = reject_case
                rejection = await reject_mcp(session, doc, original, history)
                cases[reject_case] = dict(status="pass", failure_kind=None,
                                          evidence=dict(rejected_operation="invalid_qa_operation", response=rejection,
                                                        unchanged_versions=[v["id"] for v in history["versions"]],
                                                        unchanged_branch=history["branch"]["name"], stderr=tool_log))
        except Exception as error:
            cases[stage] = dict(status="fail", failure_kind="mcp_protocol" if stage == tool_case else "assertion",
                                evidence=dict(stderr=tool_log, error=str(error)))


def block(cases, ids, kind, message):
    for case in ids:
        cases.setdefault(case, dict(status="blocked", evidence={"error": message}, failure_kind=kind))


class WindowsProcessEntry(ctypes.Structure):
    """The Win32 PROCESSENTRY32W layout, including the pointer-sized heap ID."""

    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


class WindowsProcesses:
    def __init__(self):
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        entry = ctypes.POINTER(WindowsProcessEntry)
        filetime = ctypes.POINTER(wintypes.FILETIME)
        api.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for step in (api.Process32FirstW, api.Process32NextW):
            step.argtypes = (wintypes.HANDLE, entry)
            step.restype = wintypes.BOOL
        api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        api.OpenProcess.restype = wintypes.HANDLE
        api.GetProcessTimes.argtypes = (wintypes.HANDLE, filetime, filetime, filetime, filetime)
        api.GetProcessTimes.restype = wintypes.BOOL
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        api.CloseHandle.restype = wintypes.BOOL
        self.api = api

    def parents(self):
        snapshot = self.api.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        parents = {}
        try:
            entry = WindowsProcessEntry(dwSize=ctypes.sizeof(WindowsProcessEntry))
            found = self.api.Process32FirstW(snapshot, ctypes.byref(entry))
            while found:
                pid = entry.th32ProcessID
                if pid in parents:
                    raise ValueError(f"Duplicate PID {pid} in Windows process snapshot")
                parents[pid] = entry.th32ParentProcessID
                found = self.api.Process32NextW(snapshot, ctypes.byref(entry))
            error = ctypes.get_last_error()
            if error != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(error)
        finally:
            self.api.CloseHandle(snapshot)
        if os.getpid() not in parents:
            raise ValueError("Incomplete Windows process snapshot")
        return parents

    def creation_time(self, pid):
        handle = self.api.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return 0
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not self.api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                            ctypes.byref(kernel), ctypes.byref(user)):
                return 0
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            self.api.CloseHandle(handle)


def windows_tree_identities(parents, root, creation_time):
    tree = {}
    pending = [(root, 0)]
    while pending:
        pid, parent_created = pending.pop()
        if pid in tree:
            raise ValueError(f"Cycle in Windows test process ancestry for PID {pid}")
        created = creation_time(pid)
        if not created or created < parent_created:
            raise ValueError(f"Cannot establish Windows test process identity and ancestry for PID {pid}")
        tree[pid] = created
        for child, parent in parents.items():
            if parent == pid:
                pending.append((child, created))
    return tree


def taskkill_exit_race(result, exited):
    # Only accept the observed taskkill diagnostic for an identified, exited process.
    if result.returncode != 255:
        return False
    lines = iter(line.strip() for line in result.stdout.splitlines() if line.strip())
    errors = set()
    for line in lines:
        if re.fullmatch(
            rb"SUCCESS: The process with PID [0-9]+(?: \(child process of PID [0-9]+\))? has been terminated\.",
            line,
        ):
            continue
        error = re.fullmatch(
            rb"ERROR: The process with PID ([0-9]+)(?: \(child process of PID [0-9]+\))? could not be terminated\.",
            line,
        )
        if not error or next(lines, None) != b"Reason: There is no running instance of the task.":
            return False
        errors.add(int(error[1]))
    return bool(errors) and errors <= exited


def terminate_windows_tree(process, env, log):
    taskkill = Path(env["SYSTEMROOT"]) / "System32/taskkill.exe"
    try:
        processes = WindowsProcesses()
        before = processes.parents()
        if before.get(process.pid) != os.getpid():
            raise RuntimeError(f"Cannot identify Windows test process root PID {process.pid}")
        tree = windows_tree_identities(before, process.pid, processes.creation_time)
        # Popen owns the original process handle. Ensure the queried root is still that live process.
        if process.poll() is not None:
            raise RuntimeError(f"Windows test process root PID {process.pid} exited before cleanup")
        log.write(f"Windows test process identities (PID: creation ticks): {tree}\n".encode())
        log.flush()

        command_error = None
        try:
            result = subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        except (OSError, subprocess.SubprocessError) as error:
            command_error = error
            log.write(f"taskkill did not complete: {error}\n".encode())
        else:
            log.write(result.stdout)
            log.write(f"taskkill exit status: {result.returncode}\n".encode())
        started = time.monotonic()
        deadline = started + 5
        log.flush()
        # taskkill can return before termination completes. Wait on the original Popen handle.
        try:
            returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        except (OSError, subprocess.SubprocessError) as error:
            log.write(f"Windows test process handle wait failed after {time.monotonic() - started:.3f}s: "
                      f"{error}\n".encode())
            raise
        log.write(f"Windows test process handle signaled after {time.monotonic() - started:.3f}s "
                  f"(exit status: {returncode})\n".encode())
        while time.monotonic() < deadline:
            after = processes.parents()
            exited = tree.keys() - after.keys()
            remaining = {pid: processes.creation_time(pid) for pid in tree.keys() & after.keys()}
            alive = [pid for pid, created in remaining.items() if created == tree[pid]]
            reused = [pid for pid, created in remaining.items() if created not in (0, tree[pid])]
            unknown = [pid for pid, created in remaining.items() if not created]
            new_children = [pid for pid, parent in after.items() if pid not in tree and parent in tree]
            observed = time.monotonic()
            log.write(f"Windows test process exit check after {observed - started:.3f}s: "
                      f"exited={sorted(exited)} alive={sorted(alive)} reused={sorted(reused)} "
                      f"unknown={sorted(unknown)} new_children={sorted(new_children)}\n".encode())
            if command_error is not None:
                raise command_error
            if observed >= deadline or reused or unknown or new_children or process.pid in alive:
                break
            if not alive:
                if result.returncode and taskkill_exit_race(result, exited):
                    log.write(b"Confirmed taskkill race: all observed Windows test processes exited.\n")
                else:
                    result.check_returncode()
                return
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        else:
            raise RuntimeError("Windows test process exit verification timed out. See the process exit log.")
        result.check_returncode()
        raise RuntimeError("Windows test process exit could not be verified. See the process exit log.")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        log.write(f"Windows test process cleanup failed: {error}\n".encode())
        log.flush()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        raise
    finally:
        log.flush()


@contextmanager
def web_server(python, engine, env, output, workspace):
    with (output / "web-server.log").open("wb") as log:
        try:
            with socket.socket() as port_holder:
                port_holder.bind(("127.0.0.1", 0))
                port = port_holder.getsockname()[1]
        except OSError as error:
            message = f"Cannot reserve an isolated loopback port for the installed viewer: {error}"
            log.write((message + "\n").encode("utf-8"))
            raise BrowserBlocked("loopback_bind", message) from error
        process = subprocess.Popen([str(python), "-E", "-s", "-B", str(engine / "app.py")],
                                   env=dict(env, DOCVERS_PORT=str(port)), cwd=env["HOME"],
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   start_new_session=os.name != "nt")
        try:
            deadline = time.monotonic() + 15
            while process.poll() is None and time.monotonic() < deadline:
                with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)) as connection:
                    try:
                        connection.request("GET", "/healthz")
                        response = connection.getresponse()
                        health = json.loads(response.read(4096))
                    except (OSError, http.client.HTTPException, ValueError):
                        time.sleep(0.1)
                        continue
                require(response.status == 200 and health["workspace_id"] == workspace
                        and health["web_review_policy"] is True, "Unexpected loopback workspace health")
                yield f"http://127.0.0.1:{port}"
                return
            raise BrowserBlocked("viewer_startup", f"Installed loopback viewer did not start (exit: {process.poll()})")
        finally:
            if process.poll() is None:
                if os.name == "nt":
                    terminate_windows_tree(process, env, log)
                else:
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)


def exercise_browser(args, python, engine, env, scratch, output, fixture, spec, cases):
    shared = dict(document_id=fixture["document_id"], original_version_id=spec["original_version_id"],
                  saved_version_id=spec["saved_version_id"], workspace_id=fixture["workspace"],
                  original_sha256=fixture["original"]["sha256"], saved_sha256=fixture["saved"]["sha256"])
    try:
        if error := getattr(args, "browser_setup_error", None):
            raise BrowserBlocked("browser_provisioning", error)
        collect_browser(args, python, engine, env, scratch, output, fixture, spec, cases)
    except BrowserBlocked as error:
        block(cases, WEB, error.kind, str(error))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        block(cases, WEB, "browser_runtime", str(error))
    finally:
        for case in WEB:
            if case in cases:
                cases[case]["evidence"].update(shared)


def collect_browser(args, python, engine, env, scratch, output, fixture, spec, cases):
    node = Path(args.node).resolve(strict=True) if args.node else which("node")
    if not node:
        raise BrowserBlocked("node_missing", "Node.js was not found")
    env = preview_env(args, env)
    preview_blocker = check_preview_host(python, engine, env, output)
    with web_server(python, engine, env, output, fixture["workspace"]) as origin:
        manifest = scratch / "browser-input.json"
        # SQLite IDs can exceed JavaScript's safe integer range.
        write_json(manifest, dict(fixture, origin=origin, preview_blocker=preview_blocker,
                                  document_id=str(fixture["document_id"]),
                                  original=dict(fixture["original"], id=str(fixture["original"]["id"])),
                                  saved=dict(fixture["saved"], id=str(fixture["saved"]["id"]))))
        node_env = dict(env)
        node_env["PLAYWRIGHT_BROWSERS_PATH"] = str(args.browser_cache.resolve())
        if args.node_path:
            node_env["NODE_PATH"] = str(args.node_path.resolve(strict=True))
        with (output / "playwright.log").open("wb") as log:
            command = [str(node), str(HERE / "browser.cjs"), str(manifest), str(output), str(scratch)]
            with subprocess.Popen(command, cwd=scratch, env=node_env, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT) as process:
                timeout_error = None
                try:
                    returncode = process.wait(timeout=240)
                except subprocess.TimeoutExpired:
                    returncode = None
                    timeout_error = dict(kind="browser_timeout", message="Playwright exceeded the 240-second limit")
                finally:
                    if process.poll() is None:
                        if os.name == "nt":
                            terminate_windows_tree(process, env, log)
                        else:
                            # Playwright closes Chromium and its profile on SIGTERM.
                            process.terminate()
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
    result_file = scratch / "browser-results.json"
    results = read_json(result_file) if result_file.is_file() else {}
    runtime_error = timeout_error or results.get("browser_error", {})
    for case in WEB:
        result = results.get(case)
        evidence = dict(result["evidence"]) if result else {}
        if "browser_assertions" in results:
            cases[case] = dict(status="fail", failure_kind="browser_assertion",
                               evidence=dict(evidence, **results["browser_assertions"]))
            continue
        if (returncode != 0 or result is None) and (result is None or result["status"] != "fail"):
            # An interrupted run cannot produce a pass. Keep any recorded assertion failures.
            evidence["error"] = runtime_error.get("message", "Incomplete Playwright run. See playwright.log")
            cases[case] = dict(status="blocked", evidence=evidence,
                               failure_kind=runtime_error.get("kind", "browser_runtime"))
            continue
        if result["status"] == "pass" and case == WEB[0]:
            verify_download_case(cases, case, scratch, fixture, spec, evidence)
        else:
            cases[case] = dict(status=result["status"], evidence=evidence,
                               failure_kind=None if result["status"] == "pass" else result.get("failure_kind", "assertion"))


def attach_browser_logs(cases, output):
    files = {"viewer_log": "web-server.log", "browser_log": "playwright.log",
             "preview_log": "preview-preflight.log", "trace": "browser-trace.zip"}
    for key, filename in files.items():
        if (output / filename).is_file():
            for case in WEB:
                cases[case]["evidence"][key] = filename


def check_browser_evidence(cases, output):
    def inspect_trace():
        with ZipFile(output / "browser-trace.zip") as archive:
            files = [item for item in archive.infolist() if item.file_size > 0]
            require(any(item.filename.endswith(".trace") for item in files), "Missing browser events")
            require(archive.testzip() is None, "Corrupt browser trace")

    def inspect_screenshot(name):
        from PIL import Image

        # Match the viewport used by Playwright, including the narrow layout screenshots.
        narrow = re.search(r"-(390|320)\.png$", name)
        expected = (int(narrow[1]), 720) if narrow else (1440, 900)
        with Image.open(output / name, formats=["PNG"]) as image:
            require(image.size == expected, f"Expected screenshot size {expected}, got {image.size}")
            image.verify()

    trace_error = None
    if any(cases[case]["status"] == "pass" for case in BROWSER_EVIDENCE):
        try:
            inspect_trace()
        except (BadZipFile, OSError, ValueError) as error:
            trace_error = str(error)

    for case, screenshots in BROWSER_EVIDENCE.items():
        result = cases[case]
        if result["status"] != "pass":
            continue
        evidence = result["evidence"]
        reported = set(evidence.get("screenshots", []))
        expected = screenshots | {"browser-trace.zip"}
        if "trace" in evidence:
            reported.add(evidence["trace"])
        errors = []
        for name in sorted(expected):
            if name not in reported or not (output / name).is_file():
                errors.append(f"{name} is missing")
            elif name == "browser-trace.zip":
                if trace_error:
                    errors.append(f"{name}: {trace_error}")
            else:
                try:
                    inspect_screenshot(name)
                except (OSError, SyntaxError, ValueError) as error:
                    errors.append(f"{name}: {error}")
        if errors:
            result.update(status="blocked", failure_kind="browser_evidence")
            evidence["error"] = "Invalid Playwright evidence: " + ", ".join(errors)


PREVIEW_HOST_CHECK = """
import os
from pathlib import Path
import sys

from preview import BUNDLED_BIN, PreviewError, executable, run_converter

try:
    converter = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    if not Path(converter).is_file() or not os.access(converter, os.X_OK):
        raise PreviewError("Configured LibreOffice executable is unavailable")
    if sys.platform == "darwin":
        # Use the installed engine's converter launcher with a harmless local command.
        run_converter(["/usr/bin/true"], Path.home(), dict(os.environ))
except PreviewError as error:
    print(error, file=sys.stderr)
    cause = error.__cause__
    if cause is not None and getattr(cause, "stderr", None):
        print(cause.stderr.decode("utf-8", "replace").strip(), file=sys.stderr)
    sys.exit(3)
"""


def check_preview_host(python, engine, env, output):
    """Identify known host limitations while keeping navigation checks runnable."""
    with (output / "preview-preflight.log").open("wb") as log:
        log.write(b"Starting preview host preflight\n")
        log.flush()
        try:
            result = subprocess.run([str(python), "-E", "-s", "-B", "-c", PREVIEW_HOST_CHECK],
                                    cwd=engine, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, timeout=10, check=False)
        except subprocess.TimeoutExpired:
            log.write(b"\nPreview host preflight timed out\n")
            return None  # The browser's actual preview request determines the result.
        log.write(f"\nPreview host preflight exit code: {result.returncode}\n".encode("ascii"))
    if result.returncode == 3:
        return "LibreOffice or the converter sandbox is unavailable. See preview-preflight.log"
    return None


def preview_env(args, env):
    configured = dict(env)
    for option, key in (("soffice", "DOCVERS_SOFFICE"), ("pdftoppm", "DOCVERS_PDFTOPPM")):
        if executable := getattr(args, option):
            configured[key] = str(executable.resolve())
    return configured


def preview_arguments(parser):
    parser.add_argument("--soffice", type=Path, default=os.environ.get("DOCVERS_SOFFICE"),
                        help="Optional local LibreOffice executable (DOCVERS_SOFFICE)")
    parser.add_argument("--pdftoppm", type=Path, default=os.environ.get("DOCVERS_PDFTOPPM"),
                        help="Optional local Poppler executable (DOCVERS_PDFTOPPM)")


def browser_arguments(parser):
    parser.add_argument("--node")
    parser.add_argument("--node-path", type=Path, default=os.environ.get("NODE_PATH"),
                        help="Existing Playwright node_modules directory")
    cache = (Path.home() / "Library/Caches" if PLATFORM == "macos" else
             Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")))
    parser.add_argument("--browser-cache", type=Path,
                        default=os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or cache / "ms-playwright",
                        help="Existing Playwright browser cache, defaults to this platform's standard cache")
    preview_arguments(parser)


def run_checks(args, load_fixture, *, csv_fixture=False):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    identity = dict(commit=args.commit, version=args.version, package_sha256=None, platform=PLATFORM)
    cases = {}
    case_ids = WEB + (MCP_CSV if csv_fixture else MCP)
    gaps = list(GAPS)
    if csv_fixture:
        gaps[1] = "MCP covers the full tool profile and one CSV editing flow. TSV, read-only configuration and other tool behavior remain unverified."
    if args.rehearsal:
        gaps.append("The rehearsal seeds its own original and bold save. Desktop capture and release approval are unverified.")
    try:
        identity["package_sha256"] = digest(args.package)
        require(identity["package_sha256"] == args.package_sha256, "Candidate installer SHA-256 differs")
        python, engine = package_paths(args)
        with tempfile.TemporaryDirectory(prefix="gitdoc-release-web-") as temp:
            scratch = Path(temp).resolve()
            db = scratch / "synthetic.sqlite3"
            env = isolated_env(scratch, db)
            try:
                spec = load_fixture(identity, db)
            except (KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
                block(cases, WEB, "fixture", str(error))
                spec = None
                # A failed SQLite backup can leave a partially initialized destination.
                db.unlink(missing_ok=True)
            # The edit/reject flow has its own store. The copied desktop store is used only by the viewer
            # and the stdio reads that verify the same workspace and exact version IDs.
            mcp_work = scratch / "mcp"
            mcp_work.mkdir()
            asyncio.run(exercise_mcp(python, engine, isolated_env(mcp_work, mcp_work / db.name),
                                     mcp_work, output, cases, csv_fixture=csv_fixture))
            if spec is not None or args.rehearsal:
                result = asyncio.run(load_browser_fixture(python, engine, env, scratch, output, spec, cases,
                                                          rehearsal=args.rehearsal))
                if result is not None:
                    exercise_browser(args, python, engine, env, scratch, output, *result, cases)
    except (OSError, ValueError) as error:
        block(cases, case_ids, "package_preflight", str(error))
    block(cases, case_ids, "dependency", "A prerequisite QA case did not complete")
    attach_browser_logs(cases, output)
    check_browser_evidence(cases, output)
    mode = "rehearsal" if args.rehearsal else "desktop-handoff"
    for case in cases.values():
        case["evidence"]["mode"] = mode
    report = {
        "mode": mode,
        "gaps": gaps,
        "cases": [dict(case_id=case, target=case.split(".")[0], **identity, **cases[case]) for case in case_ids],
    }
    write_json(output / "report.json", report)
    return report


def main():
    if any(arg == "--context" or arg.startswith("--context=") for arg in sys.argv[1:]):
        from release_driver import main as run_driver
        return run_driver()

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installed", "package", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("commit", "version", "package-sha256"):
        parser.add_argument("--" + name, required=True)
    fixture = parser.add_mutually_exclusive_group(required=True)
    fixture.add_argument("--desktop-handoff", type=Path)
    fixture.add_argument("--rehearsal", action="store_true")
    browser_arguments(parser)
    args = parser.parse_args()
    for value, pattern in ((args.commit, r"[0-9a-f]{40}"), (args.version, r"[0-9]+\.[0-9]+\.[0-9]+"),
                           (args.package_sha256, r"[0-9a-f]{64}")):
        if not re.fullmatch(pattern, value):
            parser.error("Provide a full lowercase commit SHA, X.Y.Z version and lowercase package SHA-256")
    report = run_checks(args, lambda identity, db: snapshot(args.desktop_handoff, identity, db)
                        if args.desktop_handoff else None)
    print(args.output.resolve() / "report.json")
    return int(any(case["status"] != "pass" for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
