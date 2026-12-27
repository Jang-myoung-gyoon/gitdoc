"""Exercise published launchers with synthetic use-case responses in a guarded child."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BEFORE = b"name,score\r\nalpha,1\r\n"
SECOND = b"name,score\r\nalpha,2\r\n"

SCRIPT = r"""
import importlib, io, json, sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import Mock

root, work = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(root))
import app, docvers, mcp_server
bridge = importlib.import_module("desktop.bridge")
from gitdoc.entrypoints.cli import commands as cli
from gitdoc.entrypoints.desktop_bridge import server as desktop
from gitdoc.entrypoints.mcp import server as mcp
from gitdoc.entrypoints.web import app as web
from uploads import prepare_upload

report = {"aliases": [app is web, docvers is cli, mcp_server is mcp, bridge is desktop], "calls": []}

def record(version, name, status):
    data = (work / "inputs" / name).read_bytes()
    filename, extension, size, digest, note, extracted, data = prepare_upload(name, data)
    return dict(id=version, document_id=1, number=version, version_label=f"v1.0.{version - 1}",
                filename=filename, extension=extension, size=size, sha256=digest,
                extraction_note=note, extracted=extracted, content=data, status=status,
                base_id=1 if version == 2 else None, branch_id=1, branch_name="main",
                created_at="2026-01-01 00:00:00", split_document_id=None)

rows = {1: record(1, "first.csv", "approved"), 2: record(2, "second.csv", "pending")}
branches = {"main": dict(id=1, document_id=1, name="main", head_id=1)}
db = object()

def version(connection, document_id, version_id, *fields, **options):
    assert connection is db and document_id == 1
    row = rows[version_id].copy()
    if not options.get("content") and not any("content" in field for field in fields):
        row.pop("content")
    return row

def original(document_id, version_id):
    return version(db, document_id, version_id, content=True)["content"]

def branch(connection, document_id, name):
    assert connection is db and document_id == 1
    return branches[name].copy()

def history(connection, active, limit=30, offset=0):
    assert connection is db and active == branches["main"]
    return [version(db, 1, item) for item in (2, 1)][offset:offset + limit]

def create_branch(document_id, name, start):
    assert (document_id, name, start) in {(1, "work", 2), (1, "desk", 1)}
    branches[name] = dict(id=len(branches) + 1, document_id=1, name=name, head_id=start)
    return branches[name].copy()

def compare_heads(connection, target, source):
    assert connection is db and target == branches["main"] and source == branches["work"]
    return rows[2], "merged"

def approve(document_id, version_id, action, base, note):
    assert (document_id, version_id, action, base, note) == (1, 2, "approve", 1, "")
    rows[2]["status"] = "approved"
    branches["main"]["head_id"] = 2
    return 2

for entry in (cli, desktop, mcp, web):
    entry.initialize = Mock()
    entry.database = Mock(side_effect=lambda **options: nullcontext(db))

cli.register_document = Mock(return_value=(1, 1))
cli.find_branch = branch
cli.read_version = cli.read_comparison_version = version
mcp.save_proposal = Mock(return_value=2)
mcp.review_revision = Mock(side_effect=approve)
mcp.create_branch = desktop.create_document_branch = Mock(side_effect=create_branch)
mcp.load_version = mcp.read_comparison_version = version
mcp.read_history_page = history
mcp.load_comparison = lambda connection, document_id, base, target, **options: (
    version(connection, document_id, base), version(connection, document_id, target))

for entry in (desktop, web, mcp):
    entry.find_branch = branch
    entry.compare_branch_heads = compare_heads
for entry in (desktop, web):
    entry.find_document = lambda connection, document_id: {"id": document_id, "title": "Synthetic"}
    entry.find_version = entry.read_comparison_version = version
    entry.read_original = original
    entry.branch_list = lambda connection, document_id: list(branches.values())
    entry.resolve_view_branch = lambda connection, document_id, name, opened: branch(
        connection, document_id, name or "main")
    entry.read_full_history = history
desktop.read_first_parents = lambda connection, head: [head, 1]
desktop.split_origin = lambda connection, document_id: None
web.comparison_history = lambda connection, active, *revisions: history(connection, active)
web.desktop_review_enabled = lambda connection: False

