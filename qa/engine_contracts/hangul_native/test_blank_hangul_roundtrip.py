"""Real Hangul blank creation, file round trip and MCP stdio compatibility."""

import asyncio
import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from olefile import OleFileIO

import store
from desktop.bridge import CanvasSession, create_blank
from editing import open_package, parse_part
from mcp_server import get_preview_info, list_branches, render_document_page
from preview import PreviewError, rhwp_command


class BlankHangulRoundTripTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(store, "DATABASE", folder / "blank.sqlite3"))
        store.initialize()

    def test_hangul_desktop_canvas_and_mcp_protocol_round_trip(self):
        try:
            command = rhwp_command()
        except PreviewError as error:
            self.skipTest(str(error))

        async def create_through_mcp():
            repository = Path(__file__).resolve().parents[3]
            params = StdioServerParameters(command=sys.executable, args=["-B", str(repository/"mcp_server.py")],
                                           cwd=str(repository), env=dict(os.environ, DOCVERS_DB=str(store.DATABASE),
                                                                         DOCVERS_RHWP=command))
            results = []
            async with stdio_client(params) as (receive, send):
                async with ClientSession(receive, send) as client:
                    await client.initialize()
                    for extension in ("hwp", "hwpx"):
                        result = await client.call_tool("create_blank_document", {"title": "한글 빈 문서", "extension": extension})
                        self.assertFalse(result.isError, result.content)
                        results.append(result.structuredContent)
            return results

        for ext, mcp_result in zip(("hwp", "hwpx"), asyncio.run(create_through_mcp())):
            with self.subTest(ext=ext):
                result = create_blank("한글 빈 문서", ext)
                doc, base = result["document_id"], result["version_id"]
                self.assertNotEqual(doc, mcp_result["document_id"])
                self.assertEqual((result["version_label"], mcp_result["version_label"]), ("v1.0.0", "v1.0.0"))
                self.assertIn(f"/documents/{doc}?version={base}", result["desktop_url"])
                self.assertEqual(list_branches(doc)["branches"][0]["name"], "main")
                with store.database(readonly=True) as db:
                    initial = store.find_version(db, doc, base, "content, filename, extracted")
                self.assertEqual(initial["filename"], f"한글 빈 문서.{ext}")
                self.assertFalse(initial["extracted"].strip())
                if ext == "hwp":
                    with OleFileIO(io.BytesIO(initial["content"])) as binary:
                        header = binary.openstream("FileHeader").read()
                        self.assertEqual(header[:17], b"HWP Document File")
                        self.assertEqual(header[35], 5)
                        self.assertTrue(binary.exists("BodyText/Section0"))
                else:
                    with open_package(initial["content"]) as package:
                        paragraph = parse_part(package, "Contents/section0.xml").find("{*}p")
                        self.assertIsNotNone(paragraph)
                        self.assertFalse(any(node.text for node in paragraph.iter("{*}t")))
                self.assertEqual(get_preview_info(doc, base)["page_counts"], [1])
                session = CanvasSession()
                expected = ("한글 첫 입력", "한글 다시 편집")
                head = base
                for text in expected:
                    try:
                        page = session.open(doc, "main", head, 1)
                        self.assertEqual(page["count"], 1)
                        target, = page["objects"]
                        self.assertEqual(target["text"], "" if head == base else expected[0])
                        session.page(number=1, text_edit={"target": {"id": target["id"]}, "text": text})
                        draft = session.save("한글 본문 입력", 1)
                        self.assertEqual(draft["status"], "approved")
                        head = draft["id"]
                    finally:
                        session.close()
                    self.assertEqual(get_preview_info(doc, head)["page_counts"], [1])
                    _, page = render_document_page(doc, head)
                    self.assertEqual(page.to_image_content().mimeType, "image/png")
                with store.database(readonly=True) as db:
                    latest = store.find_version(db, doc, head, "extension, extracted")
                    original = store.find_version(db, doc, base, "content")
                self.assertEqual(latest["extension"], ext)
                self.assertIn(expected[-1], latest["extracted"])
                self.assertEqual(original["content"], initial["content"])
