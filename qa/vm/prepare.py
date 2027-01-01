"""Prepare synthetic document inputs for a disposable VM job.

Usage: python -B qa/vm/prepare.py JOB_DIR PRODUCT_QA_REQUEST_JSON
The guest app must use the same job-local DOCVERS_DB as this hook. A request
without a case list selects the PPT and DOCX cases. DOC body comparison and
native save cases are selected by case ID or group.
ODT body preview and styled save, native DOC reader, PPT comparison and PPT fallback
output guard are selected by case ID. The DOC reader cases need neither the DOCX
helper nor a converter.
ODT converter audit inputs can be prepared in a batch. Each audit runs in its own VM lease.
HWP and HWPX paragraph-break cases are selected by case ID and use guest rhwp
to reconstruct their inputs when needed. The HWP CLI case stages its conversion
input so export and extraction run during case execution.
PPT fallback roundtrip and ambiguous mapping need the guest's LibreOffice or DOCVERS_SOFFICE.
The DOCX browser preflight needs the staged candidate gitdoc-pdf helper.
The native DOCX recipe also uses that helper when it is available. DOCX tracking,
shared previews and the DOCX table are also selected by default. DOCM previews,
pinned Writer, DOCM table export and physical Hangul IME use explicit case IDs.
Hangul Enter case IDs select paired HWP/HWPX inputs and need the candidate rhwp helper.
"""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True

import office_readers
from doc_compare_cases import CASES as DOC_CASES, prepare_cases as prepare_doc_cases
from doc_body_save_cases import CASES as DOC_SAVE_CASES, ENV as DOC_SAVE_ENV, GROUP as DOC_SAVE_GROUP
from doc_body_save_cases import EXCLUDED as DOC_SAVE_EXCLUDED, EXCLUDED_RUNNER, excluded_actions
from doc_body_save_cases import prepare_cases as prepare_doc_save_cases
from docx_reflow import BROWSER, NATIVE, prepare_cases as prepare_docx_cases
from hangul_paragraph_break import (
    CASE_IDS as HANGUL_BREAK_CASES, add_resume_actions, prepare_cases as prepare_hangul_break_cases,
)
from hangul_paragraph_cases import CASES as HANGUL_CASES, prepare_case as prepare_hangul_case
from odt_body_cases import CASES as ODT_CASES, prepare_cases as prepare_odt_cases
from odt_cases import AUDIT_CASE, AUDIT_CASE_IDS, CONVERTER_AUDIT, SERVICE_CONTROL
from odt_cases import prepare_cases as prepare_styled_odt_cases, select_cases as select_styled_odt_cases

DOCX_CASES = {
    NATIVE: NATIVE,
    BROWSER: BROWSER,
    "docx.compare.insert-reflow.native-gui": NATIVE,
    "docx.compare.insert-reflow.browser-gui": BROWSER,
}
# ppt_cases imports the product store, so its case IDs are needed before that import.
PPT_CASES = (
    "editor.slides.binary-ppt-text",
    "editor.slides.binary-ppt-fallback-roundtrip",
    "editor.slides.binary-ppt-fallback-ambiguous",
)
PPT_COMPARE = "compare.legacy-slides"
PPT_OUTPUT_GUARD = "editor.slides.binary-ppt-fallback-output-guard"
PPT_VM_CASES = (*PPT_CASES, PPT_COMPARE, PPT_OUTPUT_GUARD)
DOC_GROUPS = {"compare.doc-body", "compare.doc-body.native", "compare.doc-body.macos.native-display"}


RECEIPT = "evidence/prepared-fixtures.json"
TRACKING_NATIVE = "desktop.docx.tracking-native-input"
TRACKING_CONVERTER = "desktop.docx.tracking-converter-fallback"
FALLBACK = "desktop.docx.tracking-fallback."
SHARED_CASES = (
    "web.docx.preview-open",
    "web.docx.preview-page-2",
    "web.docx.pdf-download",
    "web.docx.compare-page-3",
    "desktop.docx.shared-pdf-native-ui",
)
TABLE_EXPORT = "export.docx.table-writer-output"
DOCM_TABLE = "mcp.docm.table-writer-fallback"
DOCM_BASELINE = "writer.docm.pinned-baseline-parity"
DOCM_DESKTOP = "desktop.docm.saved-preview-print"
DOCM_WEB = "web.docm.saved-preview-download"
DOCM_PREVIEW_CASES = (DOCM_BASELINE, DOCM_DESKTOP, DOCM_WEB)
PINNED_WRITER_VERSION = "LibreOfficeDev 26.8.0.0.alpha0"
PINNED_WRITER_BUILD = "2c87e51eeaa2b413ff4ae097b2705eea1995d8e5"
ORIGINAL_DOCM_SHA256 = "2af245d1e7a348b0d5620c061d4034caca7e627e31e4afc32b098ca0504ebcde"
DEFAULT_OPC_DOCM_SHA256 = "9565fbf86d57a03bec4358d244d02c1af3660bc76812a807375dc06bdb96cb01"
PHYSICAL_IME = "desktop.hangul.ime-physical-mac-500ms"

TRACKING_CASES = (TRACKING_NATIVE, TRACKING_CONVERTER,
                  *(FALLBACK + control for control in ("negative", "over-limit", "hangul-boundary", "ligature")))
