"""PDF structure decoder contract shared by the isolated child adapter and the product double.

Product tests read PDF structure through ``in_process_pdf_decoder``. It runs the
same GitDoc decoding and wire format without launching the bounded decoder child.
``qa.engine_contracts.test_pdf_decoder`` applies the cases below to both the
real child and the double.
"""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import gitdoc_src  # noqa: F401
from gitdoc.adapters.documents import structure_pdf
from gitdoc.adapters.documents.structure_source import Collector, ExtractionLimit

CONTRACT = Path(__file__).with_name("pdf-decoder-v1.json")
DECODER_FAILURE = "PDF decoder could not read the source."


def synthetic_pdf(pages):
    """Build a deterministic PDF. Each page is a content stream; text uses the standard Helvetica font."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", None,
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    kids = []
    for content in pages:
        stream = len(objects) + 2
        kids.append(len(objects) + 1)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
                       b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % stream)
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    objects[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (
        len(kids), b" ".join(b"%d 0 R" % kid for kid in kids))
    output = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(output)
    output += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    output += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    output += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%EOF\n" % (len(objects) + 1, xref)
    return bytes(output)


def text_page(*lines):
    body = b"BT /F1 14 Tf 16 TL 20 160 Td " + b" T* ".join(b"(%s) Tj" % line.encode("ascii") for line in lines)
    return body + b" ET"


INPUTS = {
    "text_layer": lambda: synthetic_pdf([text_page("Alpha 7", "Beta 007")]),
    "graphic_without_text": lambda: synthetic_pdf([b"0 0 0 rg 40 40 120 80 re f"]),
    "blank_page": lambda: synthetic_pdf([b""]),
    "page_limit": lambda: synthetic_pdf([b""] * (structure_pdf.MAX_PAGES + 1)),
    "malformed": lambda: b"not a PDF document\n",
}
# The timeout case reuses the text input with a shortened child deadline.
REAL_ONLY_INPUTS = {"timeout": INPUTS["text_layer"]}


def load_contract(path=CONTRACT):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    if (spec["version"] != 1 or set(spec["real_only"]) != set(REAL_ONLY_INPUTS)
            or set(spec["cases"]) != set(INPUTS) | set(REAL_ONLY_INPUTS)):
        raise ValueError("Unsupported PDF decoder contract")
    return spec


def input_digests():
    return {name: hashlib.sha256(build()).hexdigest() for name, build in INPUTS.items()}


def in_process(data):
    """Product double: the GitDoc decoder in this process, with the child failure mapping."""
    try:
        return structure_pdf.decode(data)
    except Exception as error:  # the bounded child exits non-zero for any decoder exception
        raise ValueError(DECODER_FAILURE) from error


@contextmanager
def in_process_pdf_decoder(decoder=in_process):
    calls = []

    def run(data):
        calls.append(hashlib.sha256(data).hexdigest())
        return decoder(data)

    with patch.object(structure_pdf, "run_decoder", run):
        yield calls


def observe(data):
    """Read PDF structure through the GitDoc adapter and describe the returned blocks or error."""
    out = Collector({})
    try:
        structure_pdf.read_pdf(data, out)
    except (ExtractionLimit, ValueError) as error:
        return {"outcome": "error", "error": type(error).__name__, "message": str(error)}
    blocks = [{"kind": block.kind, "page": block.source.get("page"),
               **{key: block.payload[key] for key in ("text", "reason", "evidence")
                  if block.payload.get(key) is not None}}
              for block in out.result.blocks]
    assets = sorted(hashlib.sha256(asset).hexdigest() for _, asset in out.result.assets.values())
    return {"outcome": "ok", "blocks": blocks, "asset_count": len(assets),
            "detail_sha256": hashlib.sha256(json.dumps(
                [[vars(block) for block in out.result.blocks], assets], sort_keys=True).encode()).hexdigest()}


def check_case(test, spec, name, observation):
    expected = spec["cases"][name]["expect"]
    with test.subTest(case=name):
        actual = {key: observation.get(key) for key in expected}
        test.assertEqual(actual, expected, f"PDF decoder contract case {name}")
