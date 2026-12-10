"""Real rhwp reference checks using the pinned upstream archive."""

import json
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

from qa.engine_contracts.rhwp_cases import Observations, check_case, digest, load_contract


class RhwpContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = load_contract()
        directory = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        archive_name = os.environ.get("GITDOC_RHWP_CONTRACT_ARCHIVE")
        if not archive_name:
            raise AssertionError("GITDOC_RHWP_CONTRACT_ARCHIVE must name an official pinned rhwp archive")
        archive = Path(archive_name)
        if cls.spec["archives"].get(archive.name) != digest(archive.read_bytes()):
            raise AssertionError(f"unrecognized rhwp archive digest: {archive.name}")

        # Read just the regular executable. The tarball cannot choose the extraction target.
        with tarfile.open(archive, "r:gz") as packed:
            member, = (item for item in packed if item.isfile() and Path(item.name).name == "rhwp")
            cls.binary = directory / "rhwp"
            with packed.extractfile(member) as source, cls.binary.open("xb") as output:
                shutil.copyfileobj(source, output)
        cls.binary.chmod(0o700)
        version = Observations(cls.binary, directory).version()
        if version != cls.spec["engine_version"]:
            raise AssertionError(f"unexpected rhwp version: {version}")
        print(json.dumps({"rhwp_version": version, "release_commit": cls.spec["engine_commit"],
                          "archive_sha256": cls.spec["archives"][archive.name],
                          "binary_sha256": digest(cls.binary.read_bytes())}), flush=True)

    def backend(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        return Observations(self.binary, directory)

    def test_declared_cases(self):
        for name, case in self.spec["cases"].items():
            if "equivalence" in case:
                print(json.dumps({"case": name, "equivalence": case["equivalence"]}), flush=True)
                continue
            with self.subTest(case=name):
                backend = self.backend()
                check_case(self, backend, self.spec, name)
                print(json.dumps({"case": name, "commands": backend.commands,
                                  "inputs": backend.inputs, "exit": backend.exit_code,
                                  "result": "agreed"}), flush=True)

    def test_mutated_layout_expectation_fails_against_real_rhwp(self):
        spec = load_contract()
        spec["cases"]["hwpx_reopen"]["expected"]["pages"] = 2
        backend = self.backend()
        with self.assertRaisesRegex(AssertionError, r"observed .*'pages': 1.*expected .*'pages': 2") as rejected:
            check_case(self, backend, spec, "hwpx_reopen")
        self.assertIn("hwpx_reopen", str(rejected.exception))
        print(json.dumps({"case": "hwpx_reopen", "inputs": backend.inputs,
                          "mutation": "pages=2", "result": "rejected"}), flush=True)
