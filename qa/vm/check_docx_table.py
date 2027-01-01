"""Collect synthetic Writer table exports through the matching GitDoc entry point."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory

from prepare import DOCM_TABLE, RECEIPT, TABLE_EXPORT, configure_workspace, job_path, write_json


def check(job, case=TABLE_EXPORT):
    receipt = json.loads(job_path(job, RECEIPT).read_text(encoding="utf-8"))
    if receipt["status"] != "prepared":
        raise ValueError("Run the VM preparation hook before exporting the table fixture")
    fixture = receipt["cases"][case]
    database = job_path(job, receipt["database"])
    if not database.is_file():
        raise ValueError("The prepared QA database is missing")
    source = job_path(job, fixture["file"]).read_bytes()
    digest = sha256(source).hexdigest()
    if digest != fixture["sha256"]:
        raise ValueError("The staged table no longer matches the prepared fixture")

    configure_workspace(database)
    from desktop import bridge
    from pypdf import PdfReader
    import preview
    import render_trace

    extension = "docm" if case == DOCM_TABLE else "docx"
    entry_point = "desktop.bridge.save_file"
    if case == DOCM_TABLE:
        from mcp_server import export_document

        entry_point = "export_document"

        def export(doc, version, path, target, *, overwrite):
            return export_document(document_id=doc, version_id=version, output_path=str(path),
                                   format=target, overwrite=overwrite)
    else:
        export = bridge.save_file

    doc, base = fixture["document_id"], fixture["base_version_id"]
    if bridge.content(doc, base) != source:
        raise ValueError(f"The seeded original does not match table.{extension}")
    report = job_path(job, fixture["evidence"])
    report.parent.mkdir(parents=True, exist_ok=True)
    result = {"candidate": receipt["candidate"], "case": case, "entry_point": entry_point,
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
            export(doc, base, pdf, "pdf", overwrite=False)
            pdf.replace(final_pdf)
            result["pdf"] = {"file": final_pdf.relative_to(job).as_posix(),
                             "sha256": sha256(final_pdf.read_bytes()).hexdigest()}
        except Exception as error:
            operation = "mcp_export_pdf" if case == DOCM_TABLE else "bridge_save_pdf"
            result["errors"][operation] = str(error) or type(error).__name__
            if case == DOCM_TABLE and isinstance(error, preview.PreviewError):
                cause = error.__cause__
                result["converter_failure"] = {"type": type(cause or error).__name__,
                                               "launch_error": isinstance(cause, OSError)}
                if isinstance(cause, CalledProcessError):
                    result["converter_failure"].update(
                        exit_code=cause.returncode, stderr=(cause.stderr or b"").decode("utf-8", errors="replace"))
        finally:
            result["trace"] = render_trace.events(clear=True)
            preview.CACHE = original_cache

        original = scratch / f"original.{extension}"
        try:
            export(doc, base, original, extension, overwrite=False)
            result["original_sha256"] = sha256(original.read_bytes()).hexdigest()
            if result["original_sha256"] != digest or bridge.content(doc, base) != source:
                raise ValueError(f"Original {extension.upper()} export or stored bytes differ from the prepared fixture")
        except Exception as error:
            result["errors"]["original"] = str(error) or type(error).__name__

    fallbacks = [event for event in result["trace"] if event["name"] == "docx_reader_fallback"
                 and event.get("error") == "UnsupportedDocx" and event.get("extension") == extension]
    conversions = [event for event in result["trace"] if event["name"] == "convert"
                   and event.get("converter") == "soffice" and event.get("extension") == extension]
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
            if not fallbacks:
                raise ValueError(f"No unsupported {extension.upper()} fallback was recorded for the table fixture")
            if not any(event.get("ok") for event in conversions):
                raise ValueError("No successful Writer conversion was recorded for the PDF export")
            if case == DOCM_TABLE and len(conversions) != 1:
                raise ValueError("Expected exactly one Writer conversion for the DOCM PDF export")
        except Exception as error:
            result["errors"]["pdf_evidence"] = str(error) or type(error).__name__

    result["status"] = "failed" if result["errors"] else "passed"
    if case == DOCM_TABLE and set(result["errors"]) == {"mcp_export_pdf"} and "converter_failure" in result:
        failure = result["converter_failure"]
        stderr = failure.get("stderr", "").lower()
        missing_writer = "soffice" in result["errors"]["mcp_export_pdf"]
        if "sandbox_apply" in stderr or failure["launch_error"] or missing_writer:
            result.update(status="unavailable", failed_step="converter start")
        elif len(conversions) == 1 and fallbacks and "source file could not be loaded" in stderr:
            result.update(status="unavailable", failed_step="writer document load")
    write_json(report, result)
    return result["status"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--case", choices=(TABLE_EXPORT, DOCM_TABLE), default=TABLE_EXPORT)
    args = parser.parse_args()
    return 0 if check(args.job_dir.resolve(strict=True), args.case) else 1


if __name__ == "__main__":
    raise SystemExit(main())
