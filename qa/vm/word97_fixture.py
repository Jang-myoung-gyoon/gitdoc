"""Generate the small Word 97 documents used by the guest QA hook."""

from struct import pack, pack_into

END_OF_CHAIN = 0xFFFFFFFE
FREE_SECTOR = NO_STREAM = 0xFFFFFFFF
FAT_SECTOR = 0xFFFFFFFD
STREAM_SIZE = 4096
SECTOR_SIZE = 512
STREAM_SECTORS = STREAM_SIZE // SECTOR_SIZE


def directory_entry(name, kind, *, right=NO_STREAM, child=NO_STREAM, start=END_OF_CHAIN, size=0):
    encoded = (name + "\0").encode("utf-16-le")
    return (encoded.ljust(64, b"\0") + pack("<HBBIII", len(encoded), kind, 1, NO_STREAM, right, child)
            + bytes(36) + pack("<IQ", start, size))


def compound_doc(table, word):
    """Wrap two 4 KiB streams in a compound file with one directory sector and one FAT sector."""
    directory_sector = STREAM_SECTORS * 2
    fat_sector = directory_sector + 1
    header = bytes.fromhex("D0CF11E0A1B11AE1") + bytes(16) + pack(
        "<HHHHH6sIIIIIIIII", 0x3E, 3, 0xFFFE, 9, 6, bytes(6), 0, 1, directory_sector, 0,
        STREAM_SIZE, END_OF_CHAIN, 0, END_OF_CHAIN, 0,
    ) + pack("<109I", fat_sector, *([FREE_SECTOR] * 108))
    directory = (
        directory_entry("Root Entry", 5, child=1)
        + directory_entry("0Table", 2, right=2, start=0, size=STREAM_SIZE)
        + directory_entry("WordDocument", 2, start=STREAM_SECTORS, size=STREAM_SIZE)
    ).ljust(SECTOR_SIZE, b"\0")
    fat = [*range(1, STREAM_SECTORS), END_OF_CHAIN,
           *range(STREAM_SECTORS + 1, directory_sector), END_OF_CHAIN, END_OF_CHAIN, FAT_SECTOR]
    fat.extend([FREE_SECTOR] * (SECTOR_SIZE // 4 - len(fat)))
    return header + table.ljust(STREAM_SIZE, b"\0") + word + directory + pack("<128I", *fat)


def synthetic_doc(paragraphs, *, damaged=False):
    body = ("\r".join(paragraphs) + "\r").encode("utf-16-le")
    body_offset = 1024
    body_end = body_offset + len(body)
    if body_end > STREAM_SIZE:
        raise ValueError("Synthetic DOC body does not fit in the fixture stream")
    character_count = len(body) // 2
    word = bytearray(STREAM_SIZE)
    pack_into("<HH", word, 0, 0xA5EC, 0x00C1)  # Word 97 FIB signature and version
    pack_into("<II", word, 24, body_offset, body_end)
    pack_into("<H", word, 32, 14)  # FibRgW word count
    pack_into("<H", word, 62, 22)  # FibRgLw count
    pack_into("<I", word, 64, STREAM_SIZE)
    pack_into("<I", word, 76, character_count)  # Main story character count
    pack_into("<H", word, 152, 93)  # FibRgFcLcb count
    piece_table = pack("<IIHIH", 0, character_count, 0, body_offset, 0)
    clx = pack("<BI", 0xFF if damaged else 0x02, len(piece_table)) + piece_table
    pack_into("<II", word, 154 + 33 * 8, 0, len(clx))  # fcClx/lcbClx
    word[body_offset:body_end] = body
    return compound_doc(clx, bytes(word))
