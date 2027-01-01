//! Simple, left-to-right Word body layout. The raster and editor coordinates
//! are produced from the same shaped lines in points.
use crate::pdf::Result;
use image::{
    ExtendedColorType, ImageEncoder,
    codecs::png::{CompressionType, FilterType, PngEncoder},
};
use lopdf::{Dictionary, Document, Object, Stream, dictionary};
use rustybuzz::{Face, UnicodeBuffer};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashMap},
    env,
    fmt::Write as _,
    fs,
    io,
    path::PathBuf,
};
use tiny_skia::{FillRule, Paint, PathBuilder, Pixmap, Rect, Transform};
use ttf_parser::{GlyphId, OutlineBuilder};
use unicode_linebreak::linebreaks;

pub(crate) mod sheet;

const SCALE: f32 = 2.0;
const UNSUPPORTED: &str = "DOCX body exceeds the supported layout range";
const TEXT_MARKER_HEIGHT: i64 = 4000;

#[derive(Deserialize)]
struct Request {
    width: f32,
    height: f32,
    margins: [f32; 4],
    fonts: Vec<Font>,
    paragraphs: Vec<Paragraph>,
    number: usize,
    follow_order: Option<usize>,
}

#[derive(Deserialize, Serialize)]
struct Font {
    path: PathBuf,
    index: u32,
    slant: bool,
}

