"""Compatibility import for gitdoc.domain.formats."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.domain import formats

sys.modules[__name__] = formats
