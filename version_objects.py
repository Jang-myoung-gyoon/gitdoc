"""Content-addressed snapshots and bounded, lossless binary deltas."""

import hashlib
import io
import struct
import zlib
from zipfile import BadZipFile, ZipFile

MAX_DEPTH = 6
BLOCK = 64 * 1024
MIN_MATCH = 128
MAX_RANGES = 2048
OP = struct.Struct(">II")
LITERAL = 0xFFFFFFFF
MAX_OBJECT_SIZE = 100 * 1024 * 1024


class CorruptVersion(ValueError):
    """Stored version metadata or bytes failed integrity checks."""


def verify(data, size, sha256):
    if not isinstance(data, bytes) or len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise CorruptVersion("문서 버전의 크기 또는 SHA-256이 일치하지 않습니다.")


def initialize(db):
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS version_objects (
            sha256 TEXT PRIMARY KEY NOT NULL, size INTEGER NOT NULL CHECK(size >= 0),
            codec TEXT NOT NULL CHECK(codec IN ('raw', 'zlib', 'delta')),
            base_sha256 TEXT REFERENCES version_objects(sha256),
            depth INTEGER NOT NULL CHECK(depth BETWEEN 0 AND {MAX_DEPTH}),
            payload BLOB NOT NULL,
            CHECK((codec = 'delta' AND base_sha256 IS NOT NULL AND depth > 0) OR
                  (codec != 'delta' AND base_sha256 IS NULL AND depth = 0))
        )
    """)


def edge_match(left, right):
    size = min(len(left), len(right))
    for offset in range(0, size, BLOCK):
        end = min(size, offset + BLOCK)
        if left[offset:end] != right[offset:end]:
            return next(i for i in range(offset, end) if left[i] != right[i])
    return size


def zip_members(data):
    if not data.startswith(b"PK\x03\x04"):
        return {}
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_RANGES:
                return {}
            packed = {}
            for member in members:
                offset = member.header_offset
                if offset < 0 or data[offset:offset+4] != b"PK\x03\x04" or offset+30 > len(data):
                    return {}
                name, extra = struct.unpack_from("<HH", data, offset+26)
                start = offset+30+name+extra
                end = start+member.compress_size
                if end > len(data):
                    return {}
                if member.filename in packed:
                    return {}
                packed[member.filename] = (start, end, member.CRC, member.compress_type)
            return packed
    except (BadZipFile, UnicodeError, ValueError, OverflowError, NotImplementedError):
        return {}


def copy_ranges(base, data):
    left, right = memoryview(base), memoryview(data)
    prefix = edge_match(left, right)
    suffix = edge_match(left[prefix:][::-1], right[prefix:][::-1])
    ranges = [(0, 0, prefix), (len(right)-suffix, len(left)-suffix, suffix)]
    limit = min(len(left), len(right)) - suffix
    for offset in range(prefix, limit, BLOCK):
        end = min(limit, offset+BLOCK)
        if end-offset >= MIN_MATCH and left[offset:end] == right[offset:end]:
            ranges.append((offset, offset, end-offset))
    previous = zip_members(base)
    if previous:
        for name, (start, end, crc, method) in zip_members(data).items():
            if name not in previous:
                continue
            a, b, old_crc, old_method = previous[name]
            if ((end-start, crc, method) == (b-a, old_crc, old_method) and
                    end-start >= MIN_MATCH and left[a:b] == right[start:end]):
                ranges.append((start, a, end-start))
    # Longest match wins at a shared starting position; trim already-covered bytes.
    ranges = sorted(ranges, key=lambda row: (row[0], -row[2]))
    selected = []
    cursor = 0
    for offset, source, length in ranges:
        trim = max(0, cursor-offset)
        if length-trim < MIN_MATCH:
            continue
        offset, source, length = offset+trim, source+trim, length-trim
        if selected and offset == cursor and selected[-1][1]+selected[-1][2] == source:
            start, origin, old = selected[-1]
            selected[-1] = (start, origin, old+length)
        else:
            selected.append((offset, source, length))
        cursor = offset+length
        if len(selected) >= MAX_RANGES:
            break
    return selected


def encode_delta(base, data):
    matches = copy_ranges(base, data)
    if not matches:
        return None
    stream = zlib.compressobj(level=3)
    payload = bytearray()
    view = memoryview(data)
    cursor = 0
    for offset, source, length in matches:
        if offset > cursor:
            payload.extend(stream.compress(OP.pack(LITERAL, offset-cursor)))
            payload.extend(stream.compress(view[cursor:offset]))
        payload.extend(stream.compress(OP.pack(source, length)))
        cursor = offset+length
    if cursor < len(data):
        payload.extend(stream.compress(OP.pack(LITERAL, len(data)-cursor)))
        payload.extend(stream.compress(view[cursor:]))
    payload.extend(stream.flush())
    return bytes(payload)


def inflated(payload, limit):
    stream = zlib.decompressobj()
    result = stream.decompress(payload, limit+1)
    if len(result) > limit or not stream.eof or stream.unused_data:
        raise CorruptVersion("저장된 압축 데이터의 크기가 올바르지 않습니다.")
    return result


def apply_delta(base, payload, size):
    commands = memoryview(inflated(payload, size + OP.size*(2*MAX_RANGES+1)))
    base = memoryview(base)
    result = bytearray()
    offset = 0
    count = 0
    while offset < len(commands):
        count += 1
        if count > 2*MAX_RANGES+1 or offset+OP.size > len(commands):
            raise CorruptVersion("저장된 변경분의 명령이 올바르지 않습니다.")
        source, length = OP.unpack_from(commands, offset)
        offset += OP.size
        if not length or len(result)+length > size:
            raise CorruptVersion("저장된 변경분의 길이가 올바르지 않습니다.")
        if source == LITERAL:
            if offset+length > len(commands):
                raise CorruptVersion("저장된 변경분의 데이터가 잘렸습니다.")
            result.extend(commands[offset:offset+length])
            offset += length
        else:
            if source+length > len(base):
                raise CorruptVersion("저장된 변경분의 기준 범위가 올바르지 않습니다.")
            result.extend(base[source:source+length])
    if len(result) != size:
        raise CorruptVersion("저장된 변경분을 복원할 수 없습니다.")
    return bytes(result)


def read(db, sha256, *, expected_depth=None, expected_size=None):
    row = db.execute("SELECT size, codec, base_sha256, depth, payload FROM version_objects WHERE sha256 = ?",
                     (sha256,)).fetchone()
    if row is None:
        raise CorruptVersion("버전에 연결된 저장 객체를 찾을 수 없습니다.")
    size, codec, base, depth, payload = row
    if (type(size) is not int or not 0 <= size <= MAX_OBJECT_SIZE or
            expected_size is not None and size != expected_size or not isinstance(payload, bytes)):
        raise CorruptVersion("저장 객체의 크기 또는 데이터가 올바르지 않습니다.")
    if type(depth) is not int or not 0 <= depth <= MAX_DEPTH or (
            expected_depth is not None and depth != expected_depth):
        raise CorruptVersion("저장된 변경분의 연결 정보가 올바르지 않습니다.")
    try:
        if codec == "raw" and not depth and base is None:
            data = payload
        elif codec == "zlib" and not depth and base is None:
            data = inflated(payload, size)
        elif codec == "delta" and depth and base:
            data = apply_delta(read(db, base, expected_depth=depth-1), payload, size)
        else:
            raise CorruptVersion("지원되지 않는 저장 객체입니다.")
    except zlib.error as error:
        raise CorruptVersion("저장된 문서의 압축 데이터가 손상되었습니다.") from error
    verify(data, size, sha256)
    return data


def pack_snapshot(data, compress_snapshot):
    if compress_snapshot is not None:
        packed = compress_snapshot(data)
        # Treat bytes from an external encoder as untrusted before using them for storage.
        if packed is not None:
            try:
                if inflated(packed, len(data)) == data:
                    return packed
            except (CorruptVersion, zlib.error):
                pass
    return zlib.compress(data, level=3)


def put(db, data, sha256, base=None, *, compress_snapshot=None):
    verify(data, len(data), sha256)
    if len(data) > MAX_OBJECT_SIZE:
        raise ValueError("저장할 문서가 100MiB를 초과합니다.")
    if db.execute("SELECT 1 FROM version_objects WHERE sha256 = ?", (sha256,)).fetchone():
        if read(db, sha256, expected_size=len(data)) != data:
            raise CorruptVersion("SHA-256이 같은 기존 객체의 바이트가 일치하지 않습니다.")
        return sha256
    codec, parent, depth, payload = "raw", None, 0, data
    packed = pack_snapshot(data, compress_snapshot)
    if len(packed)+32 < len(payload):
        codec, payload = "zlib", packed
    if base and len(data) >= MIN_MATCH:
        candidate = db.execute("SELECT depth FROM version_objects WHERE sha256 = ?", (base,)).fetchone()
        if candidate is not None and candidate[0] < MAX_DEPTH:
            previous = read(db, base)
            delta = encode_delta(previous, data)
            # Small gains do not justify reading and verifying a chain on each restore.
            if delta is not None and len(payload)-len(delta) > max(96, len(payload)//20):
                if apply_delta(previous, delta, len(data)) != data:
                    raise CorruptVersion("변경분을 저장하기 전에 원본을 복원할 수 없습니다.")
                codec, parent, depth, payload = "delta", base, candidate[0]+1, delta
    db.execute("""
        INSERT INTO version_objects (sha256, size, codec, base_sha256, depth, payload)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (sha256, len(data), codec, parent, depth, payload))
    return sha256
