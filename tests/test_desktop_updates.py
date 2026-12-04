import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from desktop import update_windows as updates

INSTALLER = b"synthetic update"
DIGEST = hashlib.sha256(INSTALLER).hexdigest()
PINS = ("a"*64,)


def release(version="0.2.0", **override):
    name = f"GitDoc-{version}-windows-x64-setup.exe"
    asset = {"name": name, "state": "uploaded", "digest": f"sha256:{DIGEST}", "size": len(INSTALLER),
             "browser_download_url": f"{updates.WEB}/releases/download/v{version}/{name}"}
    return dict({"tag_name": f"v{version}", "body": "Release notes", "draft": False,
                 "prerelease": False, "assets": [asset]}, **override)


class WindowsUpdatesTests(unittest.TestCase):
    def test_stable_newer_correct_asset_only(self):
        self.assertEqual(updates.release_metadata(release("0.1.3"), "0.1.3")["version"], "0.1.3")
        self.assertIsNone(updates.release_metadata(release("0.1.2"), "0.1.3"))
        self.assertIsNotNone(updates.release_metadata(release("0.1.10"), "0.1.3"))
        for fixture in (release(prerelease=True), release(draft=True), release("0.2.0-rc.1"),
                        release("00.2.0"), release(assets=[])):
            with self.assertRaises(updates.UpdateError):
                updates.release_metadata(fixture, "0.1.3")
        for field, value in (("digest", ""), ("size", True), ("size", updates.MAX_INSTALLER+1),
                             ("name", "GitDoc-0.2.0-macos-arm64.dmg"), ("state", "new"),
                             ("browser_download_url", "https://example.org/setup.exe")):
            fixture = release()
            fixture["assets"][0][field] = value
            with self.assertRaises(updates.UpdateError):
                updates.release_metadata(fixture, "0.1.3")

    def test_packaged_unsigned_check_and_approval_never_fetch_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"PACKAGED").write_text("0.1.9", encoding="ascii")
            fixtures = [release("0.1.9"), release("0.1.9"), release("0.1.10")]
            with patch.object(updates, "open_release", side_effect=[
                io.BytesIO(json.dumps(fixture).encode()) for fixture in fixtures
            ]) as fetch, patch.object(updates, "install") as install, patch.object(updates, "download") as download:
                result = updates.windows_command(root, ["check", "0.1.9"])
                self.assertEqual((result["status"], result["version"], result["can_install"]),
                                 ("available", "0.1.9", False))
                approval = ["open-windows-release", "0.1.9", "0.1.9", result["digest"]]
                self.assertEqual(updates.windows_command(root, approval),
                                 {"status": "manual", "version": "0.1.9"})
                with self.assertRaises(updates.UpdateError):
                    updates.windows_command(root, approval)
                with self.assertRaises(updates.UpdateError):
                    updates.windows_command(root, ["check", "0.1.10"])
                self.assertEqual([call.args for call in fetch.call_args_list], [(updates.LATEST,)] * 3)
                install.assert_not_called()
                download.assert_not_called()

    def test_rejects_redirect_outside_github_https(self):
        handler = updates.ReleaseRedirect()
        for address in ("http://github.com/download", "https://github.com.evil.example/download",
                        "https://github.com@evil.example/download", "https://localhost/setup.exe"):
            with self.assertRaises(updates.UpdateError):
                handler.redirect_request(Request(updates.LATEST), None, 302, "", {}, address)

    def test_install_checks_approval_digest_download_integrity_and_trust_before_launch(self):
        update = updates.release_metadata(release(), "0.1.3")
        production = updates.run_update_helper
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base/"installation/app"
            root.mkdir(parents=True)
            (root/"desktop").mkdir()
            (root/"desktop/windows-update.ps1").write_text("# fixed test fixture", "utf-8")
            with patch("store.DATABASE", base/"user-data/documents.sqlite3"), \
                    patch.object(updates.tempfile, "mkdtemp", return_value=str(base/"download")), \
                    patch.object(updates, "latest", return_value=update), \
                    patch.object(updates, "powershell", return_value="powershell.exe"):
                for pins, requested, payload, trusted in (
                    ((), DIGEST, INSTALLER, True),
                    (PINS, "d"*64, INSTALLER, True),
                    (PINS, DIGEST, INSTALLER[:-1], True),
                    (PINS, DIGEST, len(INSTALLER)*b"x", True),
                    (PINS, DIGEST, INSTALLER, False),
                ):
                    stage = base/"download"
                    stage.mkdir(exist_ok=True)
                    with patch.object(updates, "open_release", return_value=io.BytesIO(payload)), \
                            patch.object(updates, "run_update_helper", wraps=production), \
                            patch.object(updates.subprocess, "run",
                                         return_value=subprocess.CompletedProcess([], 0 if trusted else 1)) as signature, \
                            patch.object(updates.subprocess, "Popen") as launch:
                        with self.assertRaises(updates.UpdateError):
                            updates.install(root, "0.1.3", pins, "0.2.0", requested, 123)
                        launch.assert_not_called()
                        if not trusted:
                            signature.assert_called_once()
                            self.assertFalse(stage.exists())
                stage.mkdir()
                with patch.object(updates, "latest", return_value=updates.release_metadata(release("0.1.3"), "0.1.3")), \
                        patch.object(updates, "open_release", return_value=io.BytesIO(INSTALLER)), \
                        patch.object(updates.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)), \
                        patch.object(updates.subprocess, "Popen") as launch:
                    self.assertEqual(updates.install(root, "0.1.3", PINS, "0.1.3", DIGEST, 123),
                                     {"status": "installing"})
                    launch.assert_called_once()
                    self.assertEqual(launch.call_args.kwargs["env"]["GITDOC_UPDATE_PARENT"], "123")
                    self.assertEqual((stage/"GitDoc-setup.exe").read_bytes(), INSTALLER)
                    with open(f'{stage/"GitDoc-setup.exe"}:Zone.Identifier', encoding="ascii") as zone:
                        self.assertIn("ZoneId=3", zone.read())