WORD_PREVIEW_CASES = (*TRACKING_CASES, *SHARED_CASES, TABLE_EXPORT, DOCM_TABLE, *DOCM_PREVIEW_CASES)
DEFAULT_WORD_PREVIEWS = (*TRACKING_CASES, *SHARED_CASES, TABLE_EXPORT)


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def scratch_database(job, path):
    database = job_path(job, path)
    for suffix in ("-wal", "-shm", "-journal"):
        job_path(job, str(database) + suffix)
    return database


def requested_cases(request):
    """Return the requested case IDs, or None when the request has no case list."""
    entries = request.get("case_ids", request.get("cases", request.get("missing_cases")))
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise ValueError("The QA request must list its case IDs")
    ids = set()
    for entry in entries:
        if isinstance(entry, dict):
            entry = entry.get("id", entry.get("case_id"))
        if isinstance(entry, str):
            # Retry lists may group case IDs and append a failure report after a colon,
            # a middle dot, a spaced em dash or a spaced bar.
            prefix = re.split(r"[:·]|\s+[—|]\s+", entry, maxsplit=1)[0].strip()
            group = [item.strip() for item in prefix.split(",")]
            if all(group):
                ids.update(group)
                continue
        raise ValueError("Expected a case ID for each requested case")
    return ids


def reader_cases(requested):
    """Return the requested native DOC reader cases; they need no DOCX helper or converter."""
    return [] if requested is None else [case for case in office_readers.CASE_IDS if case in requested]


def select_word_previews(requested):
    if requested is None:
        return set(DEFAULT_WORD_PREVIEWS)
    return requested.intersection(WORD_PREVIEW_CASES)


def select_cases(requested):
    """Resolve the grouped recipes and validate the complete request."""
    if requested is None:
        return set(PPT_CASES), {NATIVE: NATIVE, BROWSER: BROWSER}, [], [], [], {}, set()
    ppt = requested.intersection(PPT_VM_CASES)
    docx = {case: recipe for case, recipe in DOCX_CASES.items() if case in requested}
    doc = [case for case in DOC_CASES if case in requested]
    if not doc and DOC_GROUPS.intersection(requested):
        doc = list(DOC_CASES)
    doc_save = [case for case in DOC_SAVE_CASES if case in requested]
    if not doc_save and DOC_SAVE_GROUP in requested:
        doc_save = list(DOC_SAVE_CASES)
    doc.extend(doc_save)
    odt = [case for case in ODT_CASES if case in requested]
    hangul = [case for case in HANGUL_CASES if case in requested]
    styled_odt = select_styled_odt_cases(requested)
    hangul_break = requested.intersection(HANGUL_BREAK_CASES)
    if not (ppt or docx or doc or odt or hangul or styled_odt or hangul_break or reader_cases(requested)
            or select_word_previews(requested) or PHYSICAL_IME in requested):
        raise ValueError("The QA request contains no supported VM cases")
    return ppt, docx, doc, odt, hangul, styled_odt, hangul_break


def read_request(path):
    request = json.loads(path.read_text(encoding="utf-8"))
    candidate = request.get("candidate") or request.get("candidate_sha")
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")
    return request, candidate


def write_json(path, receipt):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(receipt, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def configure_workspace(database):
    # The store reads its database configuration at import time.
    os.environ["DOCVERS_DB"] = str(database)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    import store

    if store.DATABASE != database:
        raise ValueError("The product store must use the disposable QA job database")
    return store


def guest_executable(job, name, *overrides):
    for key in overrides:
        if configured := os.environ.get(key):
            path = Path(configured).resolve(strict=True)
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"{key} must name an executable candidate helper")
            return str(path)
    for directory in ("GitDoc VM QA.app/Contents/MacOS", "artifacts"):
        path = job_path(job, Path(directory) / name)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def prepare_docx(job, receipt, pending):
    browser = BROWSER in pending.values()
    helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
    launch_environment = dict(receipt.get("launch_environment", {}))
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    layout_helper = None
    if helper:
        layout_helper = {"path": helper, "sha256": sha256(Path(helper).read_bytes()).hexdigest()}
        launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
    if browser:
        if not helper:
            raise ValueError("The DOCX browser preflight requires the staged candidate gitdoc-pdf helper")
        web = guest_executable(job, "gitdoc-local-web", "DOCVERS_AXUM_BIN")
        if web:
            launch_environment["DOCVERS_AXUM_BIN"] = web
        trace = job_path(job, "evidence/docx-reflow-preparation.jsonl")
        os.environ.update(DOCVERS_DOCX_LAYOUT=helper, GITDOC_RENDER_TRACE=str(trace))

    import store

    store.initialize()
    prepared = prepare_docx_cases(job, job_path, pending.values())
    receipt["cases"].update({case: dict(prepared[recipe], case_id=case, status="prepared",
                                        docx_layout_helper=layout_helper)
                             for case, recipe in pending.items()})
    receipt["launch_environment"] = launch_environment


def configure_rhwp(job):
    helper = guest_executable(job, "rhwp", "DOCVERS_RHWP")
    if helper:
        os.environ["DOCVERS_RHWP"] = helper
    return helper


