//! Private, single-document worker. stdout is exclusively the framed protocol.
mod font_catalog;

use font_catalog::FontCatalog;
use rhwp::DocumentCore;
use rhwp::document_core::native_interaction::{NativeTextPosition, NativeTextSelection};
use rhwp::document_core::queries::table_extract::extract_tables;
use rhwp::paint::{GroupKind, LayerNode, LayerNodeKind, PaintOp, RenderProfile};
use rhwp::renderer::{
    layer_renderer::RasterRenderOptions, skia::SkiaLayerRenderer,
    style_resolver::detect_lang_category,
};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    error::Error,
    io::{self, BufRead, BufReader, BufWriter, Cursor, Read, Write},
    path::PathBuf,
};

type Outcome<T> = Result<T, Box<dyn Error>>;
const DOCUMENT: usize = 24 * 1024 * 1024;
const GEOMETRY: usize = 8 * 1024 * 1024;
const PIXELS: u64 = 4 * 1024 * 1024;
const MAX_GLYPHS: usize = 4096;
const MAX_EDITS: u32 = 96;

type ParagraphBaselines = HashMap<usize, Vec<(usize, f64, f64)>>;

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
                if in_body
                    && line.caption_owner.is_none()
                    && line.section_index == Some(section)
                    && let Some(paragraph) = line.para_index
                    && let Some(mark) = first_body_run(node, section, paragraph)
                {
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
}

