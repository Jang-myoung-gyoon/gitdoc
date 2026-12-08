"""Compatibility import for gitdoc.application.ports.revisions."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.application.ports import revisions

sys.modules[__name__] = revisions
