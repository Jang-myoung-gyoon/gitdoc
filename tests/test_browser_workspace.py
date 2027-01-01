import os
import re
import runpy
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from unicodedata import normalize
from unittest.mock import patch

from pypdf import PdfWriter

from app import aligned_tables, app, approval_token, workbook_token
from browser_scroll_fixtures import reader_fixture
from browser_viewer import STORE_ID, WORKSPACE_PREFIX, viewer_ports, viewer_url, workspace_port
from delimited import TABLE_NAME, table_rows
from desktop.bridge import desktop_workspace, open_browser_view
import app as web
from desktop import bridge
from gitdoc import bootstrap
from gitdoc.application.use_cases import history
from gitdoc.application.use_cases.revisions import register_initial
from qa.engine_contracts.memory_revisions import MemoryRevisions
from uploads import prepare_upload
from workflow import save_proposal


@contextmanager
def browser_repository():
    repo = MemoryRevisions()

    def version(db, document, version_id, fields=""):
        return db.version(document, version_id, content="content" in fields)

    def branches(db, document):
        return [
            dict(branch, number=repo.versions[branch["head_id"]]["number"],
                 pending=sum(row["status"] == "pending" for row in repo.history(branch)))
            for (document_id, _), branch in db.branches.items() if document_id == document
        ]

    def set_policy(enabled):
        repo.policy = enabled

    with ExitStack() as patches:
        patches.enter_context(patch.object(bootstrap, "revision_transaction", repo.transaction))
        patches.enter_context(patch.multiple(bridge, database=lambda **options: repo.transaction(),
                                             desktop_review_enabled=lambda db: db.policy))
        mocks = dict(
            database=lambda **options: repo.transaction(),
            find_document=lambda db, document: db.documents.get(document),
            find_version=version,
            read_comparison_version=version,
            resolve_view_branch=history.view_branch,
            read_full_history=history.read_history,
            comparison_history=history.comparison_history,
            branch_list=branches,
            search_documents=lambda db, query: [],
            desktop_review_enabled=lambda db: db.policy,
            set_desktop_review=set_policy,
        )
        patches.enter_context(patch.multiple(web, **mocks))
        save = patches.enter_context(patch.object(web, "save_document_edit", wraps=web.save_document_edit))
        yield repo, save


