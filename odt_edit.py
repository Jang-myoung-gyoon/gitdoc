"""Compatibility import for gitdoc.adapters.documents.odt."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import odt

sys.modules[__name__] = odt
