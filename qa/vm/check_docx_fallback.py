"""Collect one prepared DOCX fallback case through GitDoc's desktop bridge."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from prepare import FALLBACK, RECEIPT, configure_workspace, job_path, write_json

CONTROLS = ("negative", "over-limit", "hangul-boundary", "ligature")


def check(job, name, *, body_edit_only=False):
    receipt = json.loads(job_path(job, RECEIPT).read_text(encoding="utf-8"))
    if receipt["status"] != "prepared":
        raise ValueError("Run the VM preparation hook before collecting fallback evidence")
    fixture = receipt["cases"][FALLBACK + name]
    database = job_path(job, receipt["database"])
    if not database.is_file():
        raise ValueError("The prepared QA database is missing")
    source = job_path(job, fixture["file"]).read_bytes()
    if sha256(source).hexdigest() != fixture["sha256"]:
        raise ValueError("The staged DOCX no longer matches the prepared fixture")

    configure_workspace(database)
    from desktop import bridge
    from PIL import Image
    import preview
    import render_trace

    report_name = "body-edit-result.json" if body_edit_only else "result.json"
    report_path = job_path(job, f"evidence/docx-tracking/{name}/{report_name}")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    doc, base = fixture["document_id"], fixture["base_version_id"]
    result = {"candidate": receipt["candidate"], "case": FALLBACK + name,
              "document_id": doc, "base_version_id": base, "fixture_sha256": fixture["sha256"], "errors": {}}

    def collect(operation, run):
        render_trace.events(clear=True)
        try:
            result[operation] = run()
        except Exception as error:
            result["errors"][operation] = str(error) or type(error).__name__
        finally:
            result.setdefault("trace", {})[operation] = render_trace.events(clear=True)

    def capture(file, name):
        with Image.open(file) as image:
            image.load()
            destination = job_path(job, report_path.parent / name)
            image.save(destination, format="PNG")
        return destination.relative_to(job).as_posix()

    def view():
        opened = bridge.view(doc, [base])
        if opened["pages"] < 1 or any(opened["faults"]) or not opened["paths"][0]:
            raise ValueError(f"Version View failed: {opened['faults']}")
        pdf = Path(opened["paths"][0])
        if pdf.parent != preview.CACHE:
            raise ValueError("Version View did not use the compatibility preview")
        destination = job_path(job, report_path.parent / "version-view.pdf")
        shutil.copyfile(pdf, destination)
        return {"pages": opened["pages"], "pdf": destination.relative_to(job).as_posix(),
                "image": capture(BytesIO(preview.preview_png(pdf, 1, prefer_pdfium=True)), "version-view.png")}

    def deck_open():
        if bridge.detail(doc, fixture["branch"])["branch"]["head_id"] != base:
            raise ValueError("Initial version is no longer the branch head. Capture Body Edit before any GUI save.")
        canvas = bridge.CanvasSession()
        try:
            opened = canvas.open(doc, fixture["branch"], base, 1)
            backend = opened.get("docx_layout_backend")
            if backend != "libreoffice":
                raise ValueError(f"Body Edit did not use the compatibility preview: {backend}")
            return {"page": opened["page"], "backend": backend,
                    "fallback_reason": opened.get("docx_layout_fallback"),
                    "image": capture(opened["image"], "body-edit.png")}
        finally:
            canvas.shutdown()

    def verify_original():
        with TemporaryDirectory(dir=report_path.parent) as folder:
            exported = Path(folder) / "original.docx"
            bridge.save_file(doc, base, exported, "docx")
            data = exported.read_bytes()
        if data != source:
            raise ValueError("Original DOCX export differs from the staged file")
        return {"sha256": sha256(data).hexdigest(), "bytes": len(data)}

    # A fresh preview cache forces the guest's product converter to run.
    # Keep the prelaunched app's own cache and workspace settings intact.
    with TemporaryDirectory(dir=report_path.parent) as cache:
        original_cache = preview.CACHE
        preview.CACHE = Path(cache)
        try:
            if preview.docx_layout_worker() is None:
                result["errors"]["worker"] = "The candidate's gitdoc-pdf helper is missing"
            if not body_edit_only:
                collect("view", view)
            collect("deck_open", deck_open)
            if not body_edit_only:
                collect("original", verify_original)
        finally:
            preview.CACHE = original_cache

    result["status"] = "failed" if result["errors"] else "passed"
    write_json(report_path, result)
    return result["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("case", choices=CONTROLS)
    parser.add_argument("--body-edit-only", action="store_true", help="Collect only the initial Body Edit PNG")
    args = parser.parse_args()
    return 0 if check(args.job_dir.resolve(strict=True), args.case, body_edit_only=args.body_edit_only) else 1


if __name__ == "__main__":
    raise SystemExit(main())
