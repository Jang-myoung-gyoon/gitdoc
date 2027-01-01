//! Resident rhwp document and Skia rendering adapter.
mod body_insert;
mod draft;
mod font_catalog;
use crate::application::apply_sizes;
use crate::ports::CharacterSizes;

use draft::{Draft, TextEdit};

use font_catalog::FontCatalog;
use rhwp::DocumentCore;
use rhwp::document_core::native_interaction::{
    NativeCellPathEntry, NativeInteractionBounds, NativeTextPosition, NativeTextSelection,
};
use rhwp::document_core::queries::table_extract::extract_tables;
use rhwp::model::control::Control;
use rhwp::paint::{GroupKind, LayerNode, LayerNodeKind, PageLayerTree, PaintOp, RenderProfile};
use rhwp::renderer::{
    layer_renderer::RasterRenderOptions, skia::SkiaLayerRenderer,
    raster_pixels::RasterRegion,
    render_tree::BoundingBox,
    style_resolver::detect_lang_category,
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet, VecDeque},
    error::Error,
    io::{self, Cursor},
    ops::Range,
    path::PathBuf,
    sync::Arc,
    time::Instant,
};

pub(crate) type Outcome<T> = Result<T, Box<dyn Error>>;
pub(crate) const DOCUMENT: usize = 24 * 1024 * 1024;
const PIXELS: u64 = 4 * 1024 * 1024;
const MAX_GLYPHS: usize = 4096;
const MAX_EDITS: u32 = 96;

type ParagraphBaselines = HashMap<usize, Vec<(usize, f64, f64)>>;

struct VisualRow {
    start: usize,
    top: f64,
    bottom: f64,
    stops: Vec<f64>,
}

impl VisualRow {
    fn new(start: usize, bounds: NativeInteractionBounds) -> Self {
        Self {
            start,
            top: bounds.y,
            bottom: bounds.y + bounds.height,
            stops: vec![bounds.x],
        }
    }

    fn overlaps(&self, bounds: NativeInteractionBounds) -> bool {
        let center = bounds.y + bounds.height * 0.5;
        self.top <= center && center <= self.bottom
    }

    fn push(&mut self, bounds: NativeInteractionBounds) {
        *self.stops.last_mut().unwrap() = bounds.x;
        self.stops.push(bounds.x + bounds.width);
        self.top = self.top.min(bounds.y);
        self.bottom = self.bottom.max(bounds.y + bounds.height);
    }

    fn packed(self) -> Value {
        json!([
            self.start,
            (self.top + self.bottom) * 0.5,
            self.stops,
            self.bottom - self.top
        ])
    }
}

fn first_body_run(node: &LayerNode, section: usize, paragraph: usize) -> Option<(usize, f64, f64)> {
    match &node.kind {
        LayerNodeKind::Group { children, .. } => children
            .iter()
            .find_map(|child| first_body_run(child, section, paragraph)),
        LayerNodeKind::ClipRect { child, .. } | LayerNodeKind::ClipPath { child, .. } => {
            first_body_run(child, section, paragraph)
        }
        LayerNodeKind::Leaf { ops } => ops.iter().find_map(|op| {
            let PaintOp::TextRun { bbox, run, .. } = op else {
                return None;
            };
            if run.section_index != Some(section)
                || run.para_index != Some(paragraph)
                || run.cell_context.is_some()
                || run.is_vertical
                || run.display_text.is_some()
                || !run.text.starts_with(|ch: char| !ch.is_whitespace())
            {
                return None;
            }
            Some((run.char_start?, bbox.x, bbox.y + run.baseline))
        }),
    }
}

fn body_baselines(
    node: &LayerNode,
    section: usize,
    in_body: bool,
    result: &mut ParagraphBaselines,
) {
    match &node.kind {
        LayerNodeKind::Group {
            children,
            group_kind,
            ..
        } => match group_kind {
            GroupKind::TextLine(line) => {
                let Some(paragraph) = line.para_index.filter(|_| {
                    in_body && line.caption_owner.is_none() && line.section_index == Some(section)
                }) else {
                    return;
                };
                if let Some(mark) = first_body_run(node, section, paragraph) {
                    result.entry(paragraph).or_default().push(mark);
                }
            }
            GroupKind::Generic | GroupKind::Body | GroupKind::Column(_) => {
                let in_body = in_body || matches!(group_kind, GroupKind::Body);
                for child in children {
                    body_baselines(child, section, in_body, result);
                }
            }
            _ => (),
        },
        LayerNodeKind::ClipRect { child, .. } | LayerNodeKind::ClipPath { child, .. } => {
            body_baselines(child, section, in_body, result);
        }
        LayerNodeKind::Leaf { .. } => (),
    }
}

