"""Compatibility import for gitdoc.adapters.storage.sqlite_repository."""

import sys

import gitdoc_src  # noqa: F401
from gitdoc.adapters.storage import sqlite_repository

sys.modules[__name__] = sqlite_repository
