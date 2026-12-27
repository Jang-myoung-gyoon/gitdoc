"""Synthetic DOCX inputs shared by the release product and SQLite checks."""

from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile, ZipInfo

from qa.release.desktop import fixture


def docx(*runs):
    output = BytesIO()
    body = "".join(f'<w:r><w:rPr>{bold}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'
                   for text, bold in runs)
    with ZipFile(output, "w") as archive:
        archive.writestr(ZipInfo("word/document.xml"), f'<w:document xmlns:w="{fixture.W[1:-1]}">'
                         f"<w:body><w:p>{body}</w:p></w:body></w:document>")
    return output.getvalue()


def upload(data, text):
    return fixture.TITLE + ".docx", "docx", len(data), sha256(data).hexdigest(), "", text, data


def handoff_cases():
    mutations = (
        ("valid", fixture.LEFT, fixture.NEW, "<w:b/>", "", False),
        ("stale marker", fixture.LEFT, fixture.OLD, "<w:b/>", "", False),
        ("changed adjacent text", "altered ", fixture.NEW, "<w:b/>", "", False),
        ("formatting spilled", fixture.LEFT, fixture.NEW, "<w:b/>", "<w:b/>", False),
        ("formatting disabled", fixture.LEFT, fixture.NEW, '<w:b w:val="0"/>', "", False),
        ("changed original", fixture.LEFT, fixture.NEW, "<w:b/>", "", True),
    )
    for name, left, marker, bold, plain, change_base in mutations:
        yield name, docx((left, plain), (marker, bold), (fixture.RIGHT, "")), left + marker + fixture.RIGHT, change_base