fn body_damage(node: &LayerNode, section: usize, paragraph: usize) -> Option<[f64; 4]> {
    match &node.kind {
        LayerNodeKind::Group { children, group_kind, .. } => {
            if let GroupKind::TextLine(line) = group_kind {
                if line.section_index != Some(section) || line.para_index != Some(paragraph)
                    || line.caption_owner.is_some() || first_body_run(node, section, paragraph).is_none()
                {
                    return None;
                }
                let BoundingBox { x, y, width, height } = node.visual_bounds(true);
                return Some([x, y, x + width, y + height]);
            }
            children.iter().filter_map(|child| body_damage(child, section, paragraph))
                .reduce(union_damage)
        }
        LayerNodeKind::ClipRect { child, .. } | LayerNodeKind::ClipPath { child, .. } => {
            body_damage(child, section, paragraph)
        }
        LayerNodeKind::Leaf { .. } => None,
    }
}

fn union_damage(a: [f64; 4], b: [f64; 4]) -> [f64; 4] {
    [a[0].min(b[0]), a[1].min(b[1]), a[2].max(b[2]), a[3].max(b[3])]
}

struct RenderedPage {
    revision: u64,
    number: u32,
    tree: Arc<PageLayerTree>,
}

struct Session {
    doc: DocumentCore,
    renderer: SkiaLayerRenderer,
    revision: u64,
    hwp: bool,
    edits: u32,
    families: HashMap<String, Vec<i32>>,
    checkpoint: Vec<u8>,
    edited_sections: HashSet<usize>,
    edited_doc_info: bool,
    active_page: u32,
    recent_pages: VecDeque<u32>,
    page_frames: VecDeque<(u32, Value, Vec<u8>)>,
    layout_update: &'static str,
    break_prefix_pages: u32,
    rendered: Option<RenderedPage>,
    body_damage: Option<(usize, usize)>,
    draft: Option<Draft>,
    draft_generation: u64,
}

pub(crate) fn integer(request: &Value, key: &str) -> Outcome<u64> {
    request[key]
        .as_u64()
        .ok_or_else(|| format!("invalid {key}").into())
}

impl Session {
    fn open(
        bytes: &[u8],
        revision: u64,
        hwp: bool,
        paths: &[PathBuf],
        fonts: &mut FontCatalog,
    ) -> Outcome<Self> {
        let mut doc = DocumentCore::from_bytes(bytes)?;
        if !(1..=128).contains(&doc.page_count()) {
            return Err("page limit".into());
        }
        let env = fonts.environment(&doc.document().doc_info)?;
        doc.set_font_environment(env)?;
        Ok(Self {
            doc,
            renderer: SkiaLayerRenderer::new().with_font_paths(paths),
            revision,
            hwp,
            edits: 0,
            families: HashMap::new(),
            checkpoint: if hwp { bytes.to_vec() } else { vec![] },
            edited_sections: HashSet::new(),
            edited_doc_info: false,
            active_page: 0,
            recent_pages: VecDeque::new(),
            page_frames: VecDeque::new(),
            layout_update: "open",
            break_prefix_pages: 0,
            rendered: None,
            body_damage: None,
            draft: None,
            draft_generation: 0,
        })
    }

    /// Validates the next revision and a body paragraph whose text still matches the caller.
    fn target(&self, request: &Value) -> Outcome<(u64, usize, usize, usize, usize)> {
        let next = integer(request, "next")?;
        if self.edits >= MAX_EDITS || self.revision.checked_add(1) != Some(next) {
            return Err("revision or edit limit".into());
        }
        let section = integer(request, "section")? as usize;
        let paragraph = integer(request, "paragraph")? as usize;
        let first = integer(request, "first")? as usize;
        let last = integer(request, "last")? as usize;
        let original = self
            .doc
            .document()
            .sections
            .get(section)
            .and_then(|s| s.paragraphs.get(paragraph))
            .ok_or("missing target paragraph")?;
        let count = original.text.chars().count();
        if original.text != request["text"].as_str().ok_or("missing target text")?
            || first > last
            || first == last
            || last > count
        {
            return Err("stale selection".into());
        }
        self.doc
            .check_native_interaction_support(&NativeTextPosition {
                section: section.try_into()?,
                paragraph: paragraph.try_into()?,
                // An insertion point after the last glyph belongs to the same paragraph.
                scalar_offset: first.min(count.saturating_sub(1)).try_into()?,
                cell_path: vec![],
            })?;
        Ok((next, section, paragraph, first, last))
    }

    fn commit(&mut self, next: u64, section: usize, doc_info: bool) {
        self.edited_sections.insert(section);
        self.edited_doc_info |= doc_info;
        self.edits += 1;
        self.revision = next;
        self.body_damage = None;
        self.break_prefix_pages = 0;
        self.page_frames.clear();
    }

    /// Materialize the current committed revision without changing it or its recovery base.
    fn serialize_committed(&mut self) -> Outcome<Vec<u8>> {
        self.discard_draft()?;
        let bytes = if self.hwp {
            let mut updated = cfb::CompoundFile::open(Cursor::new(self.doc.export_hwp_native()?))?;
            let mut original =
                cfb::CompoundFile::open(Cursor::new(self.checkpoint.clone()))?;
            let mut sections: Vec<_> = self.edited_sections.iter().copied().collect();
            sections.sort_unstable();
            let mut streams: Vec<_> = sections.iter()
                .map(|section| format!("/BodyText/Section{section}"))
                .collect();
            if self.edited_doc_info {
                streams.push("/DocInfo".to_owned());
            }
            for stream in streams {
                io::copy(
                    &mut updated.open_stream(&stream)?,
                    &mut original.create_stream(&stream)?,
                )?;
            }
            original.flush()?;
            original.into_inner().into_inner()
        } else {
            self.doc.export_hwpx_native()?
        };
        if bytes.len() > DOCUMENT {
            return Err("checkpoint size limit".into());
        }
        Ok(bytes)
    }