fn integer(request: &Value, key: &str) -> Outcome<u64> {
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
        })
    }

    fn font(&mut self, request: &Value, fonts: &mut FontCatalog) -> Outcome<Vec<u8>> {
        let next = integer(request, "next")?;
        if self.edits >= MAX_EDITS || self.revision.checked_add(1) != Some(next) {
            return Err("revision or edit limit".into());
        }
        let section = integer(request, "section")? as usize;
        let paragraph = integer(request, "paragraph")? as usize;
        let first = integer(request, "first")? as usize;
        let last = integer(request, "last")? as usize;
        let face = request["family"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 256)
            .ok_or("invalid font family")?;
        let original = self
            .doc
            .document()
            .sections
            .get(section)
            .and_then(|s| s.paragraphs.get(paragraph))
            .ok_or("missing target paragraph")?;
        if original.text != request["text"].as_str().ok_or("missing target text")?
            || first >= last
            || last > original.text.chars().count()
        {
            return Err("stale font selection".into());
        }
        self.doc
            .check_native_interaction_support(&NativeTextPosition {
                section: section.try_into()?,
                paragraph: paragraph.try_into()?,
                scalar_offset: first.try_into()?,
                cell_path: vec![],
            })?;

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
        let props = json!({"fontIds": self.families[face]}).to_string();
        self.doc
            .apply_char_format_native(section, paragraph, first, last, &props)?;
        let bytes = if self.hwp {
            let mut updated = cfb::CompoundFile::open(Cursor::new(self.doc.export_hwp_native()?))?;
            let mut original =
                cfb::CompoundFile::open(Cursor::new(std::mem::take(&mut self.checkpoint)))?;
            for stream in ["/DocInfo".to_owned(), format!("/BodyText/Section{section}")] {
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

    fn render(&self, page: u32, catalog: bool) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let page = page.min(self.doc.page_count().saturating_sub(1));
        let before = rhwp::diagnostics::perf_counters::thread_page_tree_builds();
        let tree = self
            .doc
            .build_page_layer_tree_shared_with_profile(page, RenderProfile::Screen)?;
        let geometry = self.doc.editor_page_geometry(page)?;
        let mut baselines = ParagraphBaselines::new();
        let placement = &geometry["placement"];
        body_baselines(
            &tree.root,
            integer(placement, "section")?.try_into()?,
            false,
            &mut baselines,
        );
        let glyphs = self.glyphs(page, placement, &mut baselines)?;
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
        let xml = if self.hwp && catalog {
            self.doc.export_hwpx_native()?
        } else {
            vec![]
        };
        if xml.len() > DOCUMENT {
            return Err("catalog size limit".into());
        }
        let tables = catalog.then(|| extract_tables(self.doc.document()));
        let reply = json!({
            "geometry": geometry, "glyphs": glyphs, "tables": tables, "revision": self.revision,
            "width": raster.width, "height": raster.height,
            "treeBuilds": rhwp::diagnostics::perf_counters::thread_page_tree_builds() - before,
        });
        Ok((reply, xml, raster.bytes))
    }

    fn glyphs(
        &self,
        page: u32,
        placement: &Value,
        baselines: &mut ParagraphBaselines,
    ) -> Outcome<Value> {
        let section = integer(placement, "section")? as u32;
        let mut ids = HashSet::new();
        let mut budget = MAX_GLYPHS;
        let mut output = Vec::new();
        for column in placement["columns"].as_array().ok_or("missing columns")? {
            for item in column["items"].as_array().ok_or("missing items")? {
                if item["kind"] != "fullParagraph" || item["isEndnote"] == true {
                    continue;
                }
                let paragraph = integer(item, "paraIndex")? as u32;
                if !ids.insert(paragraph) {
                    continue;
                }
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
                budget = budget.checked_sub(count).ok_or("page glyph limit")?;
                let mut position = NativeTextPosition {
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
                let mut boxes = Vec::new();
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
                    if ch.is_whitespace() {
                        continue;
                    }
                    position.scalar_offset = offset as u32;
                    let mut end = position.clone();
                    end.scalar_offset += 1;
                    let rects = self.doc.native_selection_rects(&NativeTextSelection {
                        anchor: position.clone(),
                        focus: end,
                    })?;
                    if let [rect] = rects.as_slice()
                        && rect.page == page
                        && rect.bounds.width > 0.0
                        && rect.bounds.height > 0.0
                    {
                        boxes.push(json!([
                            offset,
                            [
                                rect.bounds.x,
                                rect.bounds.y,
                                rect.bounds.x + rect.bounds.width,
                                rect.bounds.y + rect.bounds.height
                            ]
                        ]));
                    }
                }
                let mut baselines = baselines.remove(&(paragraph as usize)).unwrap_or_default();
                baselines.sort_by_key(|(index, _, _)| *index);
                baselines.dedup_by_key(|(index, _, _)| *index);
                output.push(json!({
                    "paragraph":paragraph, "text":model.text, "boxes":boxes,
                    "styles":styles, "baselines":baselines,
                }));
            }
        }
        Ok(json!(output))
    }
}

fn main() -> Outcome<()> {
    let paths: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
    let mut fonts = FontCatalog::new(&paths);
    let mut input = BufReader::new(io::stdin().lock());
    let mut output = BufWriter::new(io::stdout().lock());
    let mut session: Option<Session> = None;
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
        let result = (|| -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
            let revision = integer(&request, "revision")?;
            if request["op"] == "open" {
                let length = integer(&request, "length")? as usize;
                if length == 0 || length > DOCUMENT {
                    return Err("document size limit".into());
                }
                let mut source = vec![0; length];
                input.read_exact(&mut source)?;
                let hwp = match request["format"].as_str() {
                    Some("hwp") => true,
                    Some("hwpx") => false,
                    _ => return Err("unsupported format".into()),
                };
                drop(session.take());
                session = Some(Session::open(&source, revision, hwp, &paths, &mut fonts)?);
                return Ok((json!({"revision":revision}), vec![], vec![]));
            }
            let current = session.as_mut().ok_or("no session")?;
            if current.revision != revision {
                return Err("stale revision".into());
            }
            match request["op"].as_str() {
                Some("font") => {
                    let data = current.font(&request, &mut fonts)?;
                    Ok((json!({"revision":current.revision}), data, vec![]))
                }
                Some("render") => current.render(
                    integer(&request, "page")?.try_into()?,
                    request["catalog"] == true,
                ),
                _ => Err("unsupported command".into()),
            }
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
