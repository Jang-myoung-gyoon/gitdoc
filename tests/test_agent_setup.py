import asyncio
import hashlib
import json
import os
from subprocess import CompletedProcess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from desktop.agent_setup import AgentSetup, NAME, paths_for, skill_bytes, verify_server
from qa.engine_contracts.product_tests import GUARD_ENVIRONMENT_KEYS
from store import ROOT


class AgentSetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_server_advertises_no_write_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "readonly.sqlite3"
            sentence = {"server": [sys.executable, "-E", "-s", "-B", str(ROOT / "mcp_server.py"), "--read-only"],
                        "database": str(path)}
            def guarded_stdio(options):
                # Keep the installer command intact and let the audit hook load in this test child.
                self.assertEqual(options.args[:2], ["-E", "-s"])
                guard = {key: os.environ[key] for key in GUARD_ENVIRONMENT_KEYS if key in os.environ}
                settings = StdioServerParameters(command=options.command, args=options.args[1:],
                                                 env={**options.env, **guard})
                return stdio_client(settings)

            with patch("mcp.client.stdio.stdio_client", side_effect=guarded_stdio):
                await verify_server(sentence)
            settings = StdioServerParameters(command=sys.executable, args=sentence["server"][1:],
                                             env={"DOCVERS_DB": str(path)})
            async with guarded_stdio(settings) as (rx, tx), ClientSession(rx, tx) as client:
                await client.initialize()
                listed = await client.list_tools()
                names = {tool.name for tool in listed.tools}
                self.assertIn("search_documents", names)
                self.assertTrue({"register_document", "edit_revision", "export_document", "review_draft"}.isdisjoint(names))
                result = await client.call_tool("prepare_bug_report", {
                    "title":"글자 크기 & 빈 문서", "steps":"새 문서를 엽니다.",
                    "expected":"10pt로 표시", "actual":"크기가 바뀝니다.",
                })
                self.assertFalse(result.isError)
                draft = result.structuredContent
                self.assertEqual(draft["repository"], "Jang-myoung-gyoon/gitdoc")
                self.assertEqual(parse_qs(urlsplit(draft["draft_url"]).query),
                                 {"title":[draft["title"]], "body":[draft["body"]]})
                self.assertTrue(draft["body_prefilled"])
                long = await client.call_tool("prepare_bug_report", {
                    "title":"긴 신고", "steps":"한" * 1500, "expected":"예상", "actual":"실제",
                })
                self.assertFalse(long.isError)
                self.assertFalse(long.structuredContent["body_prefilled"])
                self.assertNotIn("body=", long.structuredContent["draft_url"])
            self.assertFalse(path.exists())

    async def test_skills_upgrade_only_a_recognized_unchanged_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            skill = Path(folder)
            manifest = skill / "SKILL.md"
            previous = b"previous managed skill"
            old_digest = hashlib.sha256(previous).hexdigest()
            manifest.write_bytes(previous)
            payload = skill_bytes()
            self.assertIn(b"prepare_bug_report", payload)
            with patch("desktop.agent_setup.PREVIOUS_SKILL_DIGESTS", {old_digest}):
                self.assertEqual(AgentSetup.check_skill(skill, payload), old_digest)
                manifest.write_bytes(b"user tailored the skill")
                with self.assertRaisesRegex(ValueError, "바뀌었습니다"):
                    AgentSetup.update_skill(skill, payload, old_digest)
                self.assertEqual(list(skill.iterdir()), [manifest])
                with self.assertRaisesRegex(ValueError, "이미 있습니다"):
                    AgentSetup.check_skill(skill, payload)
                manifest.write_bytes(previous)
                AgentSetup.update_skill(skill, payload, old_digest)
                self.assertEqual(manifest.read_bytes(), payload)

    async def test_registered_workspace_can_update_its_installed_skill(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": folder}):
            directory = Path(folder)
            database = directory / "workspace.sqlite3"
            database.touch()
            config, skill = paths_for("claude", directory)
            skill.mkdir(parents=True)
            old = b"previous GitDoc installer payload"
            manifest = skill / "SKILL.md"
            manifest.write_bytes(old)
            config.write_text(json.dumps({"mcpServers": {NAME: {
                "command": sys.executable,
                "args": ["-E", "-s", "-B", str(ROOT / "mcp_server.py"), "--read-only"],
                "env": {"DOCVERS_DB": str(database)},
            }}}))
            original_config = config.read_bytes()
            installer = AgentSetup()
            with (patch("desktop.agent_setup.find_cli", return_value=sys.executable),
                  patch("store.DATABASE", database),
                  patch("desktop.agent_setup.verify_server") as verify,
                  patch("desktop.agent_setup.run_cli",
                        return_value=CompletedProcess([sys.executable, "--version"], 0, stdout=b"claude fixture 1\n")) as cli,
                  patch("desktop.agent_setup.PREVIOUS_SKILL_DIGESTS", {hashlib.sha256(old).hexdigest()})):
                plan = installer.preview("claude")
                self.assertTrue(plan["registered"])
                await asyncio.to_thread(installer.apply, "claude", plan["id"], True, "install")
            self.assertTrue(cli.call_args_list)
            for check in cli.call_args_list:
                self.assertEqual(check.args[0], [sys.executable, "--version"])
            self.assertEqual(verify.await_count, 1)
            self.assertEqual(verify.call_args.args[0]["database"], str(database))
            self.assertEqual(manifest.read_bytes(), skill_bytes())
            self.assertEqual(config.read_bytes(), original_config)

    async def test_confirmation_and_collision_leave_agent_entry_intact(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": temp}):
            installer = AgentSetup()
            with self.assertRaisesRegex(ValueError, "설치 계획"):
                installer.apply("claude", "invalid", False, "install")
            path, _ = paths_for("claude", Path(temp))
            content = {"mcpServers": {NAME: {"command": "existing-tool", "args": []}}}
            path.write_text(json.dumps(content))
            with patch("desktop.agent_setup.find_cli", return_value=sys.executable), patch("store.DATABASE", path):
                with self.assertRaisesRegex(ValueError, "이미 있습니다"):
                    installer.preview("claude")
            self.assertEqual(json.loads(path.read_text()), content)
