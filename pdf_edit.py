"""Compatibility import for gitdoc.adapters.documents.pdf_worker."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import pdf_worker

sys.modules[__name__] = pdf_worker
