"""Targeted checks for evidence and storage assertions without an interactive desktop."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fixture
import run
import store


def docx(*runs):
    output = BytesIO()
    body = "".join(f'<w:r><w:rPr>{bold}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'
                   for text, bold in runs)
    with ZipFile(output, "w") as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{fixture.W[1:-1]}">'
                         f"<w:body><w:p>{body}</w:p></w:body></w:document>")
    return output.getvalue()


def upload(data, text):
    return fixture.TITLE + ".docx", "docx", len(data), sha256(data).hexdigest(), "", text, data


class FixtureTest(unittest.TestCase):
    def test_synthetic_storage_handoff_and_regressions(self):
        scenarios = (
            ("valid", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '', False),
            ("stale marker", fixture.LEFT, fixture.OLD, fixture.RIGHT, '<w:b/>', '', False),
            ("changed adjacent text", "altered ", fixture.NEW, fixture.RIGHT, '<w:b/>', '', False),
            ("formatting spilled", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '<w:b/>', False),
            ("formatting disabled", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b w:val="0"/>', '', False),
            ("changed original", fixture.LEFT, fixture.NEW, fixture.RIGHT, '<w:b/>', '', True),
        )
        for name, left, marker, right, bold, plain, change_base in scenarios:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                database = Path(directory) / "gitdoc-ui-qa.sqlite3"
                with patch.object(store, "DATABASE", database):
                    store.initialize()
                    with store.database(write=True) as db:
                        document = store.create_document(db, fixture.TITLE, upload(docx(), ""))
                    original, = fixture.versions(database)
                    with store.database(write=True) as db:
                        revised = store.append_version(db, store.find_branch(db, document, "main"),
                                                       upload(docx((left, plain), (marker, bold),
                                                                   (right, '')), left + marker + right), "QA")
                        if change_base:
                            replacement = docx(("tamper", ''))
                            replacement_hash = sha256(replacement).hexdigest()
                            db.execute("UPDATE versions SET sha256=?, size=?, content_object=NULL, legacy_content=? WHERE id=?",
                                       (replacement_hash, len(replacement), replacement, original.version_id))
                    versions = fixture.versions(database)
                    if name == "valid":
                        target = fixture.verify(original, versions)
                        handoff = fixture.handoff(database, original, target)
                        self.assertEqual(handoff["database"], database.name)
                        self.assertEqual(handoff["document_id"], document)
                        self.assertEqual(handoff["base_version_id"], original.version_id)
                        self.assertEqual(handoff["target_version_id"], revised)
                        self.assertEqual(handoff["target_sha256"], versions[1].digest)
                    else:
                        with self.assertRaises(ValueError):
                            fixture.verify(original, versions)

    def test_detect_blank_page_inside_window_at_scaled_coordinates(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "window.png"
            image = Image.new("RGB", (1600, 1200), (232, 236, 242))
            draw = ImageDraw.Draw(image)
            draw.rectangle((0, 0, 1599, 199), fill=(255, 255, 255))
            image.save(path)
            bounds = (100, 50, 900, 650)
            self.assertIsNone(run.paper_point(path, bounds, 150))
            draw.rectangle((440, 240, 1439, 1100), fill=(255, 255, 255))
            image.save(path)
            x, y = run.paper_point(path, bounds, 150)
            self.assertAlmostEqual(x, 570, delta=4)
            self.assertTrue(170 < y < 600)


class EvidenceTest(unittest.TestCase):
    def test_missing_package_wrong_digest_and_absent_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "fixture.dmg"
            payload = b"synthetic bytes, never mount or execute"
            package.write_bytes(payload)
            checksum = sha256(payload).hexdigest()
            for label, path, expected, code, status, kind, observed in (
                ("missing", None, checksum, 2, "blocked", "package_missing", None),
                ("mismatch", package, "0" * 64, 1, "fail", "ValueError", checksum),
                ("no-session", package, checksum, 2, "blocked", "interactive_session", checksum),
            ):
                with self.subTest(label=label):
                    out = root / label
                    args = [sys.executable, "-B", str(Path(run.__file__)), "--target", "macos",
                            "--commit", "a" * 40, "--version", "0.1.8", "--package-sha256", expected,
                            "--output", str(out)]
                    if path:
                        args += ["--package", str(path)]
                    process = subprocess.run(args, capture_output=True, text=True, timeout=10)
                    data = json.loads((out / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual(process.returncode, code, process.stderr)
                    self.assertEqual(data, json.loads(process.stdout))
                    self.assertEqual(data["package_sha256"], observed)
                    self.assertEqual((data["status"], data["failure_kind"]), (status, kind))
                    self.assertEqual(data["evidence"], ["actions.log"])

    @patch.object(run, "run_command")
    def test_unsigned_windows_probe_blocks_before_install(self, command):
        command.return_value = subprocess.CompletedProcess([], 2, stdout="NotSigned\n", stderr="")
        with tempfile.TemporaryDirectory() as directory, patch.object(run.sys, "platform", "win32"):
            with patch.dict(run.os.environ, SystemRoot=directory), patch.object(run, "installed") as install:
                root = Path(directory)
                package = root / "fixture.exe"
                package.write_bytes(b"unsigned fixture")
                args = run.argparse.Namespace(package=package, package_sha256=run.digest(package), target="windows",
                                              commit="a" * 40, version="0.1.8", isolated_session=True)
                with self.assertRaises(run.Blocked) as error:
                    run.execute(args, root, lambda _: None, {})
                self.assertEqual(error.exception.kind, "package_signature")
                install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