def spy(label, module, *names):
    for name in names:
        original = getattr(module, name)
        def wrapper(*args, _original=original, _key=f"{label}.{name}", **kwargs):
            report["calls"].append(_key)
            return _original(*args, **kwargs)
        setattr(module, name, wrapper)

spy("web", web, "resolve_view_branch", "read_full_history", "read_comparison_version", "compare_text",
    "comparison_history", "compare_branch_heads", "read_original")
spy("desktop", desktop, "resolve_view_branch", "read_full_history", "read_first_parents",
    "read_comparison_version", "compare_text", "compare_branch_heads", "read_original", "export_version",
    "create_document_branch")
spy("mcp", mcp, "read_history_page", "load_comparison", "compare_text", "compare_branch_heads",
    "read_comparison_version", "create_branch")
spy("cli", cli, "read_version", "read_comparison_version", "compare_text")
spy("mcp", mcp, "save_file")

# The format renderer is the phase 3 preview port; a synthetic two-page PDF stands in for the
# converter so the test proves each entry point routes previews and PDF exports through it.
from pypdf import PdfWriter
rendered = work / "rendered.pdf"
pdf = PdfWriter()
pdf.add_blank_page(200, 300)
pdf.add_blank_page(200, 300)
with rendered.open("wb") as handle:
    pdf.write(handle)
report["previews"] = []

def renderer(label):
    def render(extension, digest, load_content, **options):
        report["previews"].append([label, extension, load_content().decode()])
        return rendered
    return render

desktop.preview_version = renderer("desktop")
web.preview_version = renderer("web")

def run_cli(*args):
    sys.argv = ["docvers", "-C", str(work), *args]
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main()
    return code, out.getvalue()

def tool(tool_name, **fields):
    code, out = run_cli("tool", tool_name, "--json", json.dumps(fields))
    assert code == 0, (tool_name, out)
    return json.loads(out)

assert run_cli("add", str(work / "inputs" / "first.csv"))[0] == 0
draft = tool("submit_revision", document_id=1, base_version_id=1,
             file_path=str(work / "inputs" / "second.csv"), reason="Proposal")
tool("review_draft", document_id=1, version_id=draft["version"]["id"], action="approve", base_version_id=1)
cli.register_document.assert_called_once()
title, initial = cli.register_document.call_args.args
assert (title, initial[-1]) == ("first", rows[1]["content"])
mcp.save_proposal.assert_called_once()
document_id, name, base, uploaded, reason = mcp.save_proposal.call_args.args
assert (document_id, name, base, uploaded[-1], reason) == (1, "main", 1, rows[2]["content"], "Proposal")
mcp.review_revision.assert_called_once_with(1, 2, "approve", 1, "")
report["mcp_history"] = [row["id"] for row in tool("list_versions", document_id=1)["versions"]]
report["mcp_compare"] = tool("compare_versions", document_id=1, base_version_id=1, target_version_id=2)["lines"]
report["mcp_branch"] = tool("create_document_branch", document_id=1, name=" Work ", start_version_id=2)["branch"]["name"]
report["mcp_branches"] = tool("compare_branches", document_id=1, target="main", source="work")["merge_state"]
report["mcp_export"] = tool("export_document", document_id=1, version_id=2, output_path=str(work / "mcp-v2.pdf"))
report["mcp_export_pdf"] = (work / "mcp-v2.pdf").read_bytes() == rendered.read_bytes()
report["mcp_export_csv"] = tool("export_document", document_id=1, version_id=2,
                                output_path=str(work / "mcp-v2.csv"))["format"]
report["mcp_export_csv_bytes"] = (work / "mcp-v2.csv").read_bytes().decode()
report["mcp_reject"] = run_cli("tool", "export_document", "--json", json.dumps(
    {"document_id": 1, "version_id": 2, "output_path": str(work / "mcp-v2.txt"), "format": "pdf"}))[0]

