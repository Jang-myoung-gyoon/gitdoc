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
cp -R "$here/src/adapters" "$stage/source/src/bin/adapters"
cp "$here/src/application.rs" "$here/src/ports.rs" "$here/src/size_ranges.rs" "$stage/source/src/bin/"
python3 - "$stage/source" "$here/editor-geometry.rs" "$here/editor-paragraph-break.rs" <<'PY'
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
source = path.read_text()
start = source.index("    pub fn split_paragraph_native(")
end = source.index("        if section_idx >=", start)
signature = source[start:end]
source = source[:start] + signature + """        self.split_paragraph_with_layout(section_idx, para_idx, char_offset, restore_meta, false)
    }

""" + signature.replace("pub fn split_paragraph_native(", "pub(crate) fn split_paragraph_with_layout(").replace(
    "        restore_meta: Option<ParaMeta>,\n", "        restore_meta: Option<ParaMeta>,\n        preserve_body_rows: bool,\n"
) + source[end:]
old = "        // 문단 분리\n        let mut new_para ="
assert source.count(old) == 1, "rhwp paragraph split differs from v0.9.0"
source = source.replace(old, """        let preserved_rows = preserve_body_rows
            .then(|| self.editor_break_rows(section_idx, para_idx, char_offset))
            .flatten();
        // 문단 분리
        let mut new_para =""")
