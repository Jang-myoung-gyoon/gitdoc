#!/bin/sh
# Compile this private binary in a copy of the pinned rhwp Cargo workspace.
set -eu
if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo "usage: $0 /path/to/rhwp-v0.9.0-source /path/to/gitdoc-hangul-native [/absolute/path/to/Skia-archive]" >&2
    exit 2
fi
here=$(cd "$(dirname "$0")" && pwd)
source=$(cd "$1" && pwd)
output=$2
grep -qx 'version = "0.9.0"' "$source/Cargo.toml"
stage=$(mktemp -d "${TMPDIR:-/tmp}/gitdoc-rhwp-build.XXXXXX")
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/source"
tar --exclude ./target --exclude ./.git -C "$source" -cf "$stage/source.tar" .
tar -C "$stage/source" -xf "$stage/source.tar"
rm "$stage/source.tar"
cp "$here/src/main.rs" "$stage/source/src/bin/gitdoc-hangul-native.rs"
cp "$here/src/draft.rs" "$stage/source/src/bin/draft.rs"
cp "$here/src/font_catalog.rs" "$stage/source/src/bin/font_catalog.rs"
cp "$here/src/body_insert.rs" "$stage/source/src/bin/body_insert.rs"
python3 - "$stage/source" "$here/editor-geometry.rs" <<'PY'
from pathlib import Path
import sys

workspace = Path(sys.argv[1])
path = workspace / "src/document_core/queries/rendering.rs"
source = path.read_text()
marker = "    pub fn build_page_layer_tree("
if "pub fn editor_page_geometry(" not in source:
    assert source.count(marker) == 1, "rhwp page tree API differs from v0.9.0"
    i = source.rindex("    ///", 0, source.index(marker))
    path.write_text(source[:i] + Path(sys.argv[2]).read_text() + "\n" + source[i:])
with (workspace / "Cargo.toml").open("a") as manifest:
    manifest.write('\n[[bin]]\nname = "gitdoc-hangul-native"\npath = "src/bin/gitdoc-hangul-native.rs"\n')
path = workspace / "src/document_core/queries/changed_pages.rs"
source = path.read_text()
marker = "        self.paginate_if_needed();\n        let mut index:"
assert source.count(marker) == 1, "rhwp paragraph coverage API differs from v0.9.0"
source = source.replace(marker, """        self.paginate_if_needed();
        self.editor_cached_pages_covering_paragraphs(targets)
    }

    /// Read current placements without flushing layout after a flow-stable edit.
    pub fn editor_cached_pages_covering_paragraphs(&self, targets: &[(usize, usize)]) -> Option<Vec<u32>> {
        let mut index:""")
path.write_text(source)
path = workspace / "src/document_core/commands/text_editing.rs"
source = path.read_text()
start = source.index("    pub fn replace_body_text_local_native(")
end = source.index("    fn caret_utf16_at(", start)
prefix, local, suffix = source[:start], source[start:end], source[end:]
old = "        self.recompose_paragraph(section_idx, para_idx);\n\n        let flow_after"
assert local.count(old) == 1, "rhwp local text edit differs from v0.9.0"
local = local.replace(old, "        let flow_after")
old = "        let flow_changed = flow_before != flow_after || cell_grid_section;\n        if self.batch_mode {"
assert local.count(old) == 1, "rhwp local flow check differs from v0.9.0"
local = local.replace(old, """        let flow_changed = flow_before != flow_after || cell_grid_section;
        let layout_reused = !self.batch_mode && !flow_changed && flow_before.0 == 1
            && self.editor_keep_body_placement(section_idx, para_idx);
        if !layout_reused {
            self.recompose_paragraph(section_idx, para_idx);
        }
        if self.batch_mode {""")
