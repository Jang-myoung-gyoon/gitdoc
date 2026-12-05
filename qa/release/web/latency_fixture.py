"""Seed a one-page, two-version PDF in the disposable viewer latency database."""

from contextlib import closing
import ctypes
import io
import json
import os
from importlib.metadata import version
from pathlib import Path
import sys

from pypdfium2 import PdfDocument, raw


TITLE = "GitDoc Latency Fixture"
BEFORE = "Original synthetic first paragraph."
AFTER = "Revised synthetic first paragraph."


def pdf(text, font_bytes):
    # Embed the same repository font in both PDFs to avoid host font substitution.
    data = (ctypes.c_ubyte * len(font_bytes)).from_buffer_copy(font_bytes)
    encoded = text.encode("utf-16-le") + b"\0\0"
    chars = (ctypes.c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
    output = io.BytesIO()
    with PdfDocument.new() as document:
        font = raw.FPDFText_LoadFont(document, data, len(data), raw.FPDF_FONT_TRUETYPE, 1)
        if not font:
            raise ValueError("Could not embed the synthetic PDF font")
        try:
            with closing(document.new_page(480, 600)) as page:
                line = raw.FPDFPageObj_CreateTextObj(document, font, 18)
                if not line:
                    raise ValueError("Could not create the synthetic paragraph")
                raw.FPDFPage_InsertObject(page, line)
                if not raw.FPDFText_SetText(line, chars):
                    raise ValueError("Could not encode the synthetic paragraph")
                raw.FPDFPageObj_Transform(line, 1, 0, 0, 1, 40, 520)
                page.gen_content()
            document.save(output, flags=raw.FPDF_NO_INCREMENTAL)
        finally:
            raw.FPDFFont_Close(font)
    return output.getvalue()


def main():
    if Path(os.environ["DOCVERS_DB"]).exists():
        raise FileExistsError("Latency fixture requires a new synthetic database")
    source = Path(sys.argv[1]).resolve(strict=True)
    sys.path.insert(0, str(source))
    from store import create_document, database, find_document, initialize
    from uploads import prepare_upload
    from workflow import save_proposal

    initialize()
    font = (source / "assets/fonts/nanummyeongjo/NanumMyeongjo-Regular.ttf").read_bytes()
    before = prepare_upload("baseline.pdf", pdf(BEFORE, font))
    after = prepare_upload("revision.pdf", pdf(AFTER, font))
    with database(write=True) as db:
        doc = create_document(db, TITLE, before)
        base = find_document(db, doc)["current_id"]
    target = save_proposal(doc, "main", base, after, "Synthetic first paragraph change")
    print(json.dumps(dict(title=TITLE, before=BEFORE, after=AFTER, document=str(doc),
                          base=str(base), target=str(target), hashes=[before[3], after[3]],
                          python=sys.version.split()[0], engines={
                              name: version(name) for name in ("Flask", "Werkzeug", "pypdfium2", "pypdf")
                          })))


if __name__ == "__main__":
    main()
