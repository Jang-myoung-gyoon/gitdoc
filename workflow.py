"""Compatibility imports for document workflows used by the existing interfaces."""

import gitdoc_src  # noqa: F401
from gitdoc.bootstrap import (
    merge_revision, reset_branch, restore_revision, review_revision, save_document_edit, save_proposal,
    split_branch, split_history,
)
from gitdoc.domain.revisions import MissingEntity, reason_for, require
