//! Print layout for CSV and TSV tables, whose cells hold literal text only.
//! Shaping and the searchable PDF come from the Word body compositor.
use super::{
    Align, Font, LineRule, Page, Paragraph, PlacedLine, Placement, Request, Run, RunStyle,
    font_faces, paragraph_lines, read_fonts, shape, write_reader_pdf,
};
use crate::pdf::Result;
use rustybuzz::Face;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{collections::BTreeMap, env, io};

// Default Calc page and cell geometry, in points.
const PAPER: [f32; 2] = [595.276, 841.89];
const MARGIN: f32 = 56.693;
/// Height reserved for the header, and again for the footer.
const BAND: f32 = 21.26;
const FONT_SIZE: f32 = 10.0;
const PADDING: f32 = 1.0;
/// Fitted columns are two 96 DPI pixels wider than their padded text.
const COLUMN_GAP: f32 = 1.5;
const COLUMN_WIDTH: f32 = 64.0;
const ROW_HEIGHT: f32 = 12.8;
/// Fitted rows are this much lower than their padded text.
const ROW_TRIM: f32 = 1.15;

#[derive(Deserialize)]
struct Table {
    fonts: Vec<Font>,
    cells: Vec<Cell>,
}

/// One cell with text. Each run names the font that covers its characters.
#[derive(Deserialize)]
struct Cell {
    row: usize,
    column: usize,
    runs: Vec<(String, usize)>,
}

fn style(font: usize) -> RunStyle {
    RunStyle {
        font,
        size: FONT_SIZE,
        color: [0; 3],
        underline: false,
        spacing: 0.0,
    }
}

fn paragraph(id: usize, runs: Vec<(String, usize)>) -> Paragraph {
    Paragraph {
        id: id as u64,
        runs: runs
            .into_iter()
            .map(|(text, font)| Run {
                text,
                style: style(font),
            })
            .collect(),
        before: 0.0,
        after: 0.0,
        line: 1.0,
        rule: LineRule::Auto,
        align: Align::Left,
        new_page: false,
        keep_lines: false,
        keep_next: false,
    }
}

/// Page number and offset for each row or column. Pages break between them.
fn paginate(sizes: &[f32], limit: f32) -> Result<Vec<(usize, f32)>> {
    let mut page = 0;
    let mut used = 0.0;
    let mut places = Vec::with_capacity(sizes.len());
    for &size in sizes {
        // Calc cuts such a cell at the paper edge. The caller must not lose text.
        if size > limit {
            return Err("A row or column is larger than the printed page".into());
        }
        if used + size > limit {
            page += 1;
            used = 0.0;
        }
        places.push((page, used));
        used += size;
    }
    Ok(places)
}

fn layout(request: &Request, places: &[(usize, usize)], faces: &[Face<'_>]) -> Result<Vec<Page>> {
    let rows = places.iter().map(|place| place.0 + 1).max().unwrap_or(0);
    let columns = places.iter().map(|place| place.1 + 1).max().unwrap_or(0);
    let mut heights = vec![ROW_HEIGHT; rows];
    let mut widths = vec![0.0_f32; columns];
    let mut cells = Vec::with_capacity(places.len());
    for (paragraph, &(row, column)) in request.paragraphs.iter().zip(places) {
        // Shape quoted tabs with a space's advance. A space occupies the same byte
        // and character counts, so PDF text can still map back to the literal tab.
        let display_text: String = paragraph
            .runs
            .iter()
            .flat_map(|run| run.text.chars())
            .map(|ch| if ch == '\t' { ' ' } else { ch })
            .collect();
        // Columns grow to fit, so only line breaks inside the field start a line.
        let lines = paragraph_lines(paragraph, &display_text, faces, f32::MAX)?;
        let width = lines.iter().map(|line| line.width).fold(0.0, f32::max);
        let height: f32 = lines.iter().map(|line| line.ascent + line.descent).sum();
        widths[column] = widths[column].max(width + 2.0 * PADDING + COLUMN_GAP);
        heights[row] = heights[row].max(height + 2.0 * PADDING - ROW_TRIM);
        cells.push((lines, height));
    }
    for width in &mut widths {
        if *width == 0.0 {
            *width = COLUMN_WIDTH;
        }
    }
    let row_places = paginate(&heights, request.height - 2.0 * (MARGIN + BAND))?;
    let column_places = paginate(&widths, request.width - 2.0 * MARGIN)?;

    // Pages run down the sheet before moving right. Pages without text are skipped.
    let mut pages = BTreeMap::<(usize, usize), Page>::new();
    for (order, ((lines, height), &(row, column))) in cells.into_iter().zip(places).enumerate() {
        let (row_page, row_top) = row_places[row];
        let (column_page, column_left) = column_places[column];
        let page = pages.entry((column_page, row_page)).or_default();
        let left = MARGIN + column_left + PADDING;
        let mut top = MARGIN + BAND + row_top + heights[row] - PADDING - height;
        let mut glyph_boxes = Vec::new();
        for line in lines {
            let bottom = top + line.ascent + line.descent;
            let mut pen = left;
            let mut index = line.start;
            for (_, shaped) in &line.parts {
                for edge in shaped.edges.windows(2) {
                    glyph_boxes.push((
                        index,
                        [
                            (pen + edge[0]) / request.width,
                            top / request.height,
                            (pen + edge[1]) / request.width,
                            bottom / request.height,
                        ],
                    ));
                    index += 1;
                }
                pen += shaped.edges.last().unwrap();
            }
            page.lines.push(PlacedLine {
                left,
                baseline: top + line.ascent,
                parts: line
                    .parts
                    .into_iter()
                    .map(|(run, shaped)| (run.style, shaped))
                    .collect(),
            });
            top = bottom;
        }
        // The PDF writer needs only the characters and their boxes.
        page.placements.push(Placement {
            id: order as u64,
            word_order: order,
            bounds: [0.0; 4],
            ink: [0.0; 4],
            word_rows: Vec::new(),
            glyph_boxes,
            baselines: Vec::new(),
        });
    }
    if pages.is_empty() {
        return Ok(vec![Page::default()]);
    }
    let mut pages: Vec<_> = pages.into_values().collect();
    for (index, page) in pages.iter_mut().enumerate() {
        let shaped = shape(&faces[0], &format!("Page {}", index + 1), style(0))?;
        let width = shaped.edges.last().unwrap();
        page.lines.push(PlacedLine {
            left: (request.width - width) / 2.0,
            baseline: request.height - MARGIN - FONT_SIZE / 4.0,
            parts: vec![(style(0), shaped)],
        });
    }
    Ok(pages)
}

pub(crate) fn run() -> Result<Value> {
    let output = env::args_os()
        .nth(2)
        .ok_or("A table PDF path is required")?;
    let table: Table = serde_json::from_reader(io::stdin().lock())?;
    let mut places = Vec::with_capacity(table.cells.len());
    let mut paragraphs = Vec::with_capacity(table.cells.len());
    for (id, cell) in table.cells.into_iter().enumerate() {
        places.push((cell.row, cell.column));
        paragraphs.push(paragraph(id, cell.runs));
    }
    let request = Request {
        width: PAPER[0],
        height: PAPER[1],
        margins: [MARGIN; 4],
        fonts: table.fonts,
        paragraphs,
        number: 1,
        follow_order: None,
    };
    let data = read_fonts(&request.fonts)?;
    let faces = font_faces(&request.fonts, &data)?;
    let pages = layout(&request, &places, &faces)?;
    write_reader_pdf(&output, &pages, &request, &faces)?;
    Ok(json!({"count": pages.len()}))
}
