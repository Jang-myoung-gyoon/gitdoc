import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import installed
from verify import CATALOG, read_json, required_cases


class InstalledRunnerTests(unittest.TestCase):
    def test_installed_driver_assignments_match_the_gate(self):
        catalog = read_json(CATALOG)
        assigned = ["install.identity", *(case for cases in installed.DRIVERS.values() for case in cases)]
        for target in ("macos", "windows"):
            self.assertCountEqual(assigned, required_cases(catalog, target))

    def test_missing_driver_records_an_environment_block_with_evidence(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            build = {"target": "macos", "commit": "1" * 40, "version": "0.1.9",
                     "package_sha256": "2" * 64}
            with patch.object(installed, "ROOT", folder):
                results = installed.drive("desktop", installed.DRIVERS["desktop"], folder / "context.json",
                                          folder, {}, build)
            self.assertEqual(len(results), 1)
            result = results[0]
            self.assertEqual((result["status"], result["failure_kind"]), ("blocked", "environment"))
            self.assertIn("missing installed desktop driver", result["observed"])
            self.assertEqual(installed.sha256(folder / "desktop.log"), result["evidence"][0]["sha256"])

    def test_browser_provisioning_preserves_paths_with_spaces(self):
        for platform, executable, npm_path in (
            ("posix", "bin/node", "lib/node_modules/npm/bin/npm-cli.js"),
            ("nt", "node.exe", "node_modules/npm/bin/npm-cli.js"),
        ):
            with self.subTest(platform=platform), TemporaryDirectory(prefix="runner temp ") as temporary:
                work = Path(temporary).resolve()
                runtime = work / "Node runtime"
                node = runtime / executable
                node.parent.mkdir(parents=True)
                node.touch()
                env = {"PATH": str(node.parent)}
                deps = work / "browser dependencies"
                paths = {"NODE_PATH": str(deps / "node_modules"),
                         "PLAYWRIGHT_BROWSERS_PATH": str(deps / "chromium")}
                log = work / "browser-setup.log"
                host = SimpleNamespace(name=platform, environ={"QA_NODE_SETUP": "success"})
                with patch.object(installed, "os", host), patch.object(installed, "which", return_value=str(node)) as lookup, \
                        patch.object(installed, "command") as command:
                    self.assertEqual(installed.provision_browser(work, log, env), ({"node": str(node)}, paths))
                lookup.assert_called_once_with(node.name, path=env["PATH"])
                setup, download = command.call_args_list[1:]
                self.assertEqual(setup.args[1][:3], [node, runtime / npm_path, "install"])
                self.assertEqual(setup.args[1][3:5], ["--prefix", deps])
                self.assertEqual(setup.args[1][-1], "playwright@1.63.0")
                self.assertEqual(download.args[1], [node, Path(paths["NODE_PATH"]) / "playwright/cli.js",
                                                   "install", "chromium"])
                for call in (setup, download):
                    self.assertEqual(call.kwargs["env"], {**env, **paths})

    def test_browser_provisioning_failure_records_stage_and_publishes_no_paths(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary)
            log = work / "browser-setup.log"
            env = {"PATH": str(work)}
            node = work / "node"
            node.touch()
            with patch.dict(os.environ, {"QA_NODE_SETUP": "success"}), \
                    patch.object(installed, "which", return_value=str(node)), \
                    patch.object(installed, "command", side_effect=[
                        None, None, subprocess.CalledProcessError(1, "chromium install"),
                    ]):
                context, paths = installed.provision_browser(work, log, env)
            self.assertEqual(paths, {})
            self.assertIn("Chromium install failed:", context["browser_setup_error"])
            self.assertIn(context["browser_setup_error"], log.read_text(encoding="utf-8"))

    def test_package_selection_rejects_more_than_one_installer(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            current = folder / "GitDoc-0.1.9-windows-x64-setup.exe"
            current.touch()
            self.assertEqual(installed.package_path(folder, "windows", "0.1.9"), current)
            (folder / "GitDoc-0.1.8-windows-x64-setup.exe").touch()
            with self.assertRaisesRegex(ValueError, "expected exactly one"):
                installed.package_path(folder, "windows", "0.1.9")
