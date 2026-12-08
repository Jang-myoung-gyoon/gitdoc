"""Compatibility import for gitdoc.adapters.documents.pdf_exports."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import pdf_exports

sys.modules[__name__] = pdf_exports
