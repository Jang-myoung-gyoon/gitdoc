"""Compatibility import for gitdoc.adapters.storage.version_objects."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.storage import version_objects

sys.modules[__name__] = version_objects
