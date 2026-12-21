"""Document block extraction from an immutable original and already stored text."""

from zipfile import BadZipFile

from defusedxml import DefusedXmlException
from pypdfium2 import PdfiumError

from delimited import TABLE_NAME, address, table_rows
from gitdoc.adapters.documents.workbook import xls_sheets
from gitdoc.domain.formats import DELIMITED_EXTENSIONS, ODF_MIMETYPES
from legacy_slides import read_slides
from . import structure_ooxml as office, structure_opendocument as odf
from .structure_pdf import read_pdf
from .structure_source import Collector, ExtractionLimit, MAX_SOURCE, Package, cell

# Coverage describes the engine's contract, including omitted content in otherwise valid files.
# It is also returned on the wire so a consumer can decide whether it needs another source.
COVERAGE = {
    "docx": ("word_xml", "partial", "partial", "partial", "partial",
             "Native body, explicit table grid and local raster images. Secondary stories, nested table structure and some drawing types are outside coverage."),
    "docm": ("word_xml", "partial", "partial", "partial", "partial",
             "Same native body reader as DOCX. VBA, secondary stories and unsupported drawings are outside coverage."),
    "doc": ("stored_text", "partial", "unsupported", "unsupported", "unsupported",
            "Uses the existing stored extraction. Original binary structures and locations are unavailable."),
    "hwp": ("stored_text", "partial", "unsupported", "unsupported", "unsupported",
            "Uses the existing stored extraction. Original binary structures and locations are unavailable."),
    "hwpx": ("hwpx_xml", "partial", "partial", "partial", "partial",
             "Section XML body, explicit cell grid, manifest-linked raster images and supported shape anchors. Heading roles, nested objects and shape relations may be absent."),
    "ppt": ("legacy_slides", "partial", "unsupported", "unsupported", "unsupported",
            "Native supported binary decks provide slide IDs and text. Other decks use the existing stored extraction."),
    "pptx": ("drawingml", "partial", "partial", "partial", "partial",
             "Stored slide shape order, explicit cells, local raster, native connector endpoints and SmartArt data-model relations. Masters, layouts, notes and unsupported graphics may be absent."),
    "pptm": ("drawingml", "partial", "partial", "partial", "partial",
             "Same slide reader as PPTX. VBA and unsupported presentation features are outside coverage."),
    "pdf": ("pdfium", "partial", "unsupported", "partial", "partial",
            "Digital text lines and bounded render evidence for detected page graphics. Stored text provenance is unknown. OCR, table cells and inferred diagram relations are unavailable."),
    "csv": ("delimited", "complete", "complete", "unsupported", "unsupported",
            "All stored fields within limits in record order. Delimited files carry no intrinsic header or merged-cell metadata."),
    "tsv": ("delimited", "complete", "complete", "unsupported", "unsupported",
            "All stored fields within limits in record order. Delimited files carry no intrinsic header or merged-cell metadata."),
    "xls": ("xlrd", "partial", "partial", "unsupported", "unsupported",
            "Worksheet values and explicit merged ranges. Display formats, formula expressions and embedded objects are outside coverage."),
    "xlsx": ("spreadsheetml", "partial", "partial", "partial", "partial",
             "Stored worksheet cells, formula caches, some number formats, explicit merges, table headers, native connector endpoints and supported local drawings."),
    "xlsm": ("spreadsheetml", "partial", "partial", "partial", "partial",
             "Same worksheet reader as XLSX. VBA, uncached results and unsupported shapes are outside coverage."),
    "odt": ("opendocument_xml", "partial", "partial", "partial", "partial",
            "Native text, explicit cells and supported image and shape anchors. Text in excluded secondary stories and unsupported object formats may be absent."),
    "ods": ("opendocument_xml", "partial", "partial", "partial", "partial",
            "Stored worksheet cells, cached display paragraphs, explicit spans and supported figure anchors. Calculated display formatting is unavailable."),
    "odp": ("opendocument_xml", "partial", "partial", "partial", "partial",
            "Stored slide text, cells, supported local raster images and named connectors. Masters, notes and unsupported graphics are outside coverage."),
}

