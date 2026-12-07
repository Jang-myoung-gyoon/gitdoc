"""Compatibility import for gitdoc.domain.versioning."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.domain import versioning

sys.modules[__name__] = versioning
