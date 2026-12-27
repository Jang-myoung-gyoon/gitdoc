"""Exercise Hangul with the installed engine and a disposable profile."""

import asyncio
from contextlib import contextmanager
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from smoke import ISOLATED, check

PNG = b"\x89PNG\r\n\x1a\n"


@contextmanager
def bridge(app, env, launcher=None):
    if launcher is None:
        command = [sys.executable, *ISOLATED, "-m", "desktop.bridge"]
        cwd = app
    else:
        # The installed desktop executable must locate its own engine.
        command = [str(launcher), "--headless-bridge"]
        cwd = env["HOME"]
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    print(f"Hangul smoke bridge PID {process.pid}", flush=True)

    def call(op, *, expected_error=None, **params):
        process.stdin.write((json.dumps({"op": op, "params": params}) + "\n").encode("utf-8"))
        process.stdin.flush()
        response = process.stdout.readline()
        check(response, f"bridge stopped during {op}")
        reply = json.loads(response)
        if expected_error is not None:
            check(expected_error in reply.get("error", "") and "result" not in reply,
                  f"{op} should fail with {expected_error}: {reply.get('error')!r}")
            return
        check("result" in reply, f"{op} failed: {reply.get('error')}")
        return reply["result"]

    try:
        yield call, process.pid
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
        finally:
            process.stdout.close()
            print(f"Hangul smoke bridge PID {process.pid} exit {process.returncode}", flush=True)
        check(process.returncode == 0, "bridge exited unsuccessfully")


async def mcp_round_trip(app, env):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=[*ISOLATED, str(app / "mcp_server.py")],
                                  cwd=str(app), env=env)
    documents = {}
    for create in (True, False):
        async with stdio_client(params) as (receive, send):
            async with ClientSession(receive, send) as client:
                await client.initialize()
                for extension in ("hwp", "hwpx"):
                    if create:
                        result = await client.call_tool("create_blank_document",
                                                        {"title": "MCP 새 한글", "extension": extension})
                        check(not result.isError, f"MCP {extension} create: {result.content}")
                        item = result.structuredContent
                        check(item["version_label"] == "v1.0.0", f"MCP {extension} initial version")
                        documents[extension] = {key: item[key] for key in ("document_id", "version_id")}
                    else:
                        ids = documents[extension]
                        result = await client.call_tool("get_preview_info", ids)
                        check(not result.isError and result.structuredContent["page_counts"] == [1],
                              f"MCP {extension} preview info: {result.content}")
                        if sys.platform == "darwin":
                            check(result.structuredContent.get("layout", {}).get("engine") == "hangul-native",
                                  f"MCP {extension}: bundled Hangul layout was not used")
                        result = await client.call_tool("render_document_page", ids)
                        check(not result.isError and any(getattr(item, "mimeType", "") == "image/png"
                                                         for item in result.content),
                              f"MCP {extension} reopen/render failed")
    print("Installed MCP stdio created, restarted and rendered HWP and HWPX", flush=True)


