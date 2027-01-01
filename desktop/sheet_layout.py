"""Cell text and fonts for the Rust print layout of CSV and TSV tables."""

import re
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont, TTLibError

from delimited import table_rows
from desktop.docx_layout import UnsupportedDocx, font_face
from font_policy import GENERIC, KOREAN, family_key, installed_fonts, resolve_missing, substitutions

DEFAULT_FONT = "Liberation Sans"
BUNDLED_FONT = "NanumMyeongjo"
TEXT_LIMIT = 500_000
# Left-to-right scripts that need neither combining marks nor contextual shaping.
SUPPORTED_TEXT = re.compile(
    "[\t\n\x20-\x7e\u00a0-\u00ac\u00ae-\u024f\u0370-\u0482\u048a-\u052f\u1e00-\u1fff"
    "\u2010-\u2027\u2030-\u205e\u20a0-\u20c0\u2100-\u2bff\u3000-\u3029\u3030-\u3098"
    "\u309b-\u318e\u3190-\u9fff\uac00-\ud7a3\uf900-\ufaff\uff01-\uffee]*")


class UnsupportedSheet(ValueError):
    pass


@lru_cache(maxsize=32)
def characters(path, index, size, modified):
    try:
        with TTFont(path, fontNumber=index, lazy=True) as font:
            return frozenset(font.getBestCmap() or ())
    except (OSError, TTLibError, KeyError, ValueError):
        return frozenset()


def regular_faces():
    """Yield each usable font and its characters, starting with the Calc default."""
    installed, _, _ = installed_fonts()
    replacement = resolve_missing(DEFAULT_FONT, installed, substitutions())
    for family in dict.fromkeys((DEFAULT_FONT, replacement, *GENERIC["sans"], *KOREAN["sans"], BUNDLED_FONT)):
        if family is None or family != BUNDLED_FONT and family_key(family) not in installed:
            continue
        try:
            path, index, slant = font_face(family, False, False)
        except UnsupportedDocx:
            continue
        info = Path(path).stat()
        yield (dict(path=path, index=index, slant=slant),
               characters(path, index, info.st_size, info.st_mtime_ns))


def model(extension, data):
    """Return the Rust layout input or raise UnsupportedSheet for the existing converter."""
    try:
        table = table_rows(extension, data)
    except ValueError as error:
        raise UnsupportedSheet(str(error)) from error
    if sum(len(value) for record in table for value in record) > TEXT_LIMIT:
        raise UnsupportedSheet("지원 범위 밖의 표 길이")
    candidates = regular_faces()
    fonts, coverage, chosen = [], [], {}

    def font_for(char):
        if char not in chosen:
            index = 0
            while True:
                if index == len(fonts):
                    font, available = next(candidates, (None, None))
                    if font is None:
                        raise UnsupportedSheet("글자를 표시할 글꼴 없음")
                    fonts.append(font)
                    coverage.append(available)
                if ord(char) in coverage[index]:
                    break
                index += 1
            chosen[char] = index
        return chosen[char]

    cells = []
    for row, record in enumerate(table):
        for column, value in enumerate(record):
            if not value:
                continue
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            if not SUPPORTED_TEXT.fullmatch(value):
                raise UnsupportedSheet("지원 범위 밖의 문자")
            runs = []
            for char in value:
                if char in " \t\n":
                    # Tabs are shaped as spaces. A subset font may lack that glyph.
                    font = runs[-1][1] if runs else font_for(" ")
                    if char != "\n" and ord(" ") not in coverage[font]:
                        font = font_for(" ")
                else:
                    font = font_for(char)
                if runs and runs[-1][1] == font:
                    runs[-1][0].append(char)
                else:
                    runs.append(([char], font))
            cells.append(dict(row=row, column=column, runs=[("".join(text), font) for text, font in runs]))
    if cells:
        # The page number uses the first font.
        font_for("P")
    return dict(fonts=fonts, cells=cells)
