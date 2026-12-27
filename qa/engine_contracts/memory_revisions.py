"""Stateful revision port double backed by Python values."""

from contextlib import contextmanager
from copy import deepcopy
from threading import RLock


class ConstraintViolation(ValueError):
    pass


class MemoryRevisions:
    constraint_error = ConstraintViolation
    constraint_code = staticmethod(str)

    def __init__(self):
        self.documents = {}
        self.branches = {}
        self.versions = {}
        self.objects = {}
        self.policy = False
        self._lock = RLock()

    @contextmanager
    def transaction(self, *, write=False):
        with self._lock:
            if write:
                before = deepcopy((self.documents, self.branches, self.versions, self.objects))
            try:
                yield self
            except BaseException:
                if write:
                    self.documents, self.branches, self.versions, self.objects = before
                raise

    def create(self, title):
        document_id = len(self.documents) + 1
        self.documents[document_id] = {"id": document_id, "title": title, "current_id": None}
        self.insert_branch(document_id, "main", None)
        return document_id

    def branch(self, document_id, name):
        if name is None:
            return None
        row = self.branches.get((document_id, name.lower()))
        return None if row is None else row.copy()

    def version(self, document_id, version_id, *, content=False):
        row = self.versions.get(version_id)
        if row is None or row["document_id"] != document_id:
            return None
        return dict(row, content=self.objects[row["sha256"]]) if content else row.copy()

    def content(self, document_id, version_id):
        row = self.version(document_id, version_id, content=True)
        return None if row is None else row["content"]

    comparison_version = version

    def insert_branch(self, document_id, name, start_id):
        key = document_id, name.lower()
        if key in self.branches:
            raise ConstraintViolation("unique")
        self.branches[key] = {
            "id": len(self.branches) + 1, "document_id": document_id, "name": name, "head_id": start_id,
        }

    def ancestors(self, head):
        pending = [head] if head is not None else []
        reached = set()
        while pending:
            version = pending.pop()
            if version in reached:
                continue
            reached.add(version)
            row = self.versions[version]
            pending.extend(parent for parent in (row["base_id"], row["merge_parent_id"]) if parent is not None)
        return reached

    def history(self, branch, limit=-1, offset=0):
        ancestors = self.ancestors(branch["head_id"])
        rows = [
            row.copy() for version, row in reversed(self.versions.items())
            if version in ancestors or (row["branch_id"] == branch["id"] and row["status"] != "approved")
        ]
        return rows[offset:] if limit < 0 else rows[offset:offset + limit]

    def version_links(self, document_id):
        return [{key: row[key] for key in ("id", "base_id", "merge_parent_id")}
                for row in self.versions.values() if row["document_id"] == document_id]

    def review_enabled(self):
        return self.policy

    def last_version(self, document_id):
        return next((row.copy() for row in reversed(self.versions.values())
                     if row["document_id"] == document_id), None)

    def parent_summary(self, document_id, version_id):
        return self.version(document_id, version_id)

    def insert_version(self, branch, upload, number, reason, status, *, restored_from, merge_parent_id, page_edit):
        document_id = branch["document_id"]
        if status not in {"approved", "pending", "rejected"}:
            raise ConstraintViolation("status")
        if document_id not in self.documents or any(
                parent is not None and parent not in self.versions
                for parent in (branch["head_id"], restored_from, merge_parent_id)):
            raise ConstraintViolation("foreign_key")
        if any(row["document_id"] == document_id and
               (row["number"] == number.number or row["version_label"] == number.label)
               for row in self.versions.values()):
            raise ConstraintViolation("unique")
        version_id = len(self.versions) + 1
        filename, extension, size, digest, extraction_note, extracted, data = upload
        self.objects.setdefault(digest, data)
        row = {
            "id": version_id, "document_id": document_id, "number": number.number,
            "version_label": number.label, "change_scale": number.scale, "change_basis": number.basis,
            "reason": reason, "status": status, "base_id": branch["head_id"], "branch_id": branch["id"],
            "branch_name": branch["name"], "restored_from": restored_from, "merge_parent_id": merge_parent_id,
            "filename": filename, "extension": extension, "size": size, "sha256": digest,
            "extraction_note": extraction_note, "extracted": extracted, "review_note": None, "reviewed_at": None,
            "created_at": "2026-01-01 00:00:00", "split_document_id": None,
        }
        page_fields = ("page_base_count", "page_insert_before", "page_insert_count", "page_delete_at")
        row.update(zip(page_fields, page_edit or (None, None, None, None)))
        self.versions[version_id] = row
        return version_id

    def record_review(self, version_id, status, note, reviewed_at):
        self.versions[version_id].update(status=status, review_note=note, reviewed_at=reviewed_at)

    def move_head(self, branch, version_id):
        self.branches[branch["document_id"], branch["name"].lower()]["head_id"] = version_id
        if branch["name"] == "main":
            self.documents[branch["document_id"]]["current_id"] = version_id

    def inspect(self, repo, document_id):
        return {
            "document_head": repo.documents[document_id]["current_id"],
            "version_count": len(repo.versions),
            "object_count": len(repo.objects),
        }


