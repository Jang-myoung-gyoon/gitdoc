"""Cache immutable editor rasters when the generated PDF page is identical."""

from hashlib import sha256

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from pypdf.generic import (
    ArrayObject, ByteStringObject, DictionaryObject, FloatObject, IndirectObject, StreamObject,
    TextStringObject,
)

from font_policy import policy_key
from preview import requires_poppler


# Forms, optional content, output intents and unfamiliar document features
# require the usual raster path. Tagging and navigation cannot affect pixels.
CATALOG_KEYS = {"/Type", "/Pages", "/PageMode", "/PageLayout", "/StructTreeRoot",
                "/Lang", "/MarkInfo", "/Metadata", "/Outlines", "/ViewerPreferences"}
PAGE_KEYS = {"/Type", "/Parent", "/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox",
             "/Contents", "/Resources", "/Rotate", "/UserUnit", "/Group", "/StructParents", "/Tabs"}


def page_raster_key(path, number):
    """Include the page's complete content and resource dependency graph.

    PDF object numbers are local to one export. Hash the referenced content
    so resources shared across pages can still invalidate the pages using them.
    """
    references = {}
    active = set()
    budget = 32 * 1024 * 1024

    def digest(value):
        nonlocal budget
        budget -= 64
        if budget < 0:
            raise ValueError("Page dependencies exceed cache budget")
        if isinstance(value, IndirectObject):
            reference = value.idnum, value.generation
            if reference in active:
                raise ValueError("Cyclic page dependencies")
            if reference not in references:
                active.add(reference)
                references[reference] = digest(value.get_object())
                active.remove(reference)
            return references[reference]
        if isinstance(value, DictionaryObject):
            stream = b""
            if isinstance(value, StreamObject):
                # Hash the original compressed bytes and their filter dictionary.
                stream = value._data
                budget -= len(stream)
                if budget < 0:
                    raise ValueError("Page stream exceeds cache budget")
            entries = b"".join(digest(name) + digest(value.raw_get(name)) for name in sorted(value))
            key = sha256(b"stream" if isinstance(value, StreamObject) else b"dictionary")
            key.update(sha256(stream).digest())
            key.update(entries)
            return key.digest()
        if isinstance(value, ArrayObject):
            return sha256(b"array" + b"".join(digest(item) for item in value)).digest()
        if isinstance(value, ByteStringObject):
            return sha256(b"bytes" + bytes(value)).digest()
        if isinstance(value, TextStringObject):
            if not (value.autodetect_utf16 or value.autodetect_pdfdocencoding):
                raise ValueError("Unknown PDF string encoding")
            return sha256(b"text" + value.original_bytes).digest()
        if isinstance(value, FloatObject):
            return sha256(b"float" + value.hex().encode("ascii")).digest()
        return sha256(f"{type(value).__name__}:{value!r}".encode("utf-8", "surrogatepass")).digest()

    try:
        if requires_poppler(path):
            return None
        with path.open("rb") as stream:
            pdf = PdfReader(stream, strict=True)
            if pdf.is_encrypted or pdf.root_object.keys() - CATALOG_KEYS:
                return None
            page = pdf.pages[number - 1]
            if page.keys() - PAGE_KEYS:
                return None
            visual = DictionaryObject({name: page.raw_get(name) for name in page if name != "/Parent"})
            key = digest(visual), pdf.pdf_header
        return key, policy_key()
    except (PyPdfError, OSError, ValueError, TypeError, LookupError, RecursionError, AttributeError):
        return None