def prepare_hangul_break(job, receipt, pending):
    converter = configure_rhwp(job)
    if not converter:
        raise ValueError("The Hangul fixtures require the staged candidate rhwp helper")
    launch_environment = dict(receipt.get("launch_environment", {}), DOCVERS_RHWP=converter)
    launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
    trace = job_path(job, "evidence/hangul-paragraph-break-preparation.jsonl")
    os.environ["GITDOC_RENDER_TRACE"] = str(trace)

    import store

    fixtures = job_path(job, "inputs/hangul-paragraph-break")
    fixtures.mkdir(parents=True, exist_ok=True)
    store.initialize()
    receipt["cases"].update(prepare_hangul_break_cases(job, fixtures, pending))
    receipt["launch_environment"] = launch_environment


def update_workspace(receipt, database):
    from browser_viewer import workspace_info

    workspace = dict(receipt.get("workspace", {}), **workspace_info())
    workspace["desktop_label"] = f"{workspace['workspace_name']} · {workspace['workspace_id'][:8]}"
    launch_environment = dict(receipt.get("launch_environment", {}), DOCVERS_DB=str(database))
    receipt.update(launch_environment=launch_environment, workspace=workspace)


def prepare_styled_odt(job, receipt, selected):
    from desktop import bridge
    from odt_edit import NATIVE_TEXT_QA_FIXTURE

    fixture = job_path(job, "inputs/styled-linked-image.odt")
    trace = job_path(job, "evidence/render.jsonl")
    fixture.parent.mkdir(parents=True, exist_ok=True)
    digest, cases = prepare_styled_odt_cases(job, fixture, selected, bridge)
    for case_id, name, output in (
        (AUDIT_CASE, CONVERTER_AUDIT, "odt-service-access.json"),
        (f"{AUDIT_CASE}/{SERVICE_CONTROL}", SERVICE_CONTROL, "odt-service-positive-control.json"),
    ):
        if case_id in cases:
            script = Path(__file__).with_name("odt_service_audit.py").resolve(strict=True)
            recipe = {
                "argv": [sys.executable, "-B", str(script), str(job)],
                "receipt": f"evidence/{output}",
            }
            if name == CONVERTER_AUDIT:
                verifier = script.with_name("odt_service_evidence.py").resolve(strict=True)
                recipe["verify_argv"] = [sys.executable, "-B", str(verifier), str(job)]
            cases[case_id][name]["service_recipe"] = recipe
    receipt["cases"].update(cases)
    receipt["render_trace"] = trace.relative_to(job).as_posix()
    receipt["launch_environment"]["GITDOC_RENDER_TRACE"] = str(trace)
    if any(name != "unqualified" for names in selected.values() for name in names):
        receipt["launch_env"][NATIVE_TEXT_QA_FIXTURE] = digest
        receipt["launch_environment"][NATIVE_TEXT_QA_FIXTURE] = digest


