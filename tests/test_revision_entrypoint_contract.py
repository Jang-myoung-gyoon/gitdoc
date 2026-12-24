"""Review inputs and responses through desktop, Flask and MCP with patched use cases."""

import json
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class DesktopReviewContractTests(unittest.TestCase):
    def test_stdio_dispatch_calls_review_once_and_rejects_missing_input(self):
        from desktop import bridge

        inputs = [
            {"op": "review", "params": {"doc": 3, "version": 5, "action": "approve", "base": 4, "note": "checked"}},
            {"op": "review", "params": {"doc": 3, "version": 5, "action": "approve"}},
        ]
        stdin = BytesIO(b"".join(json.dumps(command).encode() + b"\n" for command in inputs))
        stdout = BytesIO()
        with (
            patch.object(bridge, "initialize") as initialize,
            patch.object(bridge, "review_revision") as review,
            patch.object(bridge.canvas_editor, "shutdown"),
            patch("sys.stdin", SimpleNamespace(buffer=stdin)),
            patch("sys.stdout", SimpleNamespace(buffer=stdout)),
        ):
            bridge.main()
        initialize.assert_called_once_with()
        review.assert_called_once_with(3, 5, "approve", 4, "checked")
        accepted, rejected = map(json.loads, stdout.getvalue().splitlines())
        self.assertEqual(accepted, {"result": 5})
        self.assertIn("base", rejected["error"])


    def test_save_reopens_hwpx_from_the_version_read_boundary(self):
        from desktop import bridge
        from qa.engine_contracts.hwpx_ranges import hwpx_sample

        source = hwpx_sample("\t")
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(bridge, "versions", return_value=[{"extension": "hwpx"}]) as versions,
            patch.object(bridge, "content", return_value=source) as content,
        ):
            destination = Path(folder) / "reopened.hwpx"
            saved = bridge.OPERATIONS["save"](doc=3, version=5, path=str(destination), format="hwpx")
            self.assertEqual(saved, "hwpx")
            self.assertEqual(destination.read_bytes(), source)
            versions.assert_called_once_with(3, [5])
            content.assert_called_once_with(3, 5)


class WebReviewContractTests(unittest.TestCase):
    def test_approve_route_checks_token_and_maps_head_conflict(self):
        import app as web

        origin = "http://localhost"
        route = "/documents/3/versions/5/approve"
        with (
            web.app.test_client() as client,
            patch.object(web, "database", return_value=nullcontext(None)) as database,
            patch.object(web, "version", return_value={"branch_name": "main"}) as read,
            patch.object(web, "review_revision") as review,
        ):
            invalid = client.post(route, data={"base": "4", "token": "bad"})
            self.assertEqual(invalid.status_code, 400)
            review.assert_not_called()
            database.assert_not_called()

            form = {"base": "4", "token": web.approval_token(3, 5, 4), "note": "checked"}
            accepted = client.post(route, data=form, headers={"Origin": origin})
            self.assertEqual(accepted.status_code, 303)
            self.assertIn("base=4", accepted.headers["Location"])
            self.assertIn("target=5", accepted.headers["Location"])
            read.assert_called_once_with(None, 3, 5)
            review.assert_called_once_with(3, 5, "approve", 4, "checked")

            review.side_effect = ValueError("확정본이 변경되었습니다.")
            stale = client.post(route, data=form, headers={"Origin": origin})
            self.assertEqual(stale.status_code, 409)
            self.assertIn("확정본이 변경", stale.get_data(as_text=True))
            self.assertEqual(review.call_count, 2)


class MCPReviewContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_tool_validates_arguments_and_returns_version(self):
        import mcp_server as mcp
        from mcp.server.fastmcp.exceptions import ToolError

        expected = {"version": {"id": 5, "status": "approved"}}
        arguments = {"document_id": 3, "version_id": 5, "action": "approve", "base_version_id": 4,
                     "note": "checked"}
        with (
            patch.object(mcp, "review_revision") as review,
            patch.object(mcp, "version_result", return_value=expected) as result,
        ):
            with self.assertRaisesRegex(ToolError, "action"):
                await mcp.server.call_tool("review_draft", dict(arguments, action="rewind"))
            review.assert_not_called()

            _, content = await mcp.server.call_tool("review_draft", arguments)
            self.assertEqual(content, expected)
            review.assert_called_once_with(3, 5, "approve", 4, "checked")
            result.assert_called_once_with(3, 5)


class SplitEntrypointContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_split_forwards_confirmation_and_returns_independent_link(self):
        import mcp_server as mcp
        from mcp.server.fastmcp.exceptions import ToolError

        args = {"document_id": 3, "branch": "proposal", "branch_id": 7,
                "expected_head_id": 5, "title": "Independent"}
        expected = {"document_id": 4, "head_id": 9, "version_count": 2,
                    "origin": {"source_head_id": 5, "source_branch": "proposal"}}
        tools = await mcp.server.list_tools()
        tool = next(tool for tool in tools if tool.name == "split_document_branch")
        self.assertTrue(tool.annotations.destructiveHint)
        with patch.object(mcp, "split_branch") as split:
            with self.assertRaisesRegex(ToolError, "expected_head_id"):
                await mcp.server.call_tool(tool.name, {**args, "expected_head_id": "invalid"})
            split.assert_not_called()
            split.side_effect = ValueError("분리에 동의해야 합니다.")
            with self.assertRaisesRegex(ToolError, "동의"):
                await mcp.server.call_tool(tool.name, args)
            split.assert_called_once_with(3, "proposal", 7, 5, "Independent", confirmed=False)

            split.reset_mock(side_effect=True)
            split.return_value = expected
            _, content = await mcp.server.call_tool(tool.name, {**args, "confirmed": True})
            split.assert_called_once_with(3, "proposal", 7, 5, "Independent", confirmed=True)
            self.assertEqual({key: content[key] for key in expected}, expected)
            self.assertIn("/documents/4?version=9", content["desktop_url"])

    def test_desktop_detail_keeps_the_selected_archived_version(self):
        from desktop import bridge

        opened = {"id": 5, "split_document_id": 4}
        main = {"name": "main", "head_id": 6}
        calls = {
            "database": nullcontext(None),
            "find_document": {"title": "Original"},
            "item": opened,
            "resolve_view_branch": main,
            "read_full_history": [{"id": 6}],
            "split_origin": None,
            "branch_list": [main],
            "read_first_parents": [6],
        }
        with patch.multiple(bridge, **{key: Mock(return_value=value) for key, value in calls.items()}):
            result = bridge.OPERATIONS["detail"](doc=3, branch="proposal", version=5)
            bridge.resolve_view_branch.assert_called_once_with(None, 3, "proposal", opened)
            bridge.read_full_history.assert_called_once_with(None, main)
            self.assertEqual(result["branch"]["name"], "main")
            self.assertEqual(result["versions"][-1], opened)

    def test_web_detail_resolves_old_version_and_reports_detached_branch(self):
        import app as web

        opened = {"id": 5, "split_document_id": 4}
        current = {"id": 6}
        main = {"name": "main", "head_id": 6}
        with (
            web.app.test_client() as client,
            patch.object(web, "database", return_value=nullcontext(None)),
            patch.object(web, "document", return_value={"title": "Original"}),
            patch.object(web, "version", side_effect=[opened, current]) as read,
            patch.object(web, "resolve_view_branch", side_effect=[main, None]) as resolve,
            patch.object(web, "branch_list", return_value=[main]),
            patch.object(web, "read_full_history", return_value=[current]) as history,
            patch.object(web, "desktop_review_enabled", return_value=False),
            patch.object(web, "detached_branch_document", return_value={"document_id": 4}) as detached,
        ):
            with patch.object(web, "render_template", return_value="detail") as template:
                old_link = client.get("/documents/3?branch=proposal&version=5")
            self.assertEqual(old_link.status_code, 200)
            resolve.assert_called_once_with(None, 3, "proposal", opened)
            history.assert_called_once_with(None, main)
            self.assertEqual([call.args for call in read.call_args_list], [(None, 3, 5), (None, 3, 6)])
            self.assertEqual(template.call_args.kwargs["opened"], opened)
            detached.assert_not_called()
            detached_link = client.get("/documents/3?branch=proposal")
            self.assertEqual(detached_link.status_code, 400)
            self.assertIn("새 문서 ID: 4", detached_link.get_data(as_text=True))
            detached.assert_called_once_with(None, 3, "proposal")


class CLIRegisterContractTests(unittest.TestCase):
    def test_published_cli_registers_synthetic_upload_and_maps_error(self):
        import os

        import docvers as cli

        working_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "synthetic.csv"
            data = b"name,score\r\nalpha,1\r\n"
            source.write_bytes(data)
            args = ["docvers", "-C", folder, "add", str(source), "--title", "Synthetic"]
            stdout, stderr = StringIO(), StringIO()
            with (
                patch("sys.argv", args),
                patch.object(cli, "initialize") as initialize,
                patch.object(cli, "register_document", return_value=(3, 1)) as register,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                try:
                    self.assertEqual(cli.main(), 0)
                    initialize.assert_called_once_with()
                    title, uploaded = register.call_args.args
                    self.assertEqual((title, uploaded[:3], uploaded[-1]),
                                     ("Synthetic", ("synthetic.csv", "csv", len(data)), data))
                    self.assertIn("3 · main v1.0.0 · synthetic.csv", stdout.getvalue())
                    register.side_effect = ValueError("invalid document")
                    self.assertEqual(cli.main(), 1)
                    self.assertIn("invalid document", stderr.getvalue())
                    self.assertEqual(register.call_count, 2)
                finally:
                    os.chdir(working_directory)


class RepositoryDoubleEntrypointTests(unittest.TestCase):
    """The in-process repository must cover functions that entry points bind at import."""

    def test_desktop_review_operation_sets_the_policy_and_rejects_other_values(self):
        from desktop import bridge
        from qa.engine_contracts.document_repository import document_repository

        with document_repository() as repo:
            for enabled in (True, False):
                self.assertIs(bridge.OPERATIONS["desktop_review"](enabled=enabled), enabled)
                self.assertIs(repo.policy, enabled)
            with self.assertRaisesRegex(ValueError, "검토 설정"):
                bridge.OPERATIONS["desktop_review"](enabled=1)
            self.assertIs(repo.policy, False)

    def test_cli_registers_and_lists_a_document(self):
        import os

        import docvers as cli
        from qa.engine_contracts.document_repository import document_repository

        working_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as folder, document_repository() as repo:
            source = Path(folder) / "synthetic.csv"
            source.write_bytes(b"name,score\r\nalpha,1\r\n")
            stdout = StringIO()
            try:
                for arguments in (["add", str(source), "--title", "Synthetic"], ["list"]):
                    with patch("sys.argv", ["docvers", "-C", folder, *arguments]), redirect_stdout(stdout):
                        self.assertEqual(cli.main(), 0)
            finally:
                os.chdir(working_directory)
            self.assertEqual(stdout.getvalue().splitlines(),
                             ["1 · main v1.0.0 · synthetic.csv", "1 · Synthetic · main v1.0.0"])
            self.assertEqual(repo.content(1, 1), source.read_bytes())