def edit_and_reopen(app, env, home):
    expected = []
    cache = home / "previews-v2"
    with bridge(app, env) as (call, _):
        call("desktop_review", enabled=False)
        for extension in ("hwp", "hwpx"):
            blank = call("create_blank", title="새 한글", extension=extension)
            doc, version = blank["document_id"], blank["version_id"]
            for original in ("", "첫 입력 한글"):
                page = call("deck_open", doc=doc, base=version, branch="main", number=1)
                target, = page["objects"]
                check(target["text"] == original, f"{extension}: unexpected initial text {target['text']!r}")
                check(Path(page["image"]).read_bytes().startswith(PNG), f"{extension}: canvas did not render")
                text = "첫 입력 한글" if not original else "기존 문서 한글 편집"
                call("deck_page", number=1, text_edit={"target": {"id": target["id"]}, "text": text})
                saved = call("deck_save", number=1, reason="설치본 한글 검증")
                version = saved["id"]
                if expected and expected[-1][1] == doc:
                    # Saving an imported document advances the branch head used on reopen.
                    expected[-1] = (extension, doc, version, text)
                output = home / f"같은 형식 {saved['id']}.{extension}"
                call("save", doc=doc, version=version, path=str(output), format=extension)
                signature = b"\xd0\xcf\x11\xe0" if extension == "hwp" else b"PK\x03\x04"
                check(output.read_bytes().startswith(signature), f"{extension}: export changed the file format")
                doc = call("register", file=str(output), title="기존 한글")
                version = call("detail", doc=doc)["versions"][0]["id"]
                expected.append((extension, doc, version, text))

    shutil.rmtree(cache)
    with bridge(app, env) as (call, _):
        for extension, doc, version, expected_text in expected:
            page = call("deck_open", doc=doc, base=version, branch="main", number=1)
            check([item["text"] for item in page["objects"]] == [expected_text],
                  f"{extension}: text changed after restart")
            check(Path(page["image"]).read_bytes().startswith(PNG), f"{extension}: restart canvas did not render")
            call("deck_close")
            shown = call("view", doc=doc, ids=[version])
            check(shown["counts"] == [1] and not any(shown["faults"]), f"{extension}: {shown['faults']}")

    shutil.rmtree(cache)
    script = """
import sys
from app import app
with app.test_client() as client:
    for doc, version in zip(sys.argv[1::2], sys.argv[2::2]):
        response = client.get(f'/documents/{doc}/versions/{version}/preview/1.png')
        if response.status_code != 200 or not response.data.startswith(b'\\x89PNG\\r\\n\\x1a\\n'):
            raise SystemExit(f'Web preview {doc}/{version}: {response.status_code} {response.get_json()}')
"""
    ids = [str(value) for _, doc, version, _ in expected for value in (doc, version)]
    subprocess.run([sys.executable, *ISOLATED, "-c", script, *ids], cwd=app, env=env, check=True, timeout=120)
    print("Installed desktop bridge and Web preview passed for new and imported HWP/HWPX", flush=True)


def installed_worker_pid(bridge_pid, expected):
    import ctypes

    libproc = ctypes.CDLL(None)
    list_children = libproc.proc_listchildpids
    list_children.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
    list_children.restype = ctypes.c_int
    children = (ctypes.c_int * 32)()
    count = list_children(bridge_pid, children, ctypes.sizeof(children))
    check(0 < count < len(children), f"failed to list worker children of bridge {bridge_pid}")
    process_path = libproc.proc_pidpath
    process_path.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
    process_path.restype = ctypes.c_int
    for child in children[:count]:
        path = ctypes.create_string_buffer(4096)
        if process_path(child, path, len(path)) > 0 and Path(os.fsdecode(path.value)).resolve() == expected:
            print(f"Installed Hangul worker PID {child}: {expected}", flush=True)
            return child
    raise SystemExit(f"smoke: no running child at {expected}")


def check_draft_frame(call, register, path, *, original):
    from PIL import Image, ImageChops

    def pixels(reply):
        frame = reply["native_frame"]
        return Image.frombytes("RGBA", (frame["width"], frame["height"]),
                               Path(frame["path"]).read_bytes()).convert("RGB")

    doc, base, opened = register(path)
    item = next(item for item in opened["objects"] if item["text"] == original)
    guard = next(item for item in opened["objects"] if item["text"] == "후속 S90")
    before = pixels(opened)
    text = original[:2] + "새" + original[2:]
    draft = call("deck_hangul_draft", number=1, revision=opened["edit_digest"], draft_generation=1,
                 target={"id": item["id"]}, text=text, focus=3, selection=[3, 3], replacement=[2, 2])
    frame = draft["native_frame"]
    check(draft["edit_digest"] == opened["edit_digest"] == frame["revision"] and frame["draft_generation"] == 1
          and frame["timings"]["exports"] == 0, f"{path.suffix}: draft advanced the committed revision")
    check(any(body["id"] == item["id"] and body["text"] == text for body in draft["body"]),
          f"{path.suffix}: inserted text is missing from the draft frame")
    after = pixels(draft)
    check(after.size == before.size, f"{path.suffix}: draft changed page size")
    top = int(guard["ink"][1] * before.height) - 2
    check(0 < top < before.height, f"{path.suffix}: protected area is outside the page")
    difference = ImageChops.difference(before, after)
    changed = sum(pixel != (0, 0, 0) for pixel in difference.crop((0, 0, before.width, top)).getdata())
    protected = sum(pixel != (0, 0, 0) for pixel in difference.crop((0, top, before.width, before.height)).getdata())
    check(changed > 0, f"{path.suffix}: input did not change pixels")
    check(protected == 0,
          f"{path.suffix}: draft changed the protected lower pixels")
    check(call("detail", doc=doc, branch="main")["branch"]["head_id"] == base,
          f"{path.suffix}: draft saved a document version")
    print(f"{path.suffix}: input frame contains 새, changed input pixels = {changed}, "
          f"changed lower pixels = {protected}", flush=True)


