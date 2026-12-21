"""Byte-preserving edits for the qualified plain-text Word 97 subset."""

from dataclasses import dataclass
from io import BytesIO
import os
import re
from struct import unpack_from

import olefile
from office_oxide import OfficeOxideError

from gitdoc.adapters.documents.legacy_word import validate_doc
from gitdoc.adapters.documents.oxide import doc_body_text

UNSUPPORTED = "내장 저장은 검토·양식·서식이 없는 단일 UTF-16 본문 DOC에서만 지원됩니다."
SUBSTITUTION = "한 곳의 영문·숫자만 같은 길이로 바꾸세요."
READ_FAILED = "이 바이너리 DOC의 본문을 읽을 수 없습니다."


@dataclass(frozen=True)
class BodyPiece:
    word: bytes
    table: bytes
    offset: int
    text: str
    sectors: tuple[int, ...]


def qa_enabled():
    # Installed-app QA must qualify the input and platform before general enablement.
    return os.environ.get("DOCVERS_NATIVE_DOC_SAVE_QA") == "1"


def read_body(data):
    """Read the original DOC with the in-process Office reader."""
    try:
        return doc_body_text(data).removesuffix("\n")
    except (OfficeOxideError, OSError, LookupError, RuntimeError, ValueError) as error:
        raise ValueError(READ_FAILED) from error


