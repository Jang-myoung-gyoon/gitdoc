"""Exercise GitDoc's Hangul editing adapter with a process double."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qa.engine_contracts.memory_rhwp import MemoryRhwp
from qa.engine_contracts.rhwp_cases import Observations, check_case, load_contract


class BrokenRhwp(MemoryRhwp):
    def read(self, path, command):
        if Path(path).suffix == ".txt":
            return {"format": "hwpx", "text": ""}
        return super().read(path, command)


class HangulPortContractTests(unittest.TestCase):
    def check(self, spec, name, fake):
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.run", side_effect=fake):
            backend = Observations(fake.binary, Path(directory).resolve(), physical_inputs=False)
            self.assertEqual(backend.version(), spec["engine_version"])
            check_case(self, backend, spec, name)

    def test_declared_cases(self):
        spec = load_contract()
        for name in spec["cases"]:
            with self.subTest(case=name):
                self.check(spec, name, MemoryRhwp(timeout=name == "timeout"))

    def test_mutated_double_fails_unsupported_input_case(self):
        with self.assertRaisesRegex(AssertionError, "unsupported"):
            self.check(load_contract(), "unsupported", BrokenRhwp())
