"""Inspect unstripped native product test artifacts before running them."""

import argparse
from pathlib import Path
import re
import subprocess
import sys

ENGINE_SYMBOL = re.compile(r"(?<![\w:])(?:__imp_)?_?(?:(?:sqlite3|rhwp)_\w+|(?:rhwp|rusqlite|libsqlite3_sys)::)")
ENGINE_LIBRARY = re.compile(r"(?i)\b(?:lib)?(?:sqlite3|rhwp(?:[_-][\w-]+)?)"
                            r"(?:\.\d+)*\.(?:dylib|so|dll|lib)\b")
ENGINE_RUST_ARCHIVE = re.compile(r"(?i)\b(?:lib)?(?:rhwp(?:_\w+)?|libsqlite3_sys|rusqlite)-[\da-f]+\.rlib\b")


def reject_engine(lines, binary, pattern):
    for line in lines.splitlines():
        if pattern.search(line):
            raise RuntimeError(f"native product test links an external engine: {binary}: {line.strip()}")


def inspect(binary):
    # Inspect defined and undefined symbols. Keep local symbols so SQLite bundled
    # into the executable is caught even when nothing is exported by the binary.
    result = subprocess.run(["nm", "-C", str(binary)], capture_output=True, text=True, check=True)
    symbols = result.stdout
    if not symbols.strip():
        raise RuntimeError(f"native product test has no inspectable symbols: {binary}")
    reject_engine(symbols, binary, ENGINE_SYMBOL)

    # Link metadata also catches an engine listed only as a dynamic dependency.
    command = ["otool", "-L"] if sys.platform == "darwin" else ["objdump", "-p"]
    libraries = subprocess.run([*command, str(binary)], capture_output=True, text=True, check=True).stdout
    reject_engine(libraries, binary, ENGINE_LIBRARY)


def inspect_link_map(binary, link_map):
    # MSVC puts symbols in the PDB. Inspect a fresh linker map before starting the executable.
    entries = link_map.read_text(encoding="utf-8", errors="replace")
    if "Publics by Value" not in entries or "entry point at" not in entries:
        raise RuntimeError(f"native product test has no inspectable MSVC link map: {binary}")
    for pattern in (ENGINE_SYMBOL, ENGINE_LIBRARY, ENGINE_RUST_ARCHIVE):
        reject_engine(entries, binary, pattern)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    try:
        inspect(args.binary)
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Native product linkage checked: {args.binary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
