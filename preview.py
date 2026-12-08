"""Compatibility import for gitdoc.adapters.documents.preview."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import preview

sys.modules[__name__] = preview
