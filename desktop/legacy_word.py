"""Compatibility import for gitdoc.adapters.documents.legacy_word."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import legacy_word

sys.modules[__name__] = legacy_word
