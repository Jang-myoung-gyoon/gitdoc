"""Check the src/gitdoc layers and the contracts at their boundaries."""

import ast
import hashlib
import tempfile
import unittest
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from gitdoc.application.use_cases.branches import create_branch
from gitdoc.application.use_cases.history import compare_text, compare_versions, read_content, read_history
from gitdoc.application.use_cases.revisions import propose, save_edit
from gitdoc.domain.revisions import MissingEntity
from test_revision_use_cases import Revisions


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
# Inner layers may only use these standard-library modules: no I/O, processes or frameworks.
PURE_MODULES = {"__future__", "bisect", "collections", "dataclasses", "datetime", "difflib", "enum",
                "itertools", "re", "typing"}
# Allow in-memory operations from modules that also expose file or stream operations.
PURE_IMPORTS = {"hashlib.sha256", "json.dumps"}
# Packages each layer may import from inside gitdoc; anything else in gitdoc is an outward edge.
INWARD = {
    "": set(),
    "domain": {"domain"},
    "application": {"domain", "application"},
    "adapters": {"domain", "application", "adapters"},
}


def layer_of(path):
    parts = path.parts[1:]  # strip the leading "gitdoc"
    return parts[0] if len(parts) > 1 else ""


def module_sources(root=SOURCE):
    package = root / "gitdoc"
    paths = [package / "__init__.py", *(package / "domain").rglob("*.py"),
             *(package / "application").rglob("*.py"), *(package / "adapters").rglob("*.py")]
    return {path.relative_to(root): path.read_text(encoding="utf-8") for path in paths}


def dependency_violations(root=SOURCE, additional_sources=None):
    """Return (file, line, imported name) for every import that points outward."""
    sources = module_sources(root)
    sources.update(additional_sources or {})
    violations = []
    for path, source in sorted(sources.items()):
        layer = layer_of(path)
        allowed = INWARD[layer]
        package = ".".join(path.parts[:-1])
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module
                targets = [f"{base}.{alias.name}" for alias in node.names]
            elif isinstance(node, ast.Name) and node.id == "__import__":
                violations.append((str(path), node.lineno, node.id))
                continue
            else:
                continue
            for target in targets:
                first, _, rest = target.partition(".")
                if first == "gitdoc":
                    if rest.split(".")[0] in allowed:
                        continue
                elif layer == "adapters":
                    # Adapters may use any library, but never interfaces or the composition root.
                    continue
                elif first in PURE_MODULES or target in PURE_IMPORTS:
                    continue
                violations.append((str(path), node.lineno, target))
    return sorted(violations)


