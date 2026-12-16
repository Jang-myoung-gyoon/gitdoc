"""Prepare the native DOC save cases without running any installed-app actions."""

from hashlib import sha256
from pathlib import Path
import runpy
import shutil
from subprocess import CalledProcessError

GROUP = "editor.doc.native-body-save"
ROUNDTRIP = f"{GROUP}.gui-roundtrip"
EXCLUDED = f"{GROUP}.gui-excluded-inputs"
CASES = (ROUNDTRIP, EXCLUDED)
ENV = "DOCVERS_NATIVE_DOC_SAVE_QA"
FOLDER = "inputs/doc-body-save"
FIELD_PREFIX = "BeforeField"


def seed(store, job, job_path, filename, data, body):
    from gitdoc.application.use_cases.revisions import register_initial

    path = job_path(job, Path(FOLDER) / filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    if path.read_bytes() != data:
        raise ValueError(f"The staged DOC differs from its fixture: {filename}")
    title = f"QA native DOC save - {path.stem}"
    digest = sha256(data).hexdigest()
    with store.database(write=True) as db:
        repo = store.SQLiteRevisions(db)
        matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
        if len(matches) > 1:
            raise ValueError(f"Duplicate synthetic document: {title}")
        if matches:
            document = matches[0]["id"]
            base = repo.branch(document, "main")["head_id"]
        else:
            upload = (filename, "doc", len(data), digest, "", body, data)
            document, base = register_initial(repo, title, upload)
        record = repo.version(document, base, content=True)
        count = db.execute("SELECT COUNT(*) FROM versions WHERE document_id = ?", (document,)).fetchone()[0]
        if (count != 1 or record is None or record["base_id"] is not None or record["extension"] != "doc"
                or record["filename"] != filename or record["content"] != data or record["sha256"] != digest):
            raise ValueError(f"Expected one unmodified initial version for {title}")
    return {"path": path.relative_to(job).as_posix(), "title": title, "sha256": digest, "branch": "main",
            "document_id": document, "initial_version_id": base, "initial_version_label": record["version_label"],
            "initial_version_count": count}


def roundtrip(store, job, job_path):
    from gitdoc.adapters.documents import native_doc_body
    from test_native_doc_body import BODY, EDIT_BYTE, EDITED, PARAGRAPHS, synthetic_doc

    data = synthetic_doc(PARAGRAPHS)
    if native_doc_body.read_body(data) != BODY or not native_doc_body.eligible(data, BODY):
        raise ValueError("The candidate cannot open the synthetic single UTF-16 DOC for native editing")
    replacement = "OMEGA".encode("utf-16le")
    expected = data[:EDIT_BYTE] + replacement + data[EDIT_BYTE + len(replacement):]
    return {
        "status": "prepared",
        "source": seed(store, job, job_path, "single-utf16.doc", data, BODY),
        "target": {"paragraph": 2, "left": "둘째 ", "before": "ALPHA", "after": "OMEGA", "right": " 문단",
                   "reject": "ALPHABET", "encoding": "UTF-16LE", "byte_offset": EDIT_BYTE,
                   "byte_count": len(replacement)},
        "expected_saved_body": EDITED,
        "expected_saved_sha256": sha256(expected).hexdigest(),
        "expected_converter_calls": 0,
        "actions": [
            "Start child-process capture for the candidate and open the prepared title at its initial version with 한 버전 보기.",
            "Turn off desktop review for this scratch workspace. Capture the original body on screen.",
            "Click DOC 본문 바꾸기 (QA), change ALPHA to ALPHABET and click DOC 새 버전 저장. Record the rejection and check that history still has one version.",
            "Change ALPHABET to OMEGA, leaving the rest of the body intact, and click DOC 새 버전 저장.",
            "Leave the document and select the new version from history. Confirm OMEGA and compare unchanged screen regions with the original capture.",
            "Reopen the original version and check ALPHA. Export both versions as DOC and match their SHA-256 values to the receipt.",
            "Record the app build, both version IDs, screenshots, doc_body_opened and doc_body_saved trace events, and zero converter calls and converter child launches.",
        ],
    }


def control_sources():
    from desktop.legacy_word import DOCUMENT, W, add_text
    from editing import open_package, parse_part, rewrite_package

    # Use the established two-page, tracked-insertion and populated FORMTEXT fixtures.
    recipe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "office-vm/prepare.py"))
    for name, data in recipe["doc_sources"]():
        with open_package(data) as package:
            root = parse_part(package, DOCUMENT)
            target, = [node for node in root.iter(W + "t") if node.text == "Neighbor paragraph"]
            target.text = "Body ALPHA paragraph"
            if "form" in name:
                field, = [p for p in root.iter(W + "p") if next(p.iter(W + "ffData"), None) is not None]
                add_text(field, FIELD_PREFIX)
                field.insert(0, field[-1])
            data = rewrite_package(package, {DOCUMENT: root})
        yield name, data, recipe["verify_doc_control"]


def excluded(store, job, job_path):
    from gitdoc.adapters.documents.external_tools import BUNDLED_BIN, PreviewError, executable

    stage = "find-soffice"
    prepared = []
    try:
        command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        if not shutil.which(command):
            raise PreviewError("The configured LibreOffice soffice is unavailable")
        from desktop.exporting import convert_format
        from gitdoc.adapters.documents import native_doc_body

        stage = "build-controls"
        for name, authoring, verify_control in control_sources():
            data = convert_format("docx", "doc", authoring)
            verify_control(name, data)
            body = native_doc_body.read_body(data)
            if body.count("ALPHA") != 1 or native_doc_body.eligible(data, body):
                raise ValueError(f"Unexpected native DOC write eligibility or body for {name}")
            edits = {"outside_controls": body.replace("ALPHA", "OMEGA")}
            if "form" in name:
                boundary = FIELD_PREFIX + "Filled"
                if body.count(boundary) != 1:
                    raise ValueError(f"Missing populated field boundary for {name}")
                edits["cross_field"] = body.replace(boundary, FIELD_PREFIX[:-2] + "ZZZZlled")
            prepared.append((name, data, body, edits))
    except (PreviewError, ValueError) as error:
        preflight = {"stage": stage, "error": str(error)}
        cause = error.__cause__
        if isinstance(cause, CalledProcessError):
            preflight["converter_exit"] = cause.returncode
            if b"sandbox_apply: Operation not permitted" in (cause.stderr or b""):
                preflight["sandbox_error"] = "sandbox_apply: Operation not permitted"
        return {"status": "blocked", "preflight": preflight}

    return {
        "status": "prepared",
        "sources": {name: dict(seed(store, job, job_path, f"{name}.doc", data, body), rejected_edits=edits)
                    for name, data, body, edits in prepared},
        "expected_converter_calls": 0,
        "actions": [
            "Start child-process capture after fixture preparation. Open each prepared title and select its initial version.",
            "Capture the read-only body and confirm that DOC 본문 바꾸기 (QA) and DOC 새 버전 저장 are unavailable.",
            "Use the rejected editor inputs in the receipt to check the save gate through the candidate bridge if the UI cannot submit them.",
            "Reopen and export each original DOC. Check version counts, branch heads and exported and stored original SHA-256 values against the receipt.",
            "Record the read-only screens, rejection results and zero converter calls and converter child launches for the installed-app actions.",
        ],
    }


def prepare_cases(store, job, job_path, selected):
    store.initialize()
    recipes = {ROUNDTRIP: roundtrip, EXCLUDED: excluded}
    return {case_id: recipes[case_id](store, job, job_path) for case_id in selected}
