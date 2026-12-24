"""Stage synthetic originals and seed their version histories in the guest scratch DB."""

from hashlib import sha256


def stage_fixture(job, path, data):
    from gitdoc.adapters.documents.conversion import write_export

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        write_export(path, data, overwrite=False)
    except FileExistsError:
        if path.read_bytes() != data:
            raise ValueError(f"Existing synthetic fixture differs: {path.relative_to(job)}")
    return {"path": path.relative_to(job).as_posix(), "sha256": sha256(data).hexdigest(), "size": len(data)}


def seed_versions(title, uploads):
    from gitdoc.application.use_cases import revisions
    import store

    with store.database(write=True) as db:
        repo = store.SQLiteRevisions(db)
        matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
        if len(matches) > 1:
            raise ValueError(f"Duplicate synthetic document: {title}")
        doc = matches[0]["id"] if matches else revisions.register_initial(repo, title, uploads[0])[0]
        ids = [row["id"] for row in db.execute(
            "SELECT id FROM versions WHERE document_id = ? ORDER BY number", (doc,),
        )]
        head = repo.branch(doc, "main")["head_id"]
        if not ids or head != ids[-1] or len(ids) > len(uploads):
            raise ValueError(f"Unexpected synthetic version history: {title}")
        if len(ids) < len(uploads):
            for upload in uploads[len(ids):]:
                ids.append(revisions.append(repo, repo.branch(doc, "main"), upload, "Synthetic VM comparison"))

        parent, labels = None, []
        for version, upload in zip(ids, uploads, strict=True):
            row = repo.version(doc, version, content=True)
            fields = ("branch_name", "base_id", "status", "extension", "sha256", "content")
            if tuple(row[field] for field in fields) != ("main", parent, "approved", upload[1], upload[3], upload[-1]):
                raise ValueError(f"Unexpected synthetic version content: {title} #{version}")
            labels.append(row["version_label"])
            parent = version
    return doc, ids, labels
