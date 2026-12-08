"""Compatibility import for the GitDoc version reader."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.storage import version_reader

sys.modules[__name__] = version_reader
