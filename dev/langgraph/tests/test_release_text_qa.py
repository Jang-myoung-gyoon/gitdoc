import hashlib
import json
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gitdoc_dev_graph import github_release as release


class ReleaseTextQaTests(unittest.TestCase):
    def test_checks_both_installed_reports_before_any_release_request(self):
        commit = "a" * 40
        tag = "v1.2.3"
        checker = Path(__file__).resolve().parents[3] / "packaging" / "check-installed-text-qa.py"
        cases = runpy.run_path(str(checker))["REQUIRED_CASES"]
        client = Mock()

        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            release.INSTALLED_TEXT_QA_DIR: directory,
        }):
            root = Path(directory)
            reports = root / commit
            reports.mkdir()
            assets = []
            for platform, (package_name, *others) in zip(("macos", "windows"), release.names(tag).values()):
                package = root / package_name
                package.write_bytes(f"synthetic {platform} package".encode())
                assets.append(package)
                if others:
                    feed = root / others[0]
                    feed.write_bytes(b"synthetic appcast")
                    assets.append(feed)
                report = {
                    "platform": platform, "commit": commit, "version": tag[1:],
                    "package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
                    "cases": {f"{extension}/{case}": "pass"
                              for extension, entries in cases.items() for case in entries},
                }
                (reports / f"{platform}.json").write_text(json.dumps(report), encoding="utf-8")

            batch = {"tag": tag}
            step = {"sha": commit, "run": 7}
            windows_report = reports / "windows.json"
            good_report = windows_report.read_text(encoding="utf-8")
            with patch.object(release, "verified_artifacts", return_value=assets) as artifacts:
                windows_report.unlink()
                with self.assertRaisesRegex(release.ReleaseError, "Waiting for the windows"):
                    release.publish(client, batch, step)
                artifacts.assert_not_called()
                client.call.assert_not_called()

                wrong_report = json.loads(good_report)
                wrong_report["package_sha256"] = "0" * 64
                windows_report.write_text(json.dumps(wrong_report), encoding="utf-8")
                with self.assertRaisesRegex(release.ReleaseError, "windows.*package_sha256"):
                    release.publish(client, batch, step)
                client.call.assert_not_called()

                windows_report.write_text(good_report, encoding="utf-8")
                # Stop after the QA check and before the first GitHub request.
                with patch.object(release, "verify_appcast", side_effect=release.ReleaseError("fixture")):
                    # Mimic the place verified_artifacts extracts the feed to.
                    def extract(_client, _tag, _run, folder):
                        (folder / feed.name).write_bytes(feed.read_bytes())
                        return assets

                    artifacts.side_effect = extract
                    with self.assertRaisesRegex(release.ReleaseError, "^fixture$"):
                        release.publish(client, batch, step)
                client.call.assert_not_called()