OFFICE_READERS = {**dict.fromkeys(("docx", "docm"), office.word),
                  **dict.fromkeys(("xlsx", "xlsm"), office.sheets),
                  **dict.fromkeys(("pptx", "pptm"), office.slides)}
SCOPES = {**dict.fromkeys(("docx", "docm", "hwpx", "odt"), "section"),
          **dict.fromkeys(("ppt", "pptx", "pptm", "odp"), "slide"),
          **dict.fromkeys(("ods", "xlsx", "xlsm", "xls", *DELIMITED_EXTENSIONS), "sheet"), "pdf": "page"}


def coverage(extension):
    engine, text, table, image, diagram, reason = COVERAGE[extension]
    return {"engine": engine, "text": text, "table": table, "image": image, "diagram": diagram,
            "scopes": [SCOPES[extension]] if extension in SCOPES else [], "note": reason}


def stored_text(version, out):
    if version["extracted"]:
        for line in version["extracted"].splitlines():
            out.emit("paragraph", {}, text=line, evidence="stored_extraction")
    else:
        out.unreadable({}, "text", "stored_text_unavailable", evidence="stored_extraction")


def spreadsheets(extension, data, out):
    if extension in DELIMITED_EXTENSIONS:
        rows = table_rows(extension, data)
        cells = [cell(address(r - 1, c - 1), r, c, value, value)
                 for r, row in enumerate(rows, 1)
                 for c, value in enumerate(row, 1)]
        out.emit("table", {"sheet": TABLE_NAME}, native=TABLE_NAME, cells=cells, row_count=len(rows),
                 merges=[], header_rows=[],
                 header_support="not_encoded", evidence="delimited_records", structure_support="complete")
        return
    for sheet in xls_sheets(data):
        cells = []
        for addr, (value, _, style, kind) in sheet["cells"].items():
            row, col = office.coordinates(addr)
            display = None if kind == "number" else value
            cells.append(cell(addr, row, col, value, display, number_format=style.get("format"),
                              display_status="stored" if display is not None else "unavailable"))
        out.emit("table", {"sheet": sheet["name"]}, native=sheet["name"], cells=cells,
                 merges=[{"range": region} for region in sheet["merges"]], header_rows=[],
                 evidence="worksheet_cells", structure_support="partial")


def extract_structure(version):
    extension, data = version["extension"], version["content"]
    if len(data) > MAX_SOURCE:
        raise ExtractionLimit("Version exceeds the source byte limit.")
    if extension not in COVERAGE:
        raise ValueError("Document format is unsupported.")
    out = Collector(coverage(extension))
    try:
        if extension in OFFICE_READERS or extension in ODF_MIMETYPES or extension == "hwpx":
            with Package(data) as package:
                if extension in OFFICE_READERS:
                    OFFICE_READERS[extension](package, extension, out)
                elif extension == "hwpx":
                    odf.hangul(package, out)
                else:
                    odf.opendocument(package, extension, out)
        elif extension == "pdf":
            read_pdf(data, out)
        elif extension == "xls" or extension in DELIMITED_EXTENSIONS:
            spreadsheets(extension, data, out)
        elif extension == "ppt" and (slides := read_slides(data)) is not None:
            for number, slide in enumerate(slides, 1):
                for line in slide.lines:
                    out.emit("paragraph", {"slide": number, "slide_id": slide.slide_id}, text=line,
                             evidence="binary_slide_text")
        else:
            stored_text(version, out)
            out.result.coverage.update(engine="stored_text", scopes=[])
    except ExtractionLimit:
        raise
    except (BadZipFile, DefusedXmlException, PdfiumError, ArithmeticError, IndexError, KeyError,
            OSError, RecursionError, SyntaxError, ValueError) as error:
        # Parser exception text may contain source contents or filesystem internals.
        raise ValueError("The exact version could not be read as a supported document.") from error
    return out.result
