"""Probe the audit hook in disposable child processes."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().with_name("guard")


class ProductGuardTests(unittest.TestCase):
    def probe(self, code):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "audit.jsonl"
            env = dict(os.environ, GITDOC_PRODUCT_ENGINE_AUDIT=str(log), PYTHONPATH=str(GUARD),
                       DOCVERS_RHWP=str(Path(folder) / "aliased-renderer"))
            if os.name == "posix":
                fake = Path(folder) / "rhwp"
                fake.write_text("#!/bin/sh\ntouch synthetic.sqlite3\n")
                fake.chmod(0o700)
                (fake.parent / "render-in-path").symlink_to(fake)
                renamed = Path(env["DOCVERS_RHWP"])
                renamed.write_bytes(fake.read_bytes())
                renamed.chmod(0o700)
                (fake.parent / "other-alias").symlink_to(renamed)
                env["PATH"] = os.pathsep.join((folder, os.defpath))
            result = subprocess.run([sys.executable, "-B", "-c", code], cwd=folder, env=env,
                                    capture_output=True, text=True, timeout=20)
            self.assertFalse((Path(folder) / "synthetic.sqlite3").exists())
            return result, [json.loads(line) for line in log.read_text().splitlines()]

    def test_detects_engine_boundaries(self):
        probes = {
            "sqlite-memory": ("import sqlite3; sqlite3.connect(':memory:')", "python-sqlite"),
            "sqlite-file": ("import sqlite3; sqlite3.connect('synthetic.sqlite3')", "python-sqlite"),
            "sqlite-child": (
                "import subprocess,sys; subprocess.run([sys.executable, '-c', "
                "\"import sqlite3; sqlite3.connect('synthetic.sqlite3')\"], check=True)", "python-sqlite"),
            "sqlite-cli": ("import subprocess; subprocess.run(['sqlite3', ':memory:'])", "sqlite3"),
            "sqlite-ffi": ("import ctypes; ctypes.CDLL(None).sqlite3_open", "sqlite-ffi"),
            "sqlite-ffi-library": ("import ctypes; ctypes.CDLL('libsqlite3.so')", "sqlite-ffi"),
            "rust-reader": (
                "import subprocess; subprocess.run(['gitdoc-version-reader', 'content', 'synthetic.sqlite3', '1', '1'])",
                "gitdoc-version-reader"),
            "rhwp-cli": ("import subprocess; subprocess.run(['rhwp', '--version'])", "rhwp"),
            "rhwp-override": (
                "import os,subprocess; subprocess.run([os.environ['DOCVERS_RHWP'], '--version'])", "DOCVERS_RHWP"),
            "rhwp-wrapper": ("import os; os.system('rhwp --version')", "rhwp"),
            "rhwp-native": ("import subprocess; subprocess.run(['gitdoc-hangul-native'])", "gitdoc-hangul-native"),
            "rhwp-ffi-library": ("import ctypes; ctypes.CDLL('librhwp.so')", "rhwp-ffi"),
            "rhwp-ffi-symbol": ("import ctypes; ctypes.CDLL(None).rhwp_render", "rhwp-ffi"),
            "isolated-child": ("import subprocess,sys; subprocess.run([sys.executable, '-I', '-c', 'pass'])",
                               "unguarded-python-child"),
            "isolated-child-after-option-value": (
                "import subprocess,sys; subprocess.run([sys.executable, '-X', 'dev', '-I', '-c', "
                "\"import sqlite3; sqlite3.connect('synthetic.sqlite3')\"], check=True)",
                "unguarded-python-child"),
        }
        for label, (code, kind) in probes.items():
            with self.subTest(path=label):
                result, events = self.probe(code)
                self.assertNotEqual(result.returncode, 0, result)
                self.assertEqual([event["kind"] for event in events if event["event"] == "blocked"], [kind])
                activated = {event["pid"] for event in events if event["event"] == "active"}
                self.assertEqual(len(activated), 2 if label == "sqlite-child" else 1)

    def test_runner_fails_even_when_the_test_catches_the_engine_attempt(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            (scratch / "test_probe.py").write_text(
                "import sqlite3, unittest\n"
                "class Probe(unittest.TestCase):\n"
                "    def test_catch(self):\n"
                "        try:\n"
                "            sqlite3.connect(':memory:')\n"
                "        except BaseException:\n"
                "            pass\n",
                encoding="utf-8",
            )
            evidence = scratch / "result.json"
            result = subprocess.run([sys.executable, "-B", "-m", "qa.engine_contracts.product_tests",
                                     "--evidence", str(evidence), "--", "discover", "-s", folder],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(report["unittest_exit"], 0)
            self.assertEqual(report["blocked_attempts"], 1)

    def test_allows_non_engine_operations(self):
        result, events = self.probe(
            "import sqlite3; import subprocess,sys; "
            "subprocess.run([sys.executable, '-Wignore::ImportWarning', '-cprint(42)'], check=True)"
        )
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(result.stdout.strip(), "42")
        self.assertEqual([event["event"] for event in events], ["active", "active"])

    def test_empty_product_discovery_fails_with_an_active_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            evidence = Path(folder) / "result.json"
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--", "discover", "-s", folder,
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("collected no tests", result.stderr)
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertTrue(report["guard_active"])
            self.assertEqual(report["blocked_attempts"], 0)

    def test_all_skipped_product_discovery_fails_with_an_active_guard(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            (scratch / "test_probe.py").write_text(
                "import unittest\n"
                "class Probe(unittest.TestCase):\n"
                "    @unittest.skip('synthetic missing prerequisite')\n"
                "    def test_skipped(self):\n"
                "        pass\n",
                encoding="utf-8",
            )
            evidence = scratch / "result.json"
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--", "discover", "-s", folder,
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("skipped every collected test", result.stderr)
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertTrue(report["guard_active"])
            self.assertEqual(report["blocked_attempts"], 0)

            (scratch / "test_probe.py").write_text(
                "import unittest\n"
                "class Probe(unittest.TestCase):\n"
                "    def test_case(self):\n"
                "        with self.subTest(case='skipped'):\n"
                "            self.skipTest('synthetic missing prerequisite')\n"
                "        with self.subTest(case='executed'):\n"
                "            self.assertEqual(2 + 2, 4)\n",
                encoding="utf-8",
            )
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--", "discover", "-s", folder,
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(os.name == "posix", "symlinked executable probe requires POSIX")
    def test_blocks_engine_alias_resolved_from_child_path(self):
        for command, engine in (("render-in-path", "rhwp"), ("other-alias", "DOCVERS_RHWP")):
            for code in (f"import subprocess; subprocess.run([{command!r}])",
                         f"import subprocess; subprocess.run({command!r}, shell=True)"):
                with self.subTest(code=code):
                    result, events = self.probe(code)
                    self.assertNotEqual(result.returncode, 0, result)
                    self.assertEqual([event["kind"] for event in events if event["event"] == "blocked"], [engine])

    def test_shim_detects_engine_invoked_by_a_grandchild(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            if os.name == "nt":
                wrapper = scratch / "wrapper.cmd"
                wrapper.write_text("@echo off\ncall sqlite3 :memory:\n", encoding="ascii")
                command = [os.environ["COMSPEC"], "/d", "/c", str(wrapper)]
            else:
                wrapper = scratch / "wrapper"
                wrapper.write_text("#!/bin/sh\nexec sqlite3 :memory:\n", encoding="utf-8")
                wrapper.chmod(0o700)
                command = [str(wrapper)]
            evidence = scratch / "result.json"
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--command", "--", sys.executable, "-B", "-c",
                "import subprocess,sys; assert subprocess.run(sys.argv[1:]).returncode == 125", *command,
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual(report["command_exit"], 0)
            self.assertTrue(report["guard_active"])
            self.assertEqual([event["kind"] for event in report["events"] if event["event"] == "blocked"],
                             ["path-sqlite3"])

    @unittest.skipUnless(os.name == "posix", "requires an executable POSIX probe")
    def test_outer_command_cannot_invoke_an_absolute_engine_path(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            fake = scratch / "gitdoc-hangul-native"
            marker = scratch / "started"
            fake.write_text("#!/bin/sh\ntouch \"$1\"\n", encoding="utf-8")
            fake.chmod(0o700)
            evidence = scratch / "result.json"
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--command", "--", str(fake), str(marker),
            ], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(marker.exists())
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertEqual([event["kind"] for event in report["events"] if event["event"] == "blocked"],
                             ["gitdoc-hangul-native"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires cc and nm")
    def test_native_link_guard_rejects_a_static_sqlite_entry(self):
        from qa.engine_contracts.native_link_guard import inspect

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "probe.c"
            binary = source.with_suffix("")
            source.write_text("int main(void) { return 0; }\n")
            subprocess.run(["cc", str(source), "-o", str(binary)], check=True)
            inspect(binary)
            source.write_text(
                "int sqlite3_open(const char *name, void **db) { return 99; }\n"
                'int main(void) { return sqlite3_open(":memory:", 0); }\n'
            )
            subprocess.run(["cc", str(source), "-o", str(binary)], check=True)
            with self.assertRaisesRegex(RuntimeError, "sqlite3_open"):
                inspect(binary)

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires cc and a native link inspector")
    def test_native_link_guard_rejects_a_dynamic_rhwp_dependency(self):
        from qa.engine_contracts.native_link_guard import inspect

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "probe.c"
            source.write_text("int probe(void) { return 0; }\n")
            library = Path(folder) / ("librhwp_core.0.dylib" if sys.platform == "darwin" else "librhwp_core.so.0")
            shared = "-dynamiclib" if sys.platform == "darwin" else "-shared"
            subprocess.run(["cc", shared, str(source), "-o", str(library)], check=True)
            binary = Path(folder) / "product-probe"
            source.write_text("extern int probe(void); int main(void) { return probe(); }\n")
            subprocess.run(["cc", str(source), str(library), "-o", str(binary)], check=True)
            with self.assertRaisesRegex(RuntimeError, r"librhwp_core\."):
                inspect(binary)

    def test_msvc_link_map_rejects_engine_symbols_and_archives(self):
        from qa.engine_contracts.native_link_guard import inspect_link_map

        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "probe.exe"
            link_map = binary.with_suffix(".map")
            header = "Address  Publics by Value  Rva+Base  Lib:Object\n"
            footer = "\n entry point at 0001:00000020\n Static symbols\n"
            link_map.write_text(header + "0001:00000020 main 0000000140001020 probe.obj" + footer)
            inspect_link_map(binary, link_map)
            for entry in ("__imp_sqlite3_open", "rusqlite::Connection::open", "librhwp_core-deadbeef.rlib", "rhwp_core.lib"):
                link_map.write_text(header + f"0001:00000000 {entry} 0000000140001000 probe.obj" + footer)
                with self.subTest(entry=entry), self.assertRaisesRegex(RuntimeError, entry):
                    inspect_link_map(binary, link_map)
