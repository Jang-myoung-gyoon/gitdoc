#!/bin/sh
# Run the developed text preservation checks in fresh synthetic workspaces.
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
qa=$(mktemp -d "$PWD/.build/text-pixels.XXXXXXXX")
printf 'Evidence directory: %s\n' "$qa"
git rev-parse HEAD > "$qa/commit.txt"
git status --porcelain > "$qa/worktree.txt"
uname -sm > "$qa/platform.txt"
export PYTHONDONTWRITEBYTECODE=1
if [ -z "${DOCVERS_PYTHON:-}" ]; then
    if [ -x .venv/bin/python ]; then
        DOCVERS_PYTHON="$PWD/.venv/bin/python"
    else
        DOCVERS_PYTHON=python3
    fi
    export DOCVERS_PYTHON
fi
export DOCVERS_DB="$qa/unused.sqlite3"
export DOCVERS_QA_ARTIFACTS="$qa"

failed=0
run() {
    label=$1
    shift
    if ! "$@" > "$qa/$label.log" 2>&1; then
        failed=1
    fi
    cat "$qa/$label.log"
}
native() {
    cargo test --locked --manifest-path desktop/native/Cargo.toml --bin gitdoc-desktop "$@"
}

run control native text_pixel_qa -- --nocapture
run line-end native line_end_enter -- --nocapture
run persistence "$DOCVERS_PYTHON" -m unittest discover -s tests -p 'test_text_edit_*.py' -v
if [ "$(uname -s)" = Darwin ]; then
    mkdir "$qa/hangul" "$qa/office"
    DOCVERS_DB="$qa/hangul/synthetic.sqlite3" run hangul native \
        actual_hangul_font_picker_preserves_the_selection_and_font_through_enter -- --ignored --nocapture
    DOCVERS_DB="$qa/office/synthetic.sqlite3" run office native \
        actual_office_line_breaks_keep_font_pixels -- --ignored --nocapture
else
    printf '%s\n' 'Canvas RGB cases require macOS CGL and were not run.' | tee "$qa/canvas.log"
fi
exit "$failed"