old = "        } else {\n            self.refresh_render_normalized_body_paragraph_after_edit(section_idx, para_idx);\n        }"
assert local.count(old) == 1, "rhwp local render refresh differs from v0.9.0"
local = local.replace(old, "        } else if !layout_reused {\n            self.paginate();\n        }")
old = r'\"charOffset\":{},\"documentPaginationPending\":{},\"flowChanged\":{}",'
assert local.count(old) == 1
local = local.replace(old, r'\"charOffset\":{},\"documentPaginationPending\":{},\"flowChanged\":{},\"layoutReused\":{}",')
local = local.replace("            flow_changed\n", "            flow_changed,\n            layout_reused\n")
path.write_text(prefix + local + suffix)
path = workspace / "src/renderer/composer/line_breaking.rs"
source = path.read_text()
start = source.index("pub(crate) fn recalculate_section_vpos(")
end = source.index("pub(crate) fn paragraph_flow_end(", start)
prefix, local, suffix = source[:start], source[start:end], source[end:]
old = """        if !para_modified {
            in_start_run = false;
        }
"""
assert local.count(old) == 1, "rhwp vpos carry differs from v0.9.0"
local = local.replace(old, """        if !para_modified {
            in_start_run = false;
            // With no further modified range, the zero carry at this boundary
            // cannot move later stored rows, even across a reset or empty row.
            if ignore_reset_range.is_none() && delta == 0 {
                break;
            }
        }
""")
path.write_text(prefix + local + suffix)
path = workspace / "src/document_core/commands/formatting.rs"
source = path.read_text()
start = source.index("    pub fn apply_char_format_native(")
end = source.index("    ///", start)
prefix, local, suffix = source[:start], source[start:end], source[end:]
old = """    ) -> Result<String, HwpError> {
"""
assert local.count(old) == 1, "rhwp format entry point differs from v0.9.0"
local = local.replace(old, """    ) -> Result<String, HwpError> {
        self.apply_body_format_with_layout(sec_idx, para_idx, start_offset, end_offset, props_json, false)?;
        Ok("{\\"ok\\":true}".to_string())
    }

    pub fn editor_apply_body_metrics(
        &mut self,
        sec_idx: usize, para_idx: usize, start_offset: usize, end_offset: usize, props_json: &str,
    ) -> Result<bool, HwpError> {
        self.apply_body_format_with_layout(sec_idx, para_idx, start_offset, end_offset, props_json, true)
    }

    fn apply_body_format_with_layout(
        &mut self,
        sec_idx: usize, para_idx: usize, start_offset: usize, end_offset: usize, props_json: &str,
        reuse_unchanged_rows: bool,
    ) -> Result<bool, HwpError> {
""")
old = """        let stored_end = paragraph_flow_end"""
assert local.count(old) == 1
local = local.replace(old, """        let old_rows = (reuse_unchanged_rows && !self.batch_mode)
            .then(|| self.document.sections[sec_idx].paragraphs[para_idx].line_segs.clone());
        let mut reused = false;
        let stored_end = paragraph_flow_end""")
old = """            let hwp3 = self.document.layout_profile().hwp3_layout();"""
assert local.count(old) == 1
local = local.replace(old, """            // A byte-for-byte identical row model proves that this edit did
            // not change the input to pagination at any row boundary.
            if old_rows.as_ref().is_some_and(|rows| !rows.is_empty()
                && *rows == self.document.sections[sec_idx].paragraphs[para_idx].line_segs)
                && self.document.sections[sec_idx].section_def.cell_grid().is_none()
            {
                let metrics = self.styles.supplemental_metrics.clone();
                self.styles = styles;
                self.styles.supplemental_metrics = metrics;
                reused = self.editor_keep_body_placement(sec_idx, para_idx);
            }
        }
        if char_shape_mods_affect_text_flow(&mods) && !reused {
            let styles = self.resolve_render_styles();
            let hwp3 = self.document.layout_profile().hwp3_layout();""")
old = """        self.rebuild_paragraph_deferred_in_batch(sec_idx, para_idx);"""
assert local.count(old) == 1
local = local.replace(old, """        if !reused {
            self.rebuild_paragraph_deferred_in_batch(sec_idx, para_idx);
        }""")
