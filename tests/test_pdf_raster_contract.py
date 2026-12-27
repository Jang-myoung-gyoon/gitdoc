"""Product side of the PDF raster contract: the same cases on the pdftoppm double."""

import io
import unittest

from PIL import Image

from qa.engine_contracts.pdf_raster import (
    PreviewError, load_contract, matches, mismatches, observe, pdfium_page, pdftoppm_double, shifted_contract,
)


class PdfRasterDoubleContractTests(unittest.TestCase):
    def test_contract_cases_match_on_the_double(self):
        cases = load_contract()["cases"]
        with pdftoppm_double() as calls:
            for case in cases:
                with self.subTest(case=case["id"]):
                    observed = observe(case)
                    self.assertTrue(matches(case, observed), observed)
        self.assertEqual(calls, [case["page"] for case in cases])

    def test_a_double_that_hides_failures_fails_the_error_cases(self):
        def lenient(path, number):
            try:
                return pdfium_page(path, number)
            except PreviewError:
                output = io.BytesIO()
                Image.new("RGB", (1650, 1100), "white").save(output, "PNG")
                return output.getvalue()

        with pdftoppm_double(lenient):
            self.assertEqual(mismatches(load_contract()["cases"]), ["page_out_of_range", "malformed"])

    def test_a_mutated_contract_fails_on_the_case_it_changes(self):
        with pdftoppm_double():
            self.assertEqual(mismatches(shifted_contract()), ["second_page"])


if __name__ == "__main__":
    unittest.main()
