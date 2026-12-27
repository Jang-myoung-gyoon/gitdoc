#!/bin/sh
# Run the developed text preservation checks in fresh synthetic workspaces.
set -eu
cd "$(dirname "$0")/.."
suite=${1:-all}
case "$suite" in
    all|engine-hangul|engine-canvas|engine-office|engine-word-render|docx-rust|engine-docx-rust-canvas|engine-pptx-render|engine-pdf|native|widget-rgb|widget-size|hwp|hwpx|doc|docx|pptx) ;;
    *) printf '%s\n' "Usage: $0 [all|engine-hangul|engine-canvas|engine-office|engine-word-render|docx-rust|engine-docx-rust-canvas|engine-pptx-render|engine-pdf|native|widget-rgb|widget-size|hwp|hwpx|doc|docx|pptx]" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
    printf '%s\n' 'Specify one suite per invocation.' >&2
    exit 2
fi
commit=$(git rev-parse HEAD)
if [ -n "${DOCVERS_QA_EXPECTED_SHA:-}" ]; then
    if [ "$commit" != "$DOCVERS_QA_EXPECTED_SHA" ] ||
        ! git diff --quiet HEAD -- || [ -n "$(git ls-files --others --exclude-standard)" ]; then
        printf '%s\n' "Expected a clean checkout of $DOCVERS_QA_EXPECTED_SHA; HEAD is $commit." >&2
        exit 2
    fi
fi
mkdir -p .build
qa=$(mktemp -d "$PWD/.build/text-pixels.XXXXXXXX")
printf 'Evidence directory: %s\n' "$qa"
printf '%s\n' "$commit" > "$qa/commit.txt"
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
native_product() {
    "$DOCVERS_PYTHON" -B -m qa.engine_contracts.native_product_tests \
        --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop -- "$@"
}

native_engine() {
    cargo test --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-desktop "$@"
}

python_test() {
    pattern=$1
    shift
    label=${DOCVERS_PIXEL_TEST_LABEL:-$pattern}
    run "$label" "$DOCVERS_PYTHON" -B -m qa.engine_contracts.product_tests \
        --evidence "$qa/$label-engine-audit.json" -- discover -s tests -p "$pattern.py" -v "$@"
}

canvas() {
    format=$1
    if [ "$(uname -s)" != Darwin ]; then
        printf '%s\n' "$format canvas RGB cases require macOS CGL." | tee "$qa/$format.log"
        failed=1
        return
    fi
    case "$format" in
        hwp|hwpx) test_name=actual_hangul_font_picker_preserves_the_selection_and_font_through_enter ;;
        *) test_name=actual_office_line_breaks_keep_font_pixels ;;
    esac
    mkdir "$qa/$format"
    DOCVERS_DB="$qa/$format/synthetic.sqlite3" DOCVERS_QA_FORMAT="$format" \
        run "$format" native_engine "$test_name" -- --ignored --nocapture
    case "$format" in
        hwp|hwpx)
            mkdir "$qa/$format-effects"
            DOCVERS_DB="$qa/$format-effects/synthetic.sqlite3" DOCVERS_QA_FORMAT="$format" \
                run "$format-effects" native_engine actual_hangul_size_preserves_mixed_effects -- --ignored --nocapture ;;
    esac
    if [ "$format" = docx ]; then
        mkdir "$qa/docx-breaks"
        DOCVERS_DB="$qa/docx-breaks/synthetic.sqlite3" \
            run docx-breaks native_engine native_docx_enter_and_shift_enter_save_and_reopen -- --ignored --nocapture
    fi
}

case "$suite" in
    all|native)
        run control native_product text_pixel_qa --nocapture
        run line-end native_product line_end_enter_moves_the_caret --nocapture
        run automatic-wrap native_product automatic_wrap_does_not_insert --nocapture ;;
esac
case "$suite" in
    all|widget-rgb)
        if [ "$(uname -s)" = Darwin ]; then
            run widget-rgb native_product line_end_enter_preserves_protected_widget_rgb --nocapture
        else
            printf '%s\n' 'Widget RGB cases require macOS CGL.' | tee "$qa/widget-rgb.log"
            failed=1
        fi ;;
