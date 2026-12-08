"""Compatibility import for gitdoc.adapters.documents.hangul_worker."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import hangul_worker

sys.modules[__name__] = hangul_worker