    fn checked_checkpoint(&mut self) -> Outcome<Vec<u8>> {
        let bytes = self.serialize_committed()?;
        let reopened = DocumentCore::from_bytes(&bytes)?;
        let paragraphs = |core: &DocumentCore| core.document().sections.iter()
            .map(|section| section.paragraphs.iter().map(|paragraph| paragraph.text.clone()).collect::<Vec<_>>())
            .collect::<Vec<_>>();
        if paragraphs(&self.doc) != paragraphs(&reopened) {
            return Err("native checkpoint did not preserve the committed body text".into());
        }
        Ok(bytes)
    }

    /// Character format on a body range: `font` (family), `size` (pt) or `color` (RRGGBB).
    fn format(&mut self, request: &Value, fonts: &mut FontCatalog) -> Outcome<()> {
        self.discard_draft()?;
        let (next, section, paragraph, first, last) = self.target(request)?;
        let property = if request["op"] == "font" {
            "font"
        } else {
            request["property"]
                .as_str()
                .ok_or("missing format property")?
        };
        let mut environment_changed = false;
        let props = match property {
            "font" => {
                let face = request["family"]
                    .as_str()
                    .or_else(|| request["value"].as_str())
                    .filter(|s| !s.is_empty() && s.len() <= 256)
                    .ok_or("invalid font family")?;
                if !self.families.contains_key(face) {
                    let ids: Vec<_> = (0..7)
                        .map(|lang| self.doc.find_or_create_font_id_for_lang(lang, face))
                        .collect();
                    if ids.iter().any(|id| *id < 0) {
                        return Err("font registration failed".into());
                    }
                    let env = fonts.environment(&self.doc.document().doc_info)?;
                    environment_changed = self.doc.set_font_environment(env)?;
                    self.families.insert(face.into(), ids);
                }
                json!({"fontIds": self.families[face]})
            }
            "size" => {
                let size = request["value"]
                    .as_u64()
                    .filter(|size| (7..=72).contains(size))
                    .ok_or("invalid font size")?;
                json!({"fontSize": size * 100})
            }
            "color" => {
                let color = request["value"]
                    .as_str()
                    .filter(|s| s.len() == 6 && s.bytes().all(|b| b.is_ascii_hexdigit()))
                    .ok_or("invalid text color")?;
                json!({"textColor": format!("#{}", color.to_ascii_uppercase())})
            }
            _ => return Err("unsupported format property".into()),
        };
        let props = props.to_string();
        self.layout_update = if property == "color" {
            self.doc.editor_apply_body_color(section, paragraph, first, last, &props)?
        } else if self.doc.editor_apply_body_metrics(section, paragraph, first, last, &props)? {
            if environment_changed { "document-font-environment" } else { "reuse-placements" }
        } else {
            "section-font-metrics"
        };
        self.commit(next, section, true);
        if self.layout_update == "reuse-placements" {
            self.body_damage = Some((section, paragraph));
        }
        Ok(())
    }

    /// Replaces scalar range `[first, last)` of one body paragraph with single-line text.
    fn text(&mut self, request: &Value) -> Outcome<()> {
        let next = integer(request, "next")?;
        if self.edits >= MAX_EDITS || self.revision.checked_add(1) != Some(next) {
            return Err("revision or edit limit".into());
        }
        let edit = TextEdit::parse(request)?;
        if edit.first == edit.last && edit.inserted.is_empty() {
            return Err("empty text edit".into());
        }
        let (section, paragraph) = (edit.section, edit.paragraph);
        self.layout_update = self.apply_committed_text(edit)?;
        self.commit(next, section, false);
        if self.layout_update == "reuse-placements" {
            self.body_damage = Some((section, paragraph));
        }
        Ok(())
    }

    fn paragraph_break(&mut self, request: &Value) -> Outcome<()> {
        self.discard_draft()?;
        let next = integer(request, "next")?;
        if self.edits >= MAX_EDITS || self.revision.checked_add(1) != Some(next) {
            return Err("revision or edit limit".into());
        }
        let edit = TextEdit::parse(request)?;
        if !edit.inserted.is_empty() || edit.original.contains('\n') {
            return Err("unsupported paragraph break".into());
        }
        edit.validate_base(&self.doc)?;
        let body = &self.doc.document().sections[edit.section].paragraphs[edit.paragraph];
        if !body_insert::has_paragraph_break_addresses(body, edit.paragraph == 0) {
            return Err("unsupported paragraph break address".into());
        }
        let styles: Vec<_> = body_insert::character_styles(body).collect();
        let (section, paragraph) = (edit.section, edit.paragraph);
        if edit.first < edit.last {
            edit.apply(&mut self.doc)?;
        }
        let prefix = self.doc.editor_split_body_paragraph(
            section, paragraph, edit.first, edit.first == edit.last,
        )?;
        let paragraphs = &self.doc.document().sections[section].paragraphs;
        let left = &paragraphs[paragraph];
        let right = &paragraphs[paragraph + 1];
        if !left.text.chars().eq(edit.original.chars().take(edit.first))
            || !right.text.chars().eq(edit.original.chars().skip(edit.last))
            || !body_insert::character_styles(left).eq(styles[..edit.first].iter().copied())
            || !body_insert::character_styles(right).eq(styles[edit.last..].iter().copied())
        {
            return Err("paragraph break changed text or character styles".into());
        }
        self.layout_update = if prefix == 0 { "section-paragraph-break" } else { "page-paragraph-break" };
        let old_frames = std::mem::take(&mut self.page_frames);
        self.commit(next, section, false);
        self.break_prefix_pages = prefix;
        self.page_frames.extend(old_frames.into_iter().filter(|(page, _, _)| *page < prefix));
        Ok(())
    }