start = source.index("        let preserved_rows = preserve_body_rows")
end = source.index("        for _ in 0..2 {", start)
prefix, split, suffix = source[:start], source[start:end], source[end:]
old = """        self.reflow_paragraph(section_idx, para_idx);
        self.reflow_paragraph(section_idx, new_para_idx);
"""
assert split.count(old) == 1
split = split.replace(old, """        let [left, right] = preserved_rows.unwrap_or_default();
        let preserve_left_origin = !left.0.is_empty();
        for (index, (rows, metrics)) in [(para_idx, left), (new_para_idx, right)] {
            if rows.is_empty() {
                self.reflow_paragraph(section_idx, index);
            } else {
                self.document.sections[section_idx].paragraphs[index]
                    .replace_line_segs_with_space_metrics(rows, metrics);
            }
        }
""")
old = """            para_idx,
            Some(new_para_idx..new_para_idx + 1),
"""
assert split.count(old) == 1
split = split.replace(old, """            if preserve_left_origin { new_para_idx } else { para_idx },
            Some(new_para_idx..new_para_idx + 1),
""")
old = """        crate::renderer::composer::recalculate_section_vpos(
            &mut self.document.sections[section_idx].paragraphs,
"""
assert split.count(old) == 1, "rhwp split flow update differs from v0.9.0"
split = split.replace(old, """        let paragraphs = &mut self.document.sections[section_idx].paragraphs;
        // An explicit page start owns its saved origin, even when the source
        // encodes cumulative coordinates. Keep the next page's own rows intact.
        let reflow_end = self.editor_break_window.as_ref()
            .and_then(|window| window.following.map(|(_, paragraph)| paragraph))
            .unwrap_or(paragraphs.len());
        crate::renderer::composer::recalculate_section_vpos(
            &mut paragraphs[..reflow_end],
""")
path.write_text(prefix + split + suffix)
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
            // After the modified range, zero carry cannot move later stored rows.
            if delta == 0 && ignore_reset_range.as_ref().is_none_or(|range| pi >= range.end) {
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
old = """        self.invalidate_page_tree_cache();
        let issue2424_invalidate_elapsed"""
assert source.count(old) == 1
source = source.replace(old, """        let editor_break = self.editor_break_window.take();
        if editor_break.is_none() {
            self.editor_break_prefix = 0;
            self.invalidate_page_tree_cache();
        }
        let issue2424_invalidate_elapsed""")
old = "        self.invalidate_page_tree_cache();\n        let _tabs = self.styles.section_tab_scope("
assert source.count(old) == 2
source = source.replace(old, """        if self.editor_break_window.is_none() {
            self.invalidate_page_tree_cache();
        }
        let _tabs = self.styles.section_tab_scope(""")
start = source.index("                typesetter.typeset_section_with_variant_with_storage(", source.index("let mut result = if use_paginator"))
end = source.index("            };\n" + marker, start)
call = source[start:end].rstrip()
assert call.endswith(")?")
call = call[:-1]
source = source[:start] + """                let run = |range, endnote_deferral| {
                    typesetter.editor_paragraph_range.set(range);
""" + "\n".join("    " + line for line in call.splitlines()) + """
                };
                let window = editor_break.as_ref().filter(|_| {
                    norm.is_none() && !hwp3_origin_page_tolerance
                        && force_breaks.iter().all(|breaks| breaks.is_empty())
                        && Self::editor_break_profile_is_local(para_src, &self.styles, self.dpi)
                });
                if let Some(window) = window {
                    let end = window.following.map_or(para_src.len(), |(_, paragraph)| paragraph);
                    let mut changed = run(Some((window.first_paragraph, end)), EndnoteDeferral::None)?;
                    crate::diagnostics::perf_counters::record_editor_typeset_pages(changed.pages.len());
                    let following_page = window.following.map(|(page, _)| page).filter(|_| {
                        changed.pages.last().is_some_and(|page| {
                            page.column_contents.iter().any(|column| !column.items.is_empty())
                        })
                    });
                    if window.following.is_some() && following_page.is_none() {
                        // An empty final page might be shared with the next hard break.
                        // Let the ordinary solver resolve that boundary.
                        changed = run(Some((window.first_paragraph, para_src.len())), EndnoteDeferral::None)?;
                        crate::diagnostics::perf_counters::record_editor_typeset_pages(changed.pages.len());
                    }
                    self.editor_break_prefix = window.first_page as u32;
                    window.join(&self.pagination[idx], changed, following_page)
                } else {
                    let result = run(None, endnote_deferral)?;
                    crate::diagnostics::perf_counters::record_editor_typeset_pages(result.pages.len());
                    result
                }
""" + source[end:]
source = source.replace(marker, """            if use_paginator {
                crate::diagnostics::perf_counters::record_editor_typeset_pages(result.pages.len());
            }
            if editor_break.is_some() {
                self.invalidate_page_tree_cache_from(self.editor_break_prefix);
            }
""" + marker)
old = "            if offset != 0 {\n                let old_result = &self.pagination[idx];"
assert source.count(old) == 1
source = source.replace(old, old.replace("offset != 0", "offset != 0 && editor_break.is_none()"))
source += "\n" + Path(sys.argv[3]).read_text() + "\n"
path.write_text(source)
path = workspace / "src/document_core/mod.rs"
source = path.read_text()
marker = "    pub(crate) para_offset: Vec<i32>,\n"
assert source.count(marker) == 1
source = source.replace(marker, marker + """    editor_break_window: Option<queries::rendering::EditorBreakWindow>,
    editor_break_prefix: u32,
""", 1)
path.write_text(source)
for initializer in (path, workspace / "src/document_core/commands/document.rs"):
    source = initializer.read_text()
    marker = "            para_offset: Vec::new(),\n"
    assert source.count(marker) == 1, f"rhwp DocumentCore initializer changed: {initializer.name}"
    initializer.write_text(source.replace(marker, marker + """            editor_break_window: None,
            editor_break_prefix: 0,
"""))
path = workspace / "src/renderer/typeset.rs"
source = path.read_text()
marker = "    section_column_spacing_hu: std::cell::Cell<Option<i32>>,\n"
assert source.count(marker) == 1
source = source.replace(marker, marker + """    pub(crate) editor_paragraph_range: std::cell::Cell<Option<(usize, usize)>>,
""")
marker = "            section_column_spacing_hu: std::cell::Cell::new(None),\n"
assert source.count(marker) == 1
source = source.replace(marker, marker + "            editor_paragraph_range: std::cell::Cell::new(None),\n")
marker = "fn ladder_spacing_omitted_signature("
assert source.count(marker) == 1
path.write_text(source.replace(marker, "pub(crate) " + marker))
path = workspace / "src/renderer/typeset/section.rs"
source = path.read_text()
marker = "        for (para_idx, para) in paragraphs.iter().enumerate() {"
assert source.count(marker) == 1
source = source.replace(marker, """        let (start, end) = self.editor_paragraph_range.get().unwrap_or((0, paragraphs.len()));
        if start != 0 {
            // Resume in the same empty page state as the explicit break in a full run.
            st.push_new_page_with_storage(storage)?;
        }
        for (para_idx, para) in paragraphs.iter().enumerate().take(end).skip(start) {""")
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
