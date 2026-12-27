"""Real Poppler side of the PDF raster contract and the PDF flows that display its pages.

Run in the isolated engine job, outside the product guard:
    PYTHONPATH=tests python -B -m unittest qa.engine_contracts.office_regressions.test_pdf_raster -v
A missing or broken pdftoppm is an error. It never skips a case.
"""

import json
import subprocess
import sys
import unittest

import gitdoc_src  # noqa: F401
# Import modules, not classes, so that unittest does not collect the product cases again.
import test_pdf_objects
import test_pdf_text_edit
import test_pdf_visual_changes
from preview import BUNDLED_BIN, cached_png, executable
from qa.engine_contracts.pdf_raster import input_digests, load_contract, matches, mismatches, observe, shifted_contract


def require_pdftoppm():
    return executable("pdftoppm", "DOCVERS_PDFTOPPM", BUNDLED_BIN / "pdftoppm")


class RealPdfRasterContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        command = require_pdftoppm()
        version = subprocess.run([command, "-v"], capture_output=True, text=True, timeout=15)
        print(json.dumps({"engine": "pdftoppm", "path": command, "inputs": input_digests(),
                          "version": (version.stderr or version.stdout).splitlines()[0]}), file=sys.stderr)

    def setUp(self):
        cached_png.cache_clear()

    def test_contract_cases_match_on_real_poppler(self):
        for case in load_contract()["cases"]:
            with self.subTest(case=case["id"]):
                observed = observe(case)
                print(json.dumps(observed), file=sys.stderr)
                self.assertTrue(matches(case, observed), observed)

    def test_mutated_contract_fails_on_the_case_it_changes(self):
        self.assertEqual(mismatches(shifted_contract()), ["second_page"])


class PdfObjectsRasterTests(test_pdf_objects.PdfObjectsTests):
    def prepare_raster(self):
        require_pdftoppm()


class PdfTextEditRasterTests(test_pdf_text_edit.PdfTextEditTests):
    def prepare_raster(self):
        require_pdftoppm()


class PagedTextChangesRasterTests(test_pdf_visual_changes.PagedTextChangesTests):
    def prepare_raster(self):
        require_pdftoppm()


if __name__ == "__main__":
    unittest.main()
