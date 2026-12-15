"""Collect the synthetic DOCX table export through the guest desktop bridge."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from prepare import RECEIPT, TABLE_EXPORT, configure_workspace, job_path, write_json


def check(job):
    receipt = json.loads(job_path(job, RECEIPT).read_text(encoding="utf-8"))
    if receipt["status"] != "prepared":
        raise ValueError("Run the VM preparation hook before exporting the table fixture")
    fixture = receipt["cases"][TABLE_EXPORT]
    database = job_path(job, receipt["database"])
    if not database.is_file():
        raise ValueError("The prepared QA database is missing")
    source = job_path(job, fixture["file"]).read_bytes()
    digest = sha256(source).hexdigest()
    if digest != fixture["sha256"]:
        raise ValueError("The staged table DOCX no longer matches the prepared fixture")

    configure_workspace(database)
    from desktop import bridge
    from pypdf import PdfReader
    import preview
    import render_trace

    doc, base = fixture["document_id"], fixture["base_version_id"]
    if bridge.content(doc, base) != source:
        raise ValueError("The seeded original does not match table.docx")
    report = job_path(job, fixture["evidence"])
    report.parent.mkdir(parents=True, exist_ok=True)
    result = {"candidate": receipt["candidate"], "case": TABLE_EXPORT,
              "document_id": doc, "base_version_id": base, "fixture_sha256": digest, "pdf": None, "errors": {}}
    final_pdf = job_path(job, report.parent / "table.pdf")
    with TemporaryDirectory(dir=report.parent) as folder:
        scratch = Path(folder)
        # Force a converter call without clearing the running GUI's preview cache.
        original_cache = preview.CACHE
        preview.CACHE = scratch / "previews"
        render_trace.events(clear=True)
        try:
            pdf = scratch / "table.pdf"
            bridge.save_file(doc, base, pdf, "pdf", overwrite=False)
            pdf.replace(final_pdf)
            result["pdf"] = {"file": final_pdf.relative_to(job).as_posix(),
                             "sha256": sha256(final_pdf.read_bytes()).hexdigest()}
        except Exception as error:
            result["errors"]["bridge_save_pdf"] = str(error) or type(error).__name__
        finally:
            result["trace"] = render_trace.events(clear=True)
            preview.CACHE = original_cache

        original = scratch / "original.docx"
        try:
            bridge.save_file(doc, base, original, "docx", overwrite=False)
            result["original_sha256"] = sha256(original.read_bytes()).hexdigest()
            if result["original_sha256"] != digest:
                raise ValueError("Original DOCX export differs from the prepared fixture")
        except Exception as error:
            result["errors"]["original"] = str(error) or type(error).__name__

    if result["pdf"]:
        try:
            with final_pdf.open("rb") as stream:
                pages = [page.extract_text() or "" for page in PdfReader(stream).pages]
            result["pdf"].update(pages=len(pages), text=pages)
            required = [fixture["before_table"], *(cell for row in fixture["cells"] for cell in row),
                        fixture["after_table"]]
            extracted = " ".join(" ".join(pages).split())
            if len(pages) != fixture["expected_pages"] or any(text not in extracted for text in required):
                raise ValueError("Writer PDF is missing the table text, surrounding paragraphs or expected page count")
            if not any(event["name"] == "docx_reader_fallback" and event.get("error") == "UnsupportedDocx"
                       for event in result["trace"]):
                raise ValueError("No unsupported DOCX fallback was recorded for the table fixture")
            if not any(event["name"] == "convert" and event.get("converter") == "soffice"
                       and event.get("extension") == "docx" and event.get("ok") for event in result["trace"]):
                raise ValueError("No successful Writer conversion was recorded for the PDF export")
        except Exception as error:
            result["errors"]["pdf_evidence"] = str(error) or type(error).__name__

    result["status"] = "failed" if result["errors"] else "passed"
    write_json(report, result)
    return result["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    args = parser.parse_args()
    return 0 if check(args.job_dir.resolve(strict=True)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
