//! Private, single-document worker. stdout is exclusively the framed protocol.
mod adapters;
mod application;
mod ports;
mod size_ranges;

use adapters::{DOCUMENT, Outcome, Worker, integer};
use serde_json::Value;
use std::{
    io::{self, BufRead, BufReader, BufWriter, Read, Write},
    path::PathBuf,
};

const GEOMETRY: usize = 8 * 1024 * 1024;

fn main() -> Outcome<()> {
    let paths: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
    let mut worker = Worker::new(paths);
    let mut input = BufReader::new(io::stdin().lock());
    let mut output = BufWriter::new(io::stdout().lock());
    loop {
        let mut line = Vec::new();
        if input
            .by_ref()
            .take(128 * 1024)
            .read_until(b'\n', &mut line)?
            == 0
        {
            return Ok(());
        }
        if line.last() != Some(&b'\n') {
            return Err("oversized command".into());
        }
        let request: Value = serde_json::from_slice(&line)?;
        let result = (|| {
            let source = if request["op"] == "open" {
                let length = usize::try_from(integer(&request, "length")?)?;
                if length == 0 || length > DOCUMENT {
                    return Err("document size limit".into());
                }
                let mut source = vec![0; length];
                input.read_exact(&mut source)?;
                Some(source)
            } else {
                None
            };
            worker.execute(&request, source)
        })();
        let (header, data, pixels) = match result {
            Ok((value, data, pixels)) => (serde_json::to_vec(&value)?, data, pixels),
            Err(error) => {
                writeln!(io::stderr(), "GitDoc native Hangul: {error}")?;
                // The caller can safely retry the legacy path with its last committed bytes.
                return Err(error);
            }
        };
        if header.len() > GEOMETRY {
            return Err("geometry size limit".into());
        }
        for length in [header.len(), data.len(), pixels.len()] {
            output.write_all(&(length as u32).to_le_bytes())?;
        }
        output.write_all(&header)?;
        output.write_all(&data)?;
        output.write_all(&pixels)?;
        output.flush()?;
    }
}
