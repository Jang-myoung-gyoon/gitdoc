"""Observable MCP stdio and CLI contract of the current GitDoc engine.

The tests start the real entry points as separate processes against synthetic workspaces:
the read-only MCP server exactly as agent setup registers it, and ``docvers.py``.
They need no Rust or rusqlite build, so any later engine adapter can be checked against them.

Run against this checkout:          python -m unittest qa.engine_contracts.compatibility.test_engine_contract
Run against an installed engine:    GITDOC_CONTRACT_ENGINE=<engine folder> GITDOC_CONTRACT_PYTHON=<bundled python> ...
Write an evidence record:           GITDOC_CONTRACT_RECORD=<path.json> ...
See docs/engine-contract.md for the recorded contract and the scope it does not cover.
"""

import asyncio
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENGINE = Path(os.environ.get("GITDOC_CONTRACT_ENGINE") or ROOT).resolve()
PYTHON = os.environ.get("GITDOC_CONTRACT_PYTHON") or sys.executable
# The same isolation flags agent setup and the package smoke test use.
ISOLATED = ["-E", "-s", "-B"]
# Windows consoles otherwise encode Korean messages with the active code page.
CLI_FLAGS = ISOLATED + (["-X", "utf8"] if os.name == "nt" else [])

READ_ONLY_TOOLS = {
    "prepare_bug_report", "search_documents", "list_branches", "list_versions", "read_version",
    "read_document", "read_document_delta", "read_document_image",
    "get_document_capabilities", "get_preview_info", "render_document_page", "list_visual_changes",
    "get_pdf_notes", "inspect_workbook", "compare_versions", "compare_branches", "list_editable_blocks",
    "list_docx_tracked_changes", "list_pdf_text_targets",
}
SAMPLE = "name,score\nalpha,1\nbeta,2\n"
RECORD = []


def engine_env(database):
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("PYTHON", "DOCVERS_", "VIRTUAL_ENV"))}
    env["DOCVERS_DB"] = str(database)
    return env


def workspace_id(database):
    return hashlib.sha256(os.fsencode(Path(database).resolve())).hexdigest()


