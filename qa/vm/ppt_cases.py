"""Case inputs for the binary PowerPoint text editor."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from shutil import which
from zipfile import ZipFile, ZipInfo

from pptx import Presentation
from pptx.util import Inches

from blank_documents import blank_builtin_bytes
from desktop import bridge
from editing import editable_office_blocks
from gitdoc.adapters.documents import legacy_ppt
from gitdoc.adapters.documents.conversion import convert_format, write_export
from gitdoc.adapters.documents.external_tools import BUNDLED_BIN, PreviewError, executable
from test_legacy_ppt import deck, ppt_bytes
import store

from prepare import job_path


NATIVE = "editor.slides.binary-ppt-text"
ROUNDTRIP = "editor.slides.binary-ppt-fallback-roundtrip"
AMBIGUOUS = "editor.slides.binary-ppt-fallback-ambiguous"
BEFORE = "Body line A"
LONGER = "Body line A, longer"
FIRST_SLIDE = "슬라이드 1"


def artifact(job, folder, name, data):
    folder.mkdir(parents=True, exist_ok=True)
    path = job_path(job, folder / name)
    write_export(path, data)
    return {"path": path.relative_to(job).as_posix(), "sha256": sha256(data).hexdigest()}


def seed(job, fixture, title):
    path = job_path(job, fixture["path"])
    with store.database(readonly=True) as db:
        matches = db.execute("SELECT id FROM documents WHERE title = ?", (title,)).fetchall()
    if len(matches) > 1:
        raise ValueError(f"Duplicate synthetic document: {title}")
    doc = matches[0]["id"] if matches else bridge.register(str(path), title)

    with store.database(readonly=True) as db:
        head = store.find_branch(db, doc, "main")["head_id"]
        base = store.find_version(db, doc, head, "sha256, filename, version_label")
        count = db.execute("SELECT COUNT(*) FROM versions WHERE document_id = ?", (doc,)).fetchone()[0]
    if count != 1 or base["sha256"] != fixture["sha256"] or base["filename"] != path.name:
        raise ValueError(f"Expected a single original version for {title}")
    return dict(fixture, title=title, document_id=doc, branch="main", initial_version_id=head,
                initial_version_label=base["version_label"], initial_version_count=count)


def input_action(document, replacement, target_count):
    blocks = bridge.edit_contents(document["document_id"], document["initial_version_id"])
    targets = [block for block in blocks if (block["section"], block["text"]) == (FIRST_SLIDE, BEFORE)]
    if len(targets) != target_count:
        raise ValueError(f"Expected {target_count} native edit target(s) on slide 1")
    # Use the first of the two matching paragraphs in the ambiguous control.
    return {"operation": "edit_blocks", "changes": [{"id": targets[0]["id"], "text": replacement}],
            "before": targets[0], "occurrence": 1}


def prepare_native(job, folder):
    original = deck()
    supported = seed(job, artifact(job, folder, "three-slides.ppt", original), "QA PPT three slides")
    action = input_action(supported, "Body line Z", 1)
    slides = legacy_ppt.read_deck(original).signature()["slides"]

    control = ppt_bytes([{"outline": [("Alpha", True)], "boxes": [0]}], vba=True)
    unsupported = seed(job, artifact(job, folder, "unsupported-vba.ppt", control), "QA PPT VBA control")
    try:
        bridge.edit_contents(unsupported["document_id"], unsupported["initial_version_id"])
    except ValueError as error:
        if not isinstance(error.__cause__, legacy_ppt.OutOfScope):
            raise
        unsupported["expected_error"] = str(error)
    else:
        raise ValueError("VBA control unexpectedly entered the native text editor")

    return {"status": "prepared", "environment": {legacy_ppt.ENV: "1"}, "source": supported,
            "unsupported": unsupported, "action": action, "expected_converter_calls": 0,
            "expected_slides": [{"id": slide_id, "hidden": hidden} for slide_id, _, hidden in slides]}


def fallback_seed(target_count):
    presentation = Presentation(BytesIO(blank_builtin_bytes("pptx", editable_slide=True)))
    slide = presentation.slides[0]
    slide.shapes[0].text_frame.text = BEFORE
    if target_count == 2:
        slide.shapes.add_textbox(Inches(1), Inches(3), Inches(8), Inches(1)).text_frame.text = BEFORE
    output = BytesIO()
    presentation.save(output)

    # Fixed ZIP timestamps give the authoring seed a reproducible SHA-256.
    fixed = BytesIO()
    with ZipFile(output) as source, ZipFile(fixed, "w") as package:
        for name in source.namelist():
            package.writestr(ZipInfo(name), source.read(name))
    return fixed.getvalue()


def prepare_fallback(job, folder, name, target_count):
    seed_data = fallback_seed(target_count)
    authoring_seed = artifact(job, folder, f"{name}-seed.pptx", seed_data)
    evidence = {"authoring_seed": authoring_seed, "environment": {legacy_ppt.ENV: "1"}}
    stage = "find-soffice"
    try:
        converter = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        path = which(converter)
        if path is None:
            raise PreviewError("The configured LibreOffice soffice is unavailable or not executable")
        evidence["environment"]["DOCVERS_SOFFICE"] = str(Path(path).resolve())

        stage = "pptx-to-ppt"
        binary = convert_format("pptx", "ppt", seed_data)
        stage = "native-ppt-targets"
        parsed = legacy_ppt.read_deck(binary)
        native_targets = [block for block in parsed.blocks if (block.slide, block.text) == (1, BEFORE)]
        if len(native_targets) != target_count:
            raise ValueError(f"Expected {target_count} native edit target(s) on slide 1")

        stage = "ppt-to-pptx"
        converted = convert_format("ppt", "pptx", binary)
        blocks = editable_office_blocks("pptx", converted)
        matches = [block for block in blocks if (block["section"], block["text"]) == (FIRST_SLIDE, BEFORE)]
        if len(matches) != target_count:
            raise ValueError(f"Expected {target_count} edit target(s) on slide 1 after conversion")
    except (PreviewError, ValueError, legacy_ppt.OutOfScope) as error:
        return dict(evidence, status="blocked", stage=stage, reason=str(error))

    source = seed(job, artifact(job, folder, f"{name}.ppt", binary), f"QA PPT {name}")
    action = input_action(source, LONGER, target_count)
    return dict(evidence, status="prepared", source=source, action=action,
                converted_target_count=len(matches),
                expected_result="new-ppt-version" if target_count == 1 else "ambiguous-mapping-rejected")


def prepare_ppt(job, cases):
    os.environ[legacy_ppt.ENV] = "1"
    store.initialize()
    if cases.get(NATIVE, {}).get("status") != "prepared":
        cases[NATIVE] = prepare_native(job, job_path(job, "inputs/native-ui"))
    for case, evidence_dir, name, count in (
        (ROUNDTRIP, "fallback-roundtrip", "fallback-unique", 1),
        (AMBIGUOUS, "fallback-ambiguous", "fallback-duplicate", 2),
    ):
        if cases.get(case, {}).get("status") != "prepared":
            cases[case] = prepare_fallback(job, job_path(job, f"inputs/{evidence_dir}"), name, count)
