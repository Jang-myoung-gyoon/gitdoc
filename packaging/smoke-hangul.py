"""Exercise Hangul with the installed engine and a disposable profile."""

import asyncio
from contextlib import contextmanager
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
def bridge(app, env):
    process = subprocess.Popen([sys.executable, *ISOLATED, "-m", "desktop.bridge"], cwd=app, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    print(f"Hangul smoke bridge PID {process.pid}", flush=True)

    def call(op, **params):
        process.stdin.write((json.dumps({"op": op, "params": params}) + "\n").encode("utf-8"))
        process.stdin.flush()
        response = process.stdout.readline()
        check(response, f"bridge stopped during {op}")
        reply = json.loads(response)
        check("result" in reply, f"{op} failed: {reply.get('error')}")
        return reply["result"]

    try:
        yield call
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
                        result = await client.call_tool("render_document_page", ids)
                        check(not result.isError and any(getattr(item, "mimeType", "") == "image/png"
                                                         for item in result.content),
                              f"MCP {extension} reopen/render failed")
    print("Installed MCP stdio created, restarted and rendered HWP and HWPX", flush=True)


def edit_and_reopen(app, env, home):
    expected = []
    cache = home / "previews-v2"
    with bridge(app, env) as call:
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
    with bridge(app, env) as call:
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


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    app, install = (Path(value).resolve() for value in sys.argv[1:])
    check(install in Path(sys.executable).resolve().parents, "Hangul smoke requires installed Python")
    with tempfile.TemporaryDirectory(prefix="GitDoc Hangul ") as directory:
        main(app, install, Path(directory).resolve())
