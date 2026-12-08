"""Compatibility import for gitdoc.adapters.documents.editing."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import editing

sys.modules[__name__] = editing
