"""Private stdio worker for the opt-in LibreOfficeKit DOCX preview experiment."""

import ctypes as C
import json
import os
import sys


class Office(C.Structure):
    pass


class Document(C.Structure):
    pass


OfficePtr = C.POINTER(Office)
DocumentPtr = C.POINTER(Document)


# Stable prefixes of LibreOfficeKitClass and LibreOfficeKitDocumentClass.
class OfficeAPI(C.Structure):
    _fields_ = [
        ("size", C.c_size_t),
        ("destroy", C.CFUNCTYPE(None, OfficePtr)),
        ("load", C.CFUNCTYPE(DocumentPtr, OfficePtr, C.c_char_p)),
    ]


class DocumentAPI(C.Structure):
    _fields_ = [
        ("size", C.c_size_t),
        ("destroy", C.CFUNCTYPE(None, DocumentPtr)),
        ("save_as", C.CFUNCTYPE(C.c_int, DocumentPtr, C.c_char_p, C.c_char_p, C.c_char_p)),
    ]


Office._fields_ = [("api", C.POINTER(OfficeAPI))]
Document._fields_ = [("api", C.POINTER(DocumentAPI))]


def main(library, install, profile):
    # Keep native diagnostics separate from the one-byte response protocol.
    replies = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    initialize = C.CDLL(library, mode=C.RTLD_GLOBAL).libreofficekit_hook_2
    initialize.argtypes = [C.c_char_p, C.c_char_p]
    initialize.restype = OfficePtr
    office = initialize(os.fsencode(install), profile.encode())
    if not office or office.contents.api.contents.size < C.sizeof(OfficeAPI):
        os._exit(1)
    api = office.contents.api.contents
    os.write(replies, b"1")
    for line in sys.stdin.buffer:
        source, output = json.loads(line)
        document = api.load(office, source.encode())
        if not document or document.contents.api.contents.size < C.sizeof(DocumentAPI):
            os._exit(1)
        writer = document.contents.api.contents
        try:
            ok = writer.save_as(document, output.encode(), b"pdf", None)
        finally:
            writer.destroy(document)
        if not ok:
            os._exit(1)
        os.write(replies, b"1")
    # All documents are closed. The process owns the remaining engine state.
    # Skip native global destructors, which can access the UI even in headless builds.
    os._exit(0)


if __name__ == "__main__":
    main(*sys.argv[1:])
