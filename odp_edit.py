"""Compatibility import for gitdoc.adapters.documents.odp."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import odp

sys.modules[__name__] = odp