    fn sizes(&mut self, request: &Value) -> Outcome<()> {
        self.discard_draft()?;
        let (next, section, paragraph, _, _) = self.target(request)?;
        let sizes = serde_json::from_value(request["sizes"].clone())?;
        let count = self.doc.document().sections[section].paragraphs[paragraph]
            .text
            .chars()
            .count();
        apply_sizes(
            &mut SizeTarget {
                doc: &mut self.doc,
                section,
                paragraph,
            },
            sizes,
            count,
        )?;
        // Multi-run size changes alter line metrics; keep the section reflow path.
        self.layout_update = "section-font-metrics";
        self.commit(next, section, true);
        Ok(())
    }

    fn saved_pdf(&self, paths: &[PathBuf]) -> Outcome<Vec<u8>> {
        if self.edits != 0 || self.draft.is_some() {
            return Err("PDF requires an immutable version session".into());
        }
        let pages: Vec<_> = (0..self.doc.page_count()).collect();
        let mut options = rhwp::renderer::pdf::DirectPdfExportOptions::default();
        options.font_paths = paths.to_vec();
        let pdf = self
            .doc
            .render_pages_pdf_direct_native_with_profile_and_options(
                &pages,
                RenderProfile::Screen,
                &options,
            )?;
        if pdf.len() > DOCUMENT {
            return Err("PDF size limit".into());
        }
        Ok(pdf)
    }

    /// Caret or selection rectangles on `page`, measured from the same layout as the pixels.
    fn caret(&self, page: u32, request: &Value) -> Outcome<Value> {
        let section = integer(request, "section")? as u32;
        let paragraph = integer(request, "paragraph")? as u32;
        let first = integer(request, "first")? as u32;
        let last = integer(request, "last")? as u32;
        let count = self
            .doc
            .document()
            .sections
            .get(section as usize)
            .and_then(|s| s.paragraphs.get(paragraph as usize))
            .ok_or("missing caret paragraph")?
            .text
            .chars()
            .count() as u32;
        if first > last || last > count {
            return Err("invalid caret range".into());
        }
        let at = |offset: u32| NativeTextPosition {
            section,
            paragraph,
            scalar_offset: offset,
            cell_path: vec![],
        };
        self.doc
            .check_native_interaction_support(&at(first.min(count.saturating_sub(1))))?;
        let rects = |start: u32, end: u32| {
            self.doc.native_selection_rects(&NativeTextSelection {
                anchor: at(start),
                focus: at(end),
            })
        };
        let mut output = Vec::new();
        if first == last {
            let caret = self.doc.native_caret_rect(&at(first))?;
            if caret.page == page {
                output.push(json!([caret.x, caret.y, caret.x, caret.y + caret.height]));
            }
        } else {
            for rect in rects(first, last)? {
                if rect.page == page {
                    output.push(json!([
                        rect.bounds.x,
                        rect.bounds.y,
                        rect.bounds.x + rect.bounds.width,
                        rect.bounds.y + rect.bounds.height
                    ]));
                }
            }
        }
        Ok(json!({
            "section": section, "paragraph": paragraph, "first": first, "last": last,
            "rects": output,
        }))
    }

