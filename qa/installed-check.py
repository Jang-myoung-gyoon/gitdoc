"""Package-only checks. No desktop windows or public issue creation."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

install = Path(sys.argv[1]).resolve()
version = sys.argv[2]
win = os.name == "nt"
root = install / ("app" if win else "Contents/Resources/app")
bin_root = install if win else install / "Contents/MacOS"
desktop = bin_root / ("gitdoc-desktop.exe" if win else "gitdoc-desktop")
python = Path(sys.executable).resolve()
assert (root / "PACKAGED").read_text().strip() == version
app_env = {key: value for key, value in os.environ.items()
           if key not in ("DOCVERS_ROOT", "DOCVERS_PYTHON", "DOCVERS_SHARED_CHECKOUT")}
meta = json.loads(subprocess.check_output([desktop, "--print-paths"], env=app_env, timeout=30))
assert Path(meta["root"]).resolve() == root and Path(meta["python"]).resolve() == python
assert meta["shared_checkout"] is None
print(f"Installed native executable selected its packaged engine and Python, v{version}", flush=True)
skill = root / "skills/document-versions-desktop/SKILL.md"
assert "prepare_bug_report" in skill.read_text(encoding="utf-8")

async def main():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=str(python),
        args=["-E", "-s", "-B", str(root / "mcp_server.py"), "--read-only"],
        env={"DOCVERS_DB": os.environ["DOCVERS_DB"]})
    async with asyncio.timeout(30), stdio_client(params) as (rx, tx), ClientSession(rx, tx) as client:
        await client.initialize()
        listed = (await client.list_tools()).tools
        assert "prepare_bug_report" in {tool.name for tool in listed}
        assert all(tool.annotations.readOnlyHint for tool in listed)
        result = await client.call_tool("prepare_bug_report", {
            "title": "Installed synthetic QA & glyphs", "steps": "Resize selected text",
            "expected": "Complete glyph", "actual": "Clipping before Enter",
        })
        assert not result.isError
        draft = result.structuredContent
        url = urlsplit(draft["draft_url"])
        assert url.netloc == "github.com" and url.path == "/Jang-myoung-gyoon/gitdoc/issues/new"
        assert parse_qs(url.query) == {"title": [draft["title"]], "body": [draft["body"]]}
        assert draft["body_prefilled"] is True
    assert not Path(os.environ["DOCVERS_DB"]).exists()
    print("Packaged GitDoc skill and read-only MCP report draft PASS (no issue posted)", flush=True)

asyncio.run(main())
