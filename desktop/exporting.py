"""Compatibility import for gitdoc.adapters.documents.conversion."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import conversion

sys.modules[__name__] = conversion