def check_continuous_cells(call, register, path):
    doc, _, opened = register(path)
    check(opened["count"] == 4, f"{path.suffix}: continuous fixture should have four pages")
    expected = {}
    for number in (2, 3):
        page = call("deck_page", number=number)
        item = next(item for item in page["objects"] if item["text"] == f"본문 {number} 가나다")
        text = "새" + item["text"]
        edited = call("deck_page", number=1, text_edit={"target": {"id": item["id"]}, "text": text})
        check(edited.get("text_backend") == "native-rhwp", f"{path.suffix}: native body edit was skipped")
        page = call("deck_page", number=number)
        table = page["tables"][0]
        original = table["cells"][0]["inline"]["text"]
        expected[number] = original[:1] + "Q" + original[1:]
        print(f"{path.suffix}: confirming inline cell on page {number}", flush=True)
        confirmed = call("deck_page", number=number, operation="edit_inline_cell", value={
            "address": table["address"], "coordinate": [0, 0], "digest": page["edit_digest"],
            "text": expected[number], "changes": [[1, 1, "Q"]],
        })
        check(confirmed["tables"][0]["cells"][0]["inline"]["text"] == expected[number],
              f"{path.suffix}: page {number} lost its cell input at confirmation")
    saved = call("deck_save", number=3, reason="설치본 다중 페이지 한글 검증")
    call("deck_open", doc=doc, base=saved["id"], branch="main", number=1)
    for number, text in expected.items():
        page = call("deck_page", number=number)
        check(page["tables"][0]["cells"][0]["inline"]["text"] == text,
              f"{path.suffix}: page {number} lost its cell input on reopen")
    print(f"{path.suffix}: confirmed and reopened inline cells on pages 2 and 3", flush=True)


def installed_native_round_trip(app, install, home, env):
    folder = home / "native"
    folder.mkdir()
    binaries = install / "Contents/MacOS"
    source = Path(__file__).resolve().parents[1]
    # Generate the same disposable fixtures as the source-level draft and cell suites.
    output = subprocess.check_output([sys.executable, *ISOLATED, "-c", """
import sys
from pathlib import Path
sys.path.extend((sys.argv[1], str(Path(sys.argv[1]) / "tests")))
from qa.engine_contracts.hangul_regressions.test_hangul_native_draft import make_fixtures
from qa.engine_contracts.hangul_regressions.test_hangul_continuous_pages import continuous_hangul_sample
from preview import rhwp_command
root = Path(sys.argv[2])
_, original, _ = make_fixtures(root, rhwp_command(require_current=True))
continuous_hangul_sample(root)
print(original)
""", str(source), str(folder)], cwd=app, env=env, timeout=180, text=True, encoding="utf-8")
    original = output.strip()
    expected = binaries / "gitdoc-hangul-native"
    with bridge(app, env, binaries / "gitdoc-desktop") as (request, bridge_pid):
        request("desktop_review", enabled=False)
        for check_case, filenames in (
            (partial(check_draft_frame, original=original), ("draft.hwp", "draft.hwpx")),
            (check_continuous_cells, ("continuous-4.hwpx", "continuous-4.hwp")),
        ):
            for filename in filenames:
                source = folder / filename
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                worker_pids = set()

                def call(op, **params):
                    reply = request(op, **params)
                    if op == "deck_open":
                        worker_pids.add(installed_worker_pid(bridge_pid, expected))
                        check("native_frame" in reply, f"{source.suffix}: worker did not render the document")
                    return reply

                def register(path):
                    doc = call("register", file=str(path), title=path.name)
                    base = call("detail", doc=doc, branch="main")["branch"]["head_id"]
                    page = call("deck_open", doc=doc, base=base, branch="main", number=1)
                    return doc, base, page

                try:
                    check_case(call, register, source)
                finally:
                    call("deck_close")
                    for pid in sorted(worker_pids):
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            print(f"Installed Hangul worker PID {pid} exited", flush=True)
                        else:
                            raise SystemExit(f"smoke: worker {pid} still running")
                    check(hashlib.sha256(source.read_bytes()).hexdigest() == digest,
                          f"{filename}: source SHA-256 changed")
                    print(f"{filename}: source SHA-256 preserved ({digest})", flush=True)

    unavailable = dict(env, DOCVERS_NATIVE_HANGUL_WORKER=str(folder / "missing-native-worker"))
    with bridge(app, unavailable, binaries / "gitdoc-desktop") as (call, _):
        call("desktop_review", enabled=False)
        for extension in ("hwp", "hwpx"):
            source = folder / f"draft.{extension}"
            doc = call("register", file=str(source), title=f"Missing native renderer {extension}")
            base = call("detail", doc=doc, branch="main")["branch"]["head_id"]
            call("deck_open", doc=doc, base=base, branch="main", number=1,
                 expected_error="macOS 네이티브 렌더러가 필요합니다")
            print(f"{source.name}: missing native renderer blocked the canvas", flush=True)


