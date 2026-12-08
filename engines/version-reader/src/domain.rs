//! Storage integrity rules shared with the Python reader: object codecs, delta replay and
//! verification messages. In-memory computation only; no database, file, process or network use.

use flate2::{Decompress, FlushDecompress, Status};
use sha2::{Digest, Sha256};

pub const MAX_DEPTH: i64 = 6;
pub const MAX_RANGES: usize = 2048;
pub const OP_SIZE: usize = 8;
pub const LITERAL: u32 = u32::MAX;
pub const MAX_OBJECT_SIZE: i64 = 100 * 1024 * 1024;

pub const VERIFY: &str = "문서 버전의 크기 또는 SHA-256이 일치하지 않습니다.";
pub const REFERENCE: &str = "버전의 저장 객체 참조가 올바르지 않습니다.";
pub const MISSING_OBJECT: &str = "버전에 연결된 저장 객체를 찾을 수 없습니다.";
pub const OBJECT_SIZE: &str = "저장 객체의 크기 또는 데이터가 올바르지 않습니다.";
pub const LINK: &str = "저장된 변경분의 연결 정보가 올바르지 않습니다.";
pub const UNSUPPORTED: &str = "지원되지 않는 저장 객체입니다.";
pub const COMPRESSED: &str = "저장된 문서의 압축 데이터가 손상되었습니다.";
pub const INFLATED_SIZE: &str = "저장된 압축 데이터의 크기가 올바르지 않습니다.";
pub const COMMANDS: &str = "저장된 변경분의 명령이 올바르지 않습니다.";
pub const LENGTH: &str = "저장된 변경분의 길이가 올바르지 않습니다.";
pub const TRUNCATED: &str = "저장된 변경분의 데이터가 잘렸습니다.";
pub const RANGE: &str = "저장된 변경분의 기준 범위가 올바르지 않습니다.";
pub const RESTORE: &str = "저장된 변경분을 복원할 수 없습니다.";

