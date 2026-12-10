"""Compatibility import for gitdoc.adapters.documents.slide_oxide."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import slide_oxide

sys.modules[__name__] = slide_oxide
