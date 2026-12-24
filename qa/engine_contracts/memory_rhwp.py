"""Strict synthetic transport double at the subprocess boundary for rhwp."""

import json
from pathlib import Path
import subprocess


class MemoryRhwp:
    binary = "rhwp-test-double"

    def __init__(self, *, timeout=False):
        self.timeout = timeout

    def __call__(self, argv, *, cwd, env, timeout, check, stdout, stderr):
        # external_tools may prepend the macOS network sandbox to the argument vector.
        command = argv[argv.index(self.binary) + 1:]
        assert env["RHWP_WEBFONT_OFFLINE"] == "1" and check and 0 < timeout <= 45
        answer = self.dispatch(command, cwd, timeout)
        return subprocess.CompletedProcess(argv, 0, answer, b"")

    @staticmethod
    def write(path, extension, text):
        Path(path).write_bytes(json.dumps({"format": extension, "text": text}).encode())

    @staticmethod
    def read(path, command):
        path = Path(path)
        try:
            document = json.loads(path.read_bytes())
            if document["format"] not in {"hwp", "hwpx"} or path.suffix != "." + document["format"]:
                raise ValueError("format mismatch")
        except (ValueError, KeyError, TypeError) as error:
            raise subprocess.CalledProcessError(1, command, stderr=b"invalid document") from error
        return document

    def dispatch(self, command, cwd, timeout):
        match command:
            case ["--version"]:
                return b"rhwp v0.9.0\n"
            case ["scaffold", source, "--format", "hwpx", "-o", output]:
                assert Path(source).parent == cwd and json.loads(Path(source).read_bytes())["version"] == "1"
                self.write(output, "hwpx", "")
            case ["convert", source, output, "--verify", "--verify-pages"]:
                self.write(output, "hwp", self.read(source, command)["text"])
            case ["edit", "insert-text", source, "--section", "0", "--para", "0", "--offset", "0",
                  "--text", text, "-o", output]:
                self.write(output, self.read(source, command)["format"], text)
            case ["edit", "replace-text", source, "--find", text, "--replace", replacement, *flags]:
                if self.timeout:
                    Path(source).with_name("edited" + Path(source).suffix).write_bytes(b"partial")
                    raise subprocess.TimeoutExpired(command, timeout)
                document = self.read(source, command)
                if flags == ["--dry-run", "--json"]:
                    return json.dumps({"replacedCount": document["text"].count(text)}).encode()
                option, output = flags
                assert option == "-o" and Path(output).parent == cwd
                self.write(output, document["format"], document["text"].replace(text, replacement))
            case ["info", source, "--json"]:
                document = self.read(source, command)
                return json.dumps({"format": {"hwp": "hwp5", "hwpx": "hwpx"}[document["format"]],
                                   "pageCount": 1}).encode()
            case ["export-text", source, "--json"]:
                return json.dumps({"pages": [{"text": self.read(source, command)["text"]}]}).encode()
            case ["dump-pages", source, "-p", "0", "--json"]:
                self.read(source, command)
                return b'{"pages":[{"section":0,"columns":[{}]}]}'
            case _:
                raise AssertionError(f"Unexpected rhwp command: {command!r}")
        return b""
