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
use rhwp::paint::{GroupKind, LayerNode, LayerNodeKind, PaintOp, RenderProfile};
use rhwp::renderer::{
    layer_renderer::RasterRenderOptions, skia::SkiaLayerRenderer,
    style_resolver::detect_lang_category,
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    error::Error,
    io::{self, Cursor},
    ops::Range,
    path::PathBuf,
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

struct Session {
    doc: DocumentCore,
    renderer: SkiaLayerRenderer,
    revision: u64,
    hwp: bool,
    edits: u32,
    families: HashMap<String, Vec<i32>>,
    checkpoint: Vec<u8>,
    active_page: u32,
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
            active_page: 0,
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

    /// Serializes the edited revision. HWP keeps every stream except the changed ones verbatim.
    fn commit(&mut self, next: u64, section: usize, doc_info: bool) -> Outcome<Vec<u8>> {
        let bytes = if self.hwp {
            let mut updated = cfb::CompoundFile::open(Cursor::new(self.doc.export_hwp_native()?))?;
            let mut original =
                cfb::CompoundFile::open(Cursor::new(std::mem::take(&mut self.checkpoint)))?;
            let mut streams = vec![format!("/BodyText/Section{section}")];
            if doc_info {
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
        if self.hwp {
            self.checkpoint = bytes.clone();
        }
        self.edits += 1;
        self.revision = next;
        Ok(bytes)
    }

    /// Character format on a body range: `font` (family), `size` (pt) or `color` (RRGGBB).
    fn format(&mut self, request: &Value, fonts: &mut FontCatalog) -> Outcome<Vec<u8>> {
        self.discard_draft()?;
        let (next, section, paragraph, first, last) = self.target(request)?;
        let property = if request["op"] == "font" {
            "font"
        } else {
            request["property"]
                .as_str()
                .ok_or("missing format property")?
        };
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
                    self.doc.set_font_environment(env)?;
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
        self.doc
            .apply_char_format_native(section, paragraph, first, last, &props.to_string())?;
        self.commit(next, section, true)
    }

    /// Replaces scalar range `[first, last)` of one body paragraph with single-line text.
    fn text(&mut self, request: &Value) -> Outcome<Vec<u8>> {
        let next = integer(request, "next")?;
        if self.edits >= MAX_EDITS || self.revision.checked_add(1) != Some(next) {
            return Err("revision or edit limit".into());
        }
        let edit = TextEdit::parse(request)?;
        if edit.first == edit.last && edit.inserted.is_empty() {
            return Err("empty text edit".into());
        }
        let section = edit.section;
        self.apply_committed_text(edit)?;
        self.commit(next, section, false)
    }

    fn sizes(&mut self, request: &Value) -> Outcome<Vec<u8>> {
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
        self.commit(next, section, true)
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
    ) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let page = page.min(self.doc.page_count().saturating_sub(1));
        if !passive {
            self.active_page = page;
        }
        self.doc
            .editor_retain_pages(&[self.active_page, page, page.saturating_sub(1), page + 1]);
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
        let raster = self.renderer.render_pixels_at_width(
            &tree,
            1167,
            RasterRenderOptions {
                max_dimension: 4096,
                max_pixels: PIXELS,
                transparent: false,
                ..Default::default()
            },
        )?;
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
        let page_sizes = if catalog {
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
            "width": raster.width, "height": raster.height, "caret": caret,
            "treeBuilds": rhwp::diagnostics::perf_counters::thread_page_tree_builds() - before,
            "timings": {
                "layoutMs": layout_ms, "glyphMs": glyph_ms, "rasterMs": raster_ms,
                "catalogMs": catalog_started.elapsed().as_secs_f64() * 1000.0,
                "catalogExports": u32::from(self.hwp && catalog),
            },
        });
        Ok((reply, xml, raster.bytes))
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
            let info = &self.doc.document().doc_info;
            let mut previous_style = None;
            for (offset, ch) in model.text.chars().enumerate() {
                if let Some(style) = model
                    .char_shape_id_at(offset)
                    .and_then(|id| info.char_shapes.get(id as usize))
                {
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
                }
            }
            let mut baselines = baselines.remove(&(paragraph as usize)).unwrap_or_default();
            baselines.sort_by_key(|(index, _, _)| *index);
            baselines.dedup_by_key(|(index, _, _)| *index);
            output.push(json!({
                "paragraph":paragraph, "text":model.text, "boxes":boxes,
                "styles":styles, "baselines":baselines, "rows":rows,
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
            return Ok((json!({"revision":revision}), vec![], vec![]));
        }
        let current = self.session.as_mut().ok_or("no session")?;
        if current.revision != revision {
            return Err("stale revision".into());
        }
        let started = Instant::now();
        let edited = match request["op"].as_str() {
            Some("font" | "format") => current.format(request, &mut self.fonts)?,
            Some("sizes") => current.sizes(request)?,
            Some("text") => current.text(request)?,
            Some("savedPdf") => {
                return Ok((
                    json!({"revision": revision}),
                    current.saved_pdf(&self.paths)?,
                    vec![],
                ));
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
                let (mut frame, xml, pixels) =
                    current.render(destination.unwrap_or(requested), catalog, caret, false)?;
                if let Some(page) = destination {
                    frame["caretPage"] = json!(page);
                }
                return Ok((frame, xml, pixels));
            }
            _ => return Err("unsupported command".into()),
        };
        let elapsed = started.elapsed().as_secs_f64() * 1000.0;
        Ok((
            json!({
                "revision": current.revision, "pageCount": current.doc.page_count(),
                "timings": {"editMs": elapsed, "exports": 1},
            }),
            edited,
            vec![],
        ))
    }
}