class ReleaseLookupTests(unittest.TestCase):
    def test_read_only_lookup_bypasses_windows_installation_configuration(self):
        mac_image = "GitDoc-0.1.10-macos-arm64.dmg"
        mac_asset = {"name": mac_image, "state": "uploaded",
                     "browser_download_url": f"{updates.WEB}/releases/download/v0.1.10/{mac_image}"}
        for system, machine, fixture in (
            ("darwin", "arm64", release("0.1.10", assets=[mac_asset])),
            ("win32", "AMD64", release("0.1.10")),
            ("linux", "aarch64", release("0.1.10", assets=[])),
        ):
            with self.subTest(system=system), patch.object(updates.sys, "platform", system), \
                    patch.object(updates.platform, "machine", return_value=machine), \
                    patch.object(updates, "open_release", return_value=io.BytesIO(json.dumps(fixture).encode())) as fetch, \
                    patch.object(updates, "publisher_pins") as pins, patch.object(updates, "install") as install, \
                    patch.object(updates, "download") as download:
                result = updates.cli_result(["check-release", "0.1.9"])
                self.assertEqual(result, {"status": "available", "version": "0.1.10", "notes": "Release notes"})
                fetch.assert_called_once_with(updates.LATEST)
                pins.assert_not_called()
                install.assert_not_called()
                download.assert_not_called()

    def test_current_requires_valid_stable_metadata(self):
        with patch.object(updates, "fetch_latest_release", return_value=release("0.1.8", assets=[])):
            self.assertEqual(updates.cli_result(["check-release", "0.1.9"]),
                             {"status": "older", "version": "0.1.8"})
        for fixture in (release(prerelease=True), release(draft=True), release("0.1.10-rc.1"),
                        release(), release(assets=[])):
            with patch.object(updates, "fetch_latest_release", return_value=fixture), \
                    patch.object(updates.sys, "platform", "darwin"), \
                    patch.object(updates.platform, "machine", return_value="arm64"):
                self.assertEqual(updates.cli_result(["check-release", "0.1.9"])["status"], "error")

    def test_same_version_and_approved_windows_manual_path_fetch_metadata_only(self):
        with patch.object(updates.sys, "platform", "win32"), \
                patch.object(updates.platform, "machine", return_value="AMD64"), \
                patch.object(updates, "open_release", side_effect=[
                    io.BytesIO(json.dumps(release(version)).encode())
                    for version in ("0.1.9", "0.1.9", "0.1.10")
                ]) as fetch, patch.object(updates, "download") as download:
            result = updates.cli_result(["check-release", "0.1.9"])
            self.assertEqual((result["status"], result["version"]), ("available", "0.1.9"))
            self.assertEqual(updates.cli_result(["open-release", "0.1.9", "0.1.9"]),
                             {"status": "manual", "version": "0.1.9"})
            self.assertEqual(updates.cli_result(["open-release", "0.1.9", "0.1.9"])["status"], "error")
            self.assertEqual([call.args for call in fetch.call_args_list], [(updates.LATEST,)] * 3)
            download.assert_not_called()

    def test_transport_invalid_payload_and_size_fail_as_errors(self):
        for error in (TimeoutError(), HTTPError(updates.LATEST, 404, "", {}, None), IncompleteRead(b"")):
            with patch.object(updates, "open_release", side_effect=error):
                self.assertEqual(updates.cli_result(["check-release", "0.1.9"])["status"], "error")
        for payload in (b"invalid JSON", b" " * (updates.MAX_RESPONSE + 1)):
            with patch.object(updates, "open_release", return_value=io.BytesIO(payload)):
                self.assertEqual(updates.cli_result(["check-release", "0.1.9"])["status"], "error")