def source_sha():
    try:
        result = subprocess.run(["git", "-C", str(ENGINE), "rev-parse", "HEAD"], capture_output=True,
                                text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def tearDownModule():
    path = os.environ.get("GITDOC_CONTRACT_RECORD")
    if not path:
        return
    evidence = {"engine": str(ENGINE), "python": PYTHON, "packaged": (ENGINE / "PACKAGED").is_file(),
                "source_sha": source_sha(), "platform": platform.platform(), "machine": platform.machine(),
                "engine_backend": "python-sqlite3", "checks": RECORD}
    Path(path).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class EngineContractTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="gitdoc-contract-")
        cls.folder = Path(cls.temporary.name).resolve()
        cls.seed = cls.folder / "seed"
        cls.seed.mkdir()
        (cls.seed / "sample.csv").write_text(SAMPLE, encoding="utf-8")
        cls.workspace_a = cls.folder / "workspace-a.sqlite3"
        cls.workspace_b = cls.folder / "workspace-b.sqlite3"
        for database, title in ((cls.workspace_a, "Contract A"), (cls.workspace_b, "Contract B")):
            added = cls.cli(database, "add", str(cls.seed / "sample.csv"), "-t", title, cwd=cls.seed)
            if added.returncode or added.stdout != "1 · main v1.0.0 · sample.csv\n" or added.stderr:
                raise AssertionError(f"synthetic workspace setup failed: {added}")

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    @classmethod
    def cli(cls, database, *args, cwd=None, stdin=None):
        return subprocess.run([PYTHON, *CLI_FLAGS, str(ENGINE / "docvers.py"), "-C", str(cwd or cls.folder), *args],
                              env=engine_env(database), input=stdin, capture_output=True, text=True,
                              encoding="utf-8", timeout=120, check=False)

    def assert_cli(self, result, code, stdout=None, stderr=None):
        RECORD.append({"cli": result.args[len(CLI_FLAGS) + 4:], "exit": result.returncode})
        self.assertEqual(result.returncode, code, result)
        if stdout is not None:
            self.assertEqual(result.stdout, stdout, result)
        if stderr is not None:
            self.assertEqual(result.stderr, stderr, result)

    def mcp(self, database, *options):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        settings = StdioServerParameters(command=PYTHON, args=[*ISOLATED, str(ENGINE / "mcp_server.py"), *options],
                                         env={"DOCVERS_DB": str(database)})
        return stdio_client(settings), ClientSession

    async def session(self, database, body):
        transport, Session = self.mcp(database, "--read-only")
        async with asyncio.timeout(60), transport as (rx, tx), Session(rx, tx) as client:
            return await body(client, await client.initialize())

    async def call(self, client, name, arguments):
        result = await client.call_tool(name, arguments)
        RECORD.append({"mcp": name, "arguments": arguments, "is_error": result.isError})
        return result

    @staticmethod
    def error_text(result):
        return "\n".join(block.text for block in result.content if block.type == "text")

    async def test_stdio_initialization_and_read_only_tool_schemas(self):
        from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS

        async def body(client, init):
            self.assertIn(init.protocolVersion, SUPPORTED_PROTOCOL_VERSIONS)
            self.assertEqual(init.serverInfo.name, "document-versions")
            self.assertIsNotNone(init.capabilities.tools)
            self.assertIn("GitDoc", init.instructions)
            RECORD.append({"mcp": "initialize", "protocol_version": init.protocolVersion,
                           "server_version": init.serverInfo.version})
            return (await client.list_tools()).tools

        tools = {tool.name: tool for tool in await self.session(self.workspace_a, body)}
        self.assertEqual(set(tools), READ_ONLY_TOOLS)
        for tool in tools.values():
            self.assertTrue(tool.annotations.readOnlyHint, tool.name)
            self.assertFalse(tool.annotations.destructiveHint, tool.name)
            if tool.name in ("render_document_page", "read_document_image"):
                self.assertIsNone(tool.outputSchema)
            else:
                self.assertIsNotNone(tool.outputSchema, tool.name)
                self.assertEqual(tool.outputSchema["type"], "object", tool.name)

        search = tools["search_documents"].inputSchema
        self.assertEqual(set(search["properties"]), {"query", "limit", "offset"})
        self.assertEqual(search.get("required", []), [])
        self.assertEqual((search["properties"]["limit"]["minimum"], search["properties"]["limit"]["maximum"]), (1, 100))
        self.assertEqual(search["properties"]["offset"]["minimum"], 0)
        read = tools["read_version"].inputSchema
        self.assertEqual(sorted(read["required"]), ["document_id", "version_id"])
        self.assertEqual(read["properties"]["length"]["maximum"], 20000)

        # The CLI lists every tool of the same server; read tools must share their schemas.
        listed = self.cli(self.workspace_a, "tool")
        self.assert_cli(listed, 0, stderr="")
        local = {tool["name"]: tool for tool in json.loads(listed.stdout)}
        self.assertLess(READ_ONLY_TOOLS, set(local))
        for name, tool in tools.items():
            self.assertEqual(local[name]["inputSchema"], tool.inputSchema, name)
            if tool.outputSchema is None:
                self.assertNotIn("outputSchema", local[name])
            else:
                self.assertEqual(local[name]["outputSchema"], tool.outputSchema, name)

    async def test_representative_reads_match_between_stdio_and_cli(self):
        async def body(client, _init):
            found = await self.call(client, "search_documents", {"query": "contract"})
            self.assertFalse(found.isError, self.error_text(found))
            version_id = found.structuredContent["documents"][0]["version_id"]
            text = await self.call(client, "read_version", {"document_id": 1, "version_id": version_id})
            self.assertFalse(text.isError, self.error_text(text))
            return found.structuredContent, text.structuredContent

        found, text = await self.session(self.workspace_a, body)
        self.assertEqual(found["next_offset"], None)
        self.assertEqual(len(found["documents"]), 1)
        document = found["documents"][0]
        self.assertEqual(set(document), {"id", "title", "filename", "version", "version_label", "version_id"})
        self.assertEqual((document["id"], document["title"], document["filename"], document["version_label"]),
                         (1, "Contract A", "sample.csv", "v1.0.0"))
        self.assertIn("alpha", text["text"])
        self.assertEqual(text["version"]["id"], document["version_id"])

        searched = self.cli(self.workspace_a, "tool", "search_documents", "--json", '{"query": "contract"}')
        self.assert_cli(searched, 0, stderr="")
        self.assertEqual(json.loads(searched.stdout), found)
        arguments = json.dumps({"document_id": 1, "version_id": document["version_id"]})
        read = self.cli(self.workspace_a, "tool", "read_version", "--json", "-", stdin=arguments)
        self.assert_cli(read, 0, stderr="")
        self.assertEqual(json.loads(read.stdout), text)
        self.assert_cli(self.cli(self.workspace_a, "list", "contract"), 0, "1 · Contract A · main v1.0.0\n", "")

    async def test_original_version_reads_use_the_published_stdio_entrypoint(self):
        async def body(client, _init):
            arguments = {"document_id": 1, "version_id": 1}
            snapshot = await self.call(client, "read_document", {**arguments, "mode": "text"})
            self.assertFalse(snapshot.isError, self.error_text(snapshot))
            self.assertEqual(snapshot.structuredContent["schema_version"], 1)
            self.assertEqual(snapshot.structuredContent["text"], "name\tscore\nalpha\t1\nbeta\t2")
            delta = await self.call(client, "read_document_delta", {
                "document_id": 1, "base_version_id": 1, "target_version_id": 1,
            })
            self.assertFalse(delta.isError, self.error_text(delta))
            self.assertEqual(delta.structuredContent["operations"], [])
            image = await self.call(client, "read_document_image", {**arguments, "image_ref": "missing"})
            self.assertTrue(image.isError)
            self.assertFalse(image.structuredContent)

        await self.session(self.workspace_a, body)

    async def test_invalid_input_and_missing_records_report_errors(self):
        missing = {"document_id": 1, "version_id": 999}

        async def body(client, _init):
            invalid = await self.call(client, "search_documents", {"limit": 0})
            absent = await self.call(client, "read_version", missing)
            return invalid, absent

        invalid, absent = await self.session(self.workspace_a, body)
        self.assertTrue(invalid.isError)
        self.assertTrue(self.error_text(invalid).strip())
        self.assertTrue(absent.isError)
        self.assertIn("버전을 찾을 수 없습니다.", self.error_text(absent))

        rejected = self.cli(self.workspace_a, "tool", "search_documents", "--json", '{"limit": 0}')
        self.assert_cli(rejected, 1, stdout="")
        self.assertIn("limit", rejected.stderr)
        not_found = self.cli(self.workspace_a, "tool", "read_version", "--json", json.dumps(missing))
        self.assert_cli(not_found, 1, stdout="")
        self.assertEqual(not_found.stderr.strip(), self.error_text(absent).strip())
        self.assert_cli(self.cli(self.workspace_a, "tool", "search_documents", "--json", "[]"), 1, "",
                        "도구 인수는 JSON 객체로 입력하세요.\n")
        usage = self.cli(self.workspace_a, "list", "--bogus")
        self.assert_cli(usage, 2, stdout="")
        self.assertTrue(usage.stderr.startswith("usage:"), usage.stderr)

    async def test_read_only_server_denies_writes_and_unknown_options(self):
        async def body(client, _init):
            return await self.call(client, "register_document",
                                   {"file_path": str(self.seed / "sample.csv"), "title": "Denied"})

        denied = await self.session(self.workspace_a, body)
        self.assertTrue(denied.isError)
        self.assertIn("register_document", self.error_text(denied))
        self.assert_cli(self.cli(self.workspace_a, "list"), 0, "1 · Contract A · main v1.0.0\n", "")

        started = subprocess.run([PYTHON, *ISOLATED, str(ENGINE / "mcp_server.py"), "--write"],
                                 env=engine_env(self.workspace_a), stdin=subprocess.DEVNULL, capture_output=True,
                                 text=True, encoding="utf-8", timeout=60, check=False)
        RECORD.append({"mcp_options": ["--write"], "exit": started.returncode})
        self.assertEqual(started.returncode, 1)
        self.assertEqual(started.stdout, "")
        self.assertEqual(started.stderr.strip(), "Unexpected MCP server options.")

        absent = self.folder / "absent.sqlite3"

        async def missing(client, _init):
            return await self.call(client, "search_documents", {})

        self.assertTrue((await self.session(absent, missing)).isError)
        self.assertFalse(absent.exists())

    async def test_default_server_initializes_workspace_and_lists_all_tools(self):
        database = self.folder / "write-server.sqlite3"
        self.assertFalse(database.exists())
        transport, Session = self.mcp(database)
        async with asyncio.timeout(60), transport as (rx, tx), Session(rx, tx) as client:
            await client.initialize()
            self.assertTrue(database.is_file())
            tools = {tool.name for tool in (await client.list_tools()).tools}
            self.assertLess(READ_ONLY_TOOLS, tools)
            self.assertIn("register_document", tools)
            found = await self.call(client, "search_documents", {})
            self.assertFalse(found.isError, self.error_text(found))
            self.assertEqual(found.structuredContent, {"documents": [], "next_offset": None})

        listed = self.cli(database, "tool")
        self.assert_cli(listed, 0, stderr="")
        self.assertEqual(tools, {tool["name"] for tool in json.loads(listed.stdout)})

    async def test_each_entry_point_reads_only_the_selected_workspace(self):
        async def body(client, _init):
            info = await self.call(client, "get_document_capabilities", {})
            found = await self.call(client, "search_documents", {"query": "contract"})
            return info.structuredContent, found.structuredContent

        info_a, found_a = await self.session(self.workspace_a, body)
        info_b, found_b = await self.session(self.workspace_b, body)
        self.assertEqual((info_a["workspace_id"], info_a["workspace_name"]),
                         (workspace_id(self.workspace_a), "workspace-a"))
        self.assertEqual((info_b["workspace_id"], info_b["workspace_name"]),
                         (workspace_id(self.workspace_b), "workspace-b"))
        self.assertEqual([row["title"] for row in found_a["documents"]], ["Contract A"])
        self.assertEqual([row["title"] for row in found_b["documents"]], ["Contract B"])
        self.assert_cli(self.cli(self.workspace_b, "list"), 0, "1 · Contract B · main v1.0.0\n", "")

        # A checkout folder stays bound to the workspace it was created from.
        work = self.folder / "work"
        work.mkdir(exist_ok=True)
        self.assert_cli(self.cli(self.workspace_a, "checkout", "1", cwd=work), 0,
                        "main v1.0.0 · sample.csv\n", "")
        self.assert_cli(self.cli(self.workspace_a, "status", cwd=work), 0,
                        "main v1.0.0 · sample.csv\n변경 없음\n", "")
        self.assert_cli(self.cli(self.workspace_b, "status", cwd=work), 1, "",
                        "이 작업 폴더는 다른 로컬 저장소를 사용합니다.\n")


if __name__ == "__main__":
    unittest.main()