requests = [
    {"op": "detail", "params": {"doc": 1}},
    {"op": "view", "params": {"doc": 1, "ids": [1, 2]}},
    {"op": "save", "params": {"doc": 1, "version": 1, "path": str(work / "v1.csv"), "format": "csv"}},
    {"op": "save", "params": {"doc": 1, "version": 1, "path": str(work / "v1.txt"), "format": "csv"}},
    {"op": "branch", "params": {"doc": 1, "name": " Desk ", "start": 1}},
    {"op": "branch_compare", "params": {"doc": 1, "target": "main", "source": "work"}},
    {"op": "save", "params": {"doc": 1, "version": 2, "path": str(work / "v2.pdf"), "format": "pdf"}},
]
stdin, stdout = sys.stdin, sys.stdout
sys.stdin = io.TextIOWrapper(io.BytesIO("".join(json.dumps(r) + "\n" for r in requests).encode()))
sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
try:
    desktop.main()
    sys.stdout.flush()
    lines = sys.stdout.buffer.getvalue().decode("utf-8").splitlines()
finally:
    sys.stdin, sys.stdout = stdin, stdout
replies = [json.loads(line) for line in lines]
report["bridge"] = {
    "history": [row["id"] for row in replies[0]["result"]["versions"]],
    "first_parents": replies[0]["result"]["first_parents"],
    "diff": replies[1]["result"]["diff"],
    "save": replies[2].get("result"), "saved": (work / "v1.csv").read_bytes().decode(),
    "rejected": replies[3].get("error"), "branch": replies[4].get("result"),
    "state": replies[5]["result"]["state"],
    "pdf": replies[6].get("result"), "pdf_bytes": (work / "v2.pdf").read_bytes() == rendered.read_bytes(),
}

client = web.app.test_client()
pages = {}
for url in ("/documents/1", "/documents/1/compare?base=1&target=2",
            "/documents/1/branches/compare?target=main&source=work", "/documents/1/versions/1/file",
            "/static/app.css", "/static/gitdoc-64.png", "/healthz", "/documents/1/versions/2/preview/export.pdf"):
    response = client.get(url)
    pages[url] = response.status_code
    if url.endswith("/file"):
        report["web_file"] = response.data.decode()
    if url.endswith("export.pdf"):
        report["web_pdf"] = response.data == rendered.read_bytes()
    if "compare?base" in url:
        report["web_compare"] = "데이터!B2" in response.get_data(as_text=True)
    response.close()
report["web"] = pages

assert run_cli("checkout", "1")[0] == 0
tracked = json.loads((work / cli.TRACKING).read_text(encoding="utf-8"))
(work / tracked["filename"]).write_bytes(b"name,score\r\nalpha,5\r\n")
for command in ("status", "diff"):
    code, output = run_cli(command)
    assert code == 0, (command, output)
    report[f"cli_{command}"] = output