#[derive(Deserialize)]
struct Paragraph {
    id: u64,
    runs: Vec<Run>,
    before: f32,
    after: f32,
    line: f32,
    rule: LineRule,
    align: Align,
    new_page: bool,
    keep_lines: bool,
    #[serde(default)]
    keep_next: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum LineRule {
    Auto,
    Exact,
    AtLeast,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Align {
    Left,
    Center,
    Right,
}

#[derive(Deserialize)]
struct Run {
    text: String,
    #[serde(flatten)]
    style: RunStyle,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
struct RunStyle {
    font: usize,
    size: f32,
    color: [u8; 3],
    underline: bool,
    #[serde(default)]
    spacing: f32,
}

#[derive(Deserialize, Serialize)]
struct Glyph {
    id: u16,
    x: f32,
    y: f32,
}

#[derive(Deserialize, Serialize)]
struct Shaped {
    glyphs: Vec<Glyph>,
    edges: Vec<f32>,
}

fn shape(face: &Face<'_>, text: &str, style: RunStyle) -> Result<Shaped> {
    if !(0.0..=3.0).contains(&style.spacing) {
        return Err(UNSUPPORTED.into());
    }
    // A literal tab in a sheet cell has a space's advance. Keep the source run
    // intact for the PDF's Unicode mapping. Both characters occupy one byte.
    let display_text;
    let text = if text.contains('\t') {
        display_text = text.replace('\t', " ");
        display_text.as_str()
    } else {
        text
    };
    let mut buffer = UnicodeBuffer::new();
    buffer.push_str(text);
    buffer.set_direction(rustybuzz::Direction::LeftToRight);
    buffer.guess_segment_properties();
    let output = rustybuzz::shape(face, &[], buffer);
    let scale = style.size / face.units_per_em() as f32;
    let mut clusters = HashMap::new();
    let mut glyphs = Vec::new();
    let mut pen = 0.0;
    let mut positions = output
        .glyph_infos()
        .iter()
        .zip(output.glyph_positions())
        .peekable();
    while let Some((info, pos)) = positions.next() {
        let id = GlyphId(info.glyph_id as u16);
        let at = info.cluster as usize;
        let whitespace = text[at..].starts_with(char::is_whitespace);
        if info.glyph_id == 0 || !whitespace && face.glyph_bounding_box(id).is_none() {
            return Err("A required DOCX glyph outline is missing".into());
        }
        let advance = pos.x_advance as f32 * scale;
        glyphs.push(Glyph {
            id: id.0,
            x: pen + pos.x_offset as f32 * scale,
            y: pos.y_offset as f32 * scale,
        });
        let width = clusters.entry(at).or_insert(0.0);
        *width += advance;
        pen += advance;
        if style.spacing != 0.0 {
            let end = positions
                .peek()
                .map_or(text.len(), |(next, _)| next.cluster as usize);
            if end != at {
                // Tracked ligatures need a different layout.
                if text[at..end].chars().count() != 1 {
                    return Err(UNSUPPORTED.into());
                }
                *width += style.spacing;
                pen += style.spacing;
            }
        }
    }
    let mut edges = vec![0.0];
    // Ligature clusters have one total advance. Divide it among their source
    // characters so the editor still exposes all source boundaries.
    let mut group = None;
    for (offset, _) in text.char_indices() {
        if let Some(&advance) = clusters.get(&offset) {
            if let Some((first, width)) = group {
                append_edges(&mut edges, first, offset, text, width);
            }
            group = Some((offset, advance));
        }
    }
    if let Some((first, width)) = group {
        append_edges(&mut edges, first, text.len(), text, width);
    }
    if edges.len() != text.chars().count() + 1 {
        return Err(UNSUPPORTED.into());
    }
    Ok(Shaped { glyphs, edges })
}

fn append_edges(edges: &mut Vec<f32>, first: usize, last: usize, text: &str, width: f32) {
    let count = text[first..last].chars().count();
    let left = *edges.last().unwrap();
    edges.extend((1..=count).map(|column| left + width * column as f32 / count as f32));
}

struct Segment<'a> {
    run: &'a Run,
    first: usize,
    end: usize,
}

struct Line<'a> {
    start: usize,
    parts: Vec<(&'a Run, Shaped)>,
    width: f32,
    ascent: f32,
    descent: f32,
    height: f32,
}

fn paragraph_lines<'a>(
    paragraph: &'a Paragraph,
    text: &str,
    faces: &[Face<'_>],
    limit: f32,
) -> Result<Vec<Line<'a>>> {
    let mut byte = 0;
    let segments: Vec<_> = paragraph
        .runs
        .iter()
        .map(|run| {
            let first = byte;
            byte += run.text.len();
            Segment {
                run,
                first,
                end: byte,
            }
        })
        .collect();
    let mut lines = Vec::new();
    let tracked = paragraph.runs.iter().any(|run| run.style.spacing != 0.0);
    let mut first = 0;
    let mut start = 0;
    for hard_line in text.split('\n') {
        let end = first + hard_line.len();
        let mut advances = Vec::new();
        for segment in overlapping(&segments, first, end) {
            let run = segment.run;
            let piece = &text[first.max(segment.first)..end.min(segment.end)];
            let shaped = shape(&faces[run.style.font], piece, run.style)?;
            advances.extend(shaped.edges.windows(2).map(|pair| pair[1] - pair[0]));
        }
        let mut allowed = linebreaks(hard_line).map(|(at, _)| at).peekable();
        let offsets: Vec<_> = hard_line
            .char_indices()
            .map(|(at, _)| at)
            .chain([hard_line.len()])
            .collect();
        let mut from = 0;
        while from < advances.len() {
            let mut width = 0.0;
            let mut last_break = None;
            let mut to = from;
            while to < advances.len() && width + advances[to] <= limit {
                width += advances[to];
                to += 1;
                while allowed.peek().is_some_and(|&at| at <= offsets[to]) {
                    if allowed.next() == Some(offsets[to]) {
                        last_break = Some(to);
                    }
                }
            }
            if to < advances.len() {
                to = last_break.unwrap_or(to);
                // Writer can keep a Hangul word together near a margin even
                // when a syllable or trailing space does not fit. Use the
                // compatibility renderer for tracked lines at those boundaries.
                if tracked && !hard_line[..offsets[to]].ends_with(' ') {
                    return Err(UNSUPPORTED.into());
                }
            }
            if from == to {
                return Err(UNSUPPORTED.into());
            }
            let line = make_line(
                paragraph,
                text,
                &segments,
                faces,
                first + offsets[from],
                first + offsets[to],
                start + from,
            )?;
            if line.width > limit + 0.01 {
                return Err(UNSUPPORTED.into());
            }
            lines.push(line);
            from = to;
        }
        if advances.is_empty() {
            lines.push(make_line(
                paragraph, text, &segments, faces, first, end, start,
            )?);
        }
        first = end + 1;
        start += advances.len() + 1;
    }
    Ok(lines)
}

fn overlapping<'a, 'b>(
    segments: &'b [Segment<'a>],
    first: usize,
    end: usize,
) -> impl Iterator<Item = &'b Segment<'a>> {
    let start = segments.partition_point(|segment| segment.end <= first);
    segments[start..]
        .iter()
        .take_while(move |segment| segment.first < end)
}