class BrowserWorkspaceTests(unittest.TestCase):
    def test_reader_fixture_serves_hangul_preview_and_comparison_without_engines(self):
        with TemporaryDirectory() as directory, reader_fixture(Path(directory)) as (routes, hwp):
            current, comparison = routes["hwp"]
            path = urlsplit(current)
            version, = parse_qs(path.query)["version"]
            preview = f"{path.path}/versions/{version}/preview"
            with app.test_client() as client:
                for url in (current, comparison):
                    response = client.get(url)
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(hwp["title"], response.get_data(as_text=True))
                response = client.get(preview)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["pages"], hwp["pages"])
                response = client.get(f"{preview}/{hwp['pages']}.png")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/png")

                reflow = routes["reflow"]
                response = client.get(reflow)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"data-pdf-changes", response.data)
                changes = reflow.replace("/compare?", "/pdf-page-changes?")
                # TAIL only moved to page 2, so the inserted lines are the only marks.
                for pages, expected in (("left=1&right=1", ["ADD1", "ADD2"]), ("left=0&right=2", [])):
                    response = client.get(f"{changes}&{pages}")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual([target["text"] for _, target in response.json["marks"]], expected)

    def test_workspace_label_composes_a_decomposed_database_filename(self):
        title = "커서 동작 확인"
        path = Path(normalize("NFD", title) + ".sqlite3")
        self.assertNotEqual(path.stem, title)
        with patch("browser_viewer.DATABASE", path), patch("desktop.bridge.database"):
            self.assertEqual(desktop_workspace()["workspace_name"], title)
            with app.test_client() as client:
                workspace = client.get(f"{WORKSPACE_PREFIX}/healthz").json
                self.assertEqual(workspace["workspace_name"], title)
                self.assertEqual(workspace["workspace_id"], STORE_ID)

    def test_workspace_mount_keeps_links_scoped_and_rejects_a_foreign_store(self):
        with app.test_client() as client:
            response = client.get(f"{WORKSPACE_PREFIX}/static/app.css")
            self.assertEqual(response.status_code, 200)
            response.close()
            self.assertEqual(client.get(f"{WORKSPACE_PREFIX}/healthz").json["workspace_id"], STORE_ID)
            self.assertEqual(client.get("/workspace/foreign/documents/1").status_code, 404)
            with patch("app.search_documents", return_value=[]), patch("app.database"), \
                    patch("app.desktop_review_enabled", return_value=False):
                library = client.get(f"{WORKSPACE_PREFIX}/").get_data(as_text=True)
                self.assertIn(f'href="{WORKSPACE_PREFIX}/static/app.css"', library)
                self.assertIn('<form method="get"', library)
                self.assertIn(f'action="{WORKSPACE_PREFIX}/settings/review"', library)

    def test_web_viewer_limits_its_write_routes(self):
        self.assertEqual({rule.endpoint for rule in app.url_map.iter_rules() if "POST" in rule.methods},
                         {"approve", "paste_workbook", "review_setting"})
        with app.test_client() as client:
            self.assertEqual(client.post(f"{WORKSPACE_PREFIX}/documents/1/edit").status_code, 404)

    def test_web_paste_follows_the_shared_policy_and_requires_the_current_head(self):
        with browser_repository() as (repo, save):
            doc, base = register_initial(repo, "Range", prepare_upload("sample.tsv", b"a\tb\nc\td\n"))
            detail = f"{WORKSPACE_PREFIX}/documents/{doc}"
            endpoint = f"{detail}/versions/{base}/workbook/paste"
            headers = {"Origin": "http://localhost"}
            payload = {"branch": "main", "token": workbook_token(doc, base, "main"),
                       "sheet": TABLE_NAME, "cell": "A1", "clipboard": 'x\t"two\nlines"\n\tz'}
            with app.test_client() as client:
                library = client.get(f"{WORKSPACE_PREFIX}/").get_data(as_text=True)
                self.assertIn("수정안 검토 꺼짐", library)
                setting = f"{WORKSPACE_PREFIX}/settings/review"
                token = re.search(r'name="token" value="([0-9a-f]{64})"', library)[1]
                html = client.get(detail).get_data(as_text=True)
                self.assertIn("셀 범위 편집", html)
                self.assertIn(endpoint, html)
                self.assertEqual(client.post(endpoint, json=payload).status_code, 403)
                self.assertEqual(client.post(endpoint, json=dict(payload, token="0" * 64), headers=headers).status_code, 403)
                save.assert_not_called()
                result = client.post(endpoint, json=payload, headers=headers)
                self.assertEqual(result.status_code, 200)
                save.assert_called_once_with(doc, "main", base, {"operation": "paste_cells", "sheet": TABLE_NAME,
                                             "cell": "A1", "clipboard": payload["clipboard"]}, "셀 범위 편집",
                                             expected_mode="cell", use_workspace_policy=True)
                automatic = int(re.search(r"version=(\d+)", result.json["url"])[1])
                self.assertIn("data-workbook-paste-form", client.get(result.json["url"]).get_data(as_text=True))
                self.assertEqual(repo.documents[doc]["current_id"], automatic)
                self.assertEqual(repo.version(doc, automatic)["status"], "approved")
                self.assertEqual(client.post(endpoint, json=payload, headers=headers).status_code, 409)
                self.assertEqual(client.post(setting, data={"enabled": "on", "token": token}).status_code, 400)
                enabled = client.post(setting + "?return=reader&x=a%2Bb", data={"enabled": "on", "token": token},
                                      headers=headers)
                self.assertEqual(enabled.status_code, 303)
                self.assertEqual(enabled.headers["Location"], f"{WORKSPACE_PREFIX}/")
                self.assertTrue(desktop_workspace()["desktop_review"])
                endpoint = f"{detail}/versions/{automatic}/workbook/paste"
                payload.update(token=workbook_token(doc, automatic, "main"), cell="B2", clipboard="review")
                result = client.post(endpoint, json=payload, headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertNotIn("data-workbook-paste-form", client.get(result.json["url"]).get_data(as_text=True))
                draft = int(re.search(r"target=(\d+)", result.json["url"])[1])
                self.assertEqual(repo.documents[doc]["current_id"], automatic)
                self.assertEqual(repo.version(doc, draft)["status"], "pending")
                self.assertIn("검토 대기 1", client.get(detail).get_data(as_text=True))
                self.assertIn('class="reader-review"', client.get(f"{detail}?version={draft}").get_data(as_text=True))
                self.assertEqual(client.post(setting, data={"enabled": "off", "token": token}, headers=headers).status_code, 303)
                self.assertEqual(client.post(f"{detail}/versions/{draft}/approve",
                                             data={"base": automatic, "token": approval_token(doc, draft, automatic)},
                                             headers=headers).status_code, 303)
                self.assertEqual(client.post(endpoint, json=payload, headers=headers).status_code, 409)
            item = repo.version(doc, draft, content=True)
            self.assertEqual((item["extension"], item["base_id"]), ("tsv", automatic))
            self.assertEqual(table_rows("tsv", item["content"]), [["x", "two\nlines"], ["", "review"]])
            self.assertEqual(len(repo.history(repo.branch(doc, "main"))), 3)

    def test_web_approval_uses_the_same_head_when_desktop_review_is_off(self):
        with browser_repository() as (repo, _):
            doc, base = register_initial(repo, "Local document", prepare_upload("sample.csv", b"old,value\n"))
            self.assertFalse(repo.policy)
            draft = save_proposal(doc, "main", base, prepare_upload("sample.csv", b"new,value\n"), "change")
            stale = save_proposal(doc, "main", base, prepare_upload("sample.csv", b"stale,value\n"), "change")
            with app.test_client() as client:
                def compare(number):
                    return client.get(f"{WORKSPACE_PREFIX}/documents/{doc}/compare?base={base}&target={number}").get_data(as_text=True)

                def token(page):
                    return re.search(r'name="token" value="([0-9a-f]{64})"', page)[1]

                page = compare(draft)
                self.assertIn("검토 및 확정", page)
                self.assertIn(f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{draft}/approve", page)
                endpoint = f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{draft}/approve"
                payload = {"base": base, "token": token(page)}
                stale_token = token(compare(stale))
                self.assertEqual(client.post(endpoint, data={"base": base, "token": "0" * 64}).status_code, 400)
                self.assertEqual(client.post(endpoint, data=payload, headers={"Origin": "https://other.example"}).status_code, 400)
                approved = client.post(endpoint + "?x=a%2Bb&branch=discard",
                                       data=payload, headers={"Origin": "http://localhost"})
                self.assertEqual(approved.status_code, 303)
                self.assertEqual(approved.headers["Location"],
                                 f"{WORKSPACE_PREFIX}/documents/{doc}/compare?branch=main&base={base}&target={draft}")
                self.assertEqual(client.post(f"{WORKSPACE_PREFIX}/documents/{doc}/versions/{stale}/approve",
                                             data={"base": base, "token": stale_token}).status_code, 409)
            self.assertEqual(repo.documents[doc]["current_id"], draft)
            self.assertEqual(repo.version(doc, stale)["status"], "pending")

    def test_page_viewer_links_the_preview_pdf_of_the_open_version(self):
        with browser_repository() as (repo, _), TemporaryDirectory() as directory:
            before, after = b"old,value\n", b"new,value\n"
            previews = {}
            for source, width in ((before, 200), (after, 300)):
                writer = PdfWriter()
                writer.add_blank_page(width, 200)
                path = Path(directory) / f"{width}.pdf"
                writer.write(path)
                previews[source] = path
            doc, base = register_initial(repo, "Table", prepare_upload("sample.csv", before))
            original, _ = register_initial(
                repo, "Original", prepare_upload("sample.pdf", previews[before].read_bytes()))
            draft = save_proposal(doc, "main", base, prepare_upload("sample.csv", after), "change")
            documents = f"{WORKSPACE_PREFIX}/documents"

            def convert(extension, digest, load_content):
                self.assertEqual(extension, "csv")
                return previews[load_content()]

            with patch("gitdoc.entrypoints.formats.preview_path", side_effect=convert), app.test_client() as client:
                for number, source in ((base, before), (draft, after)):
                    response = client.get(f"{documents}/{doc}?version={number}&view=pages")
                    self.assertEqual(response.status_code, 200)
                    menu = re.search(r'<details class="reader-more">(.+?)</details>',
                                     response.get_data(as_text=True), re.DOTALL)
                    self.assertIsNotNone(menu)
                    links = re.findall(r'<a href="([^"]+)">미리보기 PDF 열기', menu[1])
                    self.assertEqual(links, [f"{documents}/{doc}/versions/{number}/preview/export.pdf"])
                    with client.get(links[0]) as exported:
                        self.assertEqual((exported.status_code, exported.mimetype), (200, "application/pdf"))
                        self.assertIn("sample.pdf", exported.headers["Content-Disposition"])
                        self.assertEqual(exported.data, previews[source].read_bytes())
                sheet = client.get(f"{documents}/{doc}").get_data(as_text=True)
                self.assertNotIn("미리보기 PDF 열기", sheet)
                # A stored PDF already is its preview, so the original download is enough.
                page = client.get(f"{documents}/{original}").get_data(as_text=True)
                self.assertIn("원본 다운로드", page)
                self.assertNotIn("미리보기 PDF 열기", page)

    def test_row_key_comparison_preserves_the_original_cell_row(self):
        left = {"extension": "csv", "content": b"id,value\na,first\nb,second\n"}
        right = {"extension": "csv", "content": b"id,value\nb,second\na,updated\nc,new\n"}
        with patch("app.version", side_effect=[left, right]):
            rows, source = aligned_tables(None, 1, 2, 3, "id", include_source=True)
        self.assertEqual(rows[1][1], ["a", "updated"])
        self.assertEqual(source, [[1, 2, 3, None], [1, 3, 2, 4]])

    def test_foreground_entry_point_passes_loopback_and_selected_port_to_flask(self):
        # browser_viewer starts the published root launcher, which runs gitdoc.entrypoints.web.app.main.
        launcher = str(Path(__file__).resolve().parents[1] / "app.py")
        for environment, port in (({}, 8796), ({"DOCVERS_PORT": "48796"}, 48796)):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True), \
                    patch("gitdoc.entrypoints.web.app.initialize") as initialize, patch("flask.Flask.run") as serve:
                runpy.run_path(launcher, run_name="__main__")
                initialize.assert_called_once_with()
                serve.assert_called_once_with(host="127.0.0.1", port=port)

        for value in ("invalid", "0", "65536"):
            with self.subTest(value=value), patch.dict(os.environ, {"DOCVERS_PORT": value}), \
                    patch("gitdoc.entrypoints.web.app.initialize"), patch("flask.Flask.run") as serve:
                with self.assertRaises(ValueError):
                    runpy.run_path(launcher, run_name="__main__")
                serve.assert_not_called()

    def test_default_ports_are_ordered_and_wrap_at_end_of_dynamic_range(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"):
            self.assertEqual(list(viewer_ports()), [8796, 65535, *range(49152, 49159)])

    def test_existing_viewer_is_reused_even_when_preferred_port_is_free(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"), \
                patch("browser_viewer.viewer_status", side_effect=[None, True]) as status, \
                patch("browser_viewer.ensure_viewer") as start:
            self.assertEqual(workspace_port(), 65535)
            self.assertEqual([call.args[0] for call in status.call_args_list], [8796, 65535])
            start.assert_not_called()

    def test_occupied_default_leaves_first_free_alternate_for_startup(self):
        with patch.dict(os.environ, {}, clear=True), patch("browser_viewer.STORE_ID", "00003fff"), \
                patch("browser_viewer.viewer_status", side_effect=[False, None, None, *([False] * 6)]), \
                patch("browser_viewer.ensure_viewer", return_value=True) as start:
            self.assertEqual(workspace_port(), 65535)
            start.assert_called_once_with(65535)

    def test_occupied_fixed_port_has_no_fallback(self):
        with patch.dict(os.environ, {"DOCVERS_PORT": "48796"}), \
                patch("browser_viewer.viewer_status", return_value=False) as status, \
                patch("browser_viewer.ensure_viewer") as start:
            self.assertEqual(list(viewer_ports()), [48796])
            with self.assertRaisesRegex(ValueError, r"48796.*DOCVERS_PORT"):
                workspace_port()
            status.assert_called_once_with(48796)
            start.assert_not_called()

    def test_native_copy_uses_workspace_url_without_launching_browser(self):
        with patch("browser_viewer.workspace_port", return_value=8796), \
                patch("browser_viewer.webbrowser.open") as launch:
            result = open_browser_view(doc=1, ids=[2, 3], branch="main", page=5,
                                       change=2, open_tab=False)
            self.assertEqual(result, {"opened": False, "browser_url":
                             viewer_url("/documents/1/compare?base=2&target=3&branch=main&page=5&change=2")})
            self.assertIn(WORKSPACE_PREFIX, result["browser_url"])
            launch.assert_not_called()
