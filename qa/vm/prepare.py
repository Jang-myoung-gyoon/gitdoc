"""Prepare synthetic document inputs in a disposable GitDoc VM job."""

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
RECEIPT = "evidence/prepared-fixtures.json"
NATIVE = "desktop.docx.tracking-native-input"
CONVERTER = "desktop.docx.tracking-converter-fallback"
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


def job_path(job, path):
    resolved = (job / path).resolve()
    if job not in resolved.parents:
        raise ValueError(f"Path must be inside the disposable QA job: {path}")
    return resolved


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    temporary = Path(output.name)
    try:
        with output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def configure_workspace(database):
    os.environ["DOCVERS_DB"] = str(database)
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    import store

    if store.DATABASE != database:
        raise ValueError("Product store must use the job database")


def requested_cases(request):
    entries = request.get("case_ids", request.get("cases", []))
    if not isinstance(entries, list):
        raise ValueError("The product QA request must list its case IDs")
    cases = set()
    for entry in entries:
        case = entry.get("id", entry.get("case_id")) if isinstance(entry, dict) else entry
        if not isinstance(case, str) or not case.strip():
            raise ValueError("Expected a case ID for each requested case")
        cases.add(re.split(r":| [·—] ", case, maxsplit=1)[0].strip())
    return cases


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


def prepare_tracking(job):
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

    native = []
    for spacing in (0, 20, 60):
        lines = (["MMMM AAAA 한글", "한글 Wrap"] if spacing == 60
                 else ["MMMM AAAA 한글 한글", "Wrap"])
        native.append({**stage(f"spacing-{spacing}", spacing), "expected_lines": lines})

    controls = {
        "negative": stage("negative", -20),
        "over-limit": stage("over-limit", 61),
        "hangul-boundary": stage("hangul-boundary", 60, 5500),
        "ligature": stage("ligature", 20, ligature=True),
    }
    return {
        NATIVE: {
            "fixtures": native, "protected_text": [ABOVE, BELOW],
            "edit": {
                "fixture": "spacing-60",
                "selection": [TRACKING_TARGET.index("Wrap"), len(TRACKING_TARGET)],
                "replacement": "Edit",
                "expected_text": TRACKING_TARGET.replace("Wrap", "Edit"),
            },
            "input_recipe": "qa/vm/README.md#native-input",
        },
        CONVERTER: {
            "fixtures": list(controls.values()),
            "input_recipe": "qa/vm/README.md#compatibility-preview",
        },
        **{
            FALLBACK + name: {
                **fixture,
                "action": {"script": "qa/vm/check_docx_fallback.py", "args": ["<job_dir>", name]},
                "evidence": f"evidence/docx-tracking/{name}/result.json",
            }
            for name, fixture in controls.items() if name != "negative"
        },
        FALLBACK + "negative": {
            **controls["negative"],
            "action": {"script": "qa/vm/check_docx_fallback.py", "args": ["<job_dir>", "negative", "--body-edit-only"]},
            "input_recipe": "qa/vm/README.md#negative-bridge-edit-retry",
            "evidence": "evidence/docx-tracking/negative/body-edit-result.json",
        },
    }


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    request = json.loads(args.request.read_text(encoding="utf-8"))
    candidate = request["candidate"]
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")
    requested = requested_cases(request)

    database = job_path(job, os.environ.get("DOCVERS_DB") or "artifacts/workspace.sqlite")
    relative_db = database.relative_to(job).as_posix()
    manifest = job_path(job, RECEIPT)
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        if (previous["candidate"], previous["database"], previous["status"]) != (
            candidate, relative_db, "prepared"
        ):
            raise ValueError("The QA job already has a mismatched fixture manifest")
        if not database.is_file():
            raise ValueError("The prepared QA database is missing")
    else:
        previous = {"cases": {}}

    configure_workspace(database)
    from store import initialize

    initialize()
    cases = {} if requested == {DOCM_BASELINE} else prepare_tracking(job)
    if not requested or requested.intersection(SHARED_CASES):
        cases.update(prepare_shared(job, requested))
    if not requested or TABLE_EXPORT in requested:
        cases[TABLE_EXPORT] = prepare_table(job)
    if docm := requested.intersection(DOCM_PREVIEW_CASES):
        cases.update(prepare_docm(job, docm))
    if DOCM_TABLE in requested:
        cases[DOCM_TABLE] = prepare_table(job, DOCM_TABLE)
    if PHYSICAL_IME in requested:
        cases[PHYSICAL_IME] = prepare_physical_ime(job)
    write_json(manifest, {**previous, "candidate": candidate, "database": relative_db, "status": "prepared",
                          "cases": {**previous["cases"], **cases}})


if __name__ == "__main__":
    main()