    fn render(
        &mut self,
        page: u32,
        catalog: bool,
        caret: &Value,
        passive: bool,
        patch_request: &Value,
    ) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let page = page.min(self.doc.page_count().saturating_sub(1));
        if !passive {
            self.active_page = page;
        }
        self.recent_pages.retain(|&cached| cached != page && cached != self.active_page);
        self.recent_pages.push_front(page);
        if page != self.active_page {
            self.recent_pages.push_front(self.active_page);
        }
        self.recent_pages.truncate(4);
        self.doc.editor_retain_pages(self.recent_pages.make_contiguous());
        if let Some(index) = self.page_frames.iter().position(|(cached, _, _)| *cached == page)
            .filter(|_| !catalog && caret.is_null())
        {
            let cached = self.page_frames.remove(index).expect("cached page index");
            let (_, mut reply, pixels) = cached.clone();
            self.page_frames.push_front(cached);
            reply["revision"] = json!(self.revision);
            reply["geometry"]["pageCount"] = json!(self.doc.page_count());
            reply["page_sizes"] = json!([]);
            reply["treeBuilds"] = json!(0);
            reply["timings"] = json!({
                "layoutMs": 0.0, "glyphMs": 0.0, "rasterMs": 0.0, "catalogMs": 0.0,
                "catalogExports": 0, "rasterPixels": 0, "reusedRaster": true,
            });
            if !passive {
                self.rendered = None;
            }
            return Ok((reply, vec![], pixels));
        }
        let before = rhwp::diagnostics::perf_counters::thread_page_tree_builds();
        let started = Instant::now();
        let tree = self
            .doc
            .build_page_layer_tree_shared_with_profile(page, RenderProfile::Screen)?;
        let geometry = self.doc.editor_page_geometry(page)?;
        let layout_ms = started.elapsed().as_secs_f64() * 1000.0;
        let mut baselines = ParagraphBaselines::new();
        let placement = &geometry["placement"];
        body_baselines(
            &tree.root,
            integer(placement, "section")?.try_into()?,
            false,
            &mut baselines,
        );
        let mut budget = MAX_GLYPHS;
        let (glyphs, fragments) = self.glyphs(page, placement, &mut baselines, &mut budget)?;
        let cell_rows = self.cell_rows(page, placement, &mut budget)?;
        // Caret geometry is advisory; an unsupported position must not end the session.
        let caret = if caret.is_object() {
            self.caret(page, caret).unwrap_or(Value::Null)
        } else {
            Value::Null
        };
        let glyph_ms = started.elapsed().as_secs_f64() * 1000.0 - layout_ms;
        let raster_started = Instant::now();
        let options = RasterRenderOptions {
            max_dimension: 4096,
            max_pixels: PIXELS,
            transparent: false,
            ..Default::default()
        };
        let patch = if passive || catalog {
            None
        } else {
            self.patch_region(page, &tree, patch_request).and_then(|(region, scale, base)| {
                self.renderer.editor_render_patch(&tree, region, RasterRenderOptions { scale, ..options })
                    .ok().map(|patch| (patch, base, scale))
            })
        };
        let (raster, dimensions, patch) = if let Some((patch, base, scale)) = patch {
            let h = (tree.page_height * scale).ceil() as i32;
            let metadata = json!({"baseRevision":base,"x":patch.origin_x,"y":patch.origin_y,
                                  "width":patch.pixels.width,"height":patch.pixels.height});
            (patch.pixels, (1167, h), metadata)
        } else {
            let full = self.renderer.render_pixels_at_width(&tree, 1167, options)?;
            let dimensions = (full.width, full.height);
            (full, dimensions, Value::Null)
        };
        if raster.stride != raster.width as usize * 4
            || raster.bytes.len() != raster.stride * raster.height as usize
        {
            return Err("unexpected raster stride".into());
        }
        let raster_ms = raster_started.elapsed().as_secs_f64() * 1000.0;
        let catalog_started = Instant::now();
        let xml = if self.hwp && catalog {
            self.doc.export_hwpx_native()?
        } else {
            vec![]
        };
        if xml.len() > DOCUMENT {
            return Err("catalog size limit".into());
        }
        let tables = catalog.then(|| extract_tables(self.doc.document()));
        // Resident revisions have no exported package to measure, so report sizes after edits too.
        let page_sizes = if catalog || !self.edited_sections.is_empty() {
            (0..self.doc.page_count())
                .map(|index| {
                    let info: Value = serde_json::from_str(&self.doc.get_page_info_native(index)?)?;
                    Ok([
                        info["width"].as_f64().ok_or("page width")? * 0.75,
                        info["height"].as_f64().ok_or("page height")? * 0.75,
                    ])
                })
                .collect::<Outcome<Vec<_>>>()?
        } else {
            Vec::new()
        };
        let reply = json!({
            "geometry": geometry, "glyphs": glyphs, "fragments": fragments, "cell_rows": cell_rows,
            "tables": tables, "revision": self.revision, "draftProtocol": 1, "draftPreservesSoftBreaks": true,
            "page_sizes": page_sizes,
            "width": dimensions.0, "height": dimensions.1, "caret": caret, "patch": patch,
            "treeBuilds": rhwp::diagnostics::perf_counters::thread_page_tree_builds() - before,
            "timings": {
                "layoutMs": layout_ms, "glyphMs": glyph_ms, "rasterMs": raster_ms,
                "catalogMs": catalog_started.elapsed().as_secs_f64() * 1000.0,
                "catalogExports": u32::from(self.hwp && catalog),
                "rasterPixels": i64::from(raster.width) * i64::from(raster.height),
            },
        });
        if !catalog && caret.is_null() && reply["patch"].is_null() {
            self.page_frames.push_front((page, reply.clone(), raster.bytes.clone()));
            self.page_frames.truncate(4);
        }
        if !passive {
            self.rendered = Some(RenderedPage { revision: self.revision, number: page, tree });
        }
        Ok((reply, xml, raster.bytes))
    }

    fn patch_region(&self, page: u32, tree: &PageLayerTree, request: &Value)
        -> Option<(RasterRegion, f64, u64)>
    {
        let previous = self.rendered.as_ref()?;
        let (section, paragraph) = self.body_damage?;
        let base = request["baseRevision"].as_u64()?;
        let viewport = request["viewport"].as_array()?;
        if previous.revision != base || base.checked_add(1) != Some(self.revision)
            || previous.number != page || previous.tree.page_width != tree.page_width
            || previous.tree.page_height != tree.page_height || viewport.len() != 4
        {
            return None;
        }
        let [left, top, right, bottom] = union_damage(
            body_damage(&previous.tree.root, section, paragraph)?,
            body_damage(&tree.root, section, paragraph)?,
        );
        let scale = 1167.0 / tree.page_width;
        let guard = 2.0 / scale;
        let left = (left - guard).max(0.0);
        let top = (top - guard).max(0.0);
        let right = (right + guard).min(tree.page_width);
        let bottom = (bottom + guard).min(tree.page_height);
        // Any damage outside the current clip needs a full replacement so that
        // scrolling can never reveal pixels from the base revision.
        if left < viewport[0].as_f64()? * tree.page_width
            || top < viewport[1].as_f64()? * tree.page_height
            || right > viewport[2].as_f64()? * tree.page_width
            || bottom > viewport[3].as_f64()? * tree.page_height
            || !(left < right && top < bottom)
        {
            return None;
        }
        Some((RasterRegion { x: left, y: top, width: right - left, height: bottom - top }, scale, base))
    }

    fn visual_text(
        &self,
        page: u32,
        mut at: NativeTextPosition,
        text: &str,
        span: Range<usize>,
    ) -> Outcome<(Vec<Value>, Vec<Value>)> {
        let mut rows = Vec::new();
        let mut boxes = Vec::new();
        let mut row: Option<VisualRow> = None;
        let mut hard_break = false;
        let caret_bounds = |at: &NativeTextPosition| {
            let caret = self.doc.native_caret_rect(at).ok()?;
            (caret.page == page && !caret.cell_overflowed).then_some(NativeInteractionBounds {
                x: caret.x,
                y: caret.y,
                width: 0.0,
                height: caret.height,
            })
        };
        let end_offset = span.end;
        for (offset, ch) in text.chars().enumerate().skip(span.start).take(span.len()) {
            at.scalar_offset = offset as u32;
            if matches!(ch, '\n' | '\u{b}') {
                if let Some(line) = row
                    .take()
                    .or_else(|| caret_bounds(&at).map(|b| VisualRow::new(offset, b)))
                {
                    rows.push(line.packed());
                }
                hard_break = true;
                continue;
            }
            hard_break = false;
            let mut end = at.clone();
            end.scalar_offset += 1;
            let rects = self.doc.native_selection_rects(&NativeTextSelection {
                anchor: at.clone(),
                focus: end,
            })?;
            let measured = rects
                .iter()
                .find(|rect| rect.page == page)
                .map(|rect| rect.bounds);
            let Some(bounds) = measured.or_else(|| caret_bounds(&at)) else {
                if !at.cell_path.is_empty() {
                    return Ok((Vec::new(), Vec::new()));
                }
                if let Some(line) = row.take() {
                    rows.push(line.packed());
                }
                continue;
            };
            if let Some(line) = row.take_if(|line| !line.overlaps(bounds)) {
                rows.push(line.packed());
            }
            row.get_or_insert_with(|| VisualRow::new(offset, bounds))
                .push(bounds);
            if !ch.is_whitespace() && bounds.width > 0.0 && bounds.height > 0.0 {
                boxes.push(json!([
                    offset,
                    [
                        bounds.x,
                        bounds.y,
                        bounds.x + bounds.width,
                        bounds.y + bounds.height
                    ]
                ]));
            }
        }
        if let Some(line) = row {
            rows.push(line.packed());
        } else if text.is_empty() || hard_break {
            at.scalar_offset = end_offset as u32;
            if let Some(bounds) = caret_bounds(&at) {
                rows.push(VisualRow::new(at.scalar_offset as usize, bounds).packed());
            }
        }
        Ok((rows, boxes))
    }

    fn cell_rows(&self, page: u32, placement: &Value, budget: &mut usize) -> Outcome<Vec<Value>> {
        let section = integer(placement, "section")? as usize;
        let mut output = Vec::new();
        let mut visited = HashSet::new();
        for column in placement["columns"].as_array().ok_or("missing columns")? {
            for item in column["items"].as_array().ok_or("missing items")? {
                if item["kind"] != "table" || item["isEndnote"] == true {
                    continue;
                }
                let paragraph = integer(item, "paraIndex")? as usize;
                let control = integer(item, "controlIndex")? as usize;
                if !visited.insert((paragraph, control)) {
                    continue;
                }
                let Some(Control::Table(table)) = self
                    .doc
                    .document()
                    .sections
                    .get(section)
                    .and_then(|section| section.paragraphs.get(paragraph))
                    .and_then(|paragraph| paragraph.controls.get(control))
                else {
                    continue;
                };
                for (index, cell) in table.cells.iter().enumerate() {
                    let [leaf] = cell.paragraphs.as_slice() else {
                        continue;
                    };
                    let count = leaf.text.chars().count();
                    let Some(remaining) = budget.checked_sub(count.max(1)) else {
                        continue;
                    };
                    *budget = remaining;
                    let position = NativeTextPosition {
                        section: section as u32,
                        paragraph: paragraph as u32,
                        scalar_offset: 0,
                        cell_path: vec![NativeCellPathEntry {
                            control: control as u32,
                            cell: index as u32,
                            paragraph: 0,
                        }],
                    };
                    let Ok((rows, _)) = self.visual_text(page, position, &leaf.text, 0..count)
                    else {
                        continue;
                    };
                    if !rows.is_empty() {
                        output.push(json!({"address":[section, paragraph, control],
                            "coordinate":[cell.row, cell.col], "text":leaf.text, "rows":rows}));
                    }
                }
            }
        }
        Ok(output)
    }

    fn glyphs(
        &self,
        page: u32,
        placement: &Value,
        baselines: &mut ParagraphBaselines,
        budget: &mut usize,
    ) -> Outcome<(Value, Value)> {
        let section = integer(placement, "section")? as u32;
        let mut placed = BTreeMap::<u32, Range<usize>>::new();
        for column in placement["columns"].as_array().ok_or("missing columns")? {
            for item in column["items"].as_array().ok_or("missing items")? {
                let lines = match item["kind"].as_str() {
                    Some("fullParagraph") => 0..usize::MAX,
                    Some("partialParagraph") => {
                        integer(item, "startLine")?.try_into()?
                            ..integer(item, "endLine")?.try_into()?
                    }
                    _ => continue,
                };
                if item["isEndnote"] == true {
                    continue;
                }
                let paragraph = integer(item, "paraIndex")?.try_into()?;
                placed
                    .entry(paragraph)
                    .and_modify(|span| {
                        span.start = span.start.min(lines.start);
                        span.end = span.end.max(lines.end);
                    })
                    .or_insert(lines);
            }
        }
        let mut output = Vec::new();
        let mut fragments = Vec::new();
        for (paragraph, lines) in placed {
            let Some(model) = self
                .doc
                .document()
                .sections
                .get(section as usize)
                .and_then(|s| s.paragraphs.get(paragraph as usize))
            else {
                continue;
            };
            let count = model.text.chars().count();
            let scalar = |line| {
                model.line_segs.get(line).map_or(
                    count,
                    |segment: &rhwp::model::paragraph::LineSeg| {
                        model
                            .char_offsets
                            .partition_point(|offset| *offset < segment.text_start)
                    },
                )
            };
            let span = if lines.end == usize::MAX {
                0..count
            } else {
                scalar(lines.start)..scalar(lines.end)
            };
            *budget = budget
                .checked_sub(span.len().max(1))
                .ok_or("page glyph limit")?;
            if lines.start < lines.end
                && lines.start < model.line_segs.len()
                && lines.end != usize::MAX
                && span.start <= span.end
                && span.end <= count
            {
                // Placement is useful even when scalar interaction is unsupported
                // or this page contains only blank lines of a split paragraph.
                let text: String = model
                    .text
                    .chars()
                    .skip(span.start)
                    .take(span.len())
                    .collect();
                fragments.push(json!({
                    "paragraph": paragraph, "first": span.start, "last": span.end, "text": text,
                }));
            }
            let position = NativeTextPosition {
                section,
                paragraph,
                scalar_offset: 0,
                cell_path: vec![],
            };
            if self
                .doc
                .check_native_interaction_support(&position)
                .is_err()
            {
                continue;
            }
            let (rows, boxes) = self.visual_text(page, position, &model.text, span.clone())?;
            let mut styles = Vec::new();
            let mut faces = Vec::with_capacity(count);
            let info = &self.doc.document().doc_info;
            let mut previous_style = None;
            for (offset, ch) in model.text.chars().enumerate() {
                if let Some(style) = model
                    .char_shape_id_at(offset)
                    .and_then(|id| info.char_shapes.get(id as usize))
                {
                    let language = usize::from(ch.is_ascii());
                    let face = info.font_faces.get(language)
                        .and_then(|fonts| fonts.get(usize::from(style.font_ids[language])))
                        .map_or("", |font| font.name.as_str());
                    faces.push(face);
                    let relative = style.relative_sizes[detect_lang_category(ch)];
                    let size = f64::from(style.base_size) * f64::from(relative) / 10_000.0;
                    let color = style.text_color;
                    if previous_style != Some((size, color)) {
                        styles.push((
                            offset,
                            size,
                            [color as u8, (color >> 8) as u8, (color >> 16) as u8],
                        ));
                        previous_style = Some((size, color));
                    }
                } else {
                    faces.push("");
                }
            }
            let mut baselines = baselines.remove(&(paragraph as usize)).unwrap_or_default();
            baselines.sort_by_key(|(index, _, _)| *index);
            baselines.dedup_by_key(|(index, _, _)| *index);
            output.push(json!({
                "paragraph":paragraph, "text":model.text, "boxes":boxes,
                "styles":styles, "faces":faces, "baselines":baselines, "rows":rows,
                "first":span.start, "last":span.end,
                "softBreakAddresses": model.text.contains('\n') && body_insert::has_scalar_addresses(model),
            }));
        }
        Ok((json!(output), json!(fragments)))
    }
}