class RevisionBoundaryTests(unittest.TestCase):
    def test_write_dependency_direction(self):
        self.assertEqual(dependency_violations(), [])
        forbidden = {
            Path("gitdoc/__init__.py"): "from . import bootstrap",
            Path("gitdoc/domain/bad.py"): ("from ..application import ports\nimport sqlite3\n"
                                          "from hashlib import file_digest\nfrom json import dump"),
            Path("gitdoc/application/use_cases/bad.py"): (
                "from ...adapters.documents import editor\nimport flask\nimport rhwp\n"
                "from gitdoc.entrypoints import cli\nimport subprocess"),
            Path("gitdoc/application/ports/bad.py"): "from gitdoc.adapters.storage import sqlite_repository",
            Path("gitdoc/adapters/storage/bad.py"): "import sqlite3\nfrom gitdoc import bootstrap\n"
                                                    "from gitdoc.entrypoints import web",
        }
        self.assertEqual(dependency_violations(additional_sources=forbidden), sorted([
            (str(path), line, target) for path, line, target in [
                (Path("gitdoc/__init__.py"), 1, "gitdoc.bootstrap"),
                (Path("gitdoc/adapters/storage/bad.py"), 2, "gitdoc.bootstrap"),
                (Path("gitdoc/adapters/storage/bad.py"), 3, "gitdoc.entrypoints.web"),
                (Path("gitdoc/application/ports/bad.py"), 1, "gitdoc.adapters.storage.sqlite_repository"),
                (Path("gitdoc/application/use_cases/bad.py"), 1, "gitdoc.adapters.documents.editor"),
                (Path("gitdoc/application/use_cases/bad.py"), 2, "flask"),
                (Path("gitdoc/application/use_cases/bad.py"), 3, "rhwp"),
                (Path("gitdoc/application/use_cases/bad.py"), 4, "gitdoc.entrypoints.cli"),
                (Path("gitdoc/application/use_cases/bad.py"), 5, "subprocess"),
                (Path("gitdoc/domain/bad.py"), 1, "gitdoc.application.ports"),
                (Path("gitdoc/domain/bad.py"), 2, "sqlite3"),
                (Path("gitdoc/domain/bad.py"), 3, "hashlib.file_digest"),
                (Path("gitdoc/domain/bad.py"), 4, "json.dump"),
            ]
        ]))

    def test_root_layout_has_no_stale_package_and_shims_alias_the_src_modules(self):
        import formats
        import revision_domain
        import revision_ports
        import revision_use_cases
        import store
        import version_objects
        import version_reader
        import versioning
        from gitdoc.adapters.storage import sqlite_repository, version_objects as objects
        from gitdoc.adapters.storage import version_reader as reader
        from gitdoc.application.ports import revisions as ports
        from gitdoc.application.use_cases import revisions as use_cases
        from gitdoc.domain import formats as domain_formats, revisions as domain, versioning as labels

        self.assertFalse((ROOT / "gitdoc").exists(), "the product package belongs in src/gitdoc")
        for legacy, module in ((store, sqlite_repository), (version_objects, objects), (version_reader, reader),
                               (formats, domain_formats),
                               (versioning, labels), (revision_domain, domain), (revision_ports, ports),
                               (revision_use_cases, use_cases)):
            self.assertIs(legacy, module)
            self.assertIn(SOURCE, Path(module.__file__).resolve().parents)
        self.assertEqual(sqlite_repository.ROOT, ROOT)

    def test_business_save_only_calls_its_ports(self):
        repo = Revisions()

        class Editor:
            def mode(self, extension):
                return "word"

            def edit(self, extension, content, fields, source, *, worksheet_pilot):
                return b"new", None

        def prepare(name, data):
            return name, "docx", len(data), hashlib.sha256(data).hexdigest(), "", "new", data

        with (patch("sqlite3.connect", side_effect=AssertionError("SQLite was invoked")) as connect,
              patch("subprocess.Popen", side_effect=AssertionError("external tool was invoked")) as launch,
              patch("subprocess.run", side_effect=AssertionError("external tool was invoked")) as run):
            self.assertEqual(save_edit(repo.transaction, Editor(), prepare, 1, "main", 1, {}, "", "word"), 2)
        connect.assert_not_called()
        launch.assert_not_called()
        run.assert_not_called()

    def test_repository_ports_share_stale_base_and_approval_contract(self):
        from gitdoc.adapters.storage import sqlite_repository
        from gitdoc.application.use_cases.revisions import register_initial

        def upload(data):
            return "test.docx", "docx", len(data), hashlib.sha256(data).hexdigest(), "", data.decode(), data

        fake = Revisions()
        fake.policy = False
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(sqlite_repository, "DATABASE", Path(directory) / "contract.sqlite3"))
        sqlite_repository.initialize()
        with sqlite_repository.revision_transaction(write=True) as repo:
            self.assertEqual(register_initial(repo, "Synthetic", upload(b"old")), (1, 1))

        for transaction in (fake.transaction, sqlite_repository.revision_transaction):
            with self.subTest(transaction=transaction):
                updated = upload(b"new")
                version = propose(transaction, 1, "main", 1, updated, "contract", use_workspace_policy=True)
                self.assertEqual(version, 2)
                with self.assertRaisesRegex(ValueError, "확정본이 변경"):
                    propose(transaction, 1, "main", 1, updated, "stale")
                with transaction() as repo:
                    self.assertIsNone(repo.branch(1, "missing"))
                    self.assertEqual(repo.version(1, 1, content=True)["content"], b"old")
                    self.assertEqual(repo.branch(1, "main")["head_id"], version)

    def test_editor_ports_share_workbook_paste_contract(self):
        from delimited import TABLE_NAME
        from gitdoc.adapters.documents.editor import EditingAdapter

        original = b"name,score\r\nalpha,1\r\n"
        updated = b"name,score\r\nalpha,2\r\n"
        paste = {"operation": "paste_cells", "sheet": TABLE_NAME, "cell": "B2", "clipboard": "2"}

        class PasteEditor:
            def mode(self, extension):
                return "cell" if extension == "csv" else None

            def edit(self, extension, content, fields, source, *, worksheet_pilot):
                return content.replace(b"alpha,1", b"alpha," + fields["clipboard"].encode()), None

        for editor in (PasteEditor(), EditingAdapter()):
            with self.subTest(editor=type(editor).__name__):
                self.assertEqual(editor.mode("csv"), "cell")
                self.assertEqual(editor.edit("csv", original, paste, None, worksheet_pilot=False), (updated, None))

    def test_history_and_comparison_contract_with_fake_and_sqlite(self):
        from gitdoc.adapters.storage import sqlite_repository as store

        class InMemoryHistory:
            def __init__(self):
                self.rows = {
                    version: {"id": version, "status": "approved", "extracted": text}
                    for version, text in ((1, "A"), (2, "A\nB"))
                }
                self.heads = {"main": 2}

            def branch(self, document_id, name):
                if document_id == 1 and name in self.heads:
                    return {"document_id": document_id, "name": name, "head_id": self.heads[name]}
                return None

            def insert_branch(self, document_id, name, start_id):
                self.heads[name] = start_id

            def version(self, document_id, version_id, *, content=False):
                if document_id != 1 or version_id not in self.rows:
                    return None
                row = self.rows[version_id]
                return dict(row, content=row["extracted"].encode()) if content else row

            comparison_version = version

            def content(self, document_id, version_id):
                row = self.version(document_id, version_id, content=True)
                return row["content"] if row is not None else None

            def history(self, branch, limit, offset):
                rows = [self.rows[index] for index in range(branch["head_id"], 0, -1)]
                return rows[offset:] if limit < 0 else rows[offset:offset + limit]

        def upload(data):
            return "D.tsv", "tsv", len(data), hashlib.sha256(data).hexdigest(), "", data.decode(), data

        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "DATABASE", Path(directory) / "history.sqlite3"))
        store.initialize()
        with store.database(write=True) as db:
            document = store.create_document(db, "D", upload(b"A"))
            store.append_version(db, store.find_branch(db, document, "main"), upload(b"A\nB"), "Add B")

        with store.revision_transaction(write=True) as sqlite:
            for repo in (InMemoryHistory(), sqlite):
                with self.subTest(repository=type(repo).__name__):
                    main = repo.branch(1, "main")
                    self.assertEqual([v["id"] for v in read_history(repo, main)], [2, 1])
                    self.assertEqual([v["id"] for v in read_history(repo, main, 1, 1)], [1])
                    self.assertEqual(read_content(repo, 1, 1), b"A")
                    self.assertIsNone(read_content(repo, 2, 1))
                    before, after = compare_versions(repo, 1, 1, 2)
                    self.assertEqual(compare_text(before["extracted"], after["extracted"]),
                                     (["@@ -1 +1,2 @@", " A", "+B"], False))
                    with self.assertRaisesRegex(MissingEntity, "비교 버전"):
                        compare_versions(repo, 1, 1, 99)
                    create_branch(repo, 1, "draft", 1)
                    self.assertEqual(repo.branch(1, "draft")["head_id"], 1)
                    self.assertEqual(repo.branch(1, "main")["head_id"], 2)


if __name__ == "__main__":
    unittest.main()