fn make_line<'a>(
    paragraph: &'a Paragraph,
    text: &str,
    segments: &[Segment<'a>],
    faces: &[Face<'_>],
    first: usize,
    end: usize,
    start: usize,
) -> Result<Line<'a>> {
    let mut line = Line {
        start,
        parts: Vec::new(),
        width: 0.0,
        ascent: 0.0,
        descent: 0.0,
        height: 0.0,
    };
    let mut gap: f32 = 0.0;
    let mut metrics = |run: &Run| {
        let face = &faces[run.style.font];
        let scale = run.style.size / face.units_per_em() as f32;
        line.ascent = line.ascent.max(face.ascender() as f32 * scale);
        line.descent = line.descent.max(-face.descender() as f32 * scale);
        gap = gap.max(face.line_gap() as f32 * scale);
    };
    if first == end {
        let run = segments
            .iter()
            .find(|segment| segment.first <= first && first < segment.end)
            .or_else(|| segments.last())
            .map_or(&paragraph.runs[0], |segment| segment.run);
        metrics(run);
    } else {
        for segment in overlapping(segments, first, end) {
            let run = segment.run;
            metrics(run);
            let shaped = shape(
                &faces[run.style.font],
                &text[first.max(segment.first)..end.min(segment.end)],
                run.style,
            )?;
            line.width += shaped.edges.last().unwrap();
            line.parts.push((run, shaped));
        }
    }
    let natural = line.ascent + line.descent + gap;
    line.height = match paragraph.rule {
        LineRule::Auto => natural * paragraph.line,
        LineRule::Exact => paragraph.line,
        LineRule::AtLeast => natural.max(paragraph.line),
    };
    // Clipping glyphs in compressed line spacing has separate Word rules.
    if line.height < line.ascent + line.descent {
        return Err(UNSUPPORTED.into());
    }
    Ok(line)
}

#[derive(Serialize)]
struct Placement {
    id: u64,
    word_order: usize,
    #[serde(rename = "box")]
    bounds: [f32; 4],
    ink: [f32; 4],
    word_rows: Vec<(usize, f32, Vec<f32>, f32)>,
    glyph_boxes: Vec<(usize, [f32; 4])>,
    baselines: Vec<(usize, f32, f32)>,
}

#[derive(Deserialize, Serialize)]
struct PlacedLine {
    left: f32,
    baseline: f32,
    parts: Vec<(RunStyle, Shaped)>,
}

#[derive(Default)]
struct Page {
    placements: Vec<Placement>,
    lines: Vec<PlacedLine>,
}

