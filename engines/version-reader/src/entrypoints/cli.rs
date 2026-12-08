//! Command line: argument parsing, the SQLite adapter, stdout bytes and exit codes.

use std::ffi::OsString;
use std::io::{Read, Write};
use std::process::ExitCode;

use serde_json::{json, Value};

use crate::adapters::sqlite::{library_version, SqliteStore};
use crate::application;
use crate::domain::{Cell, Failure, Table, MAX_OBJECT_SIZE};

fn number(value: Option<&OsString>) -> Result<i64, Failure> {
    value
        .and_then(|value| value.to_str())
        .and_then(|value| value.parse().ok())
        .ok_or_else(|| Failure::Unavailable("invalid number argument".into()))
}

pub fn pack_snapshot(input: impl Read) -> Result<Vec<u8>, Failure> {
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::new(3));
    let count = std::io::copy(&mut input.take(MAX_OBJECT_SIZE as u64 + 1), &mut encoder)
        .map_err(|error| Failure::Unavailable(error.to_string()))?;
    if count > MAX_OBJECT_SIZE as u64 {
        return Err(Failure::Unavailable("snapshot exceeds the object size limit".into()));
    }
    encoder.finish().map_err(|error| Failure::Unavailable(error.to_string()))
}

fn cell_json(cell: Cell) -> Value {
    match cell {
        Cell::Null => Value::Null,
        Cell::Integer(number) => json!(number),
        // The adapter admits finite reals only.
        Cell::Real(number) => serde_json::Number::from_f64(number).map_or(Value::Null, Value::Number),
        Cell::Text(text) => Value::String(text),
    }
}

fn table_json(table: Table) -> Value {
    let rows: Vec<Value> =
        table.rows.into_iter().map(|row| Value::Array(row.into_iter().map(cell_json).collect())).collect();
    json!({"columns": table.columns, "rows": rows})
}

fn run(args: &[OsString]) -> Result<Vec<u8>, Failure> {
    let command = args.first().and_then(|value| value.to_str()).unwrap_or("");
    if command == "sqlite-version" && args.len() == 1 {
        return Ok(library_version().as_bytes().to_vec());
    }
    if command == "pack-snapshot" && args.len() == 1 {
        return pack_snapshot(std::io::stdin().lock());
    }
    if args.len() != 4 {
        return Err(Failure::Unavailable("usage".into()));
    }
    let store = SqliteStore::open(&args[1])?;
    store.begin()?;
    let result = match command {
        "content" => application::content(&store, number(args.get(2))?, number(args.get(3))?),
        "history" => {
            let head = match args[3].to_str() {
                Some("null") => None,
                _ => Some(number(args.get(3))?),
            };
            application::history(&store, number(args.get(2))?, head)
                .map(|table| table_json(table).to_string().into_bytes())
        }
        _ => Err(Failure::Unavailable("unknown command".into())),
    };
    store.rollback();
    result
}

pub fn main() -> ExitCode {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    match run(&args) {
        Ok(bytes) => {
            let mut stdout = std::io::stdout().lock();
            if stdout.write_all(&bytes).and_then(|_| stdout.flush()).is_err() {
                return ExitCode::from(2);
            }
            ExitCode::SUCCESS
        }
        Err(Failure::Missing) => ExitCode::from(3),
        Err(Failure::Corrupt(message)) => {
            eprint!("{message}");
            ExitCode::from(4)
        }
        Err(Failure::Unavailable(message)) => {
            eprint!("{message}");
            ExitCode::from(2)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::domain::inflated;

    #[test]
    fn snapshot_is_readable_by_the_existing_inflater() {
        for data in [b"".as_slice(), b"a synthetic document"] {
            let Ok(packed) = pack_snapshot(data) else {
                panic!("snapshot compression failed");
            };
            let Ok(restored) = inflated(&packed, data.len()) else {
                panic!("snapshot inflation failed");
            };
            assert_eq!(restored, data);
        }
    }

    #[test]
    fn history_json_matches_the_python_shape() {
        let table = Table {
            columns: vec!["id".into(), "label".into(), "ratio".into(), "note".into()],
            rows: vec![vec![Cell::Integer(1), Cell::Text("v1".into()), Cell::Real(0.5), Cell::Null]],
        };
        assert_eq!(table_json(table).to_string(), r#"{"columns":["id","label","ratio","note"],"rows":[[1,"v1",0.5,null]]}"#);
    }
}
