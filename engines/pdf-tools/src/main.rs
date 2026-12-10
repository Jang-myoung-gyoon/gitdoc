use std::{env, io, process::ExitCode};

mod docx_layout;
mod pdf;

fn main() -> ExitCode {
    let result = if env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--layout-docx")) {
        docx_layout::run()
    } else {
        pdf::edit(env::args_os().skip(1), io::stdin().lock())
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
