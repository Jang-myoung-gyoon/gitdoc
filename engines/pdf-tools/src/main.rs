use std::{env, io, process::ExitCode};

mod docx_layout;
mod pdf;

fn main() -> ExitCode {
    let command = env::args_os().nth(1);
    let result = match command.as_deref().and_then(|command| command.to_str()) {
        Some("--layout-docx") => docx_layout::run(),
        Some("--layout-sheet") => docx_layout::sheet::run(),
        _ => pdf::edit(env::args_os().skip(1), io::stdin().lock()),
    };
    match result {
        Ok(receipt) => {
            println!("{receipt}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