old = r'Ok("{\"ok\":true}".to_string())'
assert local.count(old) == 2
position = local.rindex(old)
local = local[:position] + local[position:].replace(old, "Ok(reused)", 1)
path.write_text(prefix + local + suffix)
path = workspace / "src/diagnostics/perf_counters.rs"
with path.open("a") as counters:
    counters.write("""
thread_local! {
    static EDITOR_TYPESET_PAGES: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

pub fn thread_editor_typeset_pages() -> u64 {
    EDITOR_TYPESET_PAGES.with(std::cell::Cell::get)
}

pub(crate) fn record_editor_typeset_pages(pages: usize) {
    EDITOR_TYPESET_PAGES.with(|counter| counter.set(counter.get().saturating_add(pages as u64)));
}
""")
path = workspace / "src/document_core/queries/rendering.rs"
source = path.read_text()
marker = "            if let Some(started) = issue2424_typeset_started {"
assert source.count(marker) == 1, "rhwp typeset timing boundary differs from v0.9.0"
source = source.replace(marker, """            crate::diagnostics::perf_counters::record_editor_typeset_pages(result.pages.len());
""" + marker)
path.write_text(source)
path = workspace / "src/renderer/skia/renderer.rs"
source = path.read_text()
marker = "    fn render_pixels_in_window(\n"
assert source.count(marker) == 1, "rhwp raster entry point differs from v0.9.0"
source = source[:source.index(marker)] + """    /// Paint a clipped device region using the same origin as full-page replay.
    pub fn editor_render_patch(
        &self,
        tree: &PageLayerTree,
        region: RasterRegion,
        options: RasterRenderOptions,
    ) -> LayerRenderResult<RasterRegionPixels> {
        let plan = SkiaRegionPlan::new(tree.page_width, tree.page_height, region, options)?;
        let (pixels, _) = self.render_pixels_in_window(
            tree, options, (plan.width(), plan.height()), Some(plan), true,
        )?;
        Ok(RasterRegionPixels {
            pixels,
            origin_x: plan.origin_x(),
            origin_y: plan.origin_y(),
        })
    }

""" + source[source.index(marker):]
def replace_once(old, new):
    global source
    assert source.count(old) == 1, f"rhwp raster contract changed: {old}"
    source = source.replace(old, new)
replace_once("Some(plan))?;", "Some(plan), false)?;")
replace_once("(width, height), None)", "(width, height), None, false)")
replace_once("        region: Option<SkiaRegionPlan>,\n", "        region: Option<SkiaRegionPlan>,\n        clip_replay: bool,\n")
replace_once("            canvas.clear(clear_color);\n            // Full-page and region replay have identical CTM and device clip.\n",
"""            if clip_replay {
                canvas.clip_rect(
                    skia_safe::Rect::new(left as f32, top as f32, right as f32, bottom as f32),
                    skia_safe::ClipOp::Intersect, false,
                );
            }
            canvas.clear(clear_color);
            // Keep the page origin and transform unchanged for glyph positioning.
""")
path.write_text(source)
PY
target=aarch64-apple-darwin
build_target="${GITDOC_HANGUL_TARGET_DIR:-$stage/target}"
features=native-skia
if [ "$#" -eq 3 ]; then
    # Packaging supplies a verified archive. Fail if Skia cannot consume it.
    export SKIA_BINARIES_URL="file://$3"
    features="$features,skia-safe/no-compile"
fi
CARGO_TARGET_DIR="$build_target" CARGO_PROFILE_RELEASE_LTO=false CARGO_PROFILE_RELEASE_OPT_LEVEL=2 \
    "${CARGO:-cargo}" build --manifest-path "$stage/source/Cargo.toml" --locked --release \
    --target "$target" --features "$features" --bin gitdoc-hangul-native
install -m 0755 "$build_target/$target/release/gitdoc-hangul-native" "$output"
