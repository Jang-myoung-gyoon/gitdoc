"""JSON and file transport for the native Word compositor."""

import json
import os
import subprocess
from pathlib import Path

import render_trace
from store import PACKAGED, packaged_tool
from gitdoc.adapters.documents.external_tools import MAX_PREVIEW, WORKERS, PreviewError


def docx_layout_worker():
    # The packaged Rust helper also serves PDF edits. The desktop bridge
    # supplies its sibling path for source builds.
    override = os.environ.get("DOCVERS_DOCX_LAYOUT")
    if override:
        candidate = Path(override)
    elif PACKAGED:
        return packaged_tool("gitdoc-pdf")
    else:
        target = Path(os.environ.get("CARGO_TARGET_DIR") or Path(__file__).resolve().parents[4] / "apps/desktop/native/target")
        candidate = target / "debug" / ("gitdoc-pdf.exe" if os.name == "nt" else "gitdoc-pdf")
    return candidate.resolve() if candidate.is_file() else None


def render_docx_layout(worker, model, destination, *, page_plan=None):
    """Run the compositor against a validated OOXML layout model."""
    event = "docx_rust_paint" if page_plan is not None else "docx_rust_layout"
    args = [str(worker), "--layout-docx", str(destination)]
    if page_plan is not None:
        args.append(str(page_plan))
    with WORKERS, render_trace.span(event, extension="docx") as trace:
        process = subprocess.run(
            args,
            input=json.dumps(model, ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=12, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        trace["returncode"] = process.returncode
        if process.returncode or not destination.is_file() or not 0 < destination.stat().st_size <= MAX_PREVIEW:
            raise PreviewError("Rust 조판의 지원 범위를 벗어났거나 미리보기를 생성할 수 없습니다.")
        return json.loads(process.stdout)
