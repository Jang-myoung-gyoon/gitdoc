"""Probe the audit hook in disposable child processes."""

import json
import os
import shlex
import shutil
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
                       GITDOC_PRODUCT_ENGINE_PATH=os.environ.get("PATH", os.defpath),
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
        # Windows has no process-wide CDLL(None) handle. Its C runtime is an approved
        # library that loads, so the symbol lookup itself reaches the audit hook.
        runtime = "msvcrt.dll" if os.name == "nt" else None
        probes = {
            "sqlite-memory": ("import sqlite3; sqlite3.connect(':memory:')", "python-sqlite"),
            "sqlite-file": ("import sqlite3; sqlite3.connect('synthetic.sqlite3')", "python-sqlite"),
            "sqlite-child": (
                "import subprocess,sys; subprocess.run([sys.executable, '-c', "
                "\"import sqlite3; sqlite3.connect('synthetic.sqlite3')\"], check=True)", "python-sqlite"),
            "sqlite-cli": ("import subprocess; subprocess.run(['sqlite3', ':memory:'])", "sqlite3"),
            "sqlite-ffi": (f"import ctypes; ctypes.CDLL({runtime!r}).sqlite3_open", "sqlite-ffi"),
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
            "rhwp-ffi-symbol": (f"import ctypes; ctypes.CDLL({runtime!r}).rhwp_render", "rhwp-ffi"),
            "ffi-process-launch": (f"import ctypes; ctypes.CDLL({runtime!r}).system", "process-ffi"),
            "ffi-renamed-library": ("import ctypes; ctypes.CDLL('./custom-converter')", "uninspected-native-library"),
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

    def test_path_shim_records_calls_from_native_launchers(self):
        from qa.engine_contracts.product_tests import guarded_environment

        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            env, log = guarded_environment(scratch)
            if os.name == "nt":
                command = [os.environ["COMSPEC"], "/d", "/c", "sqlite3.cmd", ":memory:"]
            else:
                command = ["/bin/sh", "-c", "sqlite3 :memory:"]
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 125, result.stderr)
            events = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual([(event["event"], event["kind"]) for event in events],
                             [("blocked", "path-sqlite3")])

    @unittest.skipUnless(os.name == "posix", "requires POSIX launchers")
    def test_wrapper_cannot_start_an_unguarded_python_grandchild(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder)
            evidence = scratch / "result.json"
            database = scratch / "synthetic.sqlite3"
            child = [sys.executable, "-c",
                     "import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
                     "db.execute('CREATE TABLE witness(id)'); db.execute('INSERT INTO witness VALUES(1)'); "
                     "db.commit(); assert db.execute('SELECT id FROM witness').fetchone() == (1,)", str(database)]
            wrapper = scratch / "wrapper"
            wrapper.write_text(f"#!/bin/sh\nexec /usr/bin/env -u PYTHONPATH {shlex.join(child)}\n",
                               encoding="utf-8")
            wrapper.chmod(0o700)
            disguised = scratch / "python3"
            disguised.write_bytes(wrapper.read_bytes())
            disguised.chmod(0o700)
            (scratch / "sitecustomize.py").write_text("# intentionally omits the guard\n", encoding="utf-8")
            launchers = [
                (["/usr/bin/env", "-u", "PYTHONPATH", *child], "unguarded-python-child"),
                (["/usr/bin/env", child[0], "-I", *child[1:]], "unguarded-python-child"),
                (["/usr/bin/env", f"PYTHONPATH={scratch}{os.pathsep}{GUARD}", *child], "unguarded-python-child"),
                ([str(wrapper)], "uninspected-script-wrapper"),
                ([str(disguised)], "uninspected-script-wrapper"),
                (["/bin/sh", str(wrapper)], "uninspected-script-wrapper"),
            ]
            if sys.platform == "darwin":
                launchers.append((["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default)",
                                   child[0], "-I", *child[1:]], "unguarded-python-child"))
            for command, kind in launchers:
                with self.subTest(launcher=command[0], kind=kind):
                    result = subprocess.run([
                        sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                        "--command", "--", sys.executable, "-B", "-c",
                        "import subprocess,sys\ntry: subprocess.run(sys.argv[1:], check=True)\n"
                        "except BaseException: pass", *command,
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertFalse(database.exists())
                    report = json.loads(evidence.read_text(encoding="utf-8"))
                    self.assertTrue(report["guard_active"])
                    self.assertEqual(report["command_exit"], 0)
                    self.assertEqual([event["kind"] for event in report["events"] if event["event"] == "blocked"],
                                     [kind])

    @unittest.skipUnless(os.name == "posix", "requires POSIX env")
    def test_environment_wrapper_preserves_the_guard(self):
        result, events = self.probe(
            "import subprocess,sys; "
            "subprocess.run(['/usr/bin/env', 'GITDOC_TEST_VALUE=42', sys.executable, '-c', "
            "'import os; print(os.environ[\"GITDOC_TEST_VALUE\"])'], check=True)"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "42")
        self.assertEqual([event["event"] for event in events], ["active", "approved", "active"])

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

    @unittest.skipUnless(os.name == "posix" and shutil.which("xargs"), "requires POSIX xargs")
    def test_native_launcher_cannot_read_engine_commands_from_stdin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            database = root / "synthetic.sqlite3"
            marker = root / "rhwp-started"
            rhwp = root / "rhwp"
            rhwp.write_text('#!/bin/sh\nprintf "started" > "$1"\n', encoding="utf-8")
            rhwp.chmod(0o700)
            for engine in (
                ["/usr/bin/sqlite3", str(database),
                 "BEGIN; CREATE TABLE witness(id); INSERT INTO witness VALUES (42); COMMIT;"],
                [str(rhwp), str(marker)],
            ):
                with self.subTest(engine=Path(engine[0]).name):
                    evidence = root / "result.json"
                    wrapper = [shutil.which("xargs"), "-0", "/usr/bin/env"]
                    payload = "\0".join(engine) + "\0"
                    result = subprocess.run([
                        sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                        "--command", "--", sys.executable, "-B", "-c",
                        f"import subprocess\ntry: subprocess.run({wrapper!r}, input={payload!r}, text=True, check=True)\n"
                        "except BaseException: pass\n",
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertFalse(database.exists())
                    self.assertFalse(marker.exists())
                    report = json.loads(evidence.read_text(encoding="utf-8"))
                    self.assertTrue(report["guard_active"])
                    self.assertEqual(report["command_exit"], 0)
                    self.assertEqual([event["kind"] for event in report["events"] if event["event"] == "blocked"],
                                     ["uninspected-native-launcher"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires cc and SQLite headers")
    def test_product_runner_checks_native_paths_and_linkage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "probe.c"
            binary = root / "custom-converter"
            database = root / "synthetic.sqlite3"
            source.write_text(
                '#include <sqlite3.h>\n'
                'int main(int argc, char **argv) {\n'
                '    sqlite3 *db;\n'
                '    if (argc != 2 || sqlite3_open(argv[1], &db)) return 1;\n'
                '    int error = sqlite3_exec(db, "BEGIN; CREATE TABLE witness(id); '
                'INSERT INTO witness VALUES (42); COMMIT;", 0, 0, 0);\n'
                '    sqlite3_close(db);\n'
                '    return error;\n'
                '}\n',
                encoding="ascii",
            )
            subprocess.run(["cc", str(source), "-lsqlite3", "-o", str(binary)], check=True)
            result, events = self.probe(
                f"import os, subprocess; subprocess.run([{str(binary)!r}, {str(database)!r}], check=True)"
            )
            self.assertNotEqual(result.returncode, 0, result)
            self.assertFalse(database.exists())
            self.assertEqual([(event["event"], event["kind"]) for event in events],
                             [("active", "python-audit"), ("blocked", "uninspected-native-launcher")])
            target = root / "debug" / "gitdoc-pdf"
            target.parent.mkdir()
            binary.rename(target)
            evidence = root / "registered.json"
            result = subprocess.run([
                sys.executable, "-B", "-m", "qa.engine_contracts.product_tests", "--evidence", str(evidence),
                "--command", "--", sys.executable, "-B", "-c",
                f"import subprocess; subprocess.run([{str(target)!r}, {str(database)!r}], check=True)",
            ], env={**os.environ, "CARGO_TARGET_DIR": str(root)}, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(database.exists())
            report = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertTrue(report["guard_active"])
            self.assertEqual([event["kind"] for event in report["events"] if event["event"] == "blocked"],
                             ["native-helper-linkage"])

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