esac
case "$suite" in
    all|widget-size)
        if [ "$(uname -s)" = Darwin ]; then
            run hangul-later-line-size native_product hangul_later_line_size_keeps_the_original_page_raster --nocapture
            run widget-other-line-size native_product other_line_size_preserves_protected_widget_rgb --nocapture
            run widget-same-line-size native_product same_line_size_preserves_protected_widget_rgb --include-ignored --nocapture
        else
            printf '%s\n' 'Widget RGB cases require macOS CGL.' | tee "$qa/widget-size.log"
            failed=1
        fi ;;
esac
case "$suite" in
    all) python_test test_hangul_text_edit_preservation ;;
    engine-hangul)
        run hangul-rendered-text "$DOCVERS_PYTHON" -B -m unittest \
            qa.engine_contracts.hangul_regressions.test_hangul_rendered_text -v
        run hangul-table-cell-pixels "$DOCVERS_PYTHON" -B -m unittest discover -s qa/engine_contracts/hangul_regressions \
            -p test_hangul_table_cells.py -k test_edit_exact_cell_save_and_reopen_both_formats -v ;;
esac
case "$suite" in
    all|engine-office)
        python_test test_office_text_edit_data_preservation
        python_test test_office_text_edit_style_ranges ;;
esac
case "$suite" in
    all|engine-word-render)
        DOCVERS_PIXEL_TEST_LABEL=word-render DOCVERS_QA_RENDER_WORD=1 python_test test_office_text_edit_style_ranges -k '*WordRangePreservationTests.*rendered_and_reopened' -v ;;
esac
case "$suite" in
    docx-rust|engine-docx-rust-canvas)
        # Keep helper discovery and cache data in this synthetic workspace.
        if [ -z "${DOCVERS_DOCX_LAYOUT:-}" ]; then
            target="${CARGO_TARGET_DIR:-$PWD/apps/desktop/native/target}"
            run docx-rust-build cargo build --locked --manifest-path apps/desktop/native/Cargo.toml --bin gitdoc-pdf
            case "$(uname -s)" in
                MINGW*|MSYS*|CYGWIN*) suffix=.exe ;;
                *) suffix= ;;
            esac
            DOCVERS_DOCX_LAYOUT="$target/debug/gitdoc-pdf$suffix"
            export DOCVERS_DOCX_LAYOUT
        fi
        [ -x "$DOCVERS_DOCX_LAYOUT" ] || exit 1
        if [ "$suite" = docx-rust ]; then
            GITDOC_DOCX_RUST_EVIDENCE="$qa" python_test test_docx_rust_layout
        elif [ "$(uname -s)" = Darwin ]; then
            mkdir "$qa/docx-native"
            sentinel="$qa/docx-native/soffice"
            cat > "$sentinel" <<'EOF'
#!/bin/sh
printf '%s\n' called >> "$(dirname "$0")/soffice.log"
exit 67
EOF
            chmod 700 "$sentinel"
            DOCVERS_DB="$qa/docx-native/synthetic.sqlite3" DOCVERS_SOFFICE="$sentinel" \
                GITDOC_RENDER_TRACE="$qa/docx-native/trace.jsonl" run docx-rust-native native_engine native_rust_docx_input_drag_and_reopen_without_office -- --ignored --nocapture
        else
            printf '%s\n' 'Native DOCX canvas requires macOS CGL.' | tee "$qa/docx-rust-native.log"
            failed=1
        fi ;;
esac
case "$suite" in
    all|engine-pptx-render)
        DOCVERS_PIXEL_TEST_LABEL=pptx-render DOCVERS_QA_RENDER_PPTX=1 python_test test_office_text_edit_style_ranges -k rendered_and_reopened -v ;;
esac
case "$suite" in
    all|engine-pdf) python_test test_pdf_text_edit_preservation ;;
esac
case "$suite" in
    engine-canvas) for format in hwp hwpx doc docx pptx; do canvas "$format"; done ;;
    hwp|hwpx|doc|docx|pptx) canvas "$suite" ;;
esac
exit "$failed"