struct SizeTarget<'a> {
    doc: &'a mut DocumentCore,
    section: usize,
    paragraph: usize,
}

impl CharacterSizes for SizeTarget<'_> {
    type Error = Box<dyn Error>;

    fn set_size(&mut self, first: usize, last: usize, size: u32) -> Outcome<()> {
        let properties = json!({"fontSize": size * 100});
        self.doc.apply_char_format_native(
            self.section,
            self.paragraph,
            first,
            last,
            &properties.to_string(),
        )?;
        Ok(())
    }
}

pub(crate) struct Worker {
    fonts: FontCatalog,
    paths: Vec<PathBuf>,
    session: Option<Session>,
}

impl Worker {
    pub(crate) fn new(paths: Vec<PathBuf>) -> Self {
        Self {
            fonts: FontCatalog::new(&paths),
            paths,
            session: None,
        }
    }

    pub(crate) fn execute(
        &mut self,
        request: &Value,
        source: Option<Vec<u8>>,
    ) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let revision = integer(request, "revision")?;
        if let Some(source) = source {
            let hwp = match request["format"].as_str() {
                Some("hwp") => true,
                Some("hwpx") => false,
                _ => return Err("unsupported format".into()),
            };
            drop(self.session.take());
            self.session = Some(Session::open(
                &source,
                revision,
                hwp,
                &self.paths,
                &mut self.fonts,
            )?);
            return Ok((json!({"revision":revision, "residentProtocol":1, "paragraphBreak":true}), vec![], vec![]));
        }
        let current = self.session.as_mut().ok_or("no session")?;
        if current.revision != revision {
            return Err("stale revision".into());
        }
        let started = Instant::now();
        let typeset_before = rhwp::diagnostics::perf_counters::thread_editor_typeset_pages();
        match request["op"].as_str() {
            Some("font" | "format") => current.format(request, &mut self.fonts)?,
            Some("sizes") => current.sizes(request)?,
            Some("text") => current.text(request)?,
            Some("paragraphBreak") => current.paragraph_break(request)?,
            Some("savedPdf") => {
                return Ok((
                    json!({"revision": revision}),
                    current.saved_pdf(&self.paths)?,
                    vec![],
                ));
            }
            Some("checkpoint") => {
                // A failed export keeps the resident revision; the caller may retry saving.
                return Ok(match current.checked_checkpoint() {
                    Ok(bytes) => (json!({"revision": revision, "exports": 1}), bytes, vec![]),
                    Err(error) => (json!({"revision": revision, "error": error.to_string()}), vec![], vec![]),
                });
            }
            Some("renderDraft") => return current.render_draft(request),
            Some("render") => {
                let requested = integer(request, "page")?.try_into()?;
                let catalog = request["catalog"] == true;
                let caret = &request["caret"];
                if request["passive"] == true {
                    return current.render_committed_preview(requested, catalog, caret);
                }
                current.discard_draft()?;
                if request["referenceLayout"] == true {
                    current.doc.editor_rebuild_reference_layout();
                    current.rendered = None;
                    current.page_frames.clear();
                }
                let destination = if request["followCaret"] == true {
                    (|| -> Outcome<u32> {
                        let position = NativeTextPosition {
                            section: integer(caret, "section")?.try_into()?,
                            paragraph: integer(caret, "paragraph")?.try_into()?,
                            scalar_offset: integer(caret, "last")?.try_into()?,
                            cell_path: vec![],
                        };
                        Ok(current.doc.native_caret_rect(&position)?.page)
                    })()
                    .ok()
                } else {
                    None
                };
                let (mut frame, xml, pixels) = current.render(
                    destination.unwrap_or(requested), catalog, caret, false, &request["patch"],
                )?;
                if let Some(page) = destination {
                    frame["caretPage"] = json!(page);
                }
                return Ok((frame, xml, pixels));
            }
            _ => return Err("unsupported command".into()),
        }
        let deferred = request["deferExport"] == true;
        let typeset_pages =
            rhwp::diagnostics::perf_counters::thread_editor_typeset_pages() - typeset_before;
        let mutation_time = started.elapsed();
        let edited = if deferred {
            vec![]
        } else {
            let bytes = current.serialize_committed()?;
            if current.hwp {
                current.checkpoint = bytes.clone();
            }
            current.edited_sections.clear();
            current.edited_doc_info = false;
            bytes
        };
        let elapsed = started.elapsed();
        Ok((
            json!({
                "revision": current.revision, "pageCount": current.doc.page_count(),
                "timings": {"editMs": elapsed.as_secs_f64() * 1000.0,
                            "mutationMs": mutation_time.as_secs_f64() * 1000.0,
                            "checkpointMs": if deferred { 0.0 } else { (elapsed - mutation_time).as_secs_f64() * 1000.0 },
                            "exports": u32::from(!deferred), "typesetPages": typeset_pages,
                            "reusedPrefixPages": current.break_prefix_pages,
                            "layoutUpdate": current.layout_update},
            }),
            edited,
            vec![],
        ))
    }
}
