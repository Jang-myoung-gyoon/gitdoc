"""Compatibility import for gitdoc.adapters.documents.workbook."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import workbook

sys.modules[__name__] = workbook