def main(app, install, home):
    windows = os.name == "nt"
    expected = install / ("rhwp.exe" if windows else "Contents/MacOS/rhwp")
    notice_dir = app / "licenses/rhwp" if windows else install / "Contents/Resources/licenses/rhwp"
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.md"):
        check((notice_dir / name).stat().st_size > 0, f"missing rhwp {name}")
    if windows:
        for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            check((expected.parent / name).is_file(), f"missing app-local rhwp dependency {name}")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("DOCVERS_", "RHWP_"))}
    env.update(PATH="", HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData/Roaming"),
               LOCALAPPDATA=str(home / "AppData/Local"), XDG_CACHE_HOME=str(home / "cache"),
               DOCVERS_DB=str(home / "한글 QA.sqlite3"))
    check(shutil.which("rhwp", path=env["PATH"]) is None, "rhwp is exposed on the smoke PATH")
    script = """
import os
from pathlib import Path
import sys
from preview import PreviewError, rhwp_command, rhwp_version
from store import DATA
expected = Path(sys.argv[1])
assert os.environ["PATH"] == ""
assert not (DATA / 'tools').exists() and 'DOCVERS_RHWP' not in os.environ
for require_current in (False, True):
    chosen = Path(rhwp_command(require_current=require_current))
    assert chosen == expected, f'chose {chosen}, expected {expected}'
print(f'Installed Hangul converter selected: {str(chosen)!a}', flush=True)
try:
    version = rhwp_version(str(chosen), None)
except PreviewError as error:
    cause = error.__cause__
    stderr = getattr(cause, 'stderr', None)
    detail = stderr.decode(errors="replace").strip() if stderr else str(cause or error)
    raise SystemExit(f'Installed converter version probe failed: {detail}') from error
assert version == (0, 9, 0), version
print(f'Installed Hangul converter version: {".".join(map(str, version))}')
"""
    subprocess.run([sys.executable, *ISOLATED, "-c", script, str(expected)], cwd=app, env=env,
                   check=True, timeout=60)
    edit_and_reopen(app, env, home)
    asyncio.run(asyncio.wait_for(mcp_round_trip(app, env), timeout=240))
    if sys.platform == "darwin":
        check((install / "Contents/Resources/licenses/LICENSE_SKIA").stat().st_size > 0, "missing Skia license")
        installed_native_round_trip(app, install, home, env)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    app, install = (Path(value).resolve() for value in sys.argv[1:])
    check(install in Path(sys.executable).resolve().parents, "Hangul smoke requires installed Python")
    with tempfile.TemporaryDirectory(prefix="GitDoc Hangul ") as directory:
        main(app, install, Path(directory).resolve())