def prepare(job, request, candidate):
    requested = requested_cases(request)
    ppt, docx, doc, odt, hangul, styled_odt, hangul_break = select_cases(requested)
    readers = reader_cases(requested)
    manifest = job_path(job, RECEIPT)
    database = scratch_database(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    identity = {"candidate": candidate, "status": "prepared", "database": database.relative_to(job).as_posix()}
    receipt = dict(identity, launch_env={}, cases={})
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        previous.setdefault("database", identity["database"])
        if any(previous.get(key) != value for key, value in identity.items()) or not database.is_file():
            raise ValueError("The QA job already has a mismatched fixture receipt")
        receipt.update(previous)
        if isinstance(receipt["cases"], list):
            # Older guest receipts listed completed fixtures by title.
            receipt["cases"] = {case.get("case_id") or case["title"]: case for case in receipt["cases"]}
    cases = receipt["cases"]
    word_cases = select_word_previews(requested)
    passed = {case for case, entry in cases.items() if entry.get("status") == "passed"}
    ppt.difference_update(passed)
    doc = [case for case in doc if case not in passed]
    word = word_cases.difference(cases)
    if requested and DOCM_BASELINE in requested:
        baseline = cases.get(DOCM_BASELINE, {})
        if baseline.get("status") != "passed" and baseline.get("writer_preflight", {}).get("status") != "ready":
            word.add(DOCM_BASELINE)
    physical_ime_requested = requested is not None and PHYSICAL_IME in requested
    physical_ime = (physical_ime_requested
                    and cases.get(PHYSICAL_IME, {}).get("status") != "passed"
                    and cases.get(PHYSICAL_IME, {}).get("fixture_status") != "prepared")
    all_cases = set(cases).union(ppt, docx, doc, odt, hangul, styled_odt, hangul_break, readers, word_cases)
    if physical_ime_requested:
        all_cases.add(PHYSICAL_IME)
    lease_requests_changed = False
    if len(all_cases) > 1 and all_cases.intersection(AUDIT_CASE_IDS):
        # The guest OS audit covers the whole lease. Hand off fresh requests
        # even though the synthetic audit inputs can be seeded together.
        lease_requests = [
            {"candidate": candidate, "case_ids": [case_id]}
            for case_id in AUDIT_CASE_IDS if case_id in all_cases
        ]
        lease_requests_changed = receipt.get("dedicated_lease_requests") != lease_requests
        receipt["dedicated_lease_requests"] = lease_requests
    pending = {case: recipe for case, recipe in docx.items() if case not in cases}
    doc_save = []
    for case in doc:
        if case in DOC_SAVE_CASES:
            previous_case = receipt["cases"].get(case, {})
            if (previous_case.get("status") != "prepared"
                    or (case == DOC_SAVE_EXCLUDED and previous_case.get("runner") != EXCLUDED_RUNNER)):
                doc_save.append(case)
            elif case == DOC_SAVE_EXCLUDED:
                actions = excluded_actions(job)
                if any(previous_case.get(key) != value for key, value in actions.items()):
                    previous_case.update(actions)
                    write_json(manifest, receipt)
    doc = [case for case in doc if case in DOC_CASES]
    odt = [case for case in odt if receipt["cases"].get(case, {}).get("status") != "passed"]
    hangul = [case for case in hangul if receipt["cases"].get(case, {}).get("status") not in {"prepared", "passed"}]
    styled_odt = {case: names for case, names in styled_odt.items() if case not in cases}
    pending_break = hangul_break.difference(cases)
    readers = [case for case in readers if case not in cases]
    if not (ppt or pending or doc or doc_save or odt or hangul or styled_odt or pending_break or readers
            or word or physical_ime):
        if add_resume_actions(job, cases, hangul_break) or lease_requests_changed:
            write_json(manifest, receipt)
        return

    database.parent.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    store = configure_workspace(database)

    # Keep evidence for each completed format when a later preparation fails.
    if ppt:
        from ppt_cases import prepare_ppt

        launch_env = prepare_ppt(job, receipt["cases"], ppt)
        receipt["launch_env"] = dict(receipt["launch_env"], **launch_env)
        write_json(manifest, receipt)
    if doc:
        receipt["cases"].update(prepare_doc_cases(store, job, job_path, doc))
        update_workspace(receipt, database)
        write_json(manifest, receipt)
    if doc_save:
        os.environ["GITDOC_RENDER_TRACE"] = str(job_path(job, "evidence/doc-body-save-preparation.jsonl"))
        receipt["cases"].update(prepare_doc_save_cases(store, job, job_path, doc_save))
        update_workspace(receipt, database)
        launch_environment = receipt["launch_environment"]
        launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        launch_environment[DOC_SAVE_ENV] = "1"
        receipt["launch_env"][DOC_SAVE_ENV] = "1"
        write_json(manifest, receipt)
    if odt:
        store.initialize()
        receipt["cases"].update(prepare_odt_cases(job, job_path, odt))
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        write_json(manifest, receipt)
    native_docx = {case: recipe for case, recipe in pending.items() if recipe == NATIVE}
    if native_docx:
        prepare_docx(job, receipt, native_docx)
        update_workspace(receipt, database)
        write_json(manifest, receipt)
    if hangul:
        store.initialize()
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        for case in hangul:
            receipt["cases"][case] = prepare_hangul_case(store, job, job_path, case, lambda: configure_rhwp(job))
            write_json(manifest, receipt)
    if styled_odt:
        store.initialize()
        update_workspace(receipt, database)
        prepare_styled_odt(job, receipt, styled_odt)
        write_json(manifest, receipt)
    if readers:
        # The native DOC reader cases register their own files in the guest app; only the schema is needed here.
        store.initialize()
        fixtures = job_path(job, "inputs/office-readers")
        fixtures.mkdir(parents=True, exist_ok=True)
        receipt["cases"].update(office_readers.prepare_cases(job, fixtures, set(readers)))
        update_workspace(receipt, database)
        receipt["launch_environment"].setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        write_json(manifest, receipt)
    if word or physical_ime:
        store.initialize()
        update_workspace(receipt, database)
        launch_environment = receipt["launch_environment"]
        launch_environment.setdefault("GITDOC_RENDER_TRACE", str(job_path(job, "evidence/render.jsonl")))
        if word:
            helper = guest_executable(job, "gitdoc-pdf", "DOCVERS_DOCX_LAYOUT", "DOCVERS_PDF_EDITOR")
            if helper:
                launch_environment["DOCVERS_DOCX_LAYOUT"] = helper
            prepare_word_previews(job, manifest, receipt, word)
        if physical_ime:
            helper = configure_rhwp(job)
            if helper:
                launch_environment["DOCVERS_RHWP"] = helper
            cases[PHYSICAL_IME] = prepare_physical_ime(job)
            write_json(manifest, receipt)

    browser_docx = {case: recipe for case, recipe in pending.items() if recipe == BROWSER}
    if browser_docx:
        prepare_docx(job, receipt, browser_docx)
        update_workspace(receipt, database)
        write_json(manifest, receipt)
    if pending_break:
        prepare_hangul_break(job, receipt, pending_break)
        update_workspace(receipt, database)
    if add_resume_actions(job, cases, hangul_break) or pending_break:
        write_json(manifest, receipt)


def stage_source(job, relative, data):
    source = job_path(job, relative)
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        source.write_bytes(data)
    if source.read_bytes() != data:
        raise ValueError(f"Synthetic fixture differs from the expected bytes: {relative}")
    return source


def register_original(job, relative, title, data):
    from desktop import bridge

    source = stage_source(job, relative, data)
    existing = [row["id"] for row in bridge.library(title) if row["title"] == title]
    if len(existing) > 1:
        raise ValueError(f"Duplicate synthetic documents: {title}")
    doc = existing[0] if existing else bridge.register(source, title)
    versions = bridge.detail(doc, "main")["versions"]
    base = next(row for row in versions if row["number"] == 1)
    if base["filename"] != source.name or bridge.content(doc, base["id"]) != data:
        raise ValueError(f"Synthetic original differs from the expected input: {relative}")
    return {
        "file": relative, "title": title, "document_id": doc, "branch": "main",
        "base_version_id": base["id"], "sha256": sha256(data).hexdigest(),
    }


def prepare_tracking(job, requested):
    from xml.etree import ElementTree as ET

    from test_docx_rust_layout import (
        ABOVE, BELOW, TRACKING_TARGET, W, WORD_PART, fixed_package, members, tracking_fixture,
    )

    def stage(name, spacing, width=5300, *, ligature=False):
        data = tracking_fixture(spacing, width=width)
        target = TRACKING_TARGET
        if ligature:
            target = "office 한글"
            parts = members(data)
            root = ET.fromstring(parts[WORD_PART])
            run = root.find(W + "body")[1].find(W + "r")
            run.find(W + "t").text = target
            fonts = run.find(f"{W}rPr/{W}rFonts")
            for attribute in ("ascii", "hAnsi", "eastAsia"):
                fonts.set(W + attribute, "Times New Roman")
            parts[WORD_PART] = ET.tostring(root, encoding="utf-8")
            data = fixed_package(parts)

        return {
            **register_original(job, f"inputs/docx-tracking/{name}.docx", f"DOCX Tracking QA · {name}", data),
            "spacing_twip": spacing, "page_width_twip": width, "target_text": target,
        }

    controls = {}
    if requested.intersection((TRACKING_CONVERTER, FALLBACK + "negative")):
        controls["negative"] = stage("negative", -20)
    if requested.intersection((TRACKING_CONVERTER, FALLBACK + "over-limit")):
        controls["over-limit"] = stage("over-limit", 61)
    if requested.intersection((TRACKING_CONVERTER, FALLBACK + "hangul-boundary")):
        controls["hangul-boundary"] = stage("hangul-boundary", 60, 5500)
    if requested.intersection((TRACKING_CONVERTER, FALLBACK + "ligature")):
        controls["ligature"] = stage("ligature", 20, ligature=True)

    entries = {}
    if TRACKING_CONVERTER in requested:
        entries[TRACKING_CONVERTER] = {
            "fixtures": list(controls.values()),
            "input_recipe": "qa/vm/README.md#compatibility-preview",
        }
    for name, fixture in controls.items():
        case = FALLBACK + name
        if case not in requested:
            continue
        args = ["<job_dir>", name]
        entry = {**fixture, "evidence": f"evidence/docx-tracking/{name}/result.json"}
        if name == "negative":
            args.append("--body-edit-only")
            entry.update(input_recipe="qa/vm/README.md#negative-bridge-edit-retry",
                         evidence="evidence/docx-tracking/negative/body-edit-result.json")
        entry["action"] = {"script": "qa/vm/check_docx_fallback.py", "args": args}
        entries[case] = entry
    if TRACKING_NATIVE not in requested:
        return entries

    native = []
    for spacing in (0, 20, 60):
        lines = (["MMMM AAAA 한글", "한글 Wrap"] if spacing == 60
                 else ["MMMM AAAA 한글 한글", "Wrap"])
        native.append({**stage(f"spacing-{spacing}", spacing), "expected_lines": lines})

    entries[TRACKING_NATIVE] = {
        "fixtures": native, "protected_text": [ABOVE, BELOW],
        "edit": {
            "fixture": "spacing-60",
            "selection": [TRACKING_TARGET.index("Wrap"), len(TRACKING_TARGET)],
            "replacement": "Edit",
            "expected_text": TRACKING_TARGET.replace("Wrap", "Edit"),
        },
        "input_recipe": "qa/vm/README.md#native-input",
    }
    return entries


def seed_comparison_target(job, original, data, *, relative, reason):
    from desktop import bridge
    from gitdoc.bootstrap import save_proposal
    from uploads import load_local_file

    source = stage_source(job, relative, data)
    doc, base = original["document_id"], original["base_version_id"]
    branch = "qa-target"
    if not any(row["name"] == branch for row in bridge.detail(doc, "main")["branches"]):
        bridge.create_branch(doc, branch, base)
    detail = bridge.detail(doc, branch)
    revisions = [row for row in detail["versions"] if row["id"] != base]
    if not revisions and detail["branch"]["head_id"] == base:
        target = save_proposal(doc, branch, base, load_local_file(source), reason)
        bridge.review(doc, target, "approve", base)
    elif len(revisions) == 1:
        row = revisions[0]
        target = row["id"]
        if row["base_id"] != base or row["filename"] != source.name or bridge.content(doc, target) != data:
            raise ValueError("Unexpected existing revision on synthetic qa-target")
        if row["status"] == "pending" and detail["branch"]["head_id"] == base:
            bridge.review(doc, target, "approve", base)
    else:
        raise ValueError("Unexpected history on synthetic qa-target")
    if bridge.detail(doc, branch)["branch"]["head_id"] != target:
        raise ValueError("Expected the synthetic revision at qa-target HEAD")
    return {"file": source.relative_to(job).as_posix(), "branch": branch,
            "target_version_id": target, "sha256": sha256(data).hexdigest()}


def prepare_shared(job, requested):
    from desktop_link import desktop_url, document_path
    from test_docx_rust_layout import ABOVE, BELOW, TARGET, WORD_PART, fixed_package, keep_next_fixture, members

    shared = keep_next_fixture()
    initial = register_original(job, "inputs/docx-preview/shared.docx", "DOCX Preview QA · shared", shared)
    job_path(job, "evidence/docx-preview").mkdir(parents=True, exist_ok=True)
    doc, base = initial["document_id"], initial["base_version_id"]
    version_path = document_path(doc, branch="main", version=base)
    preview_path = f"/documents/{doc}/versions/{base}/preview"
    page_2 = ["Before heading", "Heading", TARGET]
    open_case, next_case, pdf_case, compare_case, native_case = SHARED_CASES
    entries = {
        open_case: {"browser_path": version_path, "expected_page": 1,
                    "expected_lines": [ABOVE, "Protected second line", "Protected end"],
                    "input_recipe": "qa/vm/README.md#browser-preview"},
        next_case: {"browser_path": version_path, "expected_page": 2, "expected_lines": page_2,
                    "expected_run": {"text": "Target 123", "color": "#8C2020"},
                    "input_recipe": "qa/vm/README.md#browser-preview"},
        pdf_case: {"browser_path": preview_path + "/export.pdf",
                   "downloaded_pdf": "evidence/docx-preview/browser.pdf",
                   "reference_pdf": "evidence/docx-preview/mcp.pdf",
                   "input_recipe": "qa/vm/README.md#browser-pdf-download"},
        native_case: {"desktop_url": desktop_url(version_path), "expected_page": 2,
                      "expected_lines": page_2, "saved_pdf": "evidence/docx-preview/native.pdf",
                      "input_recipe": "qa/vm/README.md#native-pdf-and-print-preview"},
    }
    if not requested or compare_case in requested:
        parts = members(shared)
        old = b"<w:t>Tail two</w:t>"
        if parts[WORD_PART].count(old) != 1:
            raise ValueError("Expected one Tail two run in shared.docx")
        parts[WORD_PART] = parts[WORD_PART].replace(old, b"<w:t>Tail new</w:t>")
        revised = seed_comparison_target(job, initial, fixed_package(parts),
                                         relative="inputs/docx-preview/revised.docx",
                                         reason="Change Tail two to Tail new")
        entries[compare_case] = {
            "target": revised,
            "browser_path": document_path(doc, branch=revised["branch"], base=base,
                                          target=revised["target_version_id"]),
            "expected_position": 3, "expected_pair": [3, 3],
            "expected_base_lines": [BELOW, "Tail one", "Tail two"],
            "expected_target_lines": [BELOW, "Tail one", "Tail new"],
            "input_recipe": "qa/vm/README.md#browser-comparison",
        }
    return {case: {**initial, "expected_pages": 3, **entry}
            for case, entry in entries.items() if not requested or case in requested}


def docm_with_default_opc_namespaces(data):
    from lxml import etree

    from test_docx_rust_layout import MAIN_RELS, TYPES, VBA_RELS, fixed_package, members

    parts = members(data)
    for name in (TYPES, MAIN_RELS, VBA_RELS):
        original = etree.fromstring(parts[name])
        root = etree.Element(original.tag, nsmap={None: etree.QName(original).namespace})
        root.extend(original)
        parts[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
    return fixed_package(parts)


def preflight_pinned_writer(job):
    from preview import BUNDLED_BIN, PreviewError, executable, office_profile, run_office_converter

    report = {"check": "pinned_writer_artifact_preflight", "platform": sys.platform,
              "machine": platform.machine()}

    def unavailable(step, diagnostic):
        return {**report, "status": "unavailable", "requirement": "pinned_writer_unavailable",
                "failed_step": step, "diagnostic": diagnostic}

    if (report["platform"], report["machine"]) != ("darwin", "arm64"):
        return unavailable("guest platform", "The pinned Writer requires a macOS arm64 guest")

    try:
        command = executable("soffice", "DOCVERS_SOFFICE", BUNDLED_BIN / "soffice")
    except PreviewError as error:
        return unavailable("artifact discovery", str(error))
    report["source"] = "DOCVERS_SOFFICE" if os.environ.get("DOCVERS_SOFFICE") else "GitDoc converter discovery"
    try:
        binary = Path(command).resolve(strict=True)
        report["binary"] = str(binary)
        if not binary.is_file():
            return unavailable("artifact read", "The converter path must refer to an executable file")
        with binary.open("rb") as stream:
            report["binary_sha256"] = file_digest(stream, "sha256").hexdigest()
    except (OSError, RuntimeError) as error:
        return unavailable("artifact read", str(error))

    with TemporaryDirectory(prefix="writer-preflight-", dir=job) as directory:
        scratch = Path(directory)
        try:
            output = run_office_converter(str(binary), ["--headless", "--version"],
                                          office_profile(scratch), scratch, timeout=10)
        except PreviewError as error:
            cause = error.__cause__
            report["exit_code"] = getattr(cause, "returncode", None)
            report["stderr"] = (getattr(cause, "stderr", None) or b"").decode("utf-8", "replace").strip()
            return unavailable("converter start", str(cause or error))

    version_output = output.decode("utf-8", "replace").strip()
    report["version_output"] = version_output
    match = re.search(r"^(LibreOffice(?:Dev)?[ \t]+\S+)(?:[ \t]+|\nBuild ID:[ \t]*)"
                      r"([0-9a-f]{40})(?=\s|$)", version_output, re.MULTILINE)
    report["observed_version"], report["observed_build"] = match.groups() if match else (None, None)
    if (report["observed_version"], report["observed_build"]) != (PINNED_WRITER_VERSION, PINNED_WRITER_BUILD):
        return unavailable("version check", "The guest converter did not identify itself as the pinned Writer build")

    try:
        result = subprocess.run(["/usr/bin/file", "-b", str(binary)], capture_output=True, text=True,
                                check=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as error:
        return unavailable("binary architecture check", str(error))
    report["binary_type"] = result.stdout.strip()
    if "Mach-O" not in report["binary_type"] or not re.search(r"\barm64\b", report["binary_type"]):
        return unavailable("binary architecture check", "The pinned Writer executable needs a native arm64 slice")
    return {**report, "status": "ready"}


def prepare_docm_baseline(job, plain, macro):
    from test_docx_rust_layout import TYPES, fixed_package, members

    default_opc = docm_with_default_opc_namespaces(macro)
    if sha256(default_opc).hexdigest() != DEFAULT_OPC_DOCM_SHA256:
        raise ValueError("The default OPC control no longer matches the recorded Writer evidence")

    # Preserve the XML declaration, whitespace and other package parts from the original.
    parts = members(macro)
    parts[TYPES] = re.sub(rb"(</?)ns0:", rb"\1", parts[TYPES]).replace(b"xmlns:ns0=", b"xmlns=", 1)
    namespace_only = fixed_package(parts)

    control = stage_source(job, "inputs/docm-preview/plain.docx", plain)
    opc = register_original(job, "inputs/docm-preview/default-opc.docm", "DOCM Preview QA · default OPC", default_opc)
    types = register_original(job, "inputs/docm-preview/types-default-namespace.docm",
                              "DOCM Preview QA · content types namespace", namespace_only)
    return {
        "docx_control": {"file": control.relative_to(job).as_posix(), "sha256": sha256(plain).hexdigest()},
        "docm_opc_control": opc,
        "docm_types_namespace_control": types,
        "writer_version": PINNED_WRITER_VERSION,
        "writer_build": PINNED_WRITER_BUILD,
        "writer_preflight": preflight_pinned_writer(job),
        "samples": 3,
        "input_recipe": "qa/vm/README.md#docm-pinned-writer-baseline",
    }


def prepare_docm(job, requested):
    from desktop_link import desktop_url, document_path
    from test_docx_rust_layout import (
        ABOVE, BELOW, EDITED, TARGET, WORD_PART, fixed_package, keep_next_fixture, macro_document, members,
    )

    plain = keep_next_fixture()
    macro = macro_document(plain)
    if DOCM_BASELINE in requested and sha256(macro).hexdigest() != ORIGINAL_DOCM_SHA256:
        raise ValueError("The original DOCM no longer matches the recorded Writer evidence")
    initial = register_original(job, "inputs/docm-preview/macro.docm", "DOCM Preview QA · macro", macro)
    doc, base = initial["document_id"], initial["base_version_id"]
    version_path = document_path(doc, branch="main", version=base)
    page_lines = [[ABOVE, "Protected second line", "Protected end"],
                  ["Before heading", "Heading", TARGET], [BELOW, "Tail one", "Tail two"]]
    output = "evidence/docm-preview"
    job_path(job, output).mkdir(parents=True, exist_ok=True)
    shared = {**initial, "expected_pages": len(page_lines), "expected_page": 2,
              "expected_lines": page_lines[1], "expected_run": {"text": "Target 123", "color": "#8C2020"},
              "reference_pdf": f"{output}/mcp.pdf"}
    entries = {}
    if requested.intersection((DOCM_DESKTOP, DOCM_WEB)):
        parts = members(macro)
        old = b"<w:t>Target 123</w:t>"
        if parts[WORD_PART].count(old) != 1:
            raise ValueError("Expected one Target 123 run in macro.docm")
        parts[WORD_PART] = parts[WORD_PART].replace(old, b"<w:t>Edited 123</w:t>")
        revised = seed_comparison_target(job, initial, fixed_package(parts),
                                         relative="inputs/docm-preview/edited.docm",
                                         reason="Change Target 123 to Edited 123")
        target_path = document_path(doc, branch=revised["branch"], version=revised["target_version_id"], page=2)
        shared["target"] = {**revised, "browser_path": target_path, "desktop_url": desktop_url(target_path),
                            "expected_lines": [*page_lines[1][:-1], EDITED],
                            "comparison_path": document_path(doc, branch=revised["branch"], base=base,
                                                             target=revised["target_version_id"], page=2)}
    if DOCM_DESKTOP in requested:
        entries[DOCM_DESKTOP] = {**shared, "desktop_url": desktop_url(version_path),
                                 "saved_pdf": f"{output}/native.pdf",
                                 "page_screenshot": f"{output}/native-page-2.png",
                                 "print_screenshot": f"{output}/native-print.png",
                                 "input_recipe": "qa/vm/README.md#docm-native-save-and-print"}
    if DOCM_WEB in requested:
        entries[DOCM_WEB] = {**shared, "browser_path": version_path,
                             "pdf_path": f"/documents/{doc}/versions/{base}/preview/export.pdf",
                             "downloaded_pdf": f"{output}/browser.pdf",
                             "page_screenshot": f"{output}/browser-page-2.png",
                             "download_screenshot": f"{output}/browser-download.png",
                             "input_recipe": "qa/vm/README.md#docm-browser-preview-and-download"}
    if DOCM_BASELINE in requested:
        entries[DOCM_BASELINE] = {
            **shared, **prepare_docm_baseline(job, plain, macro), "expected_page_lines": page_lines,
            "evidence": f"{output}/writer-baseline.json",
        }
    return entries


def prepare_table(job, case=TABLE_EXPORT):
    from lxml import etree

    from desktop.document_objects import word, word_table
    from test_docx_rust_layout import BELOW, TARGET, W, WORD_PART, fixed_package, fixture, macro_document, members

    cells = [["Writer A1", "Writer B1"], ["Writer A2", "Writer B2"]]
    parts = members(fixture())
    root = etree.fromstring(parts[WORD_PART])
    body = root.find(W + "body")
    table = word_table(2, 2)
    for row, values in zip(table.findall(W + "tr"), cells):
        for cell, value in zip(row.findall(W + "tc"), values):
            word(word(cell.find(W + "p"), "r"), "t").text = value
    body.insert(body.index(body.findall(W + "p")[-1]), table)
    parts[WORD_PART] = etree.tostring(root, encoding="utf-8")
    extension = "docm" if case == DOCM_TABLE else "docx"
    data = fixed_package(parts)
    if case == DOCM_TABLE:
        data = docm_with_default_opc_namespaces(macro_document(data))
    folder = f"{extension}-preview"
    initial = register_original(job, f"inputs/{folder}/table.{extension}", f"{extension.upper()} Preview QA · table", data)
    args = ["<job_dir>", "--case", case] if case == DOCM_TABLE else ["<job_dir>"]
    return {
        **initial, "before_table": TARGET, "cells": cells, "after_table": BELOW,
        "expected_pages": 1, "action": {"script": "qa/vm/check_docx_table.py", "args": args},
        "input_recipe": "qa/vm/README.md#writer-table-export",
        "evidence": f"evidence/{folder}/table/result.json",
    }


def prepare_physical_ime(job):
    from desktop.exporting import convert_format
    from desktop_link import desktop_url, document_path
    from extract import extract_for_version
    from preview import PreviewError, rhwp_command, run_converter

    target = "가A12 mixed 한글 Z89"
    paragraphs = ["Upper guard 012", target, "Lower guard 890", target]
    hwpx_path = "inputs/hangul-ime/ime.hwpx"
    hwp_path = "inputs/hangul-ime/ime.hwp"
    staged_hwpx = job_path(job, hwpx_path)
    staged_hwp = job_path(job, hwp_path)
    job_path(job, "evidence/hangul-ime").mkdir(parents=True, exist_ok=True)
    evidence = {"required_executor": "physical-mac", "max_input_to_visible_preedit_ms": 500,
                "input_source": "Korean – 2-Set Korean", "keys": ["r", "k"], "paragraph_index": 1,
                "initial_paragraphs": paragraphs,
                "expected_paragraphs": [paragraphs[0], target + "가", *paragraphs[2:]],
                "evidence": "evidence/hangul-ime/physical-mac.json",
                "input_recipe": "qa/vm/README.md#physical-mac-hangul-ime"}
    try:
        if staged_hwpx.is_file():
            hwpx = staged_hwpx.read_bytes()
        else:
            with TemporaryDirectory(dir=job) as directory:
                scratch = Path(directory)
                spec = scratch / "scaffold.json"
                write_json(spec, {"version": "1", "blocks": [
                    {"type": "paragraph", "text": text} for text in paragraphs]})
                output = scratch / "ime.hwpx"
                run_converter([rhwp_command(require_current=True), "scaffold", str(spec), "--format", "hwpx",
                               "-o", str(output)], scratch, env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
                if not output.is_file():
                    raise PreviewError("rhwp did not write the synthetic HWPX scaffold")
                hwpx = output.read_bytes()
        hwp = staged_hwp.read_bytes() if staged_hwp.is_file() else convert_format("hwpx", "hwp", hwpx)
    except PreviewError as error:
        return {**evidence, "fixture_status": "unavailable", "diagnostic": str(error)}

    fixtures = []
    for relative, extension, data in ((hwp_path, "hwp", hwp), (hwpx_path, "hwpx", hwpx)):
        text, note = extract_for_version(extension, data)
        if note or text.splitlines() != paragraphs:
            raise ValueError(f"Unexpected text in synthetic {extension.upper()} IME fixture")
        fixture = register_original(job, relative, f"Hangul IME QA · {extension.upper()}", data)
        path = document_path(fixture["document_id"], branch=fixture["branch"], version=fixture["base_version_id"])
        fixtures.append({**fixture, "desktop_url": desktop_url(path)})
    return {**evidence, "fixture_status": "prepared", "fixtures": fixtures}


def prepare_word_previews(job, manifest, receipt, pending):
    cases = receipt["cases"]
    if tracking := pending.intersection(TRACKING_CASES):
        cases.update(prepare_tracking(job, tracking))
        write_json(manifest, receipt)
    if shared := pending.intersection(SHARED_CASES):
        cases.update(prepare_shared(job, shared))
        write_json(manifest, receipt)
    for table in (TABLE_EXPORT, DOCM_TABLE):
        if table in pending:
            cases[table] = prepare_table(job, table)
            write_json(manifest, receipt)
    if docm := pending.intersection((DOCM_DESKTOP, DOCM_WEB)):
        cases.update(prepare_docm(job, docm))
        write_json(manifest, receipt)
    if DOCM_BASELINE in pending:
        cases.update(prepare_docm(job, {DOCM_BASELINE}))
        write_json(manifest, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    prepare(args.job_dir.resolve(strict=True), *read_request(args.request))


if __name__ == "__main__":
    main()
