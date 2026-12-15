"""Case inputs for the binary PowerPoint text editor."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from shutil import which
from struct import error as StructError
from struct import pack, unpack_from
from zipfile import ZipFile, ZipInfo

from pptx import Presentation
from pptx.util import Inches

from blank_documents import blank_builtin_bytes
from desktop import bridge
from editing import editable_office_blocks
from gitdoc.adapters.documents import legacy_ppt
from gitdoc.adapters.documents.conversion import OFFICE_FORMATS, convert_format, write_export
from gitdoc.adapters.documents.external_tools import BUNDLED_BIN, PreviewError, executable
import store

from prepare import job_path


NATIVE = "editor.slides.binary-ppt-text"
ROUNDTRIP = "editor.slides.binary-ppt-fallback-roundtrip"
AMBIGUOUS = "editor.slides.binary-ppt-fallback-ambiguous"
BEFORE = "Body line A"
LONGER = "Body line A, longer"
FIRST_SLIDE = "슬라이드 1"
DOC_INFO_LIST = 0x07D0
# Impress writes this container even when the VBA persist ID and macro flag
# are both zero. The final DWORD is the VBAInfoAtom version.
EMPTY_IMPRESS_VBA_INFO = pack("<HHIHHIIII", 0x1F, legacy_ppt.RT_VBA_INFO, 20, 2, 0x0400, 12, 0, 0, 1)
# Impress exports of fallback_seed(1) and fallback_seed(2), captured from
# LibreOffice build 2c87e51eeaa2b413ff4ae097b2705eea1995d8e5.
FALLBACK_FIXTURES = Path(__file__).with_name("ppt-fallback-fixtures.zip")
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
    from test_legacy_ppt import deck, ppt_bytes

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


def normalize_impress_fixture(data):
    """Remove only Impress's empty VBA marker from a freshly generated QA deck."""
    streams, _ = legacy_ppt.container_streams(data)
    stream = streams[legacy_ppt.DOCUMENT_STREAM]
    try:
        edit_offset, = unpack_from("<I", streams[legacy_ppt.CURRENT_USER], 16)
        edit = legacy_ppt.record_at(stream, edit_offset, legacy_ppt.RT_USER_EDIT)
        directory_offset, document_ref = unpack_from("<II", stream, edit.body + 12)
        directory = legacy_ppt.persist_directory(stream, directory_offset)
        document_offset = directory[document_ref]
    except (StructError, KeyError) as error:
        raise legacy_ppt.OutOfScope("Invalid document reference in the synthetic Impress output") from error
    document = legacy_ppt.record_at(stream, document_offset, legacy_ppt.RT_DOCUMENT)
    for info in legacy_ppt.children(stream, document):
        if info.kind != DOC_INFO_LIST:
            continue
        for marker in legacy_ppt.children(stream, info):
            if stream[marker.start:marker.end] != EMPTY_IMPRESS_VBA_INFO:
                continue
            size = marker.end - marker.start
            # Compact the two containers and leave padding outside DocumentContainer
            # so that the slide, persist directory and user edit offsets stay fixed.
            patches = [
                (document.start + 4, pack("<I", document.end - document.body - size)),
                (info.start + 4, pack("<I", info.end - info.body - size)),
                (marker.start, stream[marker.end:document.end] + bytes(size)),
            ]
            return legacy_ppt.patch_stream(data, patches)[0]
    return data


def prepare_fallback(job, folder, name, target_count, previous):
    source = previous.get("source")
    if source is not None:
        binary = restore_original(job, source)
        fixture = previous["binary_fixture"]
        authoring_seed = previous["authoring_seed"]
        restore_authoring_seed(job, authoring_seed, target_count)
    else:
        with ZipFile(FALLBACK_FIXTURES) as fixtures:
            binary = normalize_impress_fixture(fixtures.read(f"{name}.ppt"))
        authoring_seed = artifact(job, folder, f"{name}-seed.pptx", fallback_seed(target_count))

    parsed = legacy_ppt.read_deck(binary)
    targets = [block for block in parsed.blocks if (block.slide, block.text) == (1, BEFORE)]
    if len(targets) != target_count or not all(block.editable for block in targets):
        raise ValueError(f"Expected {target_count} editable native targets on slide 1 of {name}.ppt")
    if source is None:
        fixture = artifact(job, folder, f"{name}.ppt", binary)
        source = seed(job, fixture, f"QA PPT {name}")
    evidence = {
        "status": "prepared",
        "authoring_seed": authoring_seed,
        "binary_fixture": fixture,
        "source": source,
        "action": input_action(source, LONGER, target_count),
        "expected_converter_calls": 2 if target_count == 1 else 1,
        "expected_result": "new-ppt-version" if target_count == 1 else "ambiguous-mapping-rejected",
    }

    # Converter availability gates execution, after the inputs are ready.
    stage = "find-soffice"
    try:
        converter = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
        path = which(converter)
        if path is None:
            raise PreviewError("The configured LibreOffice soffice is unavailable or not executable")
        # The product converter runs in a different cwd. Pin the executable
        # before invoking it so a relative guest configuration still works.
        os.environ["DOCVERS_SOFFICE"] = os.path.abspath(path)
        evidence["converter"] = {"path": os.environ["DOCVERS_SOFFICE"],
                                 "ppt_to_pptx_filter": OFFICE_FORMATS["ppt"]["pptx"],
                                 "pptx_to_ppt_filter": OFFICE_FORMATS["pptx"]["ppt"]}

        stage = "ppt-to-pptx"
        converted = convert_format("ppt", "pptx", binary)
        stage = "converted-pptx-targets"
        blocks = editable_office_blocks("pptx", converted)
        matches = [block for block in blocks if (block["section"], block["text"]) == (FIRST_SLIDE, BEFORE)]
        if len(matches) != target_count:
            raise ValueError(f"Expected {target_count} edit target(s) on slide 1 after conversion")
    except (PreviewError, ValueError) as error:
        evidence["converter_preflight"] = {"status": "blocked", "stage": stage, "reason": str(error)}
    else:
        evidence["converter_preflight"] = {"status": "passed"}
        evidence["converted_target_count"] = len(matches)
    return evidence


def restore_authoring_seed(job, authoring, target_count):
    path = job_path(job, authoring["path"])
    exists = path.is_file()
    data = path.read_bytes() if exists else fallback_seed(target_count)
    if sha256(data).hexdigest() != authoring["sha256"]:
        raise ValueError(f"The authoring seed does not match its receipt: {path.name}")
    if not exists:
        artifact(job, path.parent, path.name, data)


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
    for case, evidence_dir, name, count in FALLBACK_CASES:
        if case not in selected:
            continue
        previous = cases.get(case, {})
        folder = job_path(job, f"inputs/{evidence_dir}")
        preflight = previous.get("converter_preflight", {})
        if previous.get("status") == "prepared" and preflight.get("status") != "blocked":
            restore_original(job, previous["source"])
            restore_authoring_seed(job, previous["authoring_seed"], count)
        else:
            cases[case] = prepare_fallback(job, folder, name, count, previous)
        cases[case].setdefault("state_probe", {"script": "qa/vm/ppt_state.py", "case_id": case})
    return {legacy_ppt.ENV: "1"}
