"""Prepare DOCX tracking inputs in a disposable GitDoc VM job."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
RECEIPT = "evidence/prepared-fixtures.json"
NATIVE = "desktop.docx.tracking-native-input"
CONVERTER = "desktop.docx.tracking-converter-fallback"
FALLBACK = "desktop.docx.tracking-fallback."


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


def prepare_tracking(job, database):
    from hashlib import sha256
    from xml.etree import ElementTree as ET

    configure_workspace(database)
    from desktop import bridge
    from store import initialize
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

        relative = f"inputs/docx-tracking/{name}.docx"
        source = job_path(job, relative)
        source.parent.mkdir(parents=True, exist_ok=True)
        if not source.exists():
            source.write_bytes(data)
        if source.read_bytes() != data:
            raise ValueError(f"Synthetic fixture differs from the expected bytes: {relative}")

        title = f"DOCX Tracking QA · {name}"
        existing = [row["id"] for row in bridge.library(title) if row["title"] == title]
        if len(existing) > 1:
            raise ValueError(f"Duplicate synthetic documents: {title}")
        doc = existing[0] if existing else bridge.register(source, title)
        versions = bridge.detail(doc, "main")["versions"]
        base = next(row["id"] for row in versions if row["number"] == 1)
        if bridge.content(doc, base) != data:
            raise ValueError(f"Synthetic original differs from the expected bytes: {relative}")
        return {
            "file": relative, "title": title, "document_id": doc, "branch": "main",
            "base_version_id": base, "sha256": sha256(data).hexdigest(),
            "spacing_twip": spacing, "page_width_twip": width, "target_text": target,
        }

    initialize()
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
            for name, fixture in controls.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    job = args.job_dir.resolve(strict=True)
    candidate = json.loads(args.request.read_text(encoding="utf-8"))["candidate"]
    if not isinstance(candidate, str) or not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ValueError("Expected a full candidate SHA in the QA request")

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

    cases = prepare_tracking(job, database)
    write_json(manifest, {"candidate": candidate, "database": relative_db, "status": "prepared",
                          "cases": {**previous["cases"], **cases}})


if __name__ == "__main__":
    main()
