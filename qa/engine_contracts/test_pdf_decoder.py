"""Real PDF decoder child checks. Run independently of product unittest discovery."""

import json
import sys
import unittest
from importlib.metadata import version
from unittest.mock import patch

from qa.engine_contracts.pdf_decoder import (DECODER_FAILURE, INPUTS, REAL_ONLY_INPUTS, check_case, in_process,
                                             in_process_pdf_decoder, input_digests, load_contract, observe)
from gitdoc.adapters.documents import structure_pdf


def real_observations():
    return {name: observe(build()) for name, build in INPUTS.items()}


def double_observations(decoder=in_process):
    with in_process_pdf_decoder(decoder) as calls:
        observations = {name: observe(build()) for name, build in INPUTS.items()}
    if len(calls) != len(INPUTS):
        raise AssertionError(f"PDF double was not used for every case: {len(calls)}")
    return observations


class PdfDecoderContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec = load_contract()
        print(json.dumps({"backend": "pdf-decoder-child", "python": sys.version.split()[0],
                          "pypdfium2": version("pypdfium2"), "inputs": input_digests()}), flush=True)

    def test_real_child_matches_contract(self):
        observations = real_observations()
        for name, observation in observations.items():
            check_case(self, self.spec, name, observation)
        print(json.dumps({"backend": "pdf-decoder-child", "observations": observations}), flush=True)

    def test_real_child_maps_its_deadline(self):
        for name, build in REAL_ONLY_INPUTS.items():
            with patch.object(structure_pdf, "PDF_TIMEOUT", 0.001):
                check_case(self, self.spec, name, observe(build()))

    def test_product_double_matches_contract_and_child(self):
        double = double_observations()
        for name, observation in double.items():
            check_case(self, self.spec, name, observation)
        # Beyond the declared semantics, the complete decoded blocks and assets must agree.
        self.assertEqual(double, real_observations())
        print(json.dumps({"backend": "pdf-decoder-double", "observations": double}), flush=True)


class PdfDecoderMutationTests(unittest.TestCase):
    """Each mutation must fail at the changed case and only there."""

    def failing_cases(self, spec, observations):
        failures = []
        for name, observation in observations.items():
            result = unittest.TestResult()

            class Probe(unittest.TestCase):
                def runTest(probe):
                    check_case(probe, spec, name, observation)

            Probe().run(result)
            if result.failures or result.errors:
                failures.append(name)
        return failures

    def test_double_that_reports_decoder_failure_as_success_fails(self):
        def lenient(data):
            try:
                return in_process(data)
            except ValueError as error:
                if str(error) != DECODER_FAILURE:
                    raise
                return b'{"blocks": [], "assets": {}}'

        self.assertEqual(self.failing_cases(load_contract(), double_observations(lenient)), ["malformed"])

    def test_contract_with_wrong_text_layout_fails_on_real_child(self):
        spec = load_contract()
        spec["cases"]["text_layer"]["expect"]["blocks"][1]["text"] = "Beta 008"
        self.assertEqual(self.failing_cases(spec, real_observations()), ["text_layer"])


if __name__ == "__main__":
    unittest.main()