print("REPORT " + json.dumps(report, ensure_ascii=False))
"""


class EntrypointIntegrationTests(unittest.TestCase):
    def test_published_launchers_run_entrypoints_through_use_cases(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            (work / "inputs").mkdir()
            (work / "inputs" / "first.csv").write_bytes(BEFORE)
            (work / "inputs" / "second.csv").write_bytes(SECOND)
            env = dict(os.environ, DOCVERS_DB=str(work / "synthetic.sqlite3"))
            done = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", SCRIPT, str(ROOT), str(work)],
                                  cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)
            self.assertEqual(done.returncode, 0, done.stderr[-4000:])
            self.assertFalse((work / "synthetic.sqlite3").exists())
            line = next(line for line in done.stdout.splitlines() if line.startswith("REPORT "))
            report = json.loads(line[len("REPORT "):])

        # Phase 4: each published launcher is the src/gitdoc entry point module.
        self.assertEqual(report["aliases"], [True, True, True, True])

        # Phase 3: entry points call the history, comparison, branch and export use cases.
        expected = {
            "web.resolve_view_branch", "web.read_full_history", "web.read_comparison_version", "web.compare_text",
            "web.comparison_history", "web.compare_branch_heads", "web.read_original",
            "desktop.resolve_view_branch", "desktop.read_full_history", "desktop.read_first_parents",
            "desktop.read_comparison_version", "desktop.compare_text", "desktop.compare_branch_heads",
            "desktop.export_version", "desktop.create_document_branch",
            "mcp.read_history_page", "mcp.load_comparison", "mcp.compare_text", "mcp.compare_branch_heads",
            "mcp.read_comparison_version", "mcp.create_branch", "mcp.save_file",
            "cli.read_version", "cli.read_comparison_version", "cli.compare_text",
        }
        self.assertEqual(expected - set(report["calls"]), set())

        # Same observable contracts as before the move.
        self.assertEqual(report["mcp_history"], [2, 1])
        self.assertIn("+데이터!B2  '2'", report["mcp_compare"])
        self.assertEqual(report["mcp_branch"], "work")
        self.assertEqual(report["mcp_branches"], "merged")
        bridge = report["bridge"]
        self.assertEqual(bridge["history"], [2, 1])
        self.assertEqual(bridge["first_parents"], [2, 1])
        self.assertIn("+데이터!B2  '2'", bridge["diff"])
        self.assertEqual(bridge["save"], "csv")
        self.assertEqual(bridge["saved"].encode(), BEFORE)
        self.assertEqual(bridge["rejected"], "저장 형식과 파일 확장자를 확인하세요.")
        self.assertEqual(bridge["branch"], "desk")
        self.assertEqual(bridge["state"], "merged")
        self.assertEqual(set(report["web"].values()), {200}, report["web"])
        self.assertEqual(report["web_file"].encode(), BEFORE)
        self.assertTrue(report["web_compare"])
        # Phase 3 previews and PDF exports reach the format renderer from every entry point.
        second = SECOND.decode()
        self.assertEqual(bridge["pdf"], "pdf")
        self.assertTrue(bridge["pdf_bytes"])
        self.assertEqual((report["mcp_export"]["format"], report["mcp_export"]["version_id"]), ("pdf", 2))
        self.assertTrue(report["mcp_export_pdf"])
        self.assertEqual(report["mcp_export_csv"], "csv")
        self.assertEqual(report["mcp_export_csv_bytes"].encode(), SECOND)
        self.assertEqual(report["mcp_reject"], 1)
        self.assertTrue(report["web_pdf"])
        self.assertIn(["desktop", "csv", second], report["previews"])
        self.assertIn(["web", "csv", second], report["previews"])
        self.assertIn("수정됨", report["cli_status"])
        self.assertIn("+데이터!B2  '5'", report["cli_diff"])


class EngineLocationTests(unittest.TestCase):
    def test_pdf_and_docx_workers_build_from_the_desktop_manifest_and_engine_sources(self):
        import tomllib

        import pdf_edit
        import preview
        from gitdoc.adapters.documents import docx_worker, pdf_worker, preview as renderer
        from gitdoc.entrypoints import formats

        self.assertIs(pdf_edit, pdf_worker)
        self.assertIs(preview, renderer)
        self.assertIs(formats.preview_path, renderer.preview_path)
        manifest_dir = ROOT / "apps" / "desktop" / "native"
        self.assertEqual(pdf_worker.PROJECT, manifest_dir)
        manifest = tomllib.loads((manifest_dir / "Cargo.toml").read_text(encoding="utf-8"))
        binaries = {item["name"]: (manifest_dir / item["path"]).resolve() for item in manifest.get("bin", [])}
        self.assertEqual(binaries["gitdoc-pdf"], ROOT / "engines" / "pdf-tools" / "src" / "main.rs")
        self.assertTrue(binaries["gitdoc-pdf"].is_file())
        self.assertFalse((ROOT / "desktop" / "native").exists())

        name = "gitdoc-pdf.exe" if os.name == "nt" else "gitdoc-pdf"
        expected = manifest_dir / "target" / "debug" / name
        env = {key: value for key, value in os.environ.items() if key not in ("DOCVERS_DOCX_LAYOUT", "CARGO_TARGET_DIR")}
        with patch.dict(os.environ, env, clear=True), patch.object(docx_worker, "PACKAGED", False), \
                patch.object(Path, "is_file", lambda path: path == expected):
            self.assertEqual(docx_worker.docx_layout_worker(), expected.resolve())

    def test_version_reader_binary_defaults_to_engines(self):
        import version_reader
        from gitdoc.adapters.storage import sqlite_repository, version_reader as reader

        self.assertIs(version_reader, reader)
        env = {key: value for key, value in os.environ.items() if key != "GITDOC_VERSION_READER_BIN"}
        with patch.dict(os.environ, env, clear=True), patch.object(sqlite_repository, "PACKAGED", False):
            path = reader.binary()
        self.assertEqual(path.parent, ROOT / "engines" / "version-reader" / "target" / "release")
        self.assertTrue((ROOT / "engines" / "version-reader" / "Cargo.toml").is_file())
        self.assertFalse((ROOT / "desktop" / "version_reader").exists())


if __name__ == "__main__":
    unittest.main()
