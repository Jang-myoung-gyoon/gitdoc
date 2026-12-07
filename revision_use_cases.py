"""Compatibility import for gitdoc.application.use_cases.revisions."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.application.use_cases import revisions

sys.modules[__name__] = revisions