class MemoryBranches(MemoryRevisions):
    """Branch repository double with the same rollback boundary as revision writes."""

    def __init__(self):
        super().__init__()
        self.splits = {}
        self._branch_id = 0

    @contextmanager
    def transaction(self, *, write=False):
        with super().transaction(write=write):
            before = deepcopy((self.splits, self._branch_id)) if write else None
            try:
                yield self
            except BaseException:
                if before is not None:
                    self.splits, self._branch_id = before
                raise

    def insert_branch(self, document_id, name, start_id):
        super().insert_branch(document_id, name, start_id)
        self._branch_id += 1
        self.branches[document_id, name.lower()]["id"] = self._branch_id

    def upload(self, document_id, version_id):
        row = self.version(document_id, version_id, content=True)
        return tuple(row[field] for field in
                     ("filename", "extension", "size", "sha256", "extraction_note", "extracted", "content"))

    def first_parents(self, head):
        chain = []
        while head is not None:
            chain.append(head)
            head = self.versions[head]["base_id"]
        return chain

    def reassign_unapproved(self, branch, recovery, head):
        retained = self.ancestors(head)
        for row in self.versions.values():
            if (row["branch_id"] == branch["id"] and row["status"] != "approved"
                    and row["base_id"] is not None and row["base_id"] not in retained):
                row.update(branch_id=recovery["id"], branch_name=recovery["name"])

    def split_versions(self, document_id):
        return [row.copy() for row in self.versions.values() if row["document_id"] == document_id]

    def has_dependent_branch(self, branch):
        return any(candidate["document_id"] == branch["document_id"] and candidate["id"] != branch["id"]
                   and candidate["head_id"] is not None
                   and self.versions[candidate["head_id"]]["branch_id"] == branch["id"]
                   for candidate in self.branches.values())

    def copy_version(self, origin_id, destination, number, reason, *, base_id, merge_parent_id, restored_from):
        new_id = len(self.versions) + 1
        row = dict(self.versions[origin_id], id=new_id, document_id=destination["document_id"],
                   branch_id=destination["id"], branch_name=destination["name"], number=number.number,
                   version_label=number.label, change_scale=number.scale, change_basis=number.basis,
                   reason=reason, base_id=base_id, merge_parent_id=merge_parent_id, restored_from=restored_from)
        if base_id is None:
            row.update(page_base_count=None, page_insert_before=None, page_insert_count=None, page_delete_at=None)
        self.versions[new_id] = row
        return new_id

    def archive_branch(self, branch, destination_id):
        source = branch["document_id"]
        head = branch["head_id"]
        self.splits[destination_id] = {
            "source_document_id": source, "source_title": self.documents[source]["title"],
            "source_branch": branch["name"], "source_head_id": head,
            "source_version_label": self.versions[head]["version_label"],
        }
        del self.branches[source, branch["name"].lower()]

    def split_origin(self, document_id):
        return self.splits[document_id].copy()

    def detached_branch(self, document_id, name):
        for destination, origin in reversed(self.splits.items()):
            if origin["source_document_id"] == document_id and origin["source_branch"] == name:
                return {"document_id": destination, "source_head_id": origin["source_head_id"]}
        return None
