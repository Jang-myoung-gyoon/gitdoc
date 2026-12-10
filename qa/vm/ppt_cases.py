"""Case inputs for the binary PowerPoint text editor."""

from hashlib import sha256
from io import BytesIO
import os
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
FALLBACK_CASES = (
    (ROUNDTRIP, "fallback-roundtrip", "fallback-unique", 1),
    (AMBIGUOUS, "fallback-ambiguous", "fallback-duplicate", 2),
)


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


def restore_original(job, source):
    path = job_path(job, source["path"])
    original = bridge.content(source["document_id"], source["initial_version_id"])
    if sha256(original).hexdigest() != source["sha256"]:
        raise ValueError(f"The seeded original does not match its receipt: {path.name}")
    if not path.exists():
        artifact(job, path.parent, path.name, original)
    elif path.read_bytes() != original:
        raise ValueError(f"The synthetic input does not match its receipt: {path.name}")
    return original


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
    deck_before = legacy_ppt.read_deck(original)
    slides = deck_before.signature()["slides"]
    expected = legacy_ppt.edit_blocks(original, action["changes"], deck_before)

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
            "expected_saved_sha256": sha256(expected).hexdigest(),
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


def prepare_fallback(job, folder, name, target_count, previous):
    seed_data = fallback_seed(target_count)
    authoring_seed = artifact(job, folder, f"{name}-seed.pptx", seed_data)
    evidence = {}
    if previous.get("authoring_seed") == authoring_seed:
        evidence.update({key: previous[key] for key in ("binary_fixture", "source", "action") if key in previous})
    evidence.update(authoring_seed=authoring_seed, environment={legacy_ppt.ENV: "1"})
    stage = "find-soffice"
    try:
        converter = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        path = which(converter)
        if path is None:
            raise PreviewError("The configured LibreOffice soffice is unavailable or not executable")
        # The product converter runs in a different cwd. Pin the executable
        # before invoking it so a relative guest configuration still works.
        os.environ["DOCVERS_SOFFICE"] = os.path.abspath(path)
        evidence["environment"]["DOCVERS_SOFFICE"] = os.environ["DOCVERS_SOFFICE"]

        stage = "pptx-to-ppt"
        # Retain the previously recorded synthetic export when retrying the
        # reverse conversion. Impress exports can have different timestamps.
        binary_path = job_path(job, folder / f"{name}.ppt")
        cached = evidence.get("binary_fixture", {})
        binary = None
        if cached.get("path") == binary_path.relative_to(job).as_posix():
            if "source" in evidence:
                binary = restore_original(job, evidence["source"])
            elif binary_path.is_file():
                binary = binary_path.read_bytes()
            if binary is not None and sha256(binary).hexdigest() != cached["sha256"]:
                raise ValueError("The previous synthetic PPT does not match its receipt")
        if binary is None:
            binary = convert_format("pptx", "ppt", seed_data)
        stage = "native-ppt-targets"
        parsed = legacy_ppt.read_deck(binary)
        native_targets = [block for block in parsed.blocks if (block.slide, block.text) == (1, BEFORE)]
        if len(native_targets) != target_count or not all(block.editable for block in native_targets):
            raise ValueError(f"Expected {target_count} editable native targets on slide 1")
        evidence["binary_fixture"] = artifact(job, folder, f"{name}.ppt", binary)

        stage = "seed-ppt"
        source = seed(job, evidence["binary_fixture"], f"QA PPT {name}")
        evidence.update(source=source, action=input_action(source, LONGER, target_count))

        stage = "ppt-to-pptx"
        converted = convert_format("ppt", "pptx", binary)
        stage = "converted-pptx-targets"
        blocks = editable_office_blocks("pptx", converted)
        matches = [block for block in blocks if (block["section"], block["text"]) == (FIRST_SLIDE, BEFORE)]
        if len(matches) != target_count:
            raise ValueError(f"Expected {target_count} edit target(s) on slide 1 after conversion")
    except (PreviewError, ValueError, legacy_ppt.OutOfScope) as error:
        return dict(evidence, status="blocked", stage=stage, reason=str(error))

    return dict(evidence, status="prepared",
                converted_target_count=len(matches),
                expected_converter_calls=2 if target_count == 1 else 1,
                expected_result="new-ppt-version" if target_count == 1 else "ambiguous-mapping-rejected")


def prepare_ppt(job, cases, requested=None):
    supported = {NATIVE, ROUNDTRIP, AMBIGUOUS}
    selected = supported if requested is None else supported & requested
    if not selected:
        raise ValueError("The QA request contains no supported PPT VM cases")
    os.environ[legacy_ppt.ENV] = "1"
    store.initialize()
    if NATIVE in selected:
        native = cases.get(NATIVE, {})
        if native.get("status") == "prepared":
            restore_original(job, native["source"])
            restore_original(job, native["unsupported"])
        else:
            cases[NATIVE] = prepare_native(job, job_path(job, "inputs/native-ui"))
    launch_environment = {"DOCVERS_DB": str(store.DATABASE), legacy_ppt.ENV: "1"}
    for case, evidence_dir, name, count in FALLBACK_CASES:
        if case not in selected:
            continue
        previous = cases.get(case, {})
        folder = job_path(job, f"inputs/{evidence_dir}")
        if previous.get("status") == "prepared":
            restore_original(job, previous["source"])
            authoring = previous["authoring_seed"]
            path = job_path(job, authoring["path"])
            exists = path.is_file()
            data = path.read_bytes() if exists else fallback_seed(count)
            if sha256(data).hexdigest() != authoring["sha256"]:
                raise ValueError(f"The authoring seed does not match its receipt: {path.name}")
            if not exists:
                artifact(job, path.parent, path.name, data)
        else:
            cases[case] = prepare_fallback(job, folder, name, count, previous)
        if cases[case]["status"] == "prepared":
            launch_environment["DOCVERS_SOFFICE"] = cases[case]["environment"]["DOCVERS_SOFFICE"]
    return launch_environment
