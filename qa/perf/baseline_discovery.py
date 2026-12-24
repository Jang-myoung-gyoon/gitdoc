"""Run unittest discovery on the archived baseline with one renderer correction.

The historical LibreOffice formatting check compares the Word canvas with a LibreOffice
reference image. It predates prebuilt helpers in the timing run: once ``gitdoc-pdf`` exists,
the canvas selects the Rust compositor and the two images come from different renderers.
This launcher hides the Rust worker from that check only, so the canvas and its reference
both use LibreOffice with the same fonts. The archived sources and assertions are unchanged,
and the Rust layout checks still use the prebuilt helper.

Usage, from the archived tree: python -B .../baseline_discovery.py discover -s tests -v
"""

import os
import sys
import unittest
from unittest.mock import patch

MODULE = "test_paged_editor_rendering"
CASE = "PageRasterTests"
METHOD = "test_word_format_preserves_other_page_and_persists"
WORKER = "desktop.paged_editor.docx_layout_worker"


class BaselineLoader(unittest.TestLoader):
    def loadTestsFromTestCase(self, testCaseClass):
        if (testCaseClass.__module__, testCaseClass.__name__) == (MODULE, CASE):
            method = getattr(testCaseClass, METHOD)
            if not hasattr(method, "patchings"):
                setattr(testCaseClass, METHOD, patch(WORKER, new=lambda: None)(method))
        return super().loadTestsFromTestCase(testCaseClass)


if __name__ == "__main__":
    # Match ``python -m unittest``, which imports from the working directory.
    sys.path[0] = os.getcwd()
    unittest.main(module=None, testLoader=BaselineLoader())
