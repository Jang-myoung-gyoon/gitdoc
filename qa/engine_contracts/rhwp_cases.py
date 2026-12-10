"""HWP/HWPX cases shared by the pinned CLI and a product process double."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import hangul, rhwp
from gitdoc.adapters.documents.external_tools import run_converter

EDIT_ERRORS = {
    "편집 가능한 텍스트에서 찾을 문구가 없습니다.": "no_match",
    "한글 문서를 편집하지 못했습니다. rhwp 편집 기능과 문서 형식을 확인하세요.": "document_edit_failed",
}


def load_contract():
    spec = json.loads(Path(__file__).with_name("rhwp-v1.json").read_text(encoding="utf-8"))
    if spec["version"] != 1:
        raise ValueError("Unsupported rhwp contract")
    return spec


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Observations:
    def __init__(self, binary, folder, *, physical_inputs=True):
        self.binary = str(binary)
        self.folder = folder
        self.physical_inputs = physical_inputs
        self.inputs = {}
        self.exit_code = None
        self.commands = []

    def invoke(self, argv, cwd, **options):
        _, command, *arguments = argv
        if command == "edit":
            command = f"edit {arguments[0]}"
            if command == "edit replace-text" and "--dry-run" in arguments:
                command += " --dry-run"
        self.commands.append(command)
        return run_converter(argv, cwd, **options)

    def run(self, *args):
        return self.invoke([self.binary, *map(str, args)], self.folder,
                           env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))

    def prepare(self, spec, extension):
        scaffold = spec["scaffold"].encode()
        if digest(scaffold) != spec["scaffold_sha256"]:
            raise ValueError("Scaffold fixture changed")
        (self.folder / "blank.json").write_bytes(scaffold)
        blank = self.folder / "blank.hwpx"
        self.run("scaffold", self.folder / "blank.json", "--format", "hwpx", "-o", blank)
        if extension == "hwp":
            hwp = self.folder / "blank.hwp"
            self.run("convert", blank, hwp, "--verify", "--verify-pages")
            blank = hwp
        original = self.folder / f"input.{extension}"
        self.run("edit", "insert-text", blank, "--section", "0", "--para", "0", "--offset", "0",
                 "--text", spec["original"], "-o", original)
        return original.read_bytes()

    def inspect(self, extension, data):
        saved = self.folder / f"saved.{extension}"
        saved.write_bytes(data)
        structure = json.loads(self.run("info", saved, "--json"))
        pages = json.loads(self.run("export-text", saved, "--json"))["pages"]
        placement = json.loads(self.run("dump-pages", saved, "-p", "0", "--json"))["pages"][0]
        return {"format": structure["format"], "pages": structure["pageCount"],
                "text": [page["text"] for page in pages], "section": placement["section"],
                "has_columns": bool(placement["columns"])}

    def run_case(self, spec, case):
        extension = case["extension"]
        data = case["input"].encode() if "input" in case else self.prepare(spec, extension)
        self.inputs[extension] = digest(data)
        if ("input" in case or self.physical_inputs) and self.inputs[extension] != case["input_sha256"]:
            raise AssertionError(f"unexpected synthetic .{extension} input digest: {self.inputs[extension]}")
        temporary_folders = []

        def temporary(*args, **kwargs):
            directory = TemporaryDirectory(*args, dir=self.folder, **kwargs)
            temporary_folders.append(Path(directory.name))
            return directory

        with patch.dict(os.environ, {"DOCVERS_RHWP": self.binary}), \
                patch.object(hangul.tempfile, "TemporaryDirectory", temporary), \
                patch.object(hangul, "run_converter", self.invoke):
            try:
                edited = hangul.hancom_replace(extension, data, case.get("find", spec["original"]),
                                               spec["updated"], 2**20)
            except ValueError as error:
                result = {"error": EDIT_ERRORS[str(error)]}
                process_error = getattr(error.__cause__, "__cause__", None)
                if isinstance(process_error, subprocess.TimeoutExpired):
                    result["cause"] = "timeout"
                if isinstance(process_error, subprocess.CalledProcessError):
                    self.exit_code = process_error.returncode
                    result["cause"] = "nonzero_exit"
                    result["exit_code"] = self.exit_code
            else:
                result = self.inspect(extension, edited)
        if not temporary_folders or any(path.exists() for path in temporary_folders):
            raise AssertionError("rhwp edit left a temporary workspace behind")
        return result

    def version(self):
        return list(rhwp.rhwp_version.__wrapped__(self.binary, ()))


def check_case(test, backend, spec, name):
    fixture = spec["cases"][name]
    try:
        actual = backend.run_case(spec, fixture)
    except AssertionError as error:
        raise AssertionError(f"{name}: {error}") from error
    test.assertEqual(backend.commands, fixture["commands"], f"{name}: unexpected rhwp command sequence")
    if actual != fixture["expected"]:
        test.assertEqual(actual, fixture["expected"],
                         f"{name}: observed {actual!r}, expected {fixture['expected']!r}")