#[derive(Debug, PartialEq)]
pub enum Failure {
    Missing,
    Corrupt(&'static str),
    Unavailable(String),
}

pub fn corrupt<T>(message: &'static str) -> Result<T, Failure> {
    Err(Failure::Corrupt(message))
}

/// The content columns of one version row, as stored.
#[derive(Clone, Debug, Default)]
pub struct VersionRecord {
    pub size: Option<i64>,
    pub sha256: Option<String>,
    /// `None`: no object reference. `Some(None)`: a reference that is not valid text.
    pub reference: Option<Option<String>>,
    pub legacy: Option<Vec<u8>>,
}

/// One `version_objects` row, as stored.
#[derive(Clone, Debug, Default)]
pub struct ObjectRecord {
    pub size: Option<i64>,
    pub codec: Option<String>,
    pub base: Option<String>,
    pub depth: Option<i64>,
    pub payload: Option<Vec<u8>>,
}

/// One history cell. Adapters reject blobs, non-UTF-8 text and non-finite reals.
#[derive(Clone, Debug, PartialEq)]
pub enum Cell {
    Null,
    Integer(i64),
    Real(f64),
    Text(String),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Table {
    pub columns: Vec<String>,
    pub rows: Vec<Vec<Cell>>,
}

pub fn hex_sha256(data: &[u8]) -> String {
    Sha256::digest(data).iter().map(|byte| format!("{byte:02x}")).collect()
}

/// `version_objects.verify`: a non-integer size or non-text hash never matches.
pub fn verify(data: &[u8], size: Option<i64>, sha256: Option<&str>) -> Result<(), Failure> {
    let size_matches = size.is_some_and(|size| usize::try_from(size).is_ok_and(|size| size == data.len()));
    if !size_matches || sha256 != Some(hex_sha256(data).as_str()) {
        return corrupt(VERIFY);
    }
    Ok(())
}

/// `version_objects.inflated`: at most `limit` bytes, one complete zlib stream, no trailing input.
pub fn inflated(payload: &[u8], limit: usize) -> Result<Vec<u8>, Failure> {
    let mut stream = Decompress::new(true);
    let mut output = Vec::with_capacity(limit.saturating_add(1));
    loop {
        let consumed = stream.total_in() as usize;
        let produced = output.len();
        let status = stream
            .decompress_vec(&payload[consumed..], &mut output, FlushDecompress::None)
            .map_err(|_| Failure::Corrupt(COMPRESSED))?;
        if status == Status::StreamEnd {
            break;
        }
        if output.len() > limit || (stream.total_in() as usize == consumed && output.len() == produced) {
            return corrupt(INFLATED_SIZE);
        }
    }
    if output.len() > limit || stream.total_in() as usize != payload.len() {
        return corrupt(INFLATED_SIZE);
    }
    Ok(output)
}

/// `version_objects.apply_delta`, including its check order.
pub fn apply_delta(base: &[u8], payload: &[u8], size: usize) -> Result<Vec<u8>, Failure> {
    let commands = inflated(payload, size + OP_SIZE * (2 * MAX_RANGES + 1))?;
    let mut result = Vec::with_capacity(size);
    let mut offset = 0;
    let mut count = 0;
    while offset < commands.len() {
        count += 1;
        if count > 2 * MAX_RANGES + 1 || offset + OP_SIZE > commands.len() {
            return corrupt(COMMANDS);
        }
        let source = u32::from_be_bytes(commands[offset..offset + 4].try_into().expect("four bytes"));
        let length = u32::from_be_bytes(commands[offset + 4..offset + 8].try_into().expect("four bytes")) as usize;
        offset += OP_SIZE;
        if length == 0 || result.len() + length > size {
            return corrupt(LENGTH);
        }
        if source == LITERAL {
            if offset + length > commands.len() {
                return corrupt(TRUNCATED);
            }
            result.extend_from_slice(&commands[offset..offset + length]);
            offset += length;
        } else {
            let source = source as usize;
            if source + length > base.len() {
                return corrupt(RANGE);
            }
            result.extend_from_slice(&base[source..source + length]);
        }
    }
    if result.len() != size {
        return corrupt(RESTORE);
    }
    Ok(result)
}

/// zlib level 3, the Python snapshot codec. Builds stored payloads for unit and contract tests.
#[cfg(test)]
pub fn deflate(data: &[u8]) -> Vec<u8> {
    use std::io::Write;
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::new(3));
    encoder.write_all(data).expect("in-memory write");
    encoder.finish().expect("in-memory write")
}

/// One copy or literal command of a stored delta.
#[cfg(test)]
pub fn delta_command(source: u32, length: u32) -> [u8; OP_SIZE] {
    let mut command = [0; OP_SIZE];
    command[..4].copy_from_slice(&source.to_be_bytes());
    command[4..].copy_from_slice(&length.to_be_bytes());
    command
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delta_and_inflate_errors_match_python_messages() {
        assert_eq!(inflated(b"", 4), Err(Failure::Corrupt(INFLATED_SIZE)));
        assert_eq!(inflated(b"not zlib", 4), Err(Failure::Corrupt(COMPRESSED)));
        let mut zero_length = Vec::new();
        zero_length.extend_from_slice(&delta_command(0, 4));
        zero_length.extend_from_slice(&delta_command(0, 0));
        assert_eq!(apply_delta(b"abcd", &deflate(&zero_length), 4), Err(Failure::Corrupt(LENGTH)));
    }

    #[test]
    fn delta_copies_and_literals_restore_the_target() {
        let mut commands = Vec::new();
        commands.extend_from_slice(&delta_command(0, 5));
        commands.extend_from_slice(&delta_command(LITERAL, 1));
        commands.push(b'!');
        assert_eq!(apply_delta(b"hello world", &deflate(&commands), 6), Ok(b"hello!".to_vec()));
        assert_eq!(apply_delta(b"hi", &deflate(&commands), 6), Err(Failure::Corrupt(RANGE)));
        assert_eq!(apply_delta(b"hello world", &deflate(&commands), 7), Err(Failure::Corrupt(RESTORE)));
    }

    #[test]
    fn verify_requires_integer_size_and_hash() {
        let digest = hex_sha256(b"abc");
        assert!(verify(b"abc", Some(3), Some(&digest)).is_ok());
        assert_eq!(verify(b"abc", None, Some(&digest)), Err(Failure::Corrupt(VERIFY)));
        assert_eq!(verify(b"abc", Some(3), None), Err(Failure::Corrupt(VERIFY)));
    }
}
