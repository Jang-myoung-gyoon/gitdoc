"""Compatibility import for gitdoc.domain.revisions."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.domain import revisions

sys.modules[__name__] = revisions
