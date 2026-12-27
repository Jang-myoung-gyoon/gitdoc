"""Word and slide flows that need the real LibreOffice child.

Run in the isolated engine job, outside the product guard:
    PYTHONPATH=tests python -B -m unittest \
        qa.engine_contracts.office_regressions.test_word_and_slide_rendering -v
The cases stay beside their fixtures in tests/. Classes that override ``prepare_renderer``
repeat a product flow which runs on the converter and page doubles; the others run only here.
A missing or broken LibreOffice is an error. It never skips a case.
"""

import unittest

import gitdoc_src  # noqa: F401
import store
# Import modules, not classes, so that unittest does not collect the product cases again.
import test_blank_documents
import test_document_objects
import test_docx_commands
import test_docx_tracked_changes
import test_inline_table_cells
import test_legacy_word_objects
import test_legacy_word_review
import test_legacy_word_tables
import test_legacy_word_text
import test_paged_editor_rendering
import test_presentation_edit
from preview import BUNDLED_BIN, executable
from qa.engine_contracts.office_converter import preview_cache


def require_libreoffice():
    return executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")


class WordDocumentObjectTests(test_document_objects.WordDocumentObjectChecks, unittest.TestCase):
    pass


class BlankRenderingTests(test_blank_documents.BlankRenderingChecks, unittest.TestCase):
    def prepare_renderer(self):
        require_libreoffice()
        self.enterContext(preview_cache(store.DATABASE.parent / "previews"))


class TrackedCanvasTests(test_docx_tracked_changes.DocxTrackedChangeTests):
    def prepare_renderer(self):
        require_libreoffice()


class SlideLifecycleRenderingTests(test_presentation_edit.SlideLifecycleTests):
    def prepare_renderer(self):
        require_libreoffice()


class LegacyWordReviewRenderingTests(test_legacy_word_review.LegacyWordReviewTests):
    real_renderer = True

    @classmethod
    def prepare_renderer(cls):
        require_libreoffice()


class DocxBridgeRendererTests(test_docx_commands.DocxBridgeRendererChecks, unittest.TestCase):
    pass


class LegacyWordTextTests(test_legacy_word_text.LegacyWordTextChecks, unittest.TestCase):
    pass


class LegacyTableBridgeTests(test_legacy_word_tables.LegacyTableBridgeChecks, unittest.TestCase):
    pass


class LegacyObjectBridgeTests(test_legacy_word_objects.LegacyObjectBridgeChecks, unittest.TestCase):
    pass


class DocxInlineCellTests(test_inline_table_cells.DocxInlineCellRenderingChecks, unittest.TestCase):
    pass


class WordFormattingTests(unittest.TestCase):
    check_word_formatting = test_paged_editor_rendering.PageRasterTests.check_word_formatting

    def test_word_format_preserves_other_page_and_persists(self):
        require_libreoffice()
        self.check_word_formatting(worker=None, backend="libreoffice")


if __name__ == "__main__":
    unittest.main()