fn layout(request: &Request, faces: &[Face<'_>]) -> Result<Vec<Page>> {
    let [left, top, right, bottom] = request.margins;
    let limit = request.width - left - right;
    let bottom = request.height - bottom;
    let mut pages = vec![Page::default()];
    let mut y = top;
    let mut after: f32 = 0.0;
    let mut order = 0;
    for group in request
        .paragraphs
        .chunk_by(|previous, _| previous.keep_next)
    {
        // A directly formatted pair fits on one page. Longer groups, forced
        // breaks inside a pair, and groups requiring a split use Writer.
        if group.len() > 2 || group[1..].iter().any(|paragraph| paragraph.new_page) {
            return Err(UNSUPPORTED.into());
        }
        let mut shaped = Vec::new();
        let mut group_height = 0.0;
        let mut previous_after: f32 = 0.0;
        for paragraph in group {
            let text: String = paragraph.runs.iter().map(|run| run.text.as_str()).collect();
            let lines = paragraph_lines(paragraph, &text, faces, limit)?;
            if group.len() == 2 && lines.len() > 1 && !paragraph.keep_lines {
                return Err(UNSUPPORTED.into());
            }
            let height: f32 = lines.iter().map(|line| line.height).sum();
            let space = if shaped.is_empty() {
                0.0
            } else {
                previous_after.max(paragraph.before)
            };
            group_height += space + height;
            previous_after = paragraph.after;
            shaped.push((lines, height, space));
        }
        let first = &group[0];
        let mut space = after.max(first.before);
        let needs_page = y + space + group_height > bottom;
        if (first.new_page || needs_page) && !pages.last().unwrap().placements.is_empty() {
            if group.len() == 1
                && needs_page
                && !first.new_page
                && !first.keep_lines
                && shaped[0].0.len() > 1
            {
                return Err("A DOCX paragraph can span a page boundary".into());
            }
            pages.push(Page::default());
            y = top;
            space = 0.0;
        }
        if y + space + group_height > bottom || pages.len() > 100 {
            return Err(UNSUPPORTED.into());
        }
        y += space;
        let page = pages.last_mut().unwrap();
        for (paragraph, (lines, height, space)) in group.iter().zip(shaped) {
            y = place_paragraph(request, page, paragraph, order, lines, y + space, height);
            order += 1;
        }
        after = previous_after;
    }
    Ok(pages)
}

fn place_paragraph(
    request: &Request,
    page: &mut Page,
    paragraph: &Paragraph,
    order: usize,
    lines: Vec<Line<'_>>,
    mut y: f32,
    height: f32,
) -> f32 {
    let [left, _, right, _] = request.margins;
    let limit = request.width - left - right;
    let mut placement = Placement {
        id: paragraph.id,
        word_order: order,
        bounds: [left, y, left + limit, y + height],
        ink: [left + limit, y, left, y + height],
        word_rows: Vec::new(),
        glyph_boxes: Vec::new(),
        baselines: Vec::new(),
    };
    let w = request.width;
    let h = request.height;
    for line in lines {
        let x = left
            + match paragraph.align {
                Align::Left => 0.0,
                Align::Center => (limit - line.width) / 2.0,
                Align::Right => limit - line.width,
            };
        placement.ink[0] = placement.ink[0].min(x);
        placement.ink[2] = placement.ink[2].max(x + line.width);
        let baseline = y + (line.height + line.ascent - line.descent) / 2.0;
        let mut pen = x;
        let mut edges = vec![x / w];
        for (_, shape) in &line.parts {
            edges.extend(shape.edges[1..].iter().map(|edge| (pen + edge) / w));
            pen += shape.edges.last().unwrap();
        }
        placement
            .glyph_boxes
            .extend(edges.windows(2).enumerate().map(|(column, pair)| {
                (
                    line.start + column,
                    [pair[0], y / h, pair[1], (y + line.height) / h],
                )
            }));
        placement.word_rows.push((
            line.start,
            (y + line.height / 2.0) / h,
            edges,
            line.height / h,
        ));
        placement.baselines.push((line.start, x / w, baseline / h));
        y += line.height;
        page.lines.push(PlacedLine {
            left: x,
            baseline,
            parts: line
                .parts
                .into_iter()
                .map(|(run, shape)| (run.style, shape))
                .collect(),
        });
    }
    normalize_box(&mut placement.bounds, w, h);
    normalize_box(&mut placement.ink, w, h);
    page.placements.push(placement);
    y
}

fn normalize_box(b: &mut [f32; 4], w: f32, h: f32) {
    b[0] /= w;
    b[1] /= h;
    b[2] /= w;
    b[3] /= h;
}

struct Outline(PathBuilder);

impl OutlineBuilder for Outline {
    fn move_to(&mut self, x: f32, y: f32) {
        self.0.move_to(x, y);
    }
    fn line_to(&mut self, x: f32, y: f32) {
        self.0.line_to(x, y);
    }
    fn quad_to(&mut self, x: f32, y: f32, x1: f32, y1: f32) {
        self.0.quad_to(x, y, x1, y1);
    }
    fn curve_to(&mut self, x: f32, y: f32, x1: f32, y1: f32, x2: f32, y2: f32) {
        self.0.cubic_to(x, y, x1, y1, x2, y2);
    }
    fn close(&mut self) {
        self.0.close();
    }
}

fn paint(
    lines: &[PlacedLine],
    width: f32,
    height: f32,
    fonts: &[Font],
    faces: &[Face<'_>],
) -> Result<Pixmap> {
    let mut image = Pixmap::new(
        (width * SCALE).ceil() as u32,
        (height * SCALE).ceil() as u32,
    )
    .ok_or(UNSUPPORTED)?;
    image.fill(tiny_skia::Color::WHITE);
    let mut outlines = HashMap::new();
    for placed in lines {
        let mut pen = placed.left;
        for (run, shape) in &placed.parts {
            let face = &faces[run.font];
            let font_scale = run.size / face.units_per_em() as f32;
            let pixels = font_scale * SCALE;
            let slant = if fonts[run.font].slant {
                pixels * 0.22
            } else {
                0.0
            };
            let [r, g, b] = run.color;
            let mut brush = Paint::default();
            brush.set_color_rgba8(r, g, b, 255);
            for glyph in &shape.glyphs {
                let path = outlines.entry((run.font, glyph.id)).or_insert_with(|| {
                    let mut outline = Outline(PathBuilder::new());
                    face.outline_glyph(GlyphId(glyph.id), &mut outline)?;
                    outline.0.finish()
                });
                if let Some(path) = path {
                    let transform = Transform::from_row(
                        pixels,
                        0.0,
                        slant,
                        -pixels,
                        SCALE * (pen + glyph.x),
                        SCALE * (placed.baseline - glyph.y),
                    );
                    image.fill_path(path, &brush, FillRule::Winding, transform, None);
                }
            }
            let width = *shape.edges.last().unwrap();
            if run.underline && width > 0.0 {
                let metrics = face.underline_metrics();
                let y = placed.baseline
                    - metrics.map_or(-run.size * 0.1, |m| m.position as f32 * font_scale);
                let stroke = metrics.map_or(run.size * 0.05, |m| m.thickness as f32 * font_scale);
                if let Some(rect) = Rect::from_xywh(
                    pen * SCALE,
                    y * SCALE,
                    width * SCALE,
                    (stroke * SCALE).max(1.0),
                ) {
                    image.fill_rect(rect, &brush, Transform::identity(), None);
                }
            }
            pen += width;
        }
    }
    Ok(image)
}

/// Glyph outline as PDF path operators in font units.
#[derive(Default)]
struct PdfOutline {
    path: String,
    last: (f32, f32),
}

impl PdfOutline {
    // Formatting into a String cannot fail.
    fn push(&mut self, points: &[(f32, f32)], operator: &str) {
        for (x, y) in points {
            let _ = write!(self.path, "{x:.2} {y:.2} ");
        }
        self.path.push_str(operator);
        self.path.push('\n');
        if let Some(&point) = points.last() {
            self.last = point;
        }
    }
}

impl OutlineBuilder for PdfOutline {
    fn move_to(&mut self, x: f32, y: f32) {
        self.push(&[(x, y)], "m");
    }
    fn line_to(&mut self, x: f32, y: f32) {
        self.push(&[(x, y)], "l");
    }
    fn quad_to(&mut self, x: f32, y: f32, x1: f32, y1: f32) {
        // PDF paths only have cubic curves.
        let toward = |from: f32, control: f32| from + (control - from) * 2.0 / 3.0;
        let (x0, y0) = self.last;
        self.push(
            &[
                (toward(x0, x), toward(y0, y)),
                (toward(x1, x), toward(y1, y)),
                (x1, y1),
            ],
            "c",
        );
    }
    fn curve_to(&mut self, x: f32, y: f32, x1: f32, y1: f32, x2: f32, y2: f32) {
        self.push(&[(x, y), (x1, y1), (x2, y2)], "c");
    }
    fn close(&mut self) {
        self.push(&[], "h");
    }
}

/// A reusable form for one glyph, or None for glyphs without ink. The form
/// takes its fill color from the page content that draws it.
fn glyph_form(face: &Face<'_>, id: u16) -> Result<Option<Stream>> {
    let mut outline = PdfOutline::default();
    let Some(bounds) = face.outline_glyph(GlyphId(id), &mut outline) else {
        return Ok(None);
    };
    outline.path.push_str("f\n");
    let bbox: Vec<Object> = vec![
        (i64::from(bounds.x_min) - 1).into(),
        (i64::from(bounds.y_min) - 1).into(),
        (i64::from(bounds.x_max) + 1).into(),
        (i64::from(bounds.y_max) + 1).into(),
    ];
    let mut form = Stream::new(
        dictionary! { "Type" => "XObject", "Subtype" => "Form", "BBox" => bbox },
        outline.path.into_bytes(),
    );
    form.compress()?;
    Ok(Some(form))
}

/// Draw the placed lines as vector glyphs, at the coordinates `paint` uses.
fn draw_lines(
    pdf: &mut Document,
    forms: &mut Dictionary,
    known: &mut HashMap<(usize, u16), bool>,
    page: &Page,
    request: &Request,
    faces: &[Face<'_>],
) -> Result<String> {
    let mut content = String::new();
    for placed in &page.lines {
        let mut pen = placed.left;
        for (run, shape) in &placed.parts {
            let face = &faces[run.font];
            let scale = run.size / face.units_per_em() as f32;
            let slant = if request.fonts[run.font].slant {
                scale * 0.22
            } else {
                0.0
            };
            let [r, g, b] = run.color.map(|channel| f32::from(channel) / 255.0);
            writeln!(content, "{r:.4} {g:.4} {b:.4} rg")?;
            for glyph in &shape.glyphs {
                let key = (run.font, glyph.id);
                let name = format!("G{}_{}", run.font, glyph.id);
                let inked = match known.get(&key) {
                    Some(&inked) => inked,
                    None => {
                        let form = glyph_form(face, glyph.id)?;
                        let inked = form.is_some();
                        if let Some(form) = form {
                            forms.set(name.clone(), pdf.add_object(form));
                        }
                        known.insert(key, inked);
                        inked
                    }
                };
                if inked {
                    let x = pen + glyph.x;
                    let y = request.height - placed.baseline + glyph.y;
                    writeln!(
                        content,
                        "q {scale:.8} 0 {slant:.8} {scale:.8} {x:.4} {y:.4} cm /{name} Do Q"
                    )?;
                }
            }
            let width = *shape.edges.last().unwrap();
            if run.underline && width > 0.0 {
                let metrics = face.underline_metrics();
                let top = placed.baseline
                    - metrics.map_or(-run.size * 0.1, |m| m.position as f32 * scale);
                let stroke = metrics
                    .map_or(run.size * 0.05, |m| m.thickness as f32 * scale)
                    .max(1.0 / SCALE);
                let bottom = request.height - top - stroke;
                writeln!(content, "{pen:.4} {bottom:.4} {width:.4} {stroke:.4} re f")?;
            }
            pen += width;
        }
    }
    Ok(content)
}

/// Previews, printing and PDF export share this searchable, tagged PDF. Its
/// vector glyphs come from the same layout as the editing canvas.
fn write_reader_pdf(
    output: &std::ffi::OsStr,
    pages: &[Page],
    request: &Request,
    faces: &[Face<'_>],
) -> Result<()> {
    let mut pdf = Document::with_version("1.5");
    let parent = pdf.new_object_id();
    let resources = pdf.new_object_id();
    let structure = pdf.new_object_id();
    let body = pdf.new_object_id();
    let mut page_ids = Vec::new();
    let mut elements: Vec<Object> = Vec::new();
    let mut parents: Vec<Object> = Vec::new();
    let mut forms = Dictionary::new();
    let mut known = HashMap::new();
    let characters: Vec<_> = request
        .paragraphs
        .iter()
        .flat_map(|paragraph| &paragraph.runs)
        .flat_map(|run| run.text.chars())
        .filter(|&ch| ch != '\n')
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let mut font_resources = Dictionary::new();
    let mut codes = HashMap::new();
    let marker_bottom = -TEXT_MARKER_HEIGHT / 2;
    let marker_top = TEXT_MARKER_HEIGHT / 2;
    let marker = pdf.add_object(Stream::new(
        dictionary! {},
        format!(
            "1000 0 0 {marker_bottom} 1000 {marker_top} d1\n0 {marker_bottom} 1000 {TEXT_MARKER_HEIGHT} re f"
        )
        .into_bytes(),
    ));
    for (subset, group) in characters.chunks(200).enumerate() {
        // Invisible Type 3 glyphs supply selection boundaries and Unicode text.
        // Both geometry and visible paint come from the same Rust placement.
        let mut cmap = String::from(
            "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n/CMapName /GitDocText def\n/CMapType 2 def\n/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n",
        );
        for (block, chunk) in group.chunks(100).enumerate() {
            writeln!(cmap, "{} beginbfchar", chunk.len())?;
            for (index, ch) in chunk.iter().enumerate() {
                let code = block * 100 + index + 1;
                let encoded: String = ch
                    .encode_utf16(&mut [0; 2])
                    .iter()
                    .map(|unit| format!("{unit:04X}"))
                    .collect();
                writeln!(cmap, "<{code:02X}> <{encoded}>")?;
                codes.insert(*ch, (subset, code));
            }
            cmap.push_str("endbfchar\n");
        }
        cmap.push_str("endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n");
        let unicode = pdf.add_object(Stream::new(dictionary! {}, cmap.into_bytes()));
        let mut differences = vec![Object::Integer(1)];
        differences.extend((0..group.len()).map(|_| Object::Name(b"mark".to_vec())));
        let font = pdf.add_object(dictionary! {
            "Type" => "Font", "Subtype" => "Type3", "Name" => "GitDocText",
            "FontBBox" => vec![0.into(), marker_bottom.into(), 1000.into(), marker_top.into()],
            "FontMatrix" => vec![0.001.into(), 0.into(), 0.into(), 0.001.into(), 0.into(), 0.into()],
            "CharProcs" => dictionary! { "mark" => marker },
            "Encoding" => dictionary! { "Type" => "Encoding", "Differences" => differences },
            "FirstChar" => 1, "LastChar" => group.len() as i64,
            "Widths" => vec![Object::Integer(1000); group.len()],
            "ToUnicode" => unicode,
        });
        font_resources.set(format!("T{subset}"), font);
    }

    for (index, page) in pages.iter().enumerate() {
        let page_id = pdf.new_object_id();
        let drawing = draw_lines(&mut pdf, &mut forms, &mut known, page, request, faces)?;
        // The invisible text carries the tagged content; its drawing is decoration.
        let mut content = format!("/Artifact BMC\nq\n{drawing}Q\nEMC\nq /Invisible gs\n");
        let mut marked: Vec<Object> = Vec::new();
        for placement in &page.placements {
            if placement.glyph_boxes.is_empty() {
                continue;
            }
            let mark = marked.len() as i64;
            let element = pdf.add_object(dictionary! {
                "Type" => "StructElem", "S" => "P", "P" => body, "Pg" => page_id, "K" => mark,
            });
            marked.push(element.into());
            elements.push(element.into());
            writeln!(content, "/P <</MCID {mark}>> BDC\nBT 3 Tr")?;
            let chars: Vec<_> = request.paragraphs[placement.word_order]
                .runs
                .iter()
                .flat_map(|run| run.text.chars())
                .collect();
            for &(index, [left, top, right, bottom]) in &placement.glyph_boxes {
                if let Some(&(subset, code)) = codes.get(&chars[index]) {
                    let width = (right - left) * request.width;
                    // Keep the full selection box, but give geometric text
                    // extractors a smaller nominal size so adjacent rows stay separate.
                    let vertical_scale =
                        (bottom - top) * request.height * (1000.0 / TEXT_MARKER_HEIGHT as f32);
                    let x = left * request.width;
                    let y = (1.0 - (top + bottom) / 2.0) * request.height;
                    writeln!(
                        content,
                        "/T{subset} 1 Tf {width:.4} 0 0 {vertical_scale:.4} {x:.4} {y:.4} Tm <{code:02X}> Tj"
                    )?;
                }
            }
            content.push_str("ET\nEMC\n");
        }
        content.push_str("Q\n");
        let mut stream = Stream::new(dictionary! {}, content.into_bytes());
        stream.compress()?;
        let contents = pdf.add_object(stream);
        parents.push((index as i64).into());
        parents.push(marked.into());
        pdf.objects.insert(
            page_id,
            Object::Dictionary(dictionary! {
                "Type" => "Page", "Parent" => parent, "Contents" => contents,
                "Resources" => resources, "StructParents" => index as i64, "Tabs" => "S",
            }),
        );
        page_ids.push(Object::Reference(page_id));
    }
    pdf.objects.insert(
        resources,
        Object::Dictionary(dictionary! {
            "XObject" => forms,
            "Font" => font_resources,
            "ExtGState" => dictionary! { "Invisible" => dictionary! {"ca" => 0, "CA" => 0} },
        }),
    );
    pdf.objects.insert(
        body,
        Object::Dictionary(dictionary! {
            "Type" => "StructElem", "S" => "Document", "P" => structure, "K" => elements,
        }),
    );
    pdf.objects.insert(
        structure,
        Object::Dictionary(dictionary! {
            "Type" => "StructTreeRoot", "K" => body,
            "ParentTree" => dictionary! { "Nums" => parents },
            "ParentTreeNextKey" => pages.len() as i64,
        }),
    );
    pdf.objects.insert(
        parent,
        Object::Dictionary(dictionary! {
            "Type" => "Pages", "Count" => page_ids.len() as i64, "Kids" => page_ids,
            "MediaBox" => vec![0.into(), 0.into(), request.width.into(), request.height.into()],
        }),
    );
    let catalog = pdf.add_object(dictionary! {
        "Type" => "Catalog", "Pages" => parent, "StructTreeRoot" => structure,
        "MarkInfo" => dictionary! { "Marked" => true },
    });
    pdf.trailer.set("Root", catalog);
    pdf.save(PathBuf::from(output))?;
    Ok(())
}

fn read_fonts(fonts: &[Font]) -> Result<HashMap<PathBuf, Vec<u8>>> {
    let mut data = HashMap::new();
    for font in fonts {
        if !data.contains_key(&font.path) {
            data.insert(font.path.clone(), fs::read(&font.path)?);
        }
    }
    Ok(data)
}

fn font_faces<'a>(fonts: &[Font], data: &'a HashMap<PathBuf, Vec<u8>>) -> Result<Vec<Face<'a>>> {
    fonts
        .iter()
        .map(|font| {
            Face::from_slice(&data[&font.path], font.index)
                .ok_or_else(|| "Unsupported DOCX font".into())
        })
        .collect()
}

#[derive(Deserialize, Serialize)]
struct PagePlan {
    width: f32,
    height: f32,
    lines: Vec<PlacedLine>,
}

fn write_png(output: PathBuf, image: Pixmap) -> Result<()> {
    PngEncoder::new_with_quality(
        io::BufWriter::new(fs::File::create(output)?),
        CompressionType::Fast,
        FilterType::NoFilter,
    )
    .write_image(
        image.data(),
        image.width(),
        image.height(),
        ExtendedColorType::Rgba8,
    )?;
    Ok(())
}

pub(crate) fn run() -> Result<Value> {
    let mut args = env::args_os().skip(2).map(PathBuf::from);
    let output = args.next().ok_or(UNSUPPORTED)?;
    if let Some(plan) = args.next() {
        let fonts: Vec<Font> = serde_json::from_reader(io::stdin().lock())?;
        let page: PagePlan = serde_json::from_reader(io::BufReader::new(fs::File::open(plan)?))?;
        let font_data = read_fonts(&fonts)?;
        let faces = font_faces(&fonts, &font_data)?;
        write_png(
            output,
            paint(&page.lines, page.width, page.height, &fonts, &faces)?,
        )?;
        return Ok(json!({}));
    }

    let request: Request = serde_json::from_reader(io::stdin().lock())?;
    let font_data = read_fonts(&request.fonts)?;
    let faces = font_faces(&request.fonts, &font_data)?;
    let pages = layout(&request, &faces)?;
    match output.extension().and_then(|ext| ext.to_str()) {
        Some("pdf") => {
            write_reader_pdf(output.as_os_str(), &pages, &request, &faces)?;
            Ok(json!({"count": pages.len()}))
        }
        Some("json") => {
            // The canvas owns this revision directory. A page plan contains
            // all paint coordinates, so visiting it never reshapes the body.
            let mut locations = Vec::new();
            for (index, page) in pages.into_iter().enumerate() {
                let path = output.with_file_name(format!("{}.json", index + 1));
                let mut file = io::BufWriter::new(fs::File::create(path)?);
                serde_json::to_writer(
                    &mut file,
                    &PagePlan {
                        width: request.width,
                        height: request.height,
                        lines: page.lines,
                    },
                )?;
                io::Write::flush(&mut file)?;
                locations.push(page.placements);
            }
            serde_json::to_writer(fs::File::create(output)?, &locations)?;
            Ok(json!({"count": locations.len()}))
        }
        _ => {
            let number = request
                .follow_order
                .and_then(|order| {
                    pages
                        .iter()
                        .position(|page| {
                            page.placements.iter().any(|item| item.word_order == order)
                        })
                        .map(|index| index + 1)
                })
                .unwrap_or_else(|| request.number.clamp(1, pages.len()));
            write_png(
                output,
                paint(
                    &pages[number - 1].lines,
                    request.width,
                    request.height,
                    &request.fonts,
                    &faces,
                )?,
            )?;
            Ok(
                json!({"page": number, "pages": pages.into_iter().map(|page| page.placements).collect::<Vec<_>>()}),
            )
        }
    }
}