def sector_chain(container, sector, size):
    chain = []
    for _ in range(size // 512):
        if not 0 <= sector < len(container.fat) or sector in chain:
            raise ValueError(UNSUPPORTED)
        chain.append(sector)
        sector = container.fat[sector]
    if sector != olefile.ENDOFCHAIN:
        raise ValueError(UNSUPPORTED)
    return tuple(chain)


def body_sectors(data, container, table_name, word_size, table_size):
    # This subset has no mini stream or extended DIFAT. Check every owner of a
    # regular sector before accepting physical offsets as WordDocument bytes.
    if (container.num_mini_fat_sectors or container.root.size or container.num_difat_sectors
            or not 1 <= container.num_fat_sectors <= 109 or len(container.fat) != container.nb_sect):
        raise ValueError(UNSUPPORTED)
    fat = unpack_from(f"<{container.num_fat_sectors}I", data, 76)
    if any(sector >= len(container.fat) or container.fat[sector] != olefile.FATSECT for sector in fat):
        raise ValueError(UNSUPPORTED)
    directory = container.directory_fp.getvalue()
    for sid, entry in enumerate(container.direntries):
        if entry is None and directory[128 * sid + 66] != olefile.STGTY_EMPTY:
            raise ValueError(UNSUPPORTED)
    directory_chain = sector_chain(container, container.first_dir_sector, len(directory))
    word_start = container.direntries[container._find("WordDocument")].isectStart
    table_start = container.direntries[container._find(table_name)].isectStart
    word_chain = sector_chain(container, word_start, word_size)
    table_chain = sector_chain(container, table_start, table_size)
    allocated = (*fat, *directory_chain, *word_chain, *table_chain)
    owners = set(allocated)
    in_use = {sector for sector, link in enumerate(container.fat) if link != olefile.FREESECT}
    if len(owners) != len(allocated) or owners != in_use:
        raise ValueError(UNSUPPORTED)
    return word_chain


def read_piece(data):
    """Qualify the source and locate its single plain-text piece."""
    if len(data) > 256 * 1024 or len(data) % 512:
        raise ValueError(UNSUPPORTED)
    try:
        validate_doc(data, exported=True)
        with olefile.OleFileIO(BytesIO(data), raise_defects=olefile.DEFECT_INCORRECT) as container:
            word = container.openstream("WordDocument").read()
            if container.sectorsize != 512 or len(word) < 4096 or len(word) % 512:
                raise ValueError(UNSUPPORTED)
            flags = unpack_from("<H", word, 10)[0]
            table_name = "1Table" if flags & 0x0200 else "0Table"
            if sorted(container.listdir(storages=True)) != sorted([["WordDocument"], [table_name]]):
                raise ValueError(UNSUPPORTED)
            table = container.openstream(table_name).read()
            if len(table) < 4096 or len(table) % 512:
                raise ValueError(UNSUPPORTED)
            sectors = body_sectors(data, container, table_name, len(word), len(table))
        offset, text = plain_piece(word, table, flags)
        return BodyPiece(word, table, offset, text, sectors)
    except (OSError, UnicodeError) as error:
        raise ValueError(UNSUPPORTED) from error


def plain_piece(word, table, flags):
    # Word 97 FIB only. Other stories, DOP, CHPX, PAPX, bookmarks, and
    # field/annotation tables are excluded by the fixed FIB and pair checks.
    if (unpack_from("<H", word, 2)[0] != 0x00C1 or flags & ~0x1204
            or unpack_from("<H", word, 32)[0] != 14
            or unpack_from("<H", word, 62)[0] != 22
            or unpack_from("<H", word, 152)[0] != 93
            or any(word[80:108]) or any(word[898:900])):
        raise ValueError(UNSUPPORTED)
    clx = 154 + 33 * 8
    if any(word[154:clx]) or any(word[clx + 8:898]):
        raise ValueError(UNSUPPORTED)
    fc, size = unpack_from("<II", word, clx)
    if size != 21 or fc + size > len(table):
        raise ValueError(UNSUPPORTED)
    marker, plc_size, first_cp, last_cp, pcd_flags, start, prm = unpack_from("<BIIIHIH", table, fc)
    body_length = unpack_from("<I", word, 76)[0]
    stop = start + 2 * body_length
    used = unpack_from("<I", word, 64)[0]
    if ((marker, plc_size, first_cp, last_cp, pcd_flags, prm) != (2, 16, 0, body_length, 0, 0)
            or start < 900 or start % 2 or not stop <= used <= len(word)
            or unpack_from("<II", word, 24) != (start, stop)):
        raise ValueError(UNSUPPORTED)
    raw = word[start:stop].decode("utf-16le")
    if not re.fullmatch(r"[\x20-\x7e가-힣\r]+\r", raw) or not raw.strip():
        raise ValueError(UNSUPPORTED)
    return start, raw[:-1].replace("\r", "\n")


def eligible(data, body):
    try:
        return bool(re.search(r"[A-Za-z0-9]", body)) and read_piece(data).text == body
    except ValueError:
        return False


def changed_span(before, after):
    if not isinstance(after, str) or len(before) != len(after) or before == after:
        raise ValueError(SUBSTITUTION)
    start = next(i for i, (old, new) in enumerate(zip(before, after)) if old != new)
    stop = len(before)
    while before[stop - 1] == after[stop - 1]:
        stop -= 1
    if not all(re.fullmatch(r"[A-Za-z0-9]+", text[start:stop]) for text in (before, after)):
        raise ValueError(SUBSTITUTION)
    return start, stop


def replace(data, body):
    source = read_piece(data)
    try:
        if read_body(data) != source.text:
            raise ValueError(UNSUPPORTED)
        start, stop = changed_span(source.text, body)
        first, last = source.offset + 2 * start, source.offset + 2 * stop
        replacement = body[start:stop].encode("utf-16le")
        updated_word = source.word[:first] + replacement + source.word[last:]
        output = BytesIO(data)
        with olefile.OleFileIO(output, write_mode=True, raise_defects=olefile.DEFECT_INCORRECT) as container:
            container.write_stream("WordDocument", updated_word)
        binary = output.getvalue()
        # Map the approved stream range through the FAT and compare the entire
        # compound file, including its directory, allocation tables and padding.
        expected = bytearray(data)
        for index, octet in enumerate(replacement, first):
            sector_index, within_sector = divmod(index, 512)
            offset = (1 + source.sectors[sector_index]) * 512 + within_sector
            expected[offset] = octet
        if (binary != expected
                or read_piece(binary) != BodyPiece(updated_word, source.table, source.offset, body, source.sectors)
                or read_body(binary) != body):
            raise ValueError("DOC의 편집 범위와 바이너리 구조를 확인할 수 없습니다.")
        return binary
    except OSError as error:
        raise ValueError(UNSUPPORTED) from error
