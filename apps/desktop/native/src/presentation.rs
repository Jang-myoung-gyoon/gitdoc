mod caret_format;
mod doc_keys;
mod docx_selection;
pub(crate) mod find_replace;
mod hangul_pages;
mod hangul_ribbon;
mod hangul_input_frame;
mod object_move;
#[cfg(all(test, target_os = "macos"))]
pub(crate) mod pixel_qa;
mod shape_tools;
mod table_cells;
mod table_clipboard;
mod text_history;
mod text_marks;
mod text_sizes;
mod toolbar;
mod workspace;

use crate::editor_fonts::{Fonts, PreviewFont, RunEffects, Span, change_bounds, preview_spans};
use crate::pages::PageImage;
use eframe::egui::*;
use serde_json::{Value, json};
use shape_tools::PageShape;
use std::{
    cmp::Ordering,
    collections::{BTreeSet, HashMap, HashSet},
};

#[derive(Clone, Copy, Hash, PartialEq, Eq)]
struct Target {
    id: u64,
    cell: Option<[usize; 2]>,
}

impl Target {
    fn read(value: &Value) -> Option<Self> {
        Some(Self {
            id: value["id"].as_u64()?,
            cell: value["cell"]
                .as_array()
                .and_then(|a| Some([a.first()?.as_u64()? as usize, a.get(1)?.as_u64()? as usize])),
        })
    }

    fn json(self) -> Value {
        match self.cell {
            Some(cell) => json!({"id": self.id, "cell": cell}),
            None => json!({"id": self.id}),
        }
    }
}

struct Object {
    target: Target,
    bounds: [f32; 4],
    ink: Option<[f32; 4]>,
    inset: [f32; 2],
    size: f32,
    group: bool,
    parent: Option<u64>,
    text: Option<String>,
    blank_caret: bool,
    grow_text: bool,
    name: String,
    align: Vec<String>,
    word_paragraph: Option<usize>,
    word_cell: Option<[usize; 2]>,
    in_word_cell: bool,
    docx_breaks: bool,
    word_cell_box: Option<[f32; 4]>,
    word_order: Option<usize>,
    word_rows: Vec<docx_selection::Row>,
    hangul_rows: Vec<docx_selection::Row>,
    native_body: bool,
    hangul_fragment_start: usize,
    hangul_format: bool,
    hangul_paragraph_format: bool,
    hangul_fragment: bool,
    hangul_character_effects: bool,
    hangul_character_sizes: Vec<(usize, f32)>,
    word_character_sizes: Vec<(usize, Option<f32>)>,
    fonts: Vec<Span>,
    font_names: Vec<(usize, String)>,
    baselines: Vec<(usize, f32, f32)>,
    glyph_boxes: Vec<(usize, [f32; 4])>,
    font_reference: String,
    text_marks: Vec<(usize, u8)>,
}

impl Object {
    fn word_character_size(&self, index: usize) -> Option<f32> {
        let end = self.word_character_sizes.partition_point(|(offset, _)| *offset <= index);
        self.word_character_sizes.get(end.checked_sub(1)?)?.1
    }

    fn read(value: &Value) -> Option<Self> {
        Some(Self {
            target: Target::read(value)?,
            bounds: serde_json::from_value(value["box"].clone()).ok()?,
            ink: serde_json::from_value(value["ink"].clone()).ok(),
            inset: serde_json::from_value(value["inset"].clone()).unwrap_or([0.0, 0.0]),
            size: value["size"].as_f64().unwrap_or(18.0) as f32,
            group: value["group"] == true,
            parent: value["parent"].as_u64(),
            text: value["text"].as_str().map(str::to_owned),
            blank_caret: value["blank_caret"] == true,
            grow_text: value["grow_text"] == true,
            name: value["name"].as_str().unwrap_or("").to_owned(),
            word_paragraph: value["word_paragraph"].as_u64().and_then(|n| usize::try_from(n).ok()),
            word_cell: serde_json::from_value(value["word_cell"].clone()).ok(),
            in_word_cell: value["in_word_cell"] == true,
            docx_breaks: value["docx_breaks"] == true,
            word_cell_box: serde_json::from_value(value["word_cell_box"].clone()).ok(),
            word_order: value["word_order"].as_u64().map(|order| order as usize),
            word_rows: serde_json::from_value(value["word_rows"].clone()).unwrap_or_default(),
            hangul_rows: serde_json::from_value(value["hangul_rows"].clone()).unwrap_or_default(),
            native_body: value["native_body"] == true,
            hangul_fragment_start: value["hangul_fragment"][0].as_u64().unwrap_or_default() as usize,
            hangul_format: value["hangul_format"] == true,
            hangul_paragraph_format: value["hangul_paragraph_format"] == true,
            hangul_fragment: value["hangul_fragment"].is_array(),
            hangul_character_effects: value["hangul_character_effects"] == true,
            hangul_character_sizes: serde_json::from_value(value["hangul_character_sizes"].clone()).unwrap_or_default(),
            word_character_sizes: serde_json::from_value(value["word_character_sizes"].clone()).unwrap_or_default(),
            align: serde_json::from_value(value["align"].clone()).unwrap_or_default(),
            fonts: serde_json::from_value(value["fonts"].clone()).unwrap_or_default(),
            font_names: serde_json::from_value(value["font_names"].clone()).unwrap_or_default(),
            baselines: serde_json::from_value(value["baselines"].clone()).unwrap_or_default(),
            glyph_boxes: serde_json::from_value(value["glyph_boxes"].clone()).unwrap_or_default(),
            text_marks: serde_json::from_value(value["text_marks"].clone()).unwrap_or_default(),
            font_reference: value["text"].as_str().unwrap_or("").replace('\u{000b}', "\n"),
        })
    }
}

#[derive(serde::Deserialize)]
struct PageTable {
    address: Vec<u32>,
    #[serde(rename = "box")]
    bounds: Option<[f32; 4]>,
    #[serde(default)]
    label: String,
    rows: u32,
    columns: u32,
    #[serde(default)]
    cells: Vec<table_cells::PageCell>,
    #[serde(default)]
    editable_grid: bool,
    #[serde(default)]
    layout_grid: bool,
    #[serde(default)]
    subdivision: bool,
    #[serde(default)]
    repeat_header: Option<bool>,
    #[serde(default)]
    fragment: bool,
}

struct Text {
    target: Target,
    original: String,
    value: String,
    focus: bool,
    cursor: Option<usize>,
    rendered_range: Option<text::CCursorRange>,
    caret_since: f64,
    font_selection: Option<text::CCursorRange>,
    sizes: Vec<Option<u16>>,
    typing_size: Option<u16>,
    marks: Vec<Option<text_marks::Override>>,
    typing_marks: text_marks::Override,
    mark_generation: u64,
    hangul_replacement: Option<[usize; 2]>,
    history: text_history::History,
}

impl Text {
    fn keeps_word_blocks(&self) -> bool {
        !self.value.trim().is_empty() && !self.value.contains('\n')
    }

    fn source_range(&self, selection: [usize; 2]) -> [usize; 2] {
        let (prefix, old_suffix, new_suffix) = hangul_input_frame::replacement_bounds(self);
        selection.map(|index| {
            if index <= prefix {
                index
            } else if index >= new_suffix {
                old_suffix + index - new_suffix
            } else {
                prefix
            }
        })
    }

    fn changed(&self) -> bool {
        self.value != self.original || !self.sizes.is_empty() || !self.marks.is_empty()
    }

    fn request(&self) -> Value {
        let replacement = hangul_input_frame::replacement(self);
        json!({
            "sizes": text_sizes::runs(&self.sizes),
            "marks": text_marks::runs(&self.marks),
            "word_replacement": if self.marks.is_empty() { None } else { replacement },
            "target": self.target.json(), "text": self.value,
            "hangul_replacement": replacement,
            "undo": self.history.committed_steps(&self.original),
        })
    }
}

struct TextResume {
    target: Target,
    range: Option<text::CCursorRange>,
    font_changed: bool,
    docx_order: Option<usize>,
}

struct HangulPageRequest {
    page: usize,
    caret: Option<(Target, usize)>,
}

impl HangulPageRequest {
    fn matches(&self, result: &Value) -> bool {
        let count = result["count"].as_u64().unwrap_or(1).max(1) as usize;
        if result["page"].as_u64() == Some(self.page.clamp(1, count) as u64) {
            return true;
        }
        let Some((target, offset)) = self.caret else { return false };
        let Some([first, last]) = serde_json::from_value::<[usize; 2]>(
            result["hangul_selection"].clone(),
        ).ok() else { return false };
        first == last && Target::read(&result["selected"]) == Some(target)
            && result["objects"].as_array().into_iter().flatten().any(|object| {
                let start = object["hangul_fragment"][0].as_u64().unwrap_or(0) as usize;
                Target::read(object) == Some(target)
                    && start.checked_add(first) == Some(offset)
                    && object["text"].as_str().is_some_and(|text| first <= text.chars().count())
            })
    }
}

struct FontPreview {
    reference: String,
    family: String,
    range: std::ops::Range<usize>,
    spans: Option<Vec<Span>>,
}

struct PendingInput {
    submitted: String,
    sizes: Vec<Option<u16>>,
    marks: Vec<Option<text_marks::Override>>,
    font: Option<FontPreview>,
    history: Option<text_history::History>,
    reflow: bool,
}

pub enum Command {
    Page(Value),
    Save(Value),
    ReviewDocx,
    Close,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Format {
    Slides,
    Word,
    Hangul,
}

#[derive(serde::Deserialize)]
struct WordStyle {
    id: String,
    name: String,
}

#[derive(serde::Deserialize)]
struct WordHeading {
    id: u64,
    level: u8,
    text: String,
}

fn changed_page_pixels(before: &ColorImage, after: &ColorImage) -> Option<([usize; 2], ColorImage)> {
    let [width, height] = after.size;
    let (mut left, mut top, mut right, mut bottom) = (width, height, 0, 0);
    for (row, (old, new)) in before
        .pixels
        .chunks_exact(width)
        .zip(after.pixels.chunks_exact(width))
        .enumerate()
    {
        if old == new {
            continue;
        }
        let matching = || old.iter().zip(new).map(|(a, b)| a == b);
        left = left.min(matching().position(|equal| !equal).unwrap());
        right = right.max(width - matching().rev().position(|equal| !equal).unwrap());
        top = top.min(row);
        bottom = row + 1;
    }
    (top < bottom).then(|| {
        let pixels = (top..bottom)
            .flat_map(|row| after.pixels[row * width + left..row * width + right].iter().copied())
            .collect();
        ([left, top], ColorImage::new([right - left, bottom - top], pixels))
    })
}

struct HangulDraftLayout {
    page: usize,
    revision: String,
    target: Target,
    text: String,
    rows: Vec<docx_selection::Row>,
}

struct HangulEnterFrame {
    started: std::time::Instant,
    target: Target,
    frame: Value,
    painted: Option<u64>,
}

impl HangulEnterFrame {
    fn mark_painted(&mut self, ui: &Ui, canvas: Rect, caret: Option<Rect>) {
        let stroke = ui.visuals().text_cursor.stroke;
        if stroke.width > 0.0 && stroke.color != Color32::TRANSPARENT
            && caret.is_some_and(|caret| canvas.intersect(ui.clip_rect()).contains_rect(caret))
        {
            self.painted = Some(ui.ctx().cumulative_frame_nr());
            ui.ctx().request_repaint();
        }
    }
}

pub struct Editor {
    pub page: usize,
    format: Format,
    extension: String,
    pub waiting: bool,
    pub error: Option<String>,
    count: usize,
    width: f32,
    height: f32,
    hangul_body_bottom: Option<f32>,
    hangul_pages: hangul_pages::Strip,
    hangul_reveal_caret: bool,
    hangul_queued_input: Vec<Event>,
    image: Option<TextureHandle>,
    pixels: Option<PageImage>,
    objects: Vec<Object>,
    selected: Option<Target>,
    multiple: BTreeSet<u64>,
    patched: HashSet<Target>,
    typefaces: Fonts,
    text: Option<Text>,
    mark_cache: std::cell::RefCell<text_marks::Cache>,
    pending_span_marks: Vec<(Target, Vec<(usize, u8)>)>,
    mark_history_cursor: Option<(Target, String, text::CCursorRange)>,
    next_text: Option<TextResume>,
    pending_input: Option<PendingInput>,
    pending_paragraph: Option<Text>,
    failed_paragraph: Option<Text>,
    pending_target: Option<Target>,
    pending_event: Option<Event>,
    table_paste_at_caret: bool,
    pending_insertion: Option<(&'static str, Value)>,
    find_replace: find_replace::FindReplace,
    word_find: find_replace::WordFind,
    doc_clipboard_keys: doc_keys::ClipboardKeys,
    docx_selection: docx_selection::Selection,
    word_styles: Vec<WordStyle>,
    word_style_name: String,
    word_default_font: String,
    word_headings: Vec<WordHeading>,
    show_word_headings: bool,
    word_format_copied: bool,
    word_text_copied: bool,
    object_drag: Option<Vec2>,
    page_moves: object_move::PageMoves,
    text_drag: Option<(Target, text::CCursor)>,
    resize_drag: Option<Vec2>,
    session: Id,
    history_page: usize,
    undo: bool,
    redo: bool,
    dirty: bool,
    track_changes: bool,
    zoom: f32,
    show_navigator: bool,
    show_page_outline: bool,
    show_paragraph_marks: bool,
    reveal: Option<Target>,
    font: String,
    font_size: i32,
    color: Color32,
    highlight: Color32,
    table: [u32; 2],
    table_fit: &'static str,
    table_width_mm: u32,
    page_tables: Vec<PageTable>,
    page_shapes: Vec<PageShape>,
    selected_shape: Option<usize>,
    shape_size: [u32; 2],
    doc_picture_xy: [u32; 2],
    doc_picture_crop: [u32; 4],
    toolbar_tab: toolbar::Tab,
    toolbar_more: bool,
    toolbar_collapsed: bool,
    toolbar_popup: bool,
    font_families: Vec<String>,
    hangul_language_fonts: HashMap<String, Vec<String>>,
    font_query: String,
    #[cfg(test)]
    font_picker_started: Option<std::time::Instant>,
    edit_digest: String,
    selected_table: Option<usize>,
    selected_cell: Option<usize>,
    cell_range_end: Option<usize>,
    cell_dimensions_mm: [u32; 2],
    cell_paint: table_cells::CellPaint,
    subdivision_counts: [u32; 2],
    cell_draft: Option<table_cells::CellDraft>,
    inline_cell: Option<table_cells::InlineCell>,
    next_cell: Option<table_cells::CellFocus>,
    grid_removal: Option<table_cells::GridRemoval>,
    reveal_table: bool,
    reason: String,
    saving: bool,
    focus_reason: bool,
    closing: bool,
    /// Timing event emitted on the next egui frame.
    frame_trace: Option<(u64, Value)>,
    hangul_enter_started: Option<std::time::Instant>,
    hangul_enter_frame: Option<HangulEnterFrame>,
    draft_trace: Option<(u64, Value)>,
    native_draft_trace: Option<(u64, Value)>,
    preview_enabled: bool,
    rust_docx: bool,
    docx_layout_fallback: Option<String>,
    edit_sequence: u64,
    hangul_draft_layout: Option<HangulDraftLayout>,
    native_input_frame: hangul_input_frame::NativeInputFrame,
    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
    display_epoch: u64,
    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
    display_native_page: bool,
    hangul_requested_page: Option<HangulPageRequest>,
    preview_snapshot: Option<Value>,
}

impl Editor {
    pub fn new(page: usize, session: Id, format: Format, extension: String) -> Self {
        Self {
            page,
            format,
            extension,
            waiting: true,
            error: None,
            count: 0,
            width: 720.0,
            height: 405.0,
            hangul_body_bottom: None,
            hangul_pages: Default::default(),
            hangul_reveal_caret: false,
            hangul_queued_input: Vec::new(),
            image: None,
            pixels: None,
            objects: Vec::new(),
            selected: None,
            multiple: BTreeSet::new(),
            patched: HashSet::new(),
            typefaces: Fonts::default(),
            text: None,
            mark_cache: Default::default(),
            pending_span_marks: Vec::new(),
            mark_history_cursor: None,
            next_text: None,
            pending_input: None,
            pending_paragraph: None,
            failed_paragraph: None,
            pending_target: None,
            pending_event: None,
            table_paste_at_caret: false,
            pending_insertion: None,
            find_replace: find_replace::FindReplace::default(),
            word_find: find_replace::WordFind::default(),
            doc_clipboard_keys: doc_keys::ClipboardKeys::default(),
            docx_selection: docx_selection::Selection::default(),
            word_styles: Vec::new(),
            word_style_name: String::new(),
            word_default_font: String::new(),
            word_headings: Vec::new(),
            show_word_headings: false,
            word_format_copied: false,
            word_text_copied: false,
            object_drag: None,
            page_moves: object_move::PageMoves::default(),
            text_drag: None,
            resize_drag: None,
            session,
            history_page: 0,
            undo: false,
            redo: false,
            dirty: false,
            track_changes: false,
            zoom: 100.0,
            show_navigator: true,
            show_page_outline: true,
            show_paragraph_marks: false,
            reveal: None,
            font: "Aptos".into(),
            font_size: 24,
            color: Color32::from_rgb(30, 89, 181),
            highlight: Color32::YELLOW,
            table: [2, 2],
            table_fit: "window",
            table_width_mm: 25,
            page_tables: Vec::new(),
            page_shapes: Vec::new(),
            selected_shape: None,
            shape_size: [0, 0],
            doc_picture_xy: [25, 25],
            doc_picture_crop: [0; 4],
            toolbar_tab: Default::default(),
            toolbar_more: false,
            toolbar_collapsed: false,
            toolbar_popup: false,
            font_families: Vec::new(),
            hangul_language_fonts: Default::default(),
            font_query: String::new(),
            #[cfg(test)]
            font_picker_started: None,
            edit_digest: String::new(),
            selected_table: None,
            selected_cell: None,
            cell_range_end: None,
            cell_dimensions_mm: [25, 10],
            cell_paint: table_cells::CellPaint::default(),
            subdivision_counts: [2, 2],
            cell_draft: None,
            inline_cell: None,
            next_cell: None,
            grid_removal: None,
            reveal_table: false,
            reason: String::new(),
            saving: false,
            focus_reason: false,
            closing: false,
            frame_trace: None,
            hangul_enter_started: None,
            hangul_enter_frame: None,
            draft_trace: None,
            native_draft_trace: None,
            rust_docx: false,
            docx_layout_fallback: None,
            preview_enabled: matches!(std::env::var("GITDOC_DOCX_PREVIEWS").as_deref(), Ok("all" | "merge")),
            edit_sequence: 0,
            hangul_draft_layout: None,
            native_input_frame: Default::default(),
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            display_epoch: 0,
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            display_native_page: false,
            hangul_requested_page: None,
            preview_snapshot: None,
        }
    }

    #[cfg(test)]
    pub fn update(&mut self, ctx: &Context, result: &Value) -> Result<(), String> {
        let preview = crate::bridge::decode_canvas_preview(result)?;
        self.update_background(ctx, result, preview)
    }

    pub fn update_background(
        &mut self,
        ctx: &Context,
        result: &Value,
        preview: Option<PageImage>,
    ) -> Result<(), String> {
        if self.format == Format::Hangul && self.edit_sequence > 0 {
            if result["request_sequence"].as_u64() != Some(self.edit_sequence) {
                return Ok(()); // A newer request still owns the pending input.
            }
            if self.hangul_requested_page.as_ref().is_some_and(|request| !request.matches(result)) {
                return Err("요청한 한글 페이지와 편집 프레임이 일치하지 않습니다.".into());
            }
        }
        let trace_frame = crate::bridge::tracing().then(|| ctx.cumulative_frame_nr());
        if let Some(current) = trace_frame {
            self.trace_drawn_frames(current);
        }
        self.mark_cache.get_mut().take();
        self.word_find.load_pages(&result["word_search_pages"]);
        self.docx_selection.break_pending = false;
        self.find_replace.hit = result["find_hit"].as_u64().map(|index| index as usize);
        self.find_replace.applied = result["replace_applied"] == true;
        self.word_styles = serde_json::from_value(result["word_styles"].clone()).unwrap_or_default();
        self.word_headings = serde_json::from_value(result["word_headings"].clone()).unwrap_or_default();
        if let Some(copied) = result["word_format_copied"].as_bool() {
            self.word_format_copied = copied;
        }
        if let Some(copied) = result["word_text_copied"].as_bool() {
            self.word_text_copied = copied;
        }
        self.copy_table_fragment(ctx, result);
        if result["table_clipboard"]["action"] == "paste" {
            self.table_paste_at_caret = false;
        }
        self.undo = result["undo"] == true;
        self.redo = result["redo"] == true;
        self.dirty = result["dirty"] == true;
        self.track_changes = result["track_changes"].as_bool().unwrap_or(false);
        if let Some(target) = Target::read(&result["patch"]) {
            let item = self
                .objects
                .iter_mut()
                .find(|item| item.target == target)
                .ok_or("정렬할 텍스트를 찾을 수 없습니다.")?;
            item.align = serde_json::from_value(result["patch"]["align"].clone()).unwrap_or_default();
            item.text = result["patch"]["text"].as_str().map(str::to_owned);
            if let Some(edit) = self.text.as_mut().filter(|edit| edit.target == target) {
                edit.hangul_replacement = None;
                if let Some(pending) = self.pending_input.take() {
                    edit.original = item.text.clone().unwrap_or(pending.submitted);
                } else {
                    edit.original.clone_from(&edit.value);
                    edit.history = text_history::History::default();
                    edit.focus = true;
                }
            }
            self.next_text = None;
            self.pending_target = None;
            self.patched.insert(target);
            self.waiting = false;
            self.error = None;
            return Ok(());
        }
        let page = result["page"].as_u64().filter(|&page| page > 0)
            .map_or(self.page, |page| page as usize);
        let count = result["count"].as_u64().filter(|&count| count > 0)
            .map_or(self.count.max(page), |count| count as usize);
        if page > count {
            return Err("편집 미리보기의 쪽 번호를 확인할 수 없습니다.".into());
        }
        let objects: Vec<_> = result["objects"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Object::read)
            .collect();
        let reflow = self.pending_input.as_ref().filter(|pending| pending.reflow);
        let docx_input = result["docx_input"] == true;
        let refreshed_target = docx_input.then(|| Target::read(&result["selected"])).flatten();
        let can_resume = self.text.as_ref().is_some_and(|edit| {
            let target = refreshed_target.unwrap_or(edit.target);
            objects.iter().any(|item| item.target == target && item.text.is_some())
        });
        // Pagination can split the edited paragraph across pages. Install the new page
        // even if that paragraph no longer has an editable object on it.
        let completed_reflow = reflow.is_some_and(|pending| {
            preview.is_some() && self.text.as_ref().is_some_and(|edit| {
                pending.submitted == edit.value && pending.sizes == edit.sizes && pending.marks == edit.marks
            })
        });
        let resume_hangul = completed_reflow && result["hangul_selection"].is_array();
        let keep_draft = (self.pending_input.is_some() || self.pending_paragraph.is_some())
            && !resume_hangul && (!completed_reflow || !docx_input && can_resume && self.page == page);
        if keep_draft
            && let Some(edit) = &mut self.text
            && (preview.is_none()
                || self.page != page && !docx_input
                || !can_resume)
        {
            if let Some(pending) = self.pending_input.take() {
                edit.original = pending.submitted;
                edit.hangul_replacement = None;
            }
            if let Some(saved) = self.pending_paragraph.take()
                && let Some(item) = self
                    .objects
                    .iter_mut()
                    .find(|item| item.target == saved.target)
            {
                item.text = Some(saved.value);
                self.patched.insert(item.target);
            }
            self.next_text = None;
            self.pending_target = None;
            self.waiting = false;
            self.error = Some(
                "편집은 반영됐습니다. 새 미리보기를 표시할 수 없어 현재 화면과 입력 내용을 유지합니다."
                    .into(),
            );
            return Ok(());
        }
        let pixels = preview.ok_or("편집 미리보기 이미지를 읽을 수 없습니다.")?;
        let pending_input = self.pending_input.take();
        self.pending_paragraph = None;
        let live = if keep_draft { self.text.take() } else { None };
        self.patched.clear();
        self.typefaces.update(ctx, &result["fonts"], result["native_frame"].is_object());
        if self.format == Format::Hangul {
            let same_revision = result["edit_digest"].as_str() == Some(self.edit_digest.as_str());
            let reusable = &result["hangul_reuse_prefix"];
            let retained_prefix = reusable["pages"].as_u64()
                .filter(|&limit| limit < count as u64)
                .filter(|_| reusable["base"].as_str() == Some(self.edit_digest.as_str()))
                .unwrap_or(0) as usize;
            if (same_revision || self.page <= retained_prefix) && self.page != page
                && let (Some(texture), Some(image)) = (&self.image, &self.pixels)
            {
                self.hangul_pages.retain_active(self.page, texture, image);
            }
            self.hangul_pages.update(page, count, !same_revision, [
                result["width"].as_f64().unwrap_or(720.0) as f32,
                result["height"].as_f64().unwrap_or(405.0) as f32,
            ], result, retained_prefix);
        }
        if let (true, Some(texture), Some(previous)) = (
            self.page == page && (self.format == Format::Hangul || result["immutable_image"] == true),
            self.image.as_mut(),
            self.pixels.as_ref(),
        ) && previous.size == pixels.size
        {
            if !std::sync::Arc::ptr_eq(previous, &pixels)
                && let Some((origin, patch)) = changed_page_pixels(previous, &pixels)
            {
                texture.set_partial(origin, patch, TextureOptions::LINEAR);
            }
        } else {
            self.image = Some(ctx.load_texture(
                "editor-page",
                ImageData::Color(pixels.clone()),
                TextureOptions::LINEAR,
            ));
        }
        self.pixels = Some(pixels);
        if let Some(current) = trace_frame {
            // The next egui frame is a timing milestone. Drawable presentation
            // is observed separately in the macOS display QA mode.
            let frame = json!({"edit_digest": result["edit_digest"], "page": result["page"],
                               "trace": result["trace"], "break_backend": result["break_backend"],
                               "break_render_backend": result["break_render_backend"],
                               "request_sequence": result["request_sequence"]});
            crate::bridge::trace_frame("shell_texture_queued", &frame, 0.0);
            self.hangul_enter_frame = None;
            if result["break_backend"].is_string()
                && let Some(started) = self.hangul_enter_started.take()
                && result["hangul_selection"] == json!([0, 0])
                && let Some(target) = Target::read(&result["selected"])
            {
                self.hangul_enter_frame = Some(HangulEnterFrame {
                    started, target, frame: frame.clone(), painted: None,
                });
            }
            self.frame_trace = Some((current, frame));
            ctx.request_repaint();
        }
        if self.page != page {
            self.hangul_reveal_caret = resume_hangul;
            self.multiple.clear();
            if !self.hangul_pages.clicking() {
                self.pending_insertion = None;
            }
            if self.format == Format::Hangul && result["selected"].is_object() && !resume_hangul
                && !self.hangul_pages.clicking()
            {
                self.scroll_to_hangul_page(ctx, page);
            }
        }
        self.page = page;
        if live.is_none() {
            self.history_page = self.history_page.wrapping_add(1);
        }
        self.count = count;
        self.width = result["width"].as_f64().unwrap_or(720.0) as f32;
        self.height = result["height"].as_f64().unwrap_or(405.0) as f32;
        self.hangul_body_bottom = result["hangul_body_bottom"].as_f64().map(|y| y as f32);
        self.native_input_frame.reset_for_page(result);
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        if self.format == Format::Hangul && crate::hangul_display_qa::enabled() {
            self.display_epoch += 1;
            self.display_native_page = result["native_frame"].is_object();
        }
        self.pending_span_marks.clear();
        self.objects = objects;
        self.rust_docx = result["docx_layout_backend"] == "rust";
        self.docx_layout_fallback = result["docx_layout_fallback"].as_str().map(str::to_owned);
        self.docx_selection.neighbors =
            serde_json::from_value(result["word_neighbors"].clone()).unwrap_or_default();
        self.docx_selection.draft_rows.clear();
        self.hangul_draft_layout = None;
        self.multiple.retain(|id| {
            self.objects
                .iter()
                .any(|item| item.target.id == *id && item.parent.is_none())
        });
        self.font_families =
            serde_json::from_value(result["font_families"].clone()).unwrap_or_default();
        let hangul_fonts: Vec<String> =
            serde_json::from_value(result["hangul_fonts"].clone()).unwrap_or_default();
        self.font_families.extend(hangul_fonts);
        let hangul_font_families: HashSet<String> =
            serde_json::from_value(result["hangul_font_families"].clone()).unwrap_or_default();
        self.font_families
            .sort_by_cached_key(|name| (!hangul_font_families.contains(name), name.to_lowercase()));
        self.font_families.dedup();
        self.page_moves.replace_layout(result);
        self.show_table_clipboard(result);
        self.hangul_language_fonts =
            serde_json::from_value(result["hangul_language_fonts"].clone()).unwrap_or_default();
        self.page_tables = serde_json::from_value(result["tables"].clone()).unwrap_or_default();
        self.page_shapes = serde_json::from_value(result["shapes"].clone()).unwrap_or_default();
        self.selected_shape = serde_json::from_value::<Vec<u32>>(result["shape_selection"].clone())
            .ok()
            .and_then(|address| {
                self.page_shapes
                    .iter()
                    .position(|shape| shape.address == address)
            });
        if let Some(index) = self.selected_shape {
            self.shape_size = self.page_shapes[index].size;
            self.doc_picture_xy = self.page_shapes[index].xy;
            self.doc_picture_crop = self.page_shapes[index].crop;
        }
        self.edit_digest = result["edit_digest"].as_str().unwrap_or_default().into();
        self.selected_table = None;
        self.selected_cell = None;
        self.cell_range_end = None;
        self.restore_table_selection(&result["table_selection"]);
        self.cell_draft = None;
        self.inline_cell = None;
        self.grid_removal = None;
        self.reveal_table = false;
        self.object_drag = None;
        self.text_drag = None;
        self.resize_drag = None;
        self.selected = Target::read(&result["selected"])
            .or(self.pending_target.take())
            .filter(|target| self.objects.iter().any(|item| item.target == *target));
        // Once the inserted glyphs carry the chosen marks, ordinary typing
        // can inherit them from the new page just like any other text.
        let marks_committed = completed_reflow
            && pending_input.as_ref().is_some_and(|pending| !pending.marks.is_empty());
        let typing_marks = if !marks_committed
            && (docx_input || result["docx_text_break"] == true || resume_hangul)
        {
            self.text.as_ref().map(|edit| edit.typing_marks).unwrap_or_default()
        } else {
            Default::default()
        };
        let typing_size = if docx_input || result["docx_text_break"] == true || resume_hangul {
            self.text.as_ref().and_then(|edit| edit.typing_size)
        } else {
            None
        };
        self.text = None;
        let find_selection = result["text_selection"].is_array();
        let mark_history = self.mark_history_cursor.take();
        let next_text = self.next_text.take().or_else(|| {
            if find_selection || self.format == Format::Hangul && result["hangul_selection"].is_array()
            {
                Target::read(&result["selected"]).map(|target| TextResume {
                    target,
                    range: None,
                    font_changed: false,
                    docx_order: None,
                })
            } else if let Some((target, original, range)) = mark_history
                && self.objects.iter().any(|item| item.target == target && item.font_reference == original)
            {
                Some(TextResume { target, range: Some(range), font_changed: false, docx_order: None })
            } else {
                None
            }
        });
        if let Some(mut edit) = live {
            if let Some(target) = refreshed_target {
                if target != edit.target {
                    edit.target = target;
                    edit.focus = true;
                }
            }
            if let Some(pending) = pending_input
                && pending.submitted == edit.value && pending.sizes == edit.sizes && pending.marks == edit.marks
            {
                edit.sizes.clear();
                if !edit.marks.is_empty() {
                    edit.marks.clear();
                    edit.clear_typing_marks();
                }
            }
            let baseline = self
                .objects
                .iter()
                .find(|item| item.target == edit.target)
                .and_then(|item| item.text.as_deref())
                .unwrap();
            edit.original = baseline.replace('\u{000b}', "\n");
            edit.hangul_replacement = None;
            self.selected = Some(edit.target);
            self.text = Some(edit);
        } else if let Some(TextResume {
            target,
            range,
            font_changed,
            docx_order,
        }) = next_text
        {
            let target = match docx_order {
                Some(order) => self.objects.iter()
                    .find(|item| item.word_order == Some(order)).map(|item| item.target),
                None => Some(target),
            };
            if let Some(target) = target {
                self.start_text(target, None);
            }
            if find_selection && !docx_input {
                self.reveal = target;
            }
            let range = range.or_else(|| {
                let key = if find_selection {
                    "text_selection"
                } else {
                    "hangul_selection"
                };
                let [first, last] = serde_json::from_value::<[usize; 2]>(result[key].clone()).ok()?;
                Some(text::CCursorRange::two(
                    text::CCursor::new(first),
                    text::CCursor::new(last),
                ))
            });
            if let Some(edit) = &mut self.text
                && let Some(range) = range
            {
                edit.typing_size = typing_size;
                edit.typing_marks = typing_marks;
                let limit = edit.value.chars().count();
                let range = text::CCursorRange {
                    primary: text::CCursor {
                        index: range.primary.index.min(limit),
                        ..range.primary
                    },
                    secondary: text::CCursor {
                        index: range.secondary.index.min(limit),
                        ..range.secondary
                    },
                    ..range
                };
                let id = text_id(self.session, self.history_page, edit.target);
                let mut state = TextEdit::load_state(ctx, id).unwrap_or_default();
                state.cursor.set_char_range(Some(range));
                state.store(ctx, id);
                edit.rendered_range = Some(range);
                edit.font_selection = (font_changed && !range.is_empty()).then_some(range);
                if find_selection {
                    edit.focus = false;
                }
                if let Some(focus) = result["text_selection_focus"].as_bool() {
                    edit.focus = focus;
                }
            }
        }
        self.waiting = false;
        self.error = (result["caret_unavailable"] == true)
            .then(|| "줄바꿈은 적용됐지만 새 커서 위치를 화면에서 확인할 수 없습니다.".into());
        if std::mem::take(&mut self.word_find.navigating) && result["word_search_pages"].is_array() {
            // Navigation can commit a draft and repaginate. Search the new
            // index rather than using offsets from the previous layout.
            self.word_find.clear();
            self.search_docx();
        }
        if let Some(cell) = self.next_cell.take() {
            self.focus_inline(cell);
            self.reveal_table = true;
        }
        Ok(())
    }

    pub fn show_font_preview(&mut self, ctx: &Context, face: PreviewFont) {
        let Some(input) = &mut self.pending_input else { return };
        let Some(preview) = input.font.as_mut().filter(|preview| preview.family == face.name) else {
            return;
        };
        let Some(edit) = self.text.as_ref() else { return };
        let Some(object) = self.objects.iter().find(|object| object.target == edit.target) else {
            return;
        };
        if self.typefaces.show_preview(ctx, face) {
            preview.spans = Some(preview_spans(
                &object.font_reference, &preview.reference, &object.fonts, preview.range.clone(), object.size,
            ));
            ctx.request_repaint();
        }
    }

    #[cfg(test)]
    pub fn awaiting_initial_frame(&self) -> bool {
        self.waiting && self.count == 0
    }

    pub fn keeps_committed_preview(&self) -> bool {
        // The worker commits a resident Hangul frame under the saved digest for both HWP and HWPX.
        matches!(self.extension.as_str(), "DOCX" | "HWP" | "HWPX")
    }

    pub fn release_fonts(&mut self, ctx: &Context) {
        self.typefaces.reset(ctx);
    }

    pub fn set_error(&mut self, error: String) {
        self.restore_pending_span_marks();
        if self.word_find.navigating {
            self.word_find.clear();
        }
        self.waiting = false;
        if self.hangul_pages.cancel_click() {
            self.hangul_queued_input.clear();
        }
        self.docx_selection.break_pending = false;
        self.hangul_enter_started = None;
        self.next_cell = None;
        if let Some(cell) = &mut self.inline_cell {
            self.saving = false;
            cell.refocus();
        }
        if std::mem::take(&mut self.table_paste_at_caret) && let Some(edit) = &mut self.text {
            edit.focus = true;
        }
        if let Some(pending) = self.pending_input.take()
            && let Some(history) = pending.history
            && let Some(edit) = &mut self.text
        {
            edit.history.restore_checkpoint(history);
        }
        if let Some(previous) = self.pending_paragraph.take() {
            self.failed_paragraph = Some(previous);
        }
        self.next_text = None;
        self.mark_history_cursor = None;
        if self.docx_selection.span.is_some_and(|[_, caret]| Some(caret.target) != self.selected) {
            self.docx_selection.span = None;
        }
        self.pending_target = self.selected;
        self.error = Some(error);
    }

    fn text_edit(&self) -> Option<Value> {
        self.text
            .as_ref()
            .filter(|edit| edit.changed())
            .map(Text::request)
    }

    pub(crate) fn preview_request(&mut self) -> Option<Value> {
        let snapshot = self.text.as_ref().filter(|edit| {
            self.preview_enabled && self.is_docx() && !self.rust_docx && !self.waiting && !self.saving
                && !self.closing && !self.track_changes && edit.changed() && !edit.history.composing()
        }).map(|edit| {
            let text_edit = edit.request();
            json!({"number": self.page, "revision": self.edit_digest, "text_edit": text_edit})
        });
        if snapshot == self.preview_snapshot {
            return None;
        }
        self.preview_snapshot = snapshot.clone();
        snapshot.map(|request| self.sequence_request(request))
    }

    pub(crate) fn sequence_request(&mut self, mut request: Value) -> Value {
        if self.format == Format::Hangul {
            // A body reflow can return the page containing the submitted caret.
            // Explicit page navigation still expects the requested page.
            self.hangul_requested_page = if request["operation"] == "find"
                || request["operation"] == "hangul_text_break"
            {
                None
            } else {
                request["number"].as_u64().map(|page| HangulPageRequest {
                    page: page as usize,
                    caret: request["operation"].is_null().then(|| {
                        let text = &request["text_edit"];
                        let target = Target::read(&text["target"])?;
                        let offset = usize::try_from(text["hangul_caret"].as_u64()?).ok()?;
                        let object = self.objects.iter().find(|object| object.target == target)?;
                        Some((target, object.hangul_fragment_start.checked_add(offset)?))
                    }).flatten(),
                })
            };
        }
        if self.is_docx() || self.format == Format::Hangul {
            self.edit_sequence += 1;
            request["sequence"] = json!(self.edit_sequence);
        }
        request
    }

    fn changed(&self) -> bool {
        self.dirty || self.text_edit().is_some() || self.failed_paragraph.is_some()
            || self.inline_cell.as_ref().is_some_and(table_cells::InlineCell::changed)
    }

    fn text_range(&self, ctx: &Context) -> Option<text::CCursorRange> {
        let edit = self.text.as_ref()?;
        edit.rendered_range.or_else(|| {
            TextEdit::load_state(ctx, text_id(self.session, self.history_page, edit.target))?
                .cursor.char_range()
        })
    }

    fn selection(&self, ctx: &Context) -> Option<[usize; 2]> {
        if let Some(cell) = self.inline_cell.as_ref() {
            return self.selected.map(|_| cell.selected_range());
        }
        let [first, last] = self.text_range(ctx)?.sorted_cursors();
        Some([first.index, last.index])
    }

    fn can_anchor_insertion(&self, target: Target) -> bool {
        self.objects.iter().any(|item| {
            item.target == target
                && (item.text.as_deref() == Some("") || !item.glyph_boxes.is_empty())
        })
    }

    fn has_insertion_caret(&self, ctx: &Context) -> bool {
        let Some(edit) = &self.text else { return false };
        self.selected == Some(edit.target)
            && self.can_anchor_insertion(edit.target)
            && self.selection(ctx).is_some_and(|[first, last]| {
                first == last && last <= edit.value.chars().count()
            })
    }

    fn insertion_tools(&mut self, ui: &mut Ui, action: &mut Option<(&str, Value)>) {
        let shapes = |ui: &mut Ui, action: &mut Option<(&str, Value)>| {
            let label = if self.format == Format::Slides {
                "도형"
            } else {
                "◇ 도형"
            };
            ui.menu_button(label, |ui| {
                for (label, value) in [
                    ("사각형", "rectangle"),
                    ("타원", "ellipse"),
                    ("삼각형", "triangle"),
                    ("화살표", "arrow"),
                ] {
                    if ui.button(label).clicked() {
                        *action = Some(("shape", json!(value)));
                        ui.close();
                    }
                }
            })
            .response
            .on_hover_text("본문에 기본 도형을 삽입합니다.");
        };
        let picture_ready = self.selected.is_some() && self.text_edit().is_none();
        let mut tables = |ui: &mut Ui, action: &mut Option<(&str, Value)>| {
            let label = if self.format == Format::Slides {
                "표"
            } else {
                "▦ 표"
            };
            let trigger = ui.button(label);
            Popup::menu(&trigger)
                .close_behavior(PopupCloseBehavior::CloseOnClickOutside)
                .show(|ui| {
                    ui.horizontal(|ui| {
                        ui.add(
                            DragValue::new(&mut self.table[0])
                                .range(1..=12)
                                .suffix("행"),
                        );
                        ui.add(
                            DragValue::new(&mut self.table[1])
                                .range(1..=12)
                                .suffix("열"),
                        );
                    });
                    if self.extension == "DOCX" {
                        ui.label("열 너비");
                        ui.radio_value(&mut self.table_fit, "window", "본문 폭에 맞춤");
                        ui.radio_value(&mut self.table_fit, "contents", "내용에 맞춤");
                        ui.radio_value(&mut self.table_fit, "fixed", "고정 열 너비");
                        if self.table_fit == "fixed" {
                            ui.add(
                            DragValue::new(&mut self.table_width_mm).range(1..=100).suffix(" mm"),
                        );
                        }
                    }
                    if ui.button("표 삽입").clicked() {
                        let value = if self.extension == "DOCX" && self.table_fit != "window" {
                            json!({"dimensions": self.table, "fit": self.table_fit,
                                   "width_mm": (self.table_fit == "fixed").then_some(self.table_width_mm)})
                        } else {
                            json!(self.table)
                        };
                        *action = Some(("table", value));
                        ui.close();
                    }
                });
            trigger.on_hover_text("행과 열 수를 지정해 본문에 표를 삽입합니다.");
        };
        ui.add_enabled_ui(self.count > 0, |ui| {
            if self.format == Format::Word {
                tables(ui, action);
                shapes(ui, action);
                if self.extension == "doc" {
                    button(ui, picture_ready, "그림 삽입",
                           "선택한 본문 문단에 PNG 또는 JPEG 그림을 포함합니다.", || {
                        if let Some(file) = rfd::FileDialog::new()
                            .add_filter("PNG / JPEG", &["png", "jpg", "jpeg"]).pick_file() {
                            *action = Some(("doc_picture", json!({
                                "change": "insert", "file": file, "digest": self.edit_digest
                            })));
                        }
                    });
                }
            } else {
                shapes(ui, action);
                tables(ui, action);
            }
        });
    }

    fn table_tools(&mut self, ui: &mut Ui, action: &mut Option<(&'static str, Value)>) {
        if self.page_tables.is_empty() {
            return;
        }
        let menu = if self.format == Format::Word {
            "문서 표"
        } else {
            "기존 표"
        };
        ui.menu_button(menu, |ui| {
            for (index, table) in self.page_tables.iter().enumerate() {
                let mut label =
                    format!("표 {} · {}행 × {}열", index + 1, table.rows, table.columns);
                if !table.label.is_empty() {
                    label.push_str(" · ");
                    label.push_str(&table.label);
                }
                if ui
                    .selectable_label(self.selected_table == Some(index), label)
                    .clicked()
                {
                    self.selected_table = Some(index);
                    self.selected_cell = None;
                    self.cell_range_end = None;
                    self.selected_shape = None;
                    self.reveal_table = true;
                    ui.close();
                }
            }
        });
        self.table_grid_tools(ui, action);
        self.table_cell_tools(ui, action);
        self.table_layout_tools(ui, action);
        if let Some(table) = self
            .selected_table
            .and_then(|index| self.page_tables.get(index))
        {
            if let Some(enabled) = table.repeat_header {
                button(
                    ui,
                    self.text_edit().is_none(),
                    if enabled { "제목 줄 반복 끄기" } else { "제목 줄 반복 켜기" },
                    "다음 쪽에서도 이 표의 지정된 제목 줄을 표시합니다.",
                    || {
                        *action = Some(("repeat_table_header", json!({
                            "address": table.address, "digest": self.edit_digest, "enabled": !enabled,
                        })));
                    },
                );
            }
            if self.extension == "DOCX" {
                ui.add_enabled_ui(self.docx_commands_ready(), |ui| {
                    ui.menu_button("DOCX 표 속성", |ui| {
                        for (label, command) in [
                            ("맨 아래에 빈 행 추가", "append_row"),
                            ("첫 행을 페이지마다 반복", "repeat_header"),
                            ("첫 행 반복 끄기", "no_repeat_header"),
                            ("모든 행의 페이지 분할 허용", "allow_row_split"),
                            ("모든 행의 페이지 분할 방지", "prevent_row_split"),
                        ] {
                            if ui.button(label).clicked() {
                                *action = Some(("docx_command", json!({
                                    "command": command, "address": table.address, "digest": self.edit_digest,
                                })));
                                ui.close();
                            }
                        }
                        ui.separator();
                        let id = ui.id().with(table.address.as_slice());
                        let mut description = ui.data(|data| data.get_temp::<String>(id)).unwrap_or_default();
                        ui.label("표 대체 텍스트");
                        ui.add(TextEdit::singleline(&mut description).char_limit(500));
                        if ui.button("대체 텍스트 적용").clicked() {
                            *action = Some(("docx_command", json!({
                                "command": "table_description", "address": table.address,
                                "digest": self.edit_digest, "value": description,
                            })));
                            description.clear();
                            ui.close();
                        }
                        ui.data_mut(|data| data.insert_temp(id, description));
                    });
                });
            }
            button(
                ui,
                self.text_edit().is_none() && !table.fragment,
                "표 전체 삭제",
                "표와 셀 내용을 삭제합니다. 입력 중인 본문을 먼저 반영하세요.",
                || {
                    *action = Some((
                        "delete_table",
                        json!({"address": table.address, "digest": self.edit_digest}),
                    ));
                },
            );
        }
    }

    fn engine_ready(&self) -> bool {
        !self.waiting && self.failed_paragraph.is_none()
    }

    fn can_type(&self) -> bool {
        !self.waiting || self.pending_input.is_some() || self.pending_paragraph.is_some()
    }

    fn hangul_click_allows_ime(&self, ui: &Ui) -> bool {
        ui.is_enabled() && self.engine_ready() && !self.saving && !self.closing
            && self.pending_insertion.is_none() && self.inline_cell.is_none()
            && self.cell_draft.is_none() && self.grid_removal.is_none()
            && !self.find_replace.field_focused(ui.ctx(), self.session)
    }

    fn docx_commands_ready(&self) -> bool {
        self.text_edit().is_none() && !self.track_changes
    }

    fn font_draft_to_keep(&self, operation: &str) -> Option<&Text> {
        self.text.as_ref().filter(|edit| {
            operation == "font"
                && (edit.history.composing()
                    || self.format == Format::Word
                        && edit.value != edit.original
                        && !edit.keeps_word_blocks())
        })
    }

    fn keep_typing_during_style(
        &mut self, ctx: &Context, operation: &str, family: Option<&str>, defer_draft: bool,
    ) {
        if !matches!(
            operation,
            "font"
                | "size"
                | "bold"
                | "italic"
                | "underline"
                | "strike"
                | "superscript"
                | "subscript"
                | "color"
                | "highlight"
                | "align"
                | "spacing"
                | "indent"
                | "width"
                | "tracking"
                | "space_before"
                | "space_after"
                | "word_paragraph"
                | "bullet"
                | "number"
        ) {
            return;
        }
        let range = self.text_range(ctx);
        if let Some(edit) = self.text.as_mut().filter(|edit| {
            Some(edit.target) == self.selected
                && (!edit.history.composing() || defer_draft)
                && (defer_draft || self.format != Format::Word
                    || edit.keeps_word_blocks()
                    || edit.value == edit.original)
        }) {
            let font = if operation == "font" {
                let selected = range.filter(|range| !range.is_empty());
                edit.font_selection = selected;
                family.map(|family| FontPreview {
                    reference: edit.value.clone(),
                    family: family.to_owned(),
                    range: selected.map_or(0..edit.value.chars().count().max(1), |range| {
                        let [first, last] = range.sorted_cursors();
                        first.index..last.index
                    }),
                    spans: None,
                })
            } else {
                None
            };
            // Later keystrokes form a local draft above the submitted backend checkpoint.
            self.pending_input = Some(PendingInput {
                submitted: if defer_draft { edit.original.clone() } else { edit.value.clone() },
                sizes: if defer_draft { Vec::new() } else { edit.sizes.clone() },
                marks: if defer_draft { Vec::new() } else { edit.marks.clone() },
                font,
                history: (!defer_draft).then(|| std::mem::take(&mut edit.history)),
                reflow: false,
            });
        }
    }

    fn request(&mut self, ctx: &Context, operation: &str, value: Value) -> Command {
        self.request_at(ctx, operation, value, None)
    }

    fn request_at(
        &mut self,
        ctx: &Context,
        operation: &str,
        value: Value,
        insertion_point: Option<(Target, usize)>,
    ) -> Command {
        let mark_command = value.is_boolean() && text_marks::OPERATIONS.contains(&operation);
        let word_span = (self.is_docx() && (mark_command || matches!(operation, "color" | "font" | "size")))
            .then(|| self.docx_selection.payload())
            .flatten();
        let preserve_mark_selection = self.paged_marks() && mark_command;
        if operation != "color" && word_span.is_none() && !preserve_mark_selection
            && self.mark_history_cursor.is_none()
        {
            self.docx_selection.span = None;
            self.docx_selection.x = None;
        }
        if operation == "font"
            && self.text.is_none()
            && let Some(target) = self.selected
        {
            self.start_text(target, None);
            if let Some(edit) = &mut self.text {
                let end = edit.value.chars().count();
                edit.cursor = Some(end);
                edit.rendered_range = Some(text::CCursorRange::one(text::CCursor::new(end)));
            }
        }
        let (target, selection) = match insertion_point {
            Some((target, offset)) => (Some(target), Some([offset, offset])),
            None => (self.selected, self.selection(ctx)),
        };
        // Keep uncommitted IME text and Word edits that can renumber text blocks local
        // until the next text submission. The font request still targets the source block.
        let draft = self.font_draft_to_keep(operation);
        let selection = selection.map(|range| draft.map_or(range, |edit| edit.source_range(range)));
        let defer_draft = draft.is_some();
        let target = target.map(Target::json);
        let paged_insertion =
            self.format != Format::Slides && matches!(operation, "table" | "shape");
        let changes_word_blocks = operation == "docx_command" && matches!(
            value["command"].as_str(),
            Some("page_break" | "column_break" | "page_number" | "page_count"
                | "merge_field" | "image" | "footnote" | "endnote")
        );
        let same = !paged_insertion && !changes_word_blocks
            && !matches!(
                operation,
                "page"
                    | "docx_text_break"
                    | "hangul_text_break"
                    | "find"
                    | "replace_all"
                    | "replace_current"
                    | "word_heading"
                    | "word_paste_text"
                    | "word_case"
                    | "undo"
                    | "redo"
                    | "new_slide"
                    | "duplicate_slide"
                    | "delete_slide"
                    | "slide_earlier"
                    | "slide_later"
                    | "delete_object"
                    | "delete_table"
                    | "move_page_object"
                    | "table_clipboard"
                    | "doc_shape_color"
                    | "doc_picture"
                    | "doc_table"
                    | "edit_table_cell"
                    | "edit_table_grid"
                    | "edit_table_span"
                    | "edit_table_layout"
                    | "edit_table_subdivision"
                    | "delete_shape"
                    | "shape_up"
                    | "shape_down"
                    | "shape_size"
                    | "group"
                    | "ungroup"
            );
        self.pending_target = if same { self.selected } else { None };
        if same && operation != "move_object" {
            self.next_text = self.text.as_ref().map(|edit| TextResume {
                target: edit.target,
                range: self.text_range(ctx),
                font_changed: operation == "font",
                docx_order: None,
            });
        }
        if operation == "page" {
            self.pending_insertion = None;
        }
        let number = if operation == "page" {
            value.as_u64().unwrap_or(self.page as u64)
        } else {
            self.page as u64
        };
        let mut params = json!({"number": number, "operation": operation, "value": value,
            "target": target, "ids": self.multiple, "selection": selection,
            "patch_text": operation == "align" && self.image.is_some() && self.format == Format::Slides});
        if self.format == Format::Hangul && operation == "font" && !self.edit_digest.is_empty() {
            params["font_revision"] = json!(self.edit_digest);
        }
        if self.format == Format::Hangul
            && let Some((page, zoom, bounds)) = self.hangul_pages.active_viewport
            && page as u64 == number && zoom == self.zoom
        {
            params["hangul_viewport"] = json!({"zoom":zoom,"bounds":bounds});
        }
        if let Some(span) = &word_span {
            params["text_span"] = span.clone();
        }
        // Text belongs to the current slide, including when navigating away.
        if let Some(edit) = self
            .text_edit()
            .filter(|_| !defer_draft && !matches!(operation, "undo" | "redo"))
        {
            params["text_edit"] = edit;
            params["text_page"] = json!(self.page);
        }
        let preview_family = if word_span.is_some() { None } else { params["value"].as_str() };
        self.keep_typing_during_style(ctx, operation, preview_family, defer_draft);
        self.waiting = true;
        self.error = None;
        Command::Page(params)
    }

    fn start_text(&mut self, target: Target, cursor: Option<usize>) {
        let Some(object) = self.objects.iter().find(|item| item.target == target) else {
            return;
        };
        let Some(value) = &object.text else { return };
        if let Some(Span(_, name, size, _)) = object.fonts.first() {
            let label = self.typefaces.label(name);
            if !label.is_empty() {
                self.font = label.to_owned();
            }
            if size.is_finite() && *size > 0.0 {
                self.font_size = size.round() as i32;
            }
        }
        let value = value.replace('\u{000b}', "\n");
        self.selected = Some(target);
        self.mark_cache.get_mut().take();
        self.docx_selection.draft_rows.clear();
        self.hangul_draft_layout = None;
        self.native_input_frame.begin_target();
        self.text = Some(Text {
            target,
            original: value.clone(),
            value,
            focus: true,
            cursor,
            rendered_range: None,
            caret_since: 0.0,
            font_selection: None,
            sizes: Vec::new(),
            typing_size: None,
            marks: Vec::new(),
            typing_marks: Default::default(),
            mark_generation: 0,
            hangul_replacement: None,
            history: text_history::History::default(),
        });
    }

    fn hangul_draft(&self, target: Target) -> Option<&HangulDraftLayout> {
        self.hangul_draft_layout.as_ref().filter(|layout| {
            layout.page == self.page && layout.revision == self.edit_digest && layout.target == target
        })
    }

    fn hangul_text_rows(&self, object: &Object) -> std::borrow::Cow<'_, [docx_selection::Row]> {
        if let Some((_, rows)) = self.native_hangul_geometry(object.target) {
            return std::borrow::Cow::Borrowed(rows);
        }
        match self.hangul_draft(object.target) {
            Some(layout) => std::borrow::Cow::Borrowed(&layout.rows),
            None => std::borrow::Cow::Owned(docx_selection::hangul_rows(object)),
        }
    }

    fn native_hangul_geometry(&self, target: Target) -> Option<(&str, &[docx_selection::Row])> {
        let object = self.objects.iter().find(|object| object.target == target)?;
        let edit = self.pending_paragraph.as_ref().or(self.text.as_ref())?;
        self.native_input_frame.geometry(self.page, &self.edit_digest, edit, object)
    }

    fn hangul_input_cursor(&self, object: &Object, cursor: text::CCursor) -> text::CCursor {
        let visible = self.native_hangul_geometry(object.target).map(|(visible, _)| visible)
            .or_else(|| self.hangul_draft(object.target).map(|draft| draft.text.as_str()))
            .unwrap_or(&object.font_reference);
        self.text.as_ref().filter(|edit| edit.target == object.target)
            .map_or(cursor, |edit| remap_visible_cursor(visible, &edit.value, cursor))
    }

    fn hangul_visual_range(&self, object: &Object, range: text::CCursorRange) -> text::CCursorRange {
        let visible = self.native_hangul_geometry(object.target).map(|(visible, _)| visible)
            .or_else(|| self.hangul_draft(object.target).map(|draft| draft.text.as_str()))
            .unwrap_or(&object.font_reference);
        self.text.as_ref().filter(|edit| edit.target == object.target).map_or(range, |edit| {
            text::CCursorRange::two(
                remap_visible_cursor(&edit.value, visible, range.secondary),
                remap_visible_cursor(&edit.value, visible, range.primary),
            )
        })
    }

    fn hangul_hit(&self, object: &Object, canvas: Rect, point: Pos2, near: bool)
        -> Option<([f32; 4], text::CCursor)>
    {
        let (score, cursor) = docx_selection::Row::hit(&self.hangul_text_rows(object), canvas, point, near)?;
        Some((score, self.hangul_input_cursor(object, cursor)))
    }

    fn track_rendered_selection(&mut self, ui: &Ui, canvas: Rect) -> bool {
        let hangul = self.format == Format::Hangul;
        let composing = self.text.as_ref().is_some_and(|edit| edit.history.composing());
        if self.saving || self.closing
            || (!self.engine_ready() && !(hangul && self.can_type() && self.pending_input.is_some()))
            || (if hangul { composing } else { self.text_edit().is_some() })
        {
            self.text_drag = None;
            return false;
        }
        let (position, pressed, released, down, shift) = ui.input(|input| {
            let mouse = PointerButton::Primary;
            (
                input.pointer.interact_pos(),
                input.pointer.button_pressed(mouse),
                input.pointer.button_released(mouse),
                input.pointer.button_down(mouse),
                input.modifiers.shift,
            )
        });
        if pressed
            && ui.rect_contains_pointer(canvas)
            && let Some(point) = position
            && let Some((target, cursor)) = self.rendered_cursor_at(canvas, point)
            && (!hangul || (self.engine_ready() && self.text_edit().is_none())
                || self.text.as_ref().is_some_and(|edit| edit.target == target))
            && (self.format != Format::Slides
                || (!shift && self.text.as_ref().is_some_and(|edit| edit.target == target)))
        {
            self.docx_selection.x = None;
            let word_anchor = if self.is_docx() && shift {
                self.docx_selection.span.map(|[anchor, _]| anchor)
                    .or_else(|| self.docx_point(self.text.as_ref()?.target, self.text_range(ui.ctx())?.secondary))
            } else {
                None
            };
            self.docx_selection.span = None;
            let anchor = self
                .text
                .as_ref()
                .filter(|edit| edit.target == target && shift)
                .and_then(|edit| edit.rendered_range)
                .map_or(cursor, |range| range.secondary);
            if self.text.as_ref().is_none_or(|edit| edit.target != target) {
                self.start_text(target, None);
            }
            if let Some(edit) = &mut self.text {
                edit.focus = true;
            }
            self.selected_table = None;
            self.selected_cell = None;
            self.selected_shape = None;
            self.text_drag = Some(word_anchor.map_or((target, anchor), |point| (point.target, point.cursor)));
        }
        let Some((target, anchor)) = self.text_drag else {
            return false;
        };
        let destination = position.and_then(|point| {
            if self.is_docx() && self.docx_point(target, anchor).is_some()
                && let Some((other, cursor)) = self.rendered_cursor_at(canvas, point)
                && self.docx_point(other, cursor).is_some()
            {
                return Some((other, cursor));
            }
            let object = self.objects.iter().find(|object| object.target == target)?;
            let hit = if hangul {
                self.hangul_hit(object, canvas, point, false)
            } else {
                object.rendered_hit(canvas, point, false)
            };
            Some((target, hit?.1))
        });
        if let Some((destination, cursor)) = destination
        {
            if self.text.as_ref().is_none_or(|edit| edit.target != destination) {
                self.start_text(destination, None);
            }
            let span = (target != destination).then(|| [
                self.docx_point(target, anchor).unwrap(),
                self.docx_point(destination, cursor).unwrap(),
            ]);
            self.docx_selection.span = span;
            let Some(edit) = &mut self.text else { return false };
            let range = text::CCursorRange::two(if span.is_some() { cursor } else { anchor }, cursor);
            if edit.rendered_range != Some(range) {
                edit.typing_size = None;
                edit.clear_typing_marks();
            }
            edit.cursor = None;
            edit.rendered_range = Some(range);
            edit.font_selection = None;
            let id = text_id(self.session, self.history_page, destination);
            let mut state = TextEdit::load_state(ui.ctx(), id).unwrap_or_default();
            state.cursor.set_char_range(Some(range));
            state.store(ui.ctx(), id);
            if hangul && (released || !down) {
                ui.ctx().memory_mut(|memory| memory.request_focus(id));
            }
        }
        if released || !down {
            self.text_drag = None;
        }
        true
    }

    fn submit_paragraph(&mut self, previous: Text) -> Command {
        let params = json!({"number": self.page, "text_edit": previous.request()});
        self.pending_paragraph = Some(previous);
        self.pending_target = self.selected;
        self.waiting = true;
        self.error = None;
        Command::Page(params)
    }

    fn can_retry_paragraph(&self) -> bool {
        self.failed_paragraph.as_ref().is_some_and(|edit| {
            self.format != Format::Word || edit.value == edit.original || edit.keeps_word_blocks()
        })
    }

    fn reopen_failed_paragraph(&mut self) {
        if let Some(mut previous) = self.failed_paragraph.take() {
            previous.focus = true;
            self.selected = Some(previous.target);
            self.reveal = Some(previous.target);
            self.failed_paragraph = self
                .text
                .replace(previous)
                .filter(|edit| edit.changed());
        }
    }

    fn select(
        &mut self,
        ctx: &Context,
        item: Option<Target>,
        multi: bool,
        cursor: Option<usize>,
    ) -> Option<Command> {
        if self.waiting || self.failed_paragraph.is_some() {
            return None;
        }
        self.docx_selection.span = None;
        if self
            .text
            .as_ref()
            .is_some_and(|edit| Some(edit.target) != item)
            && self.text_edit().is_some()
        {
            if !multi
                && let Some(target) = item
                && self.objects.iter().any(|object| object.target == target && object.text.is_some())
                && self.text.as_ref().is_some_and(|edit| {
                    !edit.history.composing() && (self.format != Format::Word || edit.keeps_word_blocks())
                        && (!self.is_docx() || !edit.original.is_empty())
                })
            {
                let previous = self.text.take().unwrap();
                self.start_text(target, cursor);
                return Some(self.submit_paragraph(previous));
            }
            self.pending_target = item;
            self.next_text = item.filter(|_| !multi).map(|target| TextResume {
                target,
                range: cursor.map(|index| text::CCursorRange::one(text::CCursor::new(index))),
                font_changed: false,
                docx_order: self.is_docx().then(|| {
                    self.objects.iter().find(|object| object.target == target && object.docx_breaks)?.word_order
                }).flatten(),
            });
            self.waiting = true;
            return Some(Command::Page(
                json!({"number":self.page,"text_edit":self.text_edit()}),
            ));
        }
        if !multi
            && self
                .text
                .as_ref()
                .is_some_and(|edit| Some(edit.target) == item)
        {
            if let Some(cursor) = cursor
                && let Some(edit) = &mut self.text
            {
                edit.cursor = Some(cursor);
                edit.rendered_range = None;
                edit.typing_size = None;
                edit.clear_typing_marks();
                edit.focus = true;
            }
            self.focus_text(ctx);
            ctx.request_repaint();
            return None;
        }
        self.text = None;
        if multi && self.format == Format::Slides {
            if let Some(target) = item {
                if let Some(current) = self
                    .selected
                    .filter(|t| self.multiple.is_empty() && t.id != target.id)
                {
                    self.multiple.insert(current.id);
                }
                if !self.multiple.insert(target.id) {
                    self.multiple.remove(&target.id);
                }
            }
            self.selected = item;
        } else {
            self.multiple.clear();
            self.selected = item;
            if let Some(target) = item {
                self.start_text(target, cursor);
            }
        }
        ctx.request_repaint();
        None
    }

    fn font_picker(&mut self, ui: &mut Ui, action: &mut Option<(&str, Value)>) {
        let editable = if self.format == Format::Hangul {
            self.can_format_hangul()
                || self.text.as_ref().is_some_and(|edit| {
                    self.selected == Some(edit.target)
                        && self
                            .objects
                            .iter()
                            .any(|item| item.target == edit.target && item.blank_caret)
                })
        } else {
            self.selected.is_some_and(|target| {
                self.objects
                    .iter()
                    .any(|object| object.target == target && object.text.is_some())
            })
        };
        let button = ui.add_enabled(editable, Button::new("글꼴"));
        let opening = button.clicked();
        if opening {
            self.font_query.clear();
        }
        let caret_font = self
            .caret_format(ui.ctx())
            .filter(|format| format.basis != caret_format::Basis::Range)
            .and_then(|format| format.font);
        let current_font = if let Some(font) = caret_font {
            font.unwrap_or_else(|| "기본 글꼴".to_owned())
        } else { self
            .selected
            .and_then(|target| self.objects.iter().find(|item| item.target == target))
            .and_then(|item| {
                let index = self.selection(ui.ctx()).map_or(0, |[first, _]| first);
                item.font_names
                    .iter()
                    .rev()
                    .find(|(offset, _)| *offset <= index)
                    .map(|(_, name)| name.as_str())
                    .filter(|name| !name.is_empty())
                    .or_else(|| {
                        item.fonts
                            .iter()
                            .rev()
                            .find(|span| span.0 <= index)
                            .map(|span| self.typefaces.label(&span.1))
                    })
            })
            .unwrap_or(&self.font)
            .to_owned() };
        Popup::menu(&button).show(|ui| {
            ui.set_min_width(210.0);
            ui.label(format!("현재 글꼴 · {current_font}"));
            let search = ui.add(TextEdit::singleline(&mut self.font_query).hint_text("글꼴 검색"));
            if opening {
                search.request_focus();
            }
            let filter = self.font_query.trim().to_lowercase();
            let mut list = ScrollArea::vertical().max_height(230.0);
            if self.format == Format::Hangul && (opening || search.changed()) {
                list = list.vertical_scroll_offset(0.0);
            }
            list.show(ui, |ui| {
                let mut found = false;
                for family in &self.font_families {
                    if family.to_lowercase().contains(&filter) {
                        found = true;
                        if ui
                            .selectable_label(family == &current_font, family)
                            .clicked()
                        {
                            #[cfg(test)]
                            {
                                self.font_picker_started = Some(std::time::Instant::now());
                            }
                            *action = Some(("font", json!(family)));
                            ui.close();
                        }
                    }
                }
                if !found {
                    ui.label("일치하는 글꼴 없음");
                }
            });
        });
        button.on_hover_text("선택한 글자나 문단의 글꼴을 바꿉니다.");
    }

    pub fn show_behind_review(&mut self, ui: &mut Ui, title: &str, version: &str) {
        let waiting = std::mem::replace(&mut self.waiting, true);
        ui.add_enabled_ui(false, |ui| self.workspace(ui, title, version));
        self.waiting = waiting;
    }

    fn trace_drawn_frames(&mut self, current: u64) {
        if self.hangul_enter_frame.as_ref().and_then(|frame| frame.painted)
            .is_some_and(|painted| painted != current)
            && let Some(frame) = self.hangul_enter_frame.take()
        {
            crate::bridge::trace_frame("hangul_enter_next_frame", &frame.frame,
                                      frame.started.elapsed().as_secs_f64() * 1000.0);
        }
        for (name, pending) in [
            ("shell_next_frame", &mut self.frame_trace),
            ("draft_next_frame", &mut self.draft_trace),
            ("native_draft_next_frame", &mut self.native_draft_trace),
        ] {
            if pending.as_ref().is_some_and(|(queued, _)| *queued != current)
                && let Some((_, frame)) = pending.take()
            {
                crate::bridge::trace_frame(name, &frame, 0.0);
            }
        }
    }

    pub fn show(&mut self, ui: &mut Ui, title: &str, version: &str) -> Option<Command> {
        if crate::bridge::tracing() {
            let ctx = ui.ctx();
            let current = ctx.cumulative_frame_nr();
            self.trace_drawn_frames(current);
            // The local draft is painted in the frame that handles the input.
            let typed = ctx.input(|input| input.events.iter().any(|event| {
                matches!(event, Event::Text(_) | Event::Key { pressed: true, .. })
            }));
            if typed && self.text.is_some() {
                let draft = json!({"edit_digest": self.edit_digest, "page": self.page});
                crate::bridge::trace_frame("draft_input", &draft, 0.0);
                self.draft_trace = Some((current, draft));
                ctx.request_repaint();
            }
        }
        let command = self.show_editor(ui, title, version);
        if !self.is_docx() {
            return command;
        }
        if !self.word_find.navigating && self.word_find.draft_changed(self.text.as_ref()) {
            self.word_find.clear();
            ui.ctx().request_repaint();
        } else if command.is_some() || self.saving || self.closing {
            self.word_find.clear();
        }
        if let Some(hit) = self.word_find.advance(ui.ctx()) {
            self.word_find.visible = hit;
            self.word_find.missed = hit.is_none();
            self.word_find.reveal = hit.is_some();
            ui.ctx().request_repaint();
            if let Some((hit, _)) = hit && hit.page != self.page {
                self.word_find.navigating = true;
                return Some(self.request(ui.ctx(), "page", json!(hit.page)));
            }
        }
        command
    }

    fn search_docx(&mut self) {
        let draft = self.text.as_ref().filter(|edit| edit.value != edit.original)
            .map(|edit| (edit.target, edit.value.clone()));
        self.word_find.submit(self.page, self.find_replace.query().to_owned(), draft);
    }

    fn defer_hangul_input(&mut self, ctx: &Context) {
        ctx.input_mut(|input| input.events.retain(|event| {
            let queued = matches!(event, Event::Text(_) | Event::Paste(_) | Event::Cut | Event::Copy
                | Event::Ime(_) | Event::Key { key: Key::Enter | Key::Backspace
                    | Key::Delete | Key::ArrowLeft | Key::ArrowRight | Key::ArrowUp | Key::ArrowDown,
                    .. }) || matches!(event, Event::Key { key: Key::Z | Key::Y, modifiers, .. }
                        if modifiers.command || modifiers.ctrl);
            if queued {
                self.hangul_queued_input.push(event.clone());
            }
            !queued
        }));
    }

    fn show_editor(&mut self, ui: &mut Ui, title: &str, version: &str) -> Option<Command> {
        if self.hangul_pages.clicking() || self.hangul_pages.pressing_page()
            || self.pending_input.as_ref().is_some_and(|pending| pending.reflow)
        {
            // Give edits received during an asynchronous page change to the resolved caret.
            self.defer_hangul_input(ui.ctx());
        } else if !self.hangul_queued_input.is_empty() {
            ui.input_mut(|input| {
                input.events.splice(0..0, self.hangul_queued_input.drain(..));
            });
        }
        if self.format == Format::Hangul && ui.input(|input| input.raw_scroll_delta.y.abs() > 0.5) {
            self.hangul_reveal_caret = false;
        }
        self.handle_docx_break_input(ui.ctx());
        self.page_moves.cancel_on_escape(ui.ctx());
        if self.pending_input.is_none() {
            self.typefaces.clear_preview(ui.ctx());
        }
        let doc = self.is_binary_word();
        if doc {
            self.find_replace.update_composition(ui.ctx(), self.session);
        }
        let doc_keys = doc && self.doc_keys_available(ui.ctx());
        let mut doc_find = None;
        let mut doc_nav = None;
        if self.is_docx() && self.word_find.navigating && self.find_replace.close_on_escape(ui.ctx()) {
            self.word_find.clear();
        }
        if self.engine_ready() && !self.saving && !self.closing
            && self.cell_draft.is_none() && self.grid_removal.is_none() && (!doc || doc_keys)
        {
            if self.find_replace.close_on_escape(ui.ctx()) {
                self.word_find.clear();
                self.focus_text(ui.ctx());
                self.error = None;
            }
            let find_key = if doc { self.doc_find_key(ui.ctx()) } else { find_replace::shortcut(ui.ctx()) };
            if let Some(replace) = find_key {
                self.open_find(replace);
            }
            if doc && self.find_replace.has_query()
                && (self.doc_canvas_has_focus(ui.ctx()) || self.find_replace.field_focused(ui.ctx(), self.session))
                && let Some(previous) = self.doc_search_direction(ui.ctx())
            {
                doc_find = Some(self.find_replace.search_value(previous));
            }
            if doc && doc_find.is_none() && self.pending_insertion.is_none() {
                doc_nav = self.doc_navigation_key(ui.ctx());
            }
        }
        if self.pending_insertion.is_some()
            && ui.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape))
        {
            self.pending_insertion = None;
            self.error = None;
        }
        if doc {
            let focused = doc_keys && self.can_type() && self.text.is_some()
                && self.doc_canvas_has_focus(ui.ctx());
            self.doc_clipboard_keys.filter(ui.ctx(), focused);
        }
        self.prepare_vertical_input(ui.ctx());
        if self.inline_cell.is_none() && let Some(command) = self.vertical_key(ui.ctx()) {
            return Some(command);
        }
        self.docx_guard_span_input(ui.ctx());
        let mut history_key = self.history_shortcut(ui.ctx());
        if self.is_docx() && !self.rust_docx && self.engine_ready() && self.inline_cell.is_none()
            && let Some(redo) = history_key
            && self.can_step_history(redo)
            && self.step_text_history(ui.ctx(), redo)
        {
            // The PDF-backed editor can paint this local snapshot immediately.
            // Restore it before the ribbon and canvas read the draft.
            history_key = None;
        }
        let doc_action = (doc_keys && self.engine_ready() && self.doc_canvas_has_focus(ui.ctx()))
            .then(|| self.shortcuts(ui.ctx())).flatten();
        let (mut action, command) = self.workspace(ui, title, version);
        self.refresh_caret_format(ui.ctx());
        if command.is_none() && action.is_none()
            && let Some(command) = self.docx_body_break(ui.ctx())
        {
            return Some(command);
        }
        if let Some(command) = self.hangul_body_break(ui.ctx(), command.is_some() || action.is_some()) {
            return Some(command);
        }
        if self.saving {
            if self.inline_cell.as_ref().is_some_and(table_cells::InlineCell::composing) {
                return None;
            }
            if self.inline_cell.as_ref().is_some_and(table_cells::InlineCell::changed) {
                return self.engine_ready().then(|| self.finish_inline(ui.ctx(), None)).flatten();
            }
        }
        if self.inline_cell.is_some() && command.is_some() {
            return command;
        }
        if !self.waiting && !self.saving && !self.closing
            && self.inline_cell.as_ref().is_some_and(table_cells::InlineCell::changed)
            && action.as_ref().is_some_and(|(name, _)| {
                !matches!(*name, "undo_tool" | "redo_tool")
                    && (*name != "page" || self.format != Format::Hangul)
            })
        {
            return self.finish_inline(ui.ctx(), None);
        }

        if self.waiting || self.failed_paragraph.is_some() {
            if self.can_type()
                && let Some(redo) = history_key.or_else(|| match action.as_ref().map(|(name, _)| *name) {
                    Some("undo_tool") => Some(false),
                    Some("redo_tool") => Some(true),
                    _ => None,
                })
            {
                return self.step_history(ui.ctx(), redo);
            }
            if !self.waiting {
                match action.as_ref().map(|(name, _)| *name) {
                    Some("retry_paragraph") if self.can_retry_paragraph() => {
                        if let Some(previous) = self.failed_paragraph.take() {
                            if previous.changed() {
                                self.focus_text(ui.ctx());
                                return Some(self.submit_paragraph(previous));
                            }
                            self.error = None;
                        }
                    }
                    Some("reopen_paragraph") => self.reopen_failed_paragraph(),
                    _ => {}
                }
            }
            return command;
        }
        if self.grid_removal.is_some() {
            return self.grid_dialog(ui.ctx());
        }
        if self.cell_draft.is_some() {
            return self.cell_dialog(ui.ctx());
        }
        if let Some(modal) = self.dialog(ui.ctx()) {
            return Some(modal);
        }
        if self.saving || self.closing {
            return None;
        }
        if let Some(redo) = history_key {
            return self.step_history(ui.ctx(), redo);
        }
        if command.is_some() && doc {
            return command;
        }
        if let Some(value) = doc_find {
            return Some(self.request(ui.ctx(), "find", value));
        }
        if let Some((target, range)) = doc_nav {
            return self.move_doc_caret(ui.ctx(), target, range);
        }
        action = action.or(doc_action).or_else(|| (!doc).then(|| self.shortcuts(ui.ctx())).flatten());
        if let Some((operation @ ("copy" | "cut"), _)) = &action
            && let Some(handled) = self.toolbar_table_clipboard(ui.ctx(), operation)
        {
            return handled;
        }
        match action {
            Some(("select", value)) => {
                self.selected_shape = None;
                let target = Target::read(&value);
                self.reveal = target;
                self.select(ui.ctx(), target, false, None)
            }
            Some(("save_shortcut", _)) => {
                self.saving = true;
                self.focus_reason = true;
                ui.ctx().request_repaint();
                None
            }
            Some(("review_docx", _)) => Some(Command::ReviewDocx),
            Some(("page", value)) if self.format == Format::Hangul => {
                if let Some(page) = value.as_u64() {
                    self.scroll_to_hangul_page(ui.ctx(), page as usize);
                }
                None
            }
            Some(("select_all", _)) => {
                if let Some(edit) = &mut self.text {
                    let range = text::CCursorRange::two(
                        text::CCursor::new(0),
                        text::CCursor::new(edit.value.chars().count()),
                    );
                    let id = text_id(self.session, self.history_page, edit.target);
                    let mut state = TextEdit::load_state(ui.ctx(), id).unwrap_or_default();
                    state.cursor.set_char_range(Some(range));
                    state.store(ui.ctx(), id);
                    edit.rendered_range = Some(range);
                    edit.font_selection = None;
                    edit.typing_size = None;
                    edit.clear_typing_marks();
                }
                self.focus_text(ui.ctx());
                ui.ctx().request_repaint();
                None
            }
            Some(("undo_tool", _)) => self.step_history(ui.ctx(), false),
            Some(("redo_tool", _)) => self.step_history(ui.ctx(), true),
            Some((operation @ ("copy" | "cut" | "paste"), _)) => {
                self.focus_text(ui.ctx());
                match operation {
                    "paste" => ui.ctx().send_viewport_cmd(ViewportCommand::RequestPaste),
                    "cut" => self.pending_event = Some(Event::Cut),
                    _ => self.pending_event = Some(Event::Copy),
                }
                ui.ctx().request_repaint();
                None
            }
            Some((name @ ("table" | "shape"), value))
                if self.format == Format::Hangul && !self.has_insertion_caret(ui.ctx()) =>
            {
                self.pending_insertion = Some((name, value));
                self.error = None;
                ui.ctx().request_repaint();
                None
            }
            Some(("color", value)) if self.is_docx() => {
                if self.docx_selection.span.is_none()
                    && self.selection(ui.ctx()).is_none_or(|[first, last]| first == last)
                {
                    self.error = Some("글자색을 적용할 글자를 먼저 선택하세요.".into());
                    self.focus_text(ui.ctx());
                    None
                } else {
                    if self.inline_cell.is_some() {
                        self.resume_inline();
                    }
                    let command = self.request(ui.ctx(), "color", value);
                    if let Some(edit) = &mut self.text {
                        edit.focus = true;
                    }
                    Some(command)
                }
            }
            Some((operation, _)) if self.paged_marks() && text_marks::OPERATIONS.contains(&operation) => {
                self.apply_mark(ui.ctx(), operation)
            }
            Some(("size", value)) if self.is_docx() && self.docx_selection.span.is_some() => {
                Some(self.request(ui.ctx(), "size", value))
            }
            Some(("size", value)) if self.hangul_size_needs_document_render(ui.ctx()) => {
                Some(self.request(ui.ctx(), "size", value))
            }
            Some(("size", value)) if value.as_u64().is_some() => {
                self.apply_text_size(ui.ctx(), value.as_u64().unwrap() as u16);
                None
            }
            Some(("font", _))
                if self.font_draft_to_keep("font").is_some_and(|edit| {
                    self.selection(ui.ctx()).is_some_and(|range| {
                        let [first, last] = edit.source_range(range);
                        range[0] != range[1] && first == last
                    })
                }) =>
            {
                self.error = Some("선택한 새 글자는 입력 내용을 반영한 뒤 글꼴을 바꿀 수 있습니다.".into());
                self.focus_text(ui.ctx());
                None
            }
            Some(("find", _)) if self.is_docx() => {
                self.pending_insertion = None;
                self.search_docx();
                None
            }
            Some((name, value)) => {
                self.pending_insertion = None;
                Some(self.request(ui.ctx(), name, value))
            }
            None => command,
        }
    }

    fn hangul_size_needs_document_render(&self, ctx: &Context) -> bool {
        // Keep the previous frame while the native engine reflows a committed range.
        // Styled runs also require the document renderer on the compatibility path.
        self.format == Format::Hangul
            && self.text.as_ref().is_some_and(|edit| {
                !edit.history.composing() && self.objects.iter().any(|item| {
                    item.target == edit.target
                        && (item.hangul_character_effects
                            || (item.native_body && item.hangul_format && !edit.changed()))
                })
            })
            && self.text_range(ctx).is_some_and(|range| !range.is_empty())
    }

    fn current_text_size(&self, ctx: &Context) -> i32 {
        let selection = self.selection(ctx).unwrap_or([0, 0]);
        let at_caret = selection[0] == selection[1];
        // A collapsed caret shows the character before it in the same unit.
        if at_caret
            && let Some(size) = self.caret_format(ctx).and_then(|format| format.size)
        {
            return size;
        }
        let Some(edit) = &self.text else { return self.font_size };
        if at_caret && let Some(size) = edit.typing_size {
            return i32::from(size);
        }
        let index = if at_caret { selection[0].saturating_sub(1) } else { selection[0] };
        if let Some(Some(size)) = edit.sizes.get(index) {
            return i32::from(*size);
        }
        self.objects
            .iter()
            .find(|item| item.target == edit.target)
            .and_then(|item| {
                let index = if edit.original == edit.value {
                    index
                } else {
                    let (prefix, old_end, new_end) = hangul_input_frame::replacement_bounds(edit);
                    if index >= new_end { old_end + index - new_end } else { index.min(prefix) }
                };
                item.hangul_character_sizes.iter().rev().find(|span| span.0 <= index)
                    .map(|span| span.1)
                    .or_else(|| item.word_character_size(index))
                    .or_else(|| item.fonts.iter().rev().find(|span| span.0 <= index).map(|span| span.2))
            })
            .map_or(self.font_size, |size| size.round() as i32)
    }

    fn apply_text_size(&mut self, ctx: &Context, size: u16) {
        let range = self.text_range(ctx);
        if self.text.is_none() && let Some(target) = self.selected {
            self.start_text(target, Some(0));
        }
        if let Some(edit) = &mut self.text {
            let range = range.unwrap_or_else(|| text::CCursorRange::one(text::CCursor::new(0)));
            let [first, last] = range.sorted_cursors();
            let last = last.index.min(edit.value.chars().count());
            edit.history.break_group();
            if first.index >= last {
                edit.typing_size = Some(size);
            } else {
                let before = edit.mark_snapshot(range);
                edit.sizes.resize(edit.sizes.len().max(last), None);
                edit.sizes[first.index..last].fill(Some(size));
                let after = edit.mark_snapshot(range);
                edit.history.record(before, after, &[]);
            }
        }
        self.focus_text(ctx);
        ctx.request_repaint();
    }

    pub(crate) fn focus_text(&self, ctx: &Context) {
        if let Some(edit) = &self.text {
            ctx.memory_mut(|memory| {
                memory.request_focus(text_id(self.session, self.history_page, edit.target))
            });
        }
    }

    fn open_find(&mut self, replace: bool) {
        self.find_replace.open(replace);
        self.find_replace.applied = false;
        self.pending_insertion = None;
        self.error = None;
    }

    fn can_step_history(&self, redo: bool) -> bool {
        if let Some(cell) = &self.inline_cell {
            return cell.can_step(redo) || (!cell.changed() && !cell.composing() && if redo { self.redo } else { self.undo });
        }
        if self.pending_input.is_some() || self.pending_paragraph.is_some() || self.failed_paragraph.is_some() {
            return self.text.as_ref().is_some_and(|edit| {
                !edit.history.composing() && edit.history.can_step(redo)
            });
        }
        if let Some(edit) = &self.text {
            if edit.history.composing() {
                return false;
            }
            if edit.history.can_step(redo) || edit.changed() {
                return edit.history.can_step(redo);
            }
        }
        if redo { self.redo } else { self.undo }
    }

    fn step_history(&mut self, ctx: &Context, redo: bool) -> Option<Command> {
        if !self.can_step_history(redo) {
            return None;
        }
        if let Some(cell) = &mut self.inline_cell && cell.can_step(redo) {
            cell.step(redo);
            ctx.request_repaint();
            return None;
        }
        if self.step_text_history(ctx, redo) {
            return None;
        }
        crate::ime_reset::request(ctx);
        self.mark_history_cursor = self.text.as_ref().and_then(|edit| {
            self.objects.iter().find(|item| item.target == edit.target && !item.text_marks.is_empty())?;
            Some((edit.target, edit.original.clone(), self.text_range(ctx)?))
        });
        Some(self.request(ctx, if redo { "redo" } else { "undo" }, Value::Null))
    }

    fn step_text_history(&mut self, ctx: &Context, redo: bool) -> bool {
        let Some(edit) = &mut self.text else { return false };
        let Some(snapshot) = edit.history.step(redo) else { return false };
        let id = text_id(self.session, self.history_page, edit.target);
        edit.value = snapshot.value;
        edit.sizes = snapshot.sizes;
        edit.marks = snapshot.marks;
        edit.typing_marks = snapshot.typing_marks;
        edit.mark_generation += 1;
        edit.hangul_replacement = snapshot.replacement;
        edit.rendered_range = Some(snapshot.cursor);
        edit.cursor = None;
        edit.focus = true;
        // The restored text replaces whatever the OS input method last saw.
        crate::ime_reset::request(ctx);
        ctx.memory_mut(|memory| memory.request_focus(id));
        ctx.request_repaint();
        true
    }

    fn history_shortcut(&self, ctx: &Context) -> Option<bool> {
        if !self.can_type() || self.saving || self.closing || self.cell_draft.is_some()
            || self.grid_removal.is_some() || self.pending_insertion.is_some()
            || self.find_replace.field_focused(ctx, self.session)
        {
            return None;
        }
        if let Some(edit) = &self.text {
            let id = text_id(self.session, self.history_page, edit.target);
            if ctx.memory(|memory| memory.focused().is_some_and(|focus| focus != id)) {
                return None;
            }
        }
        if self.is_binary_word() {
            return self.doc_keys_available(ctx).then(|| self.doc_history_key(ctx)).flatten();
        }
        ctx.input_mut(|input| {
            let mut action = None;
            input.events.retain(|event| {
                if let Event::Key { key, modifiers, pressed: true, .. } = event
                    && !modifiers.alt && (modifiers.command || modifiers.ctrl)
                    && (*key == Key::Z || (*key == Key::Y && !modifiers.shift))
                {
                    action = Some(*key == Key::Y || modifiers.shift);
                    false
                } else {
                    true
                }
            });
            action
        })
    }

    fn dialog(&mut self, ctx: &Context) -> Option<Command> {
        let restore_doc_focus = self.is_binary_word() && (self.saving || self.closing);
        let mut command = None;
        if self.saving {
            let modal = Modal::new(Id::new("save-slide-deck")).show(ctx, |ui| {
                ui.set_width(360.0);
                ui.heading("수정안 저장");
                let label = ui.label("변경 사유 (선택)");
                let response = ui.add(TextEdit::singleline(&mut self.reason).desired_width(340.0).char_limit(500)).labelled_by(label.id);
                if std::mem::take(&mut self.focus_reason) { response.request_focus(); }
                let enter = response.lost_focus() && ctx.input(|input| input.key_pressed(Key::Enter));
                ui.horizontal(|ui| {
                    if ui.button("저장").clicked() || enter {
                        self.waiting = true;
                        self.saving = false;
                        command = Some(Command::Save(json!({"reason": self.reason, "number": self.page, "text_edit": self.text_edit()})));
                    }
                    if ui.button("취소").clicked() { self.saving = false; }
                });
            });
            if modal.should_close() {
                self.saving = false;
            }
        }
        if self.closing {
            if !self.changed() {
                return Some(Command::Close);
            }
            let modal = Modal::new(Id::new("close-slide-deck")).show(ctx, |ui| {
                ui.heading("편집 종료");
                ui.label("저장하지 않은 변경을 폐기할까요?");
                ui.horizontal(|ui| {
                    if ui.button("변경 폐기").clicked() {
                        command = Some(Command::Close);
                    }
                    if ui.button("계속 편집").clicked() {
                        self.closing = false;
                    }
                });
            });
            if modal.should_close() {
                self.closing = false;
            }
        }
        if restore_doc_focus && !self.saving && !self.closing && command.is_none() {
            self.focus_text(ctx);
            ctx.request_repaint();
        }
        command
    }

    fn shortcuts(&mut self, ctx: &Context) -> Option<(&'static str, Value)> {
        let doc = self.is_binary_word();
        let primary = if doc { doc_keys::primary(ctx) } else { Modifiers::COMMAND };
        let consume = |modifiers, key| {
            if doc { doc_keys::take(ctx, key, modifiers) }
            else { ctx.input_mut(|i| i.consume_key(modifiers, key)) }
        };
        if consume(primary, Key::S) && self.changed() {
            return Some(("save_shortcut", Value::Null));
        }
        if doc && self.pending_insertion.is_some() {
            return None;
        }
        if self.selected.is_some() && (!self.paged_marks() || self.can_toggle_marks(ctx)) {
            for (key, tool) in [(Key::B, "bold"), (Key::I, "italic"), (Key::U, "underline")] {
                if (self.text.is_some() || doc && self.has_selected_text()) && consume(primary, key) {
                    return Some((tool, Value::Null));
                }
            }
        }
        if doc && self.has_selected_text() && let Some(action) = self.doc_format_key(ctx) {
            return Some(action);
        }
        if self.text.is_none() {
            if self.selected.is_some() && self.format == Format::Slides {
                if consume(Modifiers::NONE, Key::Delete) || consume(Modifiers::NONE, Key::Backspace)
                {
                    return Some(("delete_object", Value::Null));
                }
                for (key, vector) in [
                    (Key::ArrowLeft, [-1, 0]),
                    (Key::ArrowRight, [1, 0]),
                    (Key::ArrowUp, [0, -1]),
                    (Key::ArrowDown, [0, 1]),
                ] {
                    if consume(Modifiers::NONE, key) {
                        return Some((
                            "move_object",
                            json!([
                                vector[0] as f32 / self.width,
                                vector[1] as f32 / self.height
                            ]),
                        ));
                    }
                }
            }
        }
        let page = self.viewport_page();
        if page > 1 && consume(Modifiers::NONE, Key::PageUp) {
            return Some(("page", json!(page - 1)));
        }
        if page < self.count && consume(Modifiers::NONE, Key::PageDown) {
            return Some(("page", json!(page + 1)));
        }
        None
    }

    fn canvas(&mut self, ui: &mut Ui) -> Option<Command> {
        self.image.as_ref()?;
        let limit = if self.format == Format::Slides {
            940.0
        } else {
            700.0
        };
        let width = (ui.available_width() - 24.0).clamp(180.0, limit) * self.zoom / 100.0;
        let left = ((ui.available_width() - width) / 2.0).max(0.0);
        let size = vec2(width, width * self.height / self.width);
        if self.format == Format::Word {
            ui.add_space(21.0);
        }
        let (_, space) = ui.allocate_space(vec2(left + size.x, size.y));
        let canvas = Rect::from_min_size(space.min + vec2(left, 0.0), size);
        self.canvas_at(ui, canvas)
    }

    fn paint_paper(&self, ui: &Ui, canvas: Rect, texture: Option<TextureId>) {
        if !ui.is_rect_visible(canvas) {
            return;
        }
        if self.show_page_outline {
            ui.painter().rect_filled(
                canvas.translate(vec2(1.0, 3.0)).expand(1.0),
                3.0,
                Color32::from_black_alpha(36),
            );
        }
        if let Some(texture) = texture {
            // Keep the Word page quad within the scroll viewport. An expanded
            // ribbon can leave most of a tall page outside the framebuffer.
            let visible = if self.format == Format::Word {
                canvas.intersect(ui.clip_rect())
            } else {
                canvas
            };
            if !visible.is_positive() {
                return;
            }
            let page_uv = |point: Pos2| ((point - canvas.min) / canvas.size()).to_pos2();
            ui.painter().image(
                texture,
                visible,
                Rect::from_min_max(page_uv(visible.min), page_uv(visible.max)),
                Color32::WHITE,
            );
        } else {
            ui.painter().rect_filled(canvas, 0.0, Color32::WHITE);
        }
    }

    fn canvas_texture(&self) -> Option<TextureId> {
        self.pending_paragraph.as_ref().or(self.text.as_ref())
            .and_then(|edit| self.native_input_frame.texture(self.page, &self.edit_digest, edit))
            .or_else(|| self.image.as_ref().map(TextureHandle::id))
    }

    fn canvas_at(&mut self, ui: &mut Ui, canvas: Rect) -> Option<Command> {
        let texture = self.canvas_texture()?;
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        let display_evidence = if self.format == Format::Hangul && self.display_native_page {
            let draft = self.native_input_frame.draft_generation(texture).unwrap_or(0);
            let body = crate::hangul_display_qa::body_revision(self.display_epoch, draft);
            crate::hangul_display_qa::FramePaint::begin(ui, canvas, body)
        } else {
            None
        };
        if ui.is_rect_visible(canvas)
            && let Some(trace) = self.native_input_frame.trace_display(texture)
        {
            self.native_draft_trace = Some((ui.ctx().cumulative_frame_nr(), trace));
        }
        self.ruler(ui, canvas);
        if !self.waiting && let Some(y) = self.docx_selection.reveal_y.take() {
            let position = Rect::from_center_size(pos2(canvas.center().x, canvas.top() + y * canvas.height()), vec2(1.0, 16.0));
            if !ui.clip_rect().contains_rect(position) {
                ui.scroll_to_rect(position, Some(Align::Center));
            }
            self.reveal = None;
        } else if !self.waiting
            && let Some(target) = self.reveal.take()
            && let Some(object) = self.objects.iter().find(|item| item.target == target)
        {
            let position = project(canvas, object.ink.unwrap_or(object.bounds));
            if !ui.clip_rect().contains_rect(position) {
                ui.scroll_to_rect(position, Some(Align::Center));
            }
        }
        self.paint_paper(ui, canvas, Some(texture));
        let find_hit = self.word_find.visible.map(|(hit, _)| hit)
            .filter(|hit| hit.page == self.page && !self.word_find.navigating);
        if let Some(hit) = find_hit
            && let Some(object) = self.objects.iter().find(|object| object.target.id == hit.id)
            && !self.text.as_ref().is_some_and(|edit| edit.target == object.target && edit.changed())
        {
            self.word_find.paint_match(ui, canvas, object.rendered_selection_rects(canvas, hit.start, hit.end));
        }
        if self.show_paragraph_marks {
            let painter = ui.painter().with_clip_rect(canvas.intersect(ui.clip_rect()));
            for object in &self.objects {
                if self.text.as_ref().is_some_and(|edit| edit.target == object.target) {
                    continue;
                }
                if object.text.is_none() {
                    continue;
                }
                if let Some((_, bounds)) = object.glyph_boxes.last() {
                    paint_paragraph_mark(&painter, project(canvas, *bounds).right_center(), "¶");
                } else if object.blank_caret {
                    paint_paragraph_mark(&painter, project(canvas, object.bounds).left_center(), "¶");
                }
            }
        }
        let response = ui.interact(
            canvas,
            ui.id().with("slide-canvas"),
            Sense::click_and_drag(),
        );
        let picking = self.pending_insertion.is_some();
        #[cfg(target_os = "macos")]
        if self.format == Format::Hangul && self.hangul_click_allows_ime(ui) {
            crate::ime_reset::register_hangul_body_click_area(ui, canvas);
        }
        let picker_click = if picking && !self.waiting && ui.rect_contains_pointer(canvas) {
            ui.ctx().set_cursor_icon(CursorIcon::Crosshair);
            ui.input(|input| {
                input.pointer.button_clicked(PointerButton::Primary)
                    .then(|| input.pointer.interact_pos()).flatten()
            })
        } else {
            None
        };
        let prefer_cell_input = self.inline_supported() && !self.track_changes;
        let tables = &self.page_tables;
        let in_cell_table = |point| {
            prefer_cell_input && tables.iter().any(|table| {
                table.bounds.is_some_and(|bounds| project(canvas, bounds).contains(point))
            })
        };
        let cell_pointer = ui.input(|input| input.pointer.interact_pos()).is_some_and(&in_cell_table);
        let pointer = response
            .hover_pos()
            .or_else(|| response.interact_pointer_pos());
        let hit = pointer.and_then(|point| self.hit(canvas, point));
        if hit.is_some() && !self.waiting && !picking {
            ui.ctx().set_cursor_icon(CursorIcon::Text);
        }
        let objects = &self.objects;
        let text_at = |point| {
            in_cell_table(point) || objects.iter().any(|item| {
                item.text.is_some() && item.ink.is_some_and(|ink| project(canvas, ink).contains(point))
            })
        };
        let can_move = self.engine_ready() && !self.saving && !self.closing && !self.track_changes
            && !self.text.as_ref().is_some_and(|edit| edit.changed() || edit.history.composing())
            && !self.inline_cell.as_ref().is_some_and(|cell| cell.changed() || cell.composing());
        let (handling_move, drop) = self.page_moves.draw(
            ui, canvas, &response, !picking && self.cell_draft.is_none(), can_move,
            text_at, &self.edit_digest,
        );
        if let Some(value) = drop {
            return Some(self.request(ui.ctx(), "move_page_object", value));
        }
        if handling_move && can_move
            && ui.input(|input| input.pointer.button_released(PointerButton::Primary))
        {
            self.focus_table_object(ui.ctx());
        }
        // Before the body and cell editors read this frame's clipboard events.
        if let Some(command) = self.route_table_clipboard(ui.ctx()) {
            return Some(command);
        }
        let mapped_cell = !handling_move && !picking && self.track_hangul_cell_pointer(ui, canvas);
        // A body click or drag only places the caret; it is not an object move or cell edit.
        let body_pointer = !handling_move && !mapped_cell && self.inline_cell.is_none();
        let mapped_pointer = handling_move || mapped_cell || (!picking
            && (!cell_pointer || self.text_drag.is_some())
            && self.inline_cell.is_none()
            && self.track_rendered_selection(ui, canvas));
        let border = Color32::from_rgb(63, 158, 249);
        if let Some(bounds) = self
            .selected_table
            .and_then(|index| self.page_tables.get(index))
            .and_then(|table| table.bounds)
        {
            let bounds = project(canvas, bounds);
            let bounds = self.selected_cell_bounds(canvas).unwrap_or(bounds);
            if std::mem::take(&mut self.reveal_table) && !ui.clip_rect().contains_rect(bounds) {
                ui.scroll_to_rect(bounds, Some(Align::Center));
            }
            ui.painter().rect_stroke(
                bounds,
                0.0,
                Stroke::new(1.5_f32, border),
                StrokeKind::Inside,
            );
        }
        if !self.waiting
            && self.format == Format::Slides
            && let Some(object) = self
                .objects
                .iter()
                .find(|item| Some(item.target) == self.selected)
            && object.target.cell.is_none()
            && object.parent.is_none()
        {
            let bounds = project(canvas, object.bounds);
            let handle = ui
                .interact(
                    Rect::from_center_size(bounds.right_bottom(), vec2(11.0, 11.0)),
                    ui.id().with(("shape-resize", object.target.id)),
                    Sense::drag(),
                )
                .on_hover_cursor(CursorIcon::ResizeNwSe);
            if let Some(delta) = handle.total_drag_delta() {
                self.resize_drag = Some(delta);
            }
            let dragged = self.resize_drag.unwrap_or_default();
            if handle.dragged() {
                ui.painter().rect_stroke(
                    Rect::from_min_max(
                        bounds.min,
                        (bounds.max + dragged).max(bounds.min + vec2(3.0, 3.0)),
                    ),
                    0.0,
                    Stroke::new(1.5_f32, border),
                    StrokeKind::Inside,
                );
            }
            if handle.drag_stopped() {
                self.resize_drag = None;
                if dragged.length_sq() > 1.0 {
                    return Some(self.request(
                        ui.ctx(),
                        "resize_object",
                        json!([dragged.x / canvas.width(), dragged.y / canvas.height()]),
                    ));
                }
            }
            if self.text.is_none()
                && ui.input(|input| {
                    input
                        .pointer
                        .press_origin()
                        .is_some_and(|point| bounds.contains(point))
                })
                && let Some(delta) = response.total_drag_delta()
            {
                self.object_drag = Some(delta);
                ui.painter().rect_stroke(
                    bounds.translate(delta),
                    0.0,
                    Stroke::new(1.5_f32, border),
                    StrokeKind::Inside,
                );
            }
            if response.drag_stopped()
                && let Some(delta) = self.object_drag.take()
                && delta.length_sq() > 1.0
            {
                return Some(self.request(
                    ui.ctx(),
                    "move_object",
                    json!([delta.x / canvas.width(), delta.y / canvas.height()]),
                ));
            }
        }
        let previous = self.pending_paragraph.as_ref().or(self.failed_paragraph.as_ref());
        for object in self.objects.iter().filter(|object| {
            self.patched.contains(&object.target)
                || previous.is_some_and(|edit| edit.target == object.target)
        }) {
            if self
                .text
                .as_ref()
                .is_some_and(|edit| edit.target == object.target)
                || self.pending_paragraph.as_ref().is_some_and(|edit| {
                    edit.target == object.target && hangul_input_frame::NativeInputFrame::accepts(edit, object)
                })
            {
                continue;
            }
            let text = previous.filter(|edit| edit.target == object.target)
                .map(|edit| edit.value.as_str()).or(object.text.as_deref());
            if let (Some(text), Some(pixels)) = (text, &self.pixels) {
                #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                if let Some(evidence) = &display_evidence {
                    evidence.unsupported();
                }
                let (area, ink, size) = editing_rect(canvas, object, self.width, true);
                let background = backdrop(pixels, canvas, ink);
                if object.draft_covers_raster(self.format) {
                    ui.painter().rect_filled(ink, 0.0, background);
                }
                let galley = object.text_layout(
                    &self.typefaces,
                    ui,
                    text,
                    FontId::proportional(size),
                    contrast(background),
                    area.width(),
                    canvas.width() / self.width,
                    true,
                    0,
                    None,
                    &[],
                    &[],
                );
                let galley = object.place_lines(galley, text, canvas, area.min, true);
                ui.painter().with_clip_rect(area.expand(2.0)).galley(
                    area.left_top(),
                    galley,
                    contrast(background),
                );
            }
        }
        self.hangul_draft_layout = None;
        let can_type = self.can_type();
        let hangul = self.format == Format::Hangul;
        let hold_hangul_raster = hangul
            && (self.docx_selection.hangul_break || self.docx_selection.break_pending);
        if hangul && mapped_pointer && self.text.is_some() {
            // A mapped pointer owns the cursor this frame. Give the resulting
            // editor any accompanying keyboard input on the next frame.
            ui.input_mut(|input| {
                let deferred = docx_selection::defer_widget_input(&mut input.events);
                self.docx_selection.deferred_input.splice(..0, deferred);
            });
        }
        let doc = self.is_binary_word();
        let docx = self.is_docx();
        let rust_docx = self.rust_docx;
        let allow_escape = !doc || self.doc_keys_available(ui.ctx());
        let mut finish = false;
        let mut draft_cursor = None;
        let mut draft_insertion = None;
        let mut grown_text_box = None;
        let mut reflow_command = None;
        if let Some(edit) = &mut self.text
            && let Some(object) = self.objects.iter().find(|item| item.target == edit.target)
        {
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            let display_cursor = display_evidence.as_ref().and_then(|evidence| {
                let slot = self.objects.iter().position(|item| std::ptr::eq(item, object))?;
                Some((evidence, self.display_epoch, slot))
            });
            let localized = self.patched.contains(&object.target);
            let (mut edit_box, ink_area, font_size) =
                editing_rect(canvas, object, self.width, localized);
            let blank_word_line = (docx && !rust_docx && !object.draft_covers_raster(Format::Word))
                .then(|| BlankWordLine::new(canvas, edit_box, object, &self.objects));
            if let Some(line) = blank_word_line {
                // Leave room above the mapped caret for the font's ascent. The
                // layouter below positions the actual glyph and decoration mesh.
                edit_box.min.y = (line.center - font_size).max(line.top);
                edit_box.max.y = edit_box.max.y.max(edit_box.min.y);
            }
            let color = self
                .pixels
                .as_ref()
                .map_or(Color32::WHITE, |image| backdrop(image, canvas, ink_area));
            let foreground = contrast(color);
            // Keep the original raster visible on focus and caret movement.
            // Reserve the background before the editor so it can be filled in
            // the same frame as the first actual text change.
            let background = ui.painter().add(Shape::Noop);
            let ctx = ui.ctx().clone();
            let id = text_id(self.session, self.history_page, edit.target);
            let now = ctx.input(|input| input.time);
            if mapped_pointer || edit.cursor.is_some() {
                edit.history.break_group();
            }
            if edit.focus && !mapped_pointer {
                let range = edit.cursor.take()
                    .map(|cursor| text::CCursorRange::one(text::CCursor::new(cursor)))
                    .or(edit.rendered_range);
                if let Some(range) = range {
                    let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
                    state.cursor.set_char_range(Some(range));
                    state.store(&ctx, id);
                }
                ctx.memory_mut(|memory| memory.request_focus(id));
                edit.focus = false;
                edit.caret_since = now;
            }
            if let Some(event) = self.pending_event.take() {
                ctx.input_mut(|input| input.events.push(event));
            }
            let track_history = can_type && !mapped_pointer && !picking
                && ctx.memory(|memory| memory.has_focus(id));
            if track_history && hangul && edit.target.cell.is_none() && !edit.history.composing()
                && !ctx.memory(|memory| memory.had_focus_last_frame(id))
                && ctx.input(|input| {
                    input.events.iter().rev().find_map(|event| match event {
                        Event::Ime(ImeEvent::Enabled | ImeEvent::Preedit(_)) => Some(true),
                        Event::Ime(ImeEvent::Commit(value)) => {
                            Some(value.is_empty() || matches!(value.as_str(), "\r" | "\n"))
                        }
                        _ => None,
                    }).unwrap_or(false)
                })
            {
                // egui clears an open IME range on focus gain. Keep unfinished
                // input for the next frame so later preedits replace the first jamo.
                // A complete commit closes the range before egui clears it, so a
                // batch replayed at a new caret can be applied immediately.
                ui.input_mut(|input| {
                    let deferred = docx_selection::defer_widget_input(&mut input.events);
                    self.docx_selection.deferred_input.splice(..0, deferred);
                });
                ctx.request_repaint();
            }
            if track_history {
                ctx.input_mut(|input| {
                    for event in &mut input.events {
                        if let Event::Paste(value) | Event::Text(value) = event
                            && value.contains('\r')
                        {
                            *value = value.replace("\r\n", "\n").replace('\r', "\n");
                        }
                    }
                });
            }
            if track_history
                && ctx.input(|input| input.key_pressed(Key::Enter))
                && let Some(range) = edit.font_selection.take()
                && edit.rendered_range == Some(range)
            {
                // Keep the styled selection visible. Enter immediately after choosing a font
                // continues from its end without replacing the selected text.
                let caret = text::CCursorRange::one(range.sorted_cursors()[1]);
                let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
                state.cursor.set_char_range(Some(caret));
                state.store(&ctx, id);
                edit.rendered_range = Some(caret);
            }
            if track_history && (object.native_body || rust_docx) && edit.history.composing()
                && ctx.input(|input| hangul_input_frame::ime_cancelled(&input.events))
                && let Some(snapshot) = edit.history.cancel_composition()
            {
                edit.value = snapshot.value;
                edit.sizes = snapshot.sizes;
                edit.marks = snapshot.marks;
                edit.typing_marks = snapshot.typing_marks;
                edit.mark_generation += 1;
                edit.hangul_replacement = snapshot.replacement;
                edit.rendered_range = Some(snapshot.cursor);
                let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
                state.cursor.set_char_range(Some(snapshot.cursor));
                state.store(&ctx, id);
                // The input method itself ended this composition, or winit reset only its
                // own IME state (on the first syllable it can report a changed input source
                // and send a bare `Disabled` while 2-Set Korean still composes ㄱ). Either
                // way the editor keeps the IME on, so a discard is at best needless and at
                // worst reaches the input method between r and k, committing ㄱ alone and
                // starting ㅏ as a new syllable. An IME that the editor turns off is
                // discarded by `ime_reset` when its marked text is abandoned.
                ctx.input_mut(|input| {
                    let disabled = input.events.iter().any(|event| matches!(event,
                        Event::Ime(ImeEvent::Disabled) | Event::Ime(ImeEvent::Commit(_))));
                    for event in &mut input.events {
                        if matches!(event, Event::Ime(ImeEvent::Preedit(value) | ImeEvent::Commit(value))
                            if value.is_empty())
                        {
                            *event = Event::Ime(if disabled { ImeEvent::Disabled } else { ImeEvent::Enabled });
                        }
                    }
                });
            }
            let word_run_effects = self.format == Format::Word && !rust_docx && !object.text_marks.is_empty();
            let marked_draft = word_run_effects && !edit.marks.is_empty();
            let before = (track_history || word_run_effects && edit.value != edit.original
                || !edit.sizes.is_empty() || edit.typing_size.is_some()
                || !edit.marks.is_empty() || edit.has_typing_marks()).then(|| edit.mark_snapshot(
                    TextEdit::load_state(&ctx, id)
                        .and_then(|state| state.cursor.char_range())
                        .or(edit.rendered_range)
                        .unwrap_or_else(|| text::CCursorRange::one(text::CCursor::new(edit.value.chars().count())))
                ));
            let scale = canvas.width() / self.width;
            let typefaces = &self.typefaces;
            let original = &edit.original;
            let preview = self.pending_input.as_ref().and_then(|input| {
                let font = input.font.as_ref()?;
                Some((font.reference.as_str(), font.spans.as_deref()?))
            });
            let native_input = !localized && preview.is_none()
                && hangul_input_frame::NativeInputFrame::accepts(edit, object);
            let typing_size = edit.typing_size;
            let sized_draft = !edit.sizes.is_empty();
            let last_sizes = &edit.sizes;
            let draft_selection = before.as_ref().map(|snapshot| {
                let [first, last] = snapshot.cursor.sorted_cursors();
                [first.index, last.index]
            });
            let draft = before.as_ref().map(|snapshot| snapshot.value.as_str());
            let protected_size_prefix = if self.format == Format::Hangul && !localized
                && preview.is_none() && edit.value == object.font_reference
            {
                last_sizes.iter().position(Option::is_some)
                    .and_then(|first| object.size_line_boundary(canvas, first))
            } else {
                None
            };
            let raster_prefix = |value: &str| {
                if value == original && let Some((start, _, _)) = protected_size_prefix {
                    return start;
                }
                if !localized && preview.is_none() && !sized_draft
                    && (typing_size.is_none() || draft == Some(value))
                {
                    object.raster_prefix(value, hangul)
                } else { 0 }
            };
            let layout_width = std::cell::Cell::new(edit_box.width());
            let mut layout = |ui: &Ui, input: &dyn TextBuffer, wrap: f32| {
                layout_width.set(wrap);
                let value = input.as_str();
                if native_input || hold_hangul_raster || rust_docx {
                    return ui.painter().layout(value.to_owned(), FontId::proportional(font_size),
                        Color32::TRANSPARENT, f32::INFINITY);
                }
                let sizes = draft.map_or_else(Vec::new, |previous| {
                    text_sizes::remap(previous, value, last_sizes, draft_selection, typing_size)
                });
                let color = if !localized && preview.is_none() && sizes.is_empty()
                    && !marked_draft && value == original
                {
                    Color32::TRANSPARENT
                } else {
                    foreground
                };
                let prefix = raster_prefix(value);
                // The PDF still contains the source runs. Paint the resolved effects in the draft.
                let effects = if word_run_effects && color != Color32::TRANSPARENT {
                    before.as_ref().map_or_else(Vec::new, |snapshot| object.draft_run_effects(snapshot, value))
                } else {
                    Vec::new()
                };
                let galley = object.text_layout(
                    typefaces,
                    ui,
                    value,
                    FontId::proportional(font_size),
                    color,
                    wrap,
                    scale,
                    localized,
                    prefix,
                    preview,
                    &sizes,
                    &effects,
                );
                if let Some(line) = blank_word_line {
                    return line.place(galley, edit_box.top());
                }
                if sizes.is_empty() {
                    let galley = object.place_lines(galley, value, canvas, edit_box.min, localized);
                    if hangul {
                        object.align_visible_prefix(galley, prefix, canvas, edit_box.min)
                    } else {
                        galley
                    }
                } else if value == original && let Some((start, top, left)) = protected_size_prefix {
                    place_resized_lines(galley, start, pos2(left, top) - edit_box.min)
                } else {
                    // The saved raster's baselines belong to the previous point sizes.
                    galley
                }
            };
            let typing = track_history && ctx.input(|input| {
                input.events.iter().any(|event| matches!(event,
                    Event::Text(_) | Event::Paste(_) | Event::Ime(ImeEvent::Preedit(_) | ImeEvent::Commit(_))
                    | Event::Key { key: Key::Enter, pressed: true, .. }
                ))
            });
            let reflowing = sized_draft || typing_size.is_some() && typing;
            let mut editor_visible = canvas;
            editor_visible.max.x = editor_visible.max.x.min(edit_box.right() + 1.0);
            editor_visible.min.x = editor_visible.min.x.max(edit_box.left() - 4.0);
            editor_visible.min.y = editor_visible
                .min
                .y
                .max(edit_box.top().min(ink_area.top()) - 4.0);
            if let Some(line) = blank_word_line {
                editor_visible.min.y = editor_visible.min.y.max(line.top);
                editor_visible.max.y = line.bottom;
            } else if !reflowing {
                if self.format != Format::Slides || object.grow_text && object.target.cell.is_none() {
                    // Give paragraphs and autofitting text boxes room to grow during input.
                    for other in &self.objects {
                        let rect = project(canvas, other.ink.unwrap_or(other.bounds));
                        if other.target != object.target && rect.top() > ink_area.bottom()
                            && rect.left() < edit_box.right()
                            && rect.right() > edit_box.left()
                        {
                            editor_visible.max.y = editor_visible.max.y.min(rect.top());
                        }
                    }
                } else {
                    editor_visible.max.y = editor_visible.max.y.min(edit_box.bottom() + 4.0);
                }
            }
            let mut child = ui.new_child(
                UiBuilder::new()
                    .max_rect(edit_box)
                    .layout(Layout::top_down(Align::Min)),
            );
            child.set_clip_rect(editor_visible.intersect(ui.clip_rect()));
            if native_input || hold_hangul_raster || rust_docx {
                child.set_opacity(0.0);
            }
            let raster_text_visible = !localized && preview.is_none() && !sized_draft
                && !marked_draft && edit.value == edit.original;
            let exact_geometry = raster_text_visible && !object.glyph_boxes.is_empty();
            // The canvas draws both kinds of caret so a mapped click restarts the blink.
            child.visuals_mut().text_cursor.stroke = Stroke::NONE;
            child.visuals_mut().text_cursor.blink = false;
            if child.visuals().dark_mode {
                // Draft selections are painted on the light page, so a dark app theme
                // must not put a dark selection fill behind page text.
                child.visuals_mut().selection.bg_fill = DRAFT_SELECTION_FILL;
                child.visuals_mut().selection.stroke.color = DRAFT_SELECTION_TEXT;
            }
            if raster_text_visible {
                // egui recolors selected glyphs even if the text layouter drew them transparent.
                child.visuals_mut().selection.stroke.color = Color32::TRANSPARENT;
                // An opaque fill would hide the raster glyphs that stay visible below it.
                child.visuals_mut().selection.bg_fill = selection_shade();
            }
            if exact_geometry || hangul {
                child.visuals_mut().selection.bg_fill = Color32::TRANSPARENT;
                if hangul {
                    child.visuals_mut().selection.stroke.color = Color32::PLACEHOLDER;
                }
            }
            // The text widget allocates its clip before processing input. A large
            // glyph can increase the line height or wrap even without an explicit break.
            let adding_line = track_history && ctx.input(|input| {
                input.events.iter().any(|event| match event {
                    Event::Key {key: Key::Enter, pressed: true, ..} => true,
                    Event::Paste(value) | Event::Text(value) => value.contains('\n'),
                    _ => false,
                })
            });
            let min_height = if adding_line || reflowing && typing {
                (editor_visible.bottom() - edit_box.top()).max(0.0)
            } else if let Some(line) = blank_word_line {
                (line.bottom - edit_box.top()).min(font_size * 2.0)
            } else {
                0.0
            };
            let flow_bottom = self.hangul_body_bottom.map(|y| canvas.top() + y * canvas.height());
            let awaiting_reflow = self.pending_input.as_ref().is_some_and(|pending| pending.reflow);
            let layer = child.layer_id();
            let first_shape = (!native_input && (hangul || flow_bottom.is_some())).then(|| {
                ctx.graphics(|layers| layers.get(layer).map_or(0, |list| list.next_idx().0))
            });
            let widget = TextEdit::multiline(&mut edit.value);
            let widget = if docx { widget.return_key(None) } else { widget };
            // Keep the real widget's focus and IME state while the canvas maps the selection.
            let paint_only = hangul && mapped_pointer && body_pointer && !picking;
            if paint_only && ctx.memory(|memory| memory.has_focus(id)) {
                ctx.check_for_id_clash(id, edit_box, "Hangul body caret");
            }
            let rendered = widget
                .id(if paint_only { id.with("paint-only") } else { id })
                .font(FontId::proportional(font_size))
                .margin(0)
                .frame(false)
                .desired_width(edit_box.width())
                .desired_rows(1)
                .min_size(vec2(0.0, min_height))
                .text_color(foreground)
                .char_limit(20000)
                .interactive(can_type && !mapped_pointer && !picking)
                .layouter(&mut layout)
                .show(&mut child);
            // egui publishes focus from memory, so the focused body ID must
            // also exist in this frame's accessibility tree during a drag.
            if paint_only
                && ctx
                    .accesskit_node_builder(id, |node| {
                        let rect = rendered.response.rect;
                        node.set_bounds(accesskit::Rect {
                            x0: rect.min.x.into(),
                            y0: rect.min.y.into(),
                            x1: rect.max.x.into(),
                            y1: rect.max.y.into(),
                        });
                        node.set_value(edit.value.as_str());
                    })
                    .is_some()
            {
                ctx.accesskit_node_builder(rendered.response.id, |node| node.set_hidden());
                text_selection::accesskit_text::update_accesskit_for_text_widget(
                    &ctx,
                    id,
                    edit.rendered_range,
                    accesskit::Role::MultilineTextInput,
                    emath::TSTransform::from_translation(rendered.galley_pos.to_vec2()),
                    &rendered.galley,
                );
            }
            if hangul && can_type && !mapped_pointer && !picking {
                hangul_pages::keep_ime_on_clipped_page(ui, &rendered);
            } else if can_type && paint_only {
                hangul_pages::keep_ime_through_caret_click(ui, &rendered, edit.rendered_range);
            }
            if !native_input && std::mem::take(&mut self.hangul_reveal_caret)
                && let Some(range) = rendered.cursor_range
                && !ctx.input(|input| input.raw_scroll_delta.y != 0.0)
            {
                let caret = rendered.galley.pos_from_cursor(range.primary)
                    .translate(rendered.galley_pos.to_vec2());
                if !ui.clip_rect().contains_rect(caret) {
                    ui.scroll_to_rect(caret, Some(Align::Center));
                }
            }
            if !native_input && !hold_hangul_raster && hangul
                && rendered.cursor_range.is_some_and(|range| !range.is_empty())
                && let Some(first_shape) = first_shape
            {
                let clean = layout(&child, &edit.value, layout_width.get());
                restore_galley_paint(&ctx, layer, first_shape, &rendered.galley, clean);
            }
            if docx && !rust_docx && edit.changed() {
                self.docx_selection.remember_draft(&rendered.galley, rendered.galley_pos, canvas);
            }
            if !native_input && !rust_docx && let Some(hit) = find_hit
                && hit.id == edit.target.id && edit.changed() && !rendered.response.changed()
            {
                self.word_find.paint_match(
                    ui, editor_visible,
                    find_replace::galley_match_rects(&rendered.galley, rendered.galley_pos, hit),
                );
            }
            if mapped_pointer && self.text_drag.is_none() {
                // The hover-only widget can lose focus while the canvas owns the click.
                edit.focus = true;
                ctx.request_repaint();
            }
            let viewport_focused = ctx.input(|input| input.focused);
            let focused = rendered.response.has_focus() && viewport_focused;
            // The Rust DOCX body also paints its own preedit over the page. Without the
            // retry Apple 2-Set drops the first jamo, so r then k composes ㅏ alone and
            // the committed compatibility jamo leaves the Rust layout range.
            #[cfg(target_os = "macos")]
            if ((hangul && edit.target.cell.is_none()) || rust_docx) && can_type && !picking
                && (focused || mapped_pointer && body_pointer && viewport_focused)
            {
                crate::ime_reset::accept_hangul_body_input(&ctx);
            }
            if let Some(before) = before {
                edit.sizes = text_sizes::remap(
                    &before.value, &edit.value, &before.sizes, draft_selection, typing_size,
                );
                if before.value != edit.value {
                    edit.marks = text_sizes::remap(
                        &before.value, &edit.value, &before.marks, draft_selection,
                        edit.has_typing_marks().then_some(edit.typing_marks),
                    );
                    edit.mark_generation += 1;
                }
                if track_history && let Some(cursor) = rendered.cursor_range {
                    if (object.native_body || !object.text_marks.is_empty()) && before.value != edit.value {
                        edit.hangul_replacement =
                            hangul_input_frame::track_replacement(edit, &before, cursor);
                    }
                    if before.value == edit.value && before.cursor != cursor {
                        edit.typing_size = None;
                        edit.clear_typing_marks();
                    }
                    let after = edit.mark_snapshot(cursor);
                    ctx.input(|input| edit.history.record(before, after, &input.events));
                }
            }
            if !mapped_pointer && focused && let Some(range) = rendered.cursor_range {
                if rendered.response.gained_focus() || rendered.response.changed()
                    || edit.rendered_range != Some(range)
                {
                    edit.caret_since = now;
                }
                if edit.rendered_range != Some(range) || rendered.response.changed() {
                    edit.font_selection = None;
                }
                edit.rendered_range = Some(range);
            }
            let enter_frame = self.hangul_enter_frame.as_mut().filter(|frame| {
                frame.painted.is_none() && frame.target == edit.target && !edit.changed()
                    && self.image.as_ref().is_some_and(|image| image.id() == texture)
                    && edit.rendered_range.is_some_and(|range| range.is_empty() && range.primary.index == 0)
            });
            let enter_caret = enter_frame.is_some() && focused;
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            let blank_raster_caret = !native_input && object.blank_caret
                && object.font_reference.is_empty() && edit.value.is_empty() && !edit.changed()
                && !localized && preview.is_none() && edit.sizes.is_empty() && edit.typing_size.is_none();
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            if !native_input && !blank_raster_caret
                && let Some(evidence) = &display_evidence
            {
                evidence.unsupported();
            }
            if native_input {
                let elapsed = focused.then_some(if enter_caret { 0.0 } else { now - edit.caret_since });
                let reveal = std::mem::take(&mut self.hangul_reveal_caret)
                    && !ctx.input(|input| input.raw_scroll_delta.y != 0.0);
                if self.pending_paragraph.is_none() {
                    let caret = self.native_input_frame.paint(ui, canvas, texture, self.page, &self.edit_digest,
                        edit, object, elapsed, reveal, self.show_paragraph_marks,
                        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                        display_cursor,
                    );
                    if let Some(frame) = enter_frame {
                        frame.mark_painted(ui, canvas, caret);
                    }
                }
                if !self.waiting && !self.saving && !self.closing && !edit.history.composing()
                    && edit.changed()
                    && (!edit.marks.is_empty() && (self.error.is_none() || rendered.response.changed())
                        || self.native_input_frame.focus_left_page(edit)
                        || !hangul_input_frame::native_replacement(edit))
                {
                    let mut request = edit.request();
                    if let Some(range) = edit.rendered_range {
                        request["hangul_caret"] = json!(range.primary.index);
                    }
                    self.pending_input = Some(PendingInput {
                        submitted: edit.value.clone(), sizes: edit.sizes.clone(), marks: edit.marks.clone(), font: None,
                        history: Some(std::mem::take(&mut edit.history)), reflow: true,
                    });
                    self.waiting = true;
                    return Some(Command::Page(json!({"number": self.page, "text_edit": request})));
                }
            } else if hold_hangul_raster {
                // The widget can commit IME input in this frame. Keep the page raster
                // intact while the split request prepares the next layout.
            } else if rust_docx {
                if let Some(range) = edit.rendered_range {
                    let visible = if edit.changed() {
                        text::CCursorRange::two(
                            remap_visible_cursor(&edit.value, &object.font_reference, range.secondary),
                            remap_visible_cursor(&edit.value, &object.font_reference, range.primary),
                        )
                    } else {
                        range
                    };
                    let painter = ui.painter().with_clip_rect(canvas);
                    docx_selection::Row::paint(&object.word_rows, ui, &painter, canvas, visible,
                        (focused || mapped_pointer).then_some(now - edit.caret_since), Some(texture));
                    if focused {
                        let composition = edit.history.composition();
                        let anchor = composition.map_or(visible.primary, |snapshot| {
                            remap_visible_cursor(&snapshot.value, &object.font_reference,
                                                 snapshot.cursor.sorted_cursors()[0])
                        });
                        if let Some(rect) = docx_selection::Row::cursor_rect(&object.word_rows, canvas, anchor) {
                            let transform = ctx.layer_transform_to_global(ui.layer_id()).unwrap_or_default();
                            let caret = transform * rect;
                            ctx.output_mut(|output| {
                                output.ime = Some(output::IMEOutput { rect: caret, cursor_rect: caret });
                            });
                            if let Some(snapshot) = composition {
                                // Preedit is transient IME feedback. Only a committed
                                // string is written to OOXML or painted as document text.
                                let (start, _, end) = change_bounds(&snapshot.value, &edit.value);
                                let value: String = edit.value.chars().skip(start).take(end - start).collect();
                                let galley = painter.layout_no_wrap(value, FontId::proportional(font_size), foreground);
                                let position = pos2(rect.left(), rect.center().y - galley.size().y * 0.5);
                                let bounds = Rect::from_min_size(position, galley.size());
                                painter.rect_filled(bounds, 0.0, color);
                                painter.galley(position, galley, foreground);
                                painter.line_segment([bounds.left_bottom(), bounds.right_bottom()],
                                                     Stroke::new(1.0_f32, foreground));
                            }
                        }
                    }
                    if self.show_paragraph_marks {
                        let breaks = object.font_reference.chars().enumerate().filter_map(|(index, ch)| {
                            (ch == '\n').then_some((index, "↵"))
                        });
                        for (offset, symbol) in breaks.chain([(object.font_reference.chars().count(), "¶")]) {
                            if let Some(rect) = docx_selection::Row::cursor_rect(
                                &object.word_rows, canvas, text::CCursor::new(offset),
                            ) {
                                paint_paragraph_mark(&painter, rect.right_center(), symbol);
                            }
                        }
                    }
                }
                if !self.waiting && !self.saving && !self.closing && !edit.history.composing()
                    && edit.changed() && (self.error.is_none() || rendered.response.changed())
                {
                    let mut request = edit.request();
                    request["docx_caret"] = json!(edit.rendered_range
                        .map_or_else(|| edit.value.chars().count(), |range| range.primary.index));
                    self.pending_input = Some(PendingInput {
                        submitted: edit.value.clone(), sizes: edit.sizes.clone(), marks: edit.marks.clone(), font: None,
                        history: Some(std::mem::take(&mut edit.history)), reflow: true,
                    });
                    self.waiting = true;
                    self.error = None;
                    return Some(Command::Page(json!({"number": self.page, "text_edit": request})));
                }
            } else {
                let needs_reflow = flow_bottom.is_some_and(|bottom| {
                    let draft_bottom = rendered.galley_pos.y + rendered.galley.rect.bottom();
                    let line_break_changed = edit.value.bytes().filter(|&byte| byte == b'\n').count()
                        != edit.original.bytes().filter(|&byte| byte == b'\n').count();
                    let height_changed = (draft_bottom - ink_area.bottom()).abs() > font_size * 0.8;
                    !self.waiting && (self.error.is_none() || rendered.response.changed())
                        && !self.saving && !self.closing
                        && !edit.history.composing()
                        && edit.changed()
                        && (!edit.marks.is_empty() || object.hangul_fragment || draft_bottom >= bottom
                            || (line_break_changed || height_changed)
                                && (self.page < self.count
                                    || self.objects.iter().any(|other| {
                                        other.target.id > object.target.id && other.text.is_some()
                                    })
                                    || self.page_tables.iter().any(|table| {
                                        table.bounds.is_some_and(|bounds| bounds[1] > object.bounds[1])
                                    })))
                });
                // A draft that keeps its line breaks stays inside the paragraph's
                // clip, so keep painting it while the engine paginates. Otherwise the
                // confirmed input would show the previous raster's blank paper until
                // a later frame, such as the one after Enter, replaced the page.
                let draft_visible = !reflowing && !localized && preview.is_none()
                    && edit.value.bytes().filter(|&byte| byte == b'\n').count()
                        == edit.original.bytes().filter(|&byte| byte == b'\n').count();
                if (awaiting_reflow || needs_reflow) && draft_visible {
                    if needs_reflow {
                        let mut request = edit.request();
                        if let Some(range) = rendered.cursor_range {
                            request["hangul_caret"] = json!(range.primary.index);
                        }
                        let params = json!({"number": self.page, "text_edit": request});
                        // Install the pending reflow after painting this frame, which still
                        // borrows the current font preview state.
                        reflow_command = Some((params, PendingInput {
                            submitted: edit.value.clone(),
                            sizes: edit.sizes.clone(),
                            marks: edit.marks.clone(),
                            font: None,
                            history: Some(std::mem::take(&mut edit.history)),
                            reflow: true,
                        }));
                    }
                } else if awaiting_reflow || needs_reflow {
                    self.hangul_draft_layout = None;
                    // Keep the last complete page while pagination runs. The local galley
                    // cannot place later paragraphs or paint across a page boundary.
                    if let Some(first) = first_shape {
                        ctx.graphics_mut(|layers| {
                            if let Some(list) = layers.get_mut(layer) {
                                for index in first..list.next_idx().0 {
                                    list.reset_shape(layers::ShapeIdx(index));
                                }
                            }
                        });
                    }
                    let saved = docx_selection::hangul_rows(object);
                    if let Some(range) = edit.rendered_range {
                        let visual_range = text::CCursorRange::two(
                            remap_visible_cursor(&edit.value, &object.font_reference, range.secondary),
                            remap_visible_cursor(&edit.value, &object.font_reference, range.primary),
                        );
                        docx_selection::Row::paint(&saved, ui, &ui.painter().with_clip_rect(editor_visible),
                                                   canvas, visual_range, Some(now - edit.caret_since), Some(texture));
                    }
                    if needs_reflow {
                        let mut request = edit.request();
                        if let Some(range) = rendered.cursor_range {
                            request["hangul_caret"] = json!(range.primary.index);
                        }
                        let params = json!({"number": self.page, "text_edit": request});
                        self.pending_input = Some(PendingInput {
                            submitted: edit.value.clone(),
                            sizes: edit.sizes.clone(),
                            marks: edit.marks.clone(),
                            font: None,
                            history: Some(std::mem::take(&mut edit.history)),
                            reflow: true,
                        });
                        self.waiting = true;
                        self.error = None;
                        return Some(Command::Page(params));
                    }
                    return None;
                }
                let caret_elapsed = if mapped_pointer {
                    Some(0.0)
                } else if focused {
                    Some(now - edit.caret_since)
                } else {
                    (self.format == Format::Hangul && viewport_focused
                        && !self.waiting && !self.saving && !self.closing).then_some(0.0)
                };
                let prefix = if !localized && preview.is_none() && edit.sizes.is_empty() {
                    object.raster_prefix(&edit.value, hangul)
                } else {
                    0
                };
                if prefix > 0 {
                    object.paint_raster_prefix(ui, canvas, ink_area, texture, prefix);
                    if !hangul && let Some([first, last]) = rendered.cursor_range.map(|range| range.sorted_cursors())
                        && first.index < prefix && first.index < last.index
                    {
                        let last = text::CCursor::new(last.index.min(prefix));
                        object.paint_rendered_selection(
                            ui, canvas, text::CCursorRange::two(first, last), None, Some(texture),
                        );
                    }
                }
                if hangul {
                    let saved = docx_selection::hangul_rows(object);
                    let raster = !localized && preview.is_none() && !edit.changed() && !saved.is_empty();
                    let rows = if raster {
                        self.hangul_draft_layout = None;
                        &saved[..]
                    } else {
                        let clip = editor_visible;
                        let mut rows = docx_selection::Selection::galley_rows(
                            &rendered.galley, rendered.galley_pos, canvas,
                        );
                        let raster_end = if edit.value == edit.original {
                            protected_size_prefix.map_or(prefix, |(start, _, _)| start)
                        } else {
                            prefix
                        };
                        keep_raster_boundaries(&mut rows, &saved, raster_end);
                        rows.retain(|row| {
                            let y = canvas.top() + row.1 * canvas.height();
                            let half = row.3 * canvas.height() * 0.5;
                            y + half > clip.top() && y - half < clip.bottom()
                        });
                        &self.hangul_draft_layout.insert(HangulDraftLayout {
                            page: self.page, revision: self.edit_digest.clone(), target: edit.target,
                            text: edit.value.clone(), rows,
                        }).rows[..]
                    };
                    if let Some(range) = edit.rendered_range.or(rendered.cursor_range) {
                        let elapsed = if enter_caret { Some(0.0) } else { caret_elapsed };
                        let painter = ui.painter().with_clip_rect(editor_visible);
                        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                        let caret_evidence = display_cursor.filter(|_| blank_raster_caret && raster)
                            .map(|evidence| (evidence, crate::hangul_display_qa::shape_boundary(&painter)));
                        docx_selection::Row::paint(rows, ui, &painter, canvas, range, elapsed,
                                                  raster.then_some(texture));
                        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                        if let Some(((evidence, epoch, slot), start)) = caret_evidence
                            && crate::hangul_display_qa::has_visible_shape(&painter, start)
                        {
                            // Empty paragraphs use the installed page geometry for their caret.
                            let source = crate::hangul_display_qa::body_revision(epoch, 0);
                            evidence.cursor(source, slot, range, edit.history.composing());
                        }
                        if let Some(frame) = enter_frame.filter(|_| elapsed.is_some() && raster) {
                            let caret = docx_selection::Row::cursor_rect(rows, canvas, range.primary);
                            frame.mark_painted(ui, editor_visible, caret);
                        }
                    }
                } else if exact_geometry && !edit.changed() {
                    if let Some(range) = edit.rendered_range {
                        object.paint_rendered_selection(ui, canvas, range, caret_elapsed, Some(texture));
                    }
                } else if let (Some(range), Some(elapsed)) =
                    (rendered.cursor_range.or(edit.rendered_range), caret_elapsed)
                {
                    let rect = text_selection::text_cursor_state::cursor_rect(
                        &rendered.galley, &range.primary, font_size,
                    ).translate(rendered.galley_pos.to_vec2());
                    let painter = ui.painter().with_clip_rect(
                        editor_visible.intersect(rendered.text_clip_rect.expand(1.0)),
                    );
                    text_selection::visuals::paint_text_cursor(ui, &painter, rect, elapsed);
                }
                if self.show_paragraph_marks {
                    let painter = ui.painter().with_clip_rect(editor_visible);
                    let breaks = edit.value.chars().enumerate().filter_map(|(index, ch)| {
                        (ch == '\n').then_some((index, "↵"))
                    });
                    for (index, symbol) in breaks.chain([(edit.value.chars().count(), "¶")]) {
                        let rect = text_selection::text_cursor_state::cursor_rect(
                            &rendered.galley, &text::CCursor::new(index), font_size,
                        ).translate(rendered.galley_pos.to_vec2());
                        paint_paragraph_mark(&painter, rect.right_center(), symbol);
                    }
                }
                if object.draft_covers_raster(self.format) && (localized || preview.is_some() || edit.changed()) {
                    let mut erase = ink_area;
                    if edit.value == edit.original && let Some((_, top, _)) = protected_size_prefix {
                        erase.min.y = erase.min.y.max(top);
                    }
                    ui.painter()
                        .set(background, Shape::rect_filled(erase, 0.0, color));
                }
                if edit.changed() {
                    if self.format == Format::Slides && object.grow_text && object.target.cell.is_none() {
                        let ink_bottom = rendered.galley_pos.y + rendered.galley.mesh_bounds.bottom();
                        grown_text_box = Some((object.target, (ink_bottom + 3.0).min(editor_visible.bottom())));
                    }
                    if !hangul && let Some(point) = picker_click
                        && editor_visible.contains(point)
                        && rendered.galley.rows.iter().any(|row| {
                            let y = point.y - rendered.galley_pos.y;
                            row.min_y() <= y && y <= row.max_y()
                        })
                    {
                        draft_insertion = Some((edit.target,
                            rendered.galley.cursor_from_pos(point - rendered.galley_pos)));
                    }
                    if !hangul && rendered.response.clicked()
                        && !rendered.response.double_clicked()
                        && !rendered.response.triple_clicked()
                        && !ctx.input(|input| input.modifiers.shift)
                        && let Some(point) = rendered.response.interact_pointer_pos()
                        && let Some(cursor) = draft_whitespace_caret(&rendered.galley, point - rendered.galley_pos)
                    {
                        edit.cursor = Some(cursor);
                        edit.focus = true;
                        ctx.request_repaint();
                    }
                    if !hangul && let Some(point) = pointer
                        && !rendered.response.rect.contains(point)
                        && point.y <= editor_visible.bottom()
                        && let Some(cursor) = draft_whitespace_caret(&rendered.galley, point - rendered.galley_pos)
                    {
                        draft_cursor = Some((edit.target, cursor));
                    }
                }
            }
            if allow_escape && !self.waiting && self.failed_paragraph.is_none()
                && (!native_input || !edit.history.composing())
                && (!doc || ctx.memory(|memory|
                    memory.has_focus(id) || memory.had_focus_last_frame(id)))
                && ctx.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape))
            {
                finish = true;
            }
        }
        if let Some((params, pending)) = reflow_command {
            self.pending_input = Some(pending);
            self.waiting = true;
            self.error = None;
            return Some(Command::Page(params));
        }
        if self.docx_selection.span.is_some() {
            for object in &self.objects {
                if let Some(range) = object.word_order.zip(object.text.as_ref())
                    .and_then(|(order, value)| self.docx_selection.range(order, value.chars().count()))
                {
                    // A patched or edited object no longer matches the page raster.
                    let raster = !self.patched.contains(&object.target)
                        && !self.text.as_ref().is_some_and(|edit| {
                            edit.target == object.target && edit.changed()
                        });
                    object.paint_rendered_selection(
                        ui, canvas, range, None, raster.then_some(texture),
                    );
                }
            }
        }
        if self.format == Format::Slides {
            for object in &self.objects {
                let mut bounds = project(canvas, object.bounds);
                if let Some((target, bottom)) = grown_text_box
                    && target == object.target
                {
                    bounds.max.y = bounds.max.y.max(bottom);
                }
                let selected = Some(object.target) == self.selected
                    || (object.target.cell.is_none() && self.multiple.contains(&object.target.id));
                let moving = Some(object.target) == self.selected
                    && (self.object_drag.is_some() || self.resize_drag.is_some());
                if selected && !moving {
                    ui.painter().rect_stroke(
                        bounds,
                        0.0,
                        Stroke::new(1.5_f32, border),
                        StrokeKind::Inside,
                    );
                    for anchor in [
                        bounds.left_top(),
                        bounds.right_top(),
                        bounds.left_bottom(),
                        bounds.right_bottom(),
                    ] {
                        ui.painter().rect_filled(
                            Rect::from_center_size(anchor, vec2(5.0, 5.0)),
                            0.0,
                            border,
                        );
                    }
                } else if self.selected.is_none() && hit == Some(object.target) {
                    ui.painter().rect_stroke(
                        bounds,
                        0.0,
                        Stroke::new(1.0_f32, border),
                        StrokeKind::Inside,
                    );
                }
            }
        }
        if !picking && self.inline_cell.is_some() {
            if let Some(command) = self.draw_inline_cell(ui, canvas, mapped_cell) {
                return Some(command);
            }
        }
        if picking {
            if let Some(point) = picker_click {
                let target = draft_insertion
                    .or_else(|| self.rendered_cursor_at(canvas, point))
                    .or_else(|| self.hit(canvas, point)
                        .filter(|target| self.objects.iter().any(|item| {
                            item.target == *target && item.text.as_deref() == Some("")
                        }))
                        .map(|target| (target, text::CCursor::new(0))));
                if let Some((target, cursor)) = target.filter(|(target, _)| self.can_anchor_insertion(*target)) {
                    let (operation, value) = self.pending_insertion.take()?;
                    // Keep any active draft intact until the edit and insertion both succeed.
                    return Some(self.request_at(ui.ctx(), operation, value, Some((target, cursor.index))));
                }
                self.error = Some("삽입 위치를 확인할 수 있는 본문 줄을 클릭하세요.".into());
            }
            return None;
        }
        if finish {
            self.docx_selection.span = None;
            self.docx_selection.x = None;
            let selected = self.selected;
            if let Some(edit) = self.text_edit() {
                self.pending_target = selected;
                self.waiting = true;
                return Some(Command::Page(json!({"number":self.page,"text_edit":edit})));
            }
            if let Some(edit) = self.text.take() {
                ui.ctx().memory_mut(|memory| {
                    memory.surrender_focus(text_id(self.session, self.history_page, edit.target))
                });
            }
            return None;
        }
        if response.clicked() && self.engine_ready() && !mapped_pointer {
            self.docx_selection.x = None;
            self.selected_shape = None;
            let multi = ui.input(|input| input.modifiers.shift);
            if self.inline_supported() && let Some(point) = pointer {
                let (handled, command) = self.click_inline_cell(ui, canvas, point, multi);
                if handled {
                    return command;
                }
                if self.is_docx() && !self.track_changes && self.objects.iter().any(|item| {
                    item.in_word_cell && item.word_cell_box.is_none()
                        && project(canvas, item.ink.unwrap_or(item.bounds)).contains(point)
                }) {
                    self.error = Some("이 화면에서 편집할 셀의 위치를 확인할 수 없습니다.".into());
                    return None;
                }
            }
            if self.format != Format::Slides || !multi {
                let caret = draft_cursor
                    .filter(|(target, _)| {
                        if self.format == Format::Slides { hit == Some(*target) }
                        else { hit.is_none_or(|other| other == *target) }
                    })
                    .or_else(|| {
                        let (target, cursor) = self.rendered_cursor_at(canvas, pointer?)?;
                        Some((target, cursor.index))
                    });
                if hangul && let Some((target, cursor)) =
                    pointer.and_then(|point| self.rendered_cursor_at(canvas, point))
                {
                    let command = self.move_doc_caret(ui.ctx(), target, text::CCursorRange::one(cursor));
                    self.reveal = None;
                    return command;
                }
                if let Some((target, cursor)) = caret {
                    return self.select(ui.ctx(), Some(target), false, Some(cursor));
                }
            }
            if hangul {
                let blank = hit.filter(|target| self.objects.iter().any(|item| {
                    item.target == *target && item.blank_caret
                }));
                return self.select(ui.ctx(), blank, false, blank.map(|_| 0));
            }
            let cursor = hit.zip(pointer).and_then(|(target, position)| {
                let object = self.objects.iter().find(|item| item.target == target)?;
                let value = object.text.as_ref()?.replace('\u{000b}', "\n");
                let localized = self.patched.contains(&target);
                let (editor, _, size) = editing_rect(canvas, object, self.width, localized);
                let galley = object.text_layout(
                    &self.typefaces,
                    ui,
                    &value,
                    FontId::proportional(size),
                    Color32::TRANSPARENT,
                    editor.width(),
                    canvas.width() / self.width,
                    localized,
                    0,
                    None,
                    &[],
                    &[],
                );
                let galley = object.place_lines(galley, &value, canvas, editor.min, localized);
                Some(galley.cursor_from_pos(position - editor.min).index)
            });
            return self.select(ui.ctx(), hit, multi, cursor);
        }
        None
    }

    fn hit(&self, canvas: Rect, point: Pos2) -> Option<Target> {
        self.objects
            .iter()
            .rev()
            .find(|item| {
                item.ink
                    .is_some_and(|ink| project(canvas, ink).expand(3.0).contains(point))
            })
            .or_else(|| {
                self.objects
                    .iter()
                    .rev()
                    .find(|item| project(canvas, item.bounds).contains(point))
            })
            .or_else(|| {
                let [first] = self.objects.as_slice() else { return None };
                // A blank page has one insertion point, even outside its first line.
                (canvas.contains(point) && first.blank_caret
                    && self.page_tables.is_empty() && self.page_shapes.is_empty()
                    && self.text.as_ref().is_none_or(|edit| edit.value.is_empty()))
                    .then_some(first)
            })
            .map(|item| item.target)
    }

    fn rendered_cursor_at(&self, canvas: Rect, point: Pos2) -> Option<(Target, text::CCursor)> {
        if !canvas.contains(point)
            || !self.is_docx() && self.page_tables.iter().any(|table| {
                table.bounds.is_some_and(|bounds| project(canvas, bounds).contains(point))
            })
        {
            return None;
        }
        // Slide whitespace belongs to the clicked shape, not another shape on the same line.
        let slide_target = if self.format == Format::Slides { Some(self.hit(canvas, point)?) } else { None };
        let word_cell = self.objects.iter().filter_map(|item| item.word_cell_box)
            .find(|bounds| project(canvas, *bounds).contains(point));
        self.objects.iter()
            .filter(|object| slide_target.is_none_or(|target| object.target == target))
            .filter(|object| {
                self.track_changes || match word_cell {
                    Some(bounds) => object.word_cell_box == Some(bounds),
                    None => !object.in_word_cell,
                }
            })
            .filter(|object| !self.patched.contains(&object.target))
            .filter_map(|object| {
                if self.format == Format::Hangul {
                    let (score, cursor) = self.hangul_hit(object, canvas, point, true)?;
                    return Some((score, object.target, cursor));
                }
                let hit = object.rendered_hit(canvas, point, true);
                let empty = object.word_rows.iter()
                    .filter_map(|row| row.empty_hit(canvas, point, 8.0))
                    .min_by(|(a, _), (b, _)| a[1].total_cmp(&b[1]));
                let (score, cursor) = match (hit, empty) {
                    (Some(glyph), Some(blank)) if blank.0[1] < glyph.0[1] => blank,
                    (Some(glyph), _) => glyph,
                    (None, blank) => blank?,
                };
                Some((score, object.target, cursor))
            })
            .min_by(|(a, _, _), (b, _, _)| a.partial_cmp(b).unwrap_or(Ordering::Equal))
            .map(|(_, target, cursor)| (target, cursor))
    }
}

fn button(ui: &mut Ui, enabled: bool, label: &str, tooltip: &str, fire: impl FnOnce()) {
    if ui
        .add_enabled(enabled, Button::new(label))
        .on_hover_text(tooltip)
        .clicked()
    {
        fire();
    }
}

fn restore_galley_paint(ctx: &Context, layer: LayerId, first: usize,
                        selected: &std::sync::Arc<Galley>, clean: std::sync::Arc<Galley>) {
    ctx.graphics_mut(|layers| {
        if let Some(list) = layers.get_mut(layer) {
            for index in first..list.next_idx().0 {
                list.mutate_shape(layers::ShapeIdx(index), |entry| {
                    if let Shape::Text(shape) = &mut entry.shape
                        && std::sync::Arc::ptr_eq(&shape.galley, selected)
                    {
                        shape.galley = clean.clone();
                    }
                });
            }
        }
    });
}

// A hidden draft cannot provide hit geometry. Translate the painted text's
// boundary through the single changed span while the old page is displayed.
fn remap_visible_cursor(before: &str, after: &str, mut cursor: text::CCursor) -> text::CCursor {
    let (prefix, old_suffix, new_suffix) = change_bounds(before, after);
    if cursor.index >= old_suffix {
        cursor.index = new_suffix + cursor.index - old_suffix;
    } else if cursor.index > prefix {
        cursor.index = prefix + (cursor.index - prefix).min(new_suffix - prefix);
    }
    cursor
}

fn keep_raster_boundaries(draft: &mut Vec<docx_selection::Row>, saved: &[docx_selection::Row], prefix: usize) {
    if prefix == 0 {
        return;
    }
    draft.retain(|row| row.end() > prefix);
    let mut retained: Vec<_> = saved.iter().take_while(|row| row.0 < prefix).cloned().collect();
    if let Some(last) = retained.last_mut() {
        last.2.truncate(prefix - last.0 + 1);
        if let Some(row) = draft.first_mut()
            && row.0 < prefix && last.end() == prefix
        {
            let first = last.0;
            let columns = last.2.len();
            let tail = row.2[prefix - row.0 + 1..].iter().copied();
            last.2.extend(tail);
            debug_assert_eq!(last.2.len(), columns + row.end() - prefix);
            row.0 = first;
            *row = retained.pop().unwrap();
        }
    }
    draft.splice(..0, retained);
}

fn text_id(session: Id, history_page: usize, target: Target) -> Id {
    session.with((history_page, target.id, target.cell))
}

fn draft_whitespace_caret(galley: &Galley, position: Vec2) -> Option<usize> {
    let mut offset = 0;
    for row in &galley.rows {
        if row.min_y() <= position.y && position.y <= row.max_y() {
            let x = position.x - row.pos.x;
            let mut caret = offset;
            for (index, glyph) in row.glyphs.iter().enumerate() {
                if glyph.chr.is_whitespace() {
                    continue;
                }
                if x < glyph.pos.x {
                    break;
                }
                if x < glyph.pos.x + glyph.advance_width {
                    return None;
                }
                caret = offset + index + 1;
            }
            return Some(caret);
        }
        offset += row.char_count_including_newline();
    }
    None
}

fn project(rect: Rect, [left, top, right, bottom]: [f32; 4]) -> Rect {
    Rect::from_min_max(
        rect.min + vec2(left * rect.width(), top * rect.height()),
        rect.min + vec2(right * rect.width(), bottom * rect.height()),
    )
}

fn paint_paragraph_mark(painter: &Painter, position: Pos2, symbol: &str) {
    painter.text(position + vec2(2.0, 0.0), Align2::LEFT_CENTER, symbol,
                 FontId::proportional(11.0), Color32::from_rgb(15, 104, 118));
}

fn editing_rect(canvas: Rect, object: &Object, width: f32, localized: bool) -> (Rect, Rect, f32) {
    let outer = project(canvas, object.bounds).intersect(canvas);
    let ink = object.ink.map(|ink| project(canvas, ink));
    let inset = vec2(
        object.inset[0] * canvas.width(),
        object.inset[1] * canvas.height(),
    );
    let mut origin = ink.map_or(outer.min + inset, |r| r.min);
    if localized {
        origin.x = outer.left() + inset.x;
    }
    let size = (object.size * canvas.width() / width).clamp(10.0, 100.0);
    let start = origin.min(outer.max - vec2(8.0, 8.0)).max(canvas.min);
    let end = outer
        .max
        .max(start + vec2(45.0, size * 1.45))
        .min(canvas.max);
    let editor = Rect::from_min_max(start, end);
    let erase = ink.unwrap_or(editor);
    (editor, erase.expand(1.5).intersect(canvas), size)
}

#[derive(Clone, Copy)]
struct BlankWordLine {
    center: f32,
    top: f32,
    bottom: f32,
}

impl BlankWordLine {
    fn new(canvas: Rect, edit_box: Rect, object: &Object, objects: &[Object]) -> Self {
        let center = object.word_rows.first().map_or_else(
            || project(canvas, object.bounds).center().y,
            |row| canvas.top() + row.1 * canvas.height(),
        );
        let mut top = canvas.top();
        let mut bottom = canvas.bottom();
        for other in objects {
            let Some(ink) = other.ink.filter(|_| other.target != object.target) else {
                continue;
            };
            let rect = project(canvas, ink);
            if rect.left() < edit_box.right() && rect.right() > edit_box.left() {
                // The caret box has a minimum widget height. Compare real page
                // ink to the mapped insertion line instead of that box's bottom.
                if rect.center().y < center {
                    top = top.max(rect.bottom() + 1.0);
                } else {
                    bottom = bottom.min(rect.top() - 1.0);
                }
            }
        }
        let bottom = bottom.max(canvas.top());
        let top = top.min(bottom);
        Self {
            center: center.clamp(top, bottom),
            top,
            bottom,
        }
    }

    fn place(self, mut galley: std::sync::Arc<Galley>, origin: f32) -> std::sync::Arc<Galley> {
        let ink = galley.mesh_bounds;
        let line = galley.rows.first().map_or(galley.rect, |row| row.rect());
        let anchor = if ink.is_positive() && galley.rows.len() == 1 { ink } else { line };
        let mut offset = self.center - origin - anchor.center().y;
        if ink.is_positive() {
            let earliest = -ink.top();
            let latest = self.bottom - origin - ink.bottom();
            offset = offset.clamp(earliest, latest.max(earliest));
        }
        let galley_mut = std::sync::Arc::make_mut(&mut galley);
        for row in &mut galley_mut.rows {
            row.pos.y += offset;
        }
        galley_mut.rect.max.y = (galley_mut.rect.bottom() + offset).max(0.0);
        galley_mut.mesh_bounds = ink.translate(vec2(0.0, offset));
        galley
    }
}

/// Multiplied over the page raster for a selection on unchanged text.
const SELECTION_TINT: Color32 = Color32::from_rgb(196, 218, 255);
/// Selection colors for draft text drawn on the page. They do not follow the
/// application theme because the page itself stays light.
const DRAFT_SELECTION_FILL: Color32 = Color32::from_rgb(217, 232, 248);
const DRAFT_SELECTION_TEXT: Color32 = Color32::from_rgb(30, 95, 153);

/// Translucent selection over a raster whose source texture cannot be repainted.
fn selection_shade() -> Color32 {
    Color32::from_rgba_unmultiplied(61, 124, 232, 76)
}

#[cfg(test)]
fn is_selection_highlight(shape: &Shape) -> bool {
    match shape {
        Shape::Rect(rect) => rect.fill == selection_shade(),
        Shape::Mesh(mesh) => !mesh.vertices.is_empty()
            && mesh.vertices.iter().all(|vertex| vertex.color == SELECTION_TINT),
        _ => false,
    }
}

fn contrast(color: Color32) -> Color32 {
    if color.r() as u32 + color.g() as u32 + (color.b() as u32) < 390 {
        Color32::WHITE
    } else {
        Color32::BLACK
    }
}

impl Object {
    fn draft_covers_raster(&self, format: Format) -> bool {
        // A blank Word paragraph has a caret box but no mapped ink. Its box
        // can overlap the next paragraph, whose pixels belong to the page raster.
        format != Format::Word || !self.blank_caret || self.ink.is_some()
    }

    fn size_line_boundary(&self, canvas: Rect, first: usize) -> Option<(usize, f32, f32)> {
        let line = self.baselines.partition_point(|mark| mark.0 <= first);
        if line < 2 {
            return None;
        }
        let (start, left, _) = self.baselines[line - 1];
        let (previous, affected) = self.glyph_boxes.split_at(
            self.glyph_boxes.partition_point(|(index, _)| *index < start),
        );
        let previous_bottom = previous.iter().map(|(_, rect)| rect[3]).reduce(f32::max)?;
        let affected_top = affected.first()?.1[1];
        // Keep the original texture above the gap, including glyph antialiasing.
        let seam = previous_bottom + (affected_top - previous_bottom).max(0.0) / 2.0;
        Some((start, canvas.top() + canvas.height() * seam, canvas.left() + canvas.width() * left))
    }

    /// Rendered glyph boxes grouped into visual lines of the current page revision.
    fn rendered_rows(&self) -> impl Iterator<Item = &[(usize, [f32; 4])]> + '_ {
        let line = move |index: usize| self.baselines.partition_point(|mark| mark.0 <= index);
        self.glyph_boxes.chunk_by(move |(a, before), (b, after)| {
            if self.baselines.is_empty() {
                before[1] < after[3] && after[1] < before[3]
            } else {
                line(*a) == line(*b)
            }
        })
    }

    /// One selection rectangle per rendered line. It spans the selected glyphs'
    /// actual left and right edges and the tallest selected glyph's top and bottom.
    fn rendered_selection_rects(&self, canvas: Rect, first: usize, last: usize) -> Vec<Rect> {
        self.rendered_rows()
            .filter_map(|row| {
                let bounds = row
                    .iter()
                    .filter(|(offset, _)| (first..last).contains(offset))
                    .fold(Rect::NOTHING, |rect, (_, bounds)| rect.union(project(canvas, *bounds)));
                bounds.is_positive().then_some(bounds)
            })
            .collect()
    }

    fn rendered_hit(&self, canvas: Rect, pointer: Pos2, near_row: bool)
        -> Option<([f32; 4], text::CCursor)>
    {
        self.rendered_rows().filter_map(|row| {
            let bounds = row.iter().fold(Rect::NOTHING, |rect, (_, box_)| {
                rect.union(project(canvas, *box_))
            });
            let vertical = (bounds.top() - pointer.y).max(pointer.y - bounds.bottom()).max(0.0);
            if near_row && vertical > bounds.height() * 0.75 {
                return None;
            }
            row.iter().map(|(index, box_)| {
                let glyph = project(canvas, *box_);
                let (side, gap) = if pointer.x > glyph.right() {
                    (1.0, pointer.x - glyph.right())
                } else if pointer.x < glyph.left() {
                    (2.0, glyph.left() - pointer.x)
                } else {
                    (0.0, (pointer.x - glyph.center().x).abs())
                };
                let trailing = pointer.x >= glyph.center().x;
                ([vertical, (pointer.y - bounds.center().y).abs(), side, gap], text::CCursor {
                    index: index + usize::from(trailing),
                    prefer_next_row: !trailing,
                })
            }).min_by(|(a, _), (b, _)| a.partial_cmp(b).unwrap_or(Ordering::Equal))
        }).min_by(|(a, _), (b, _)| a.partial_cmp(b).unwrap_or(Ordering::Equal))
    }

    fn paint_rendered_selection(
        &self,
        ui: &Ui,
        canvas: Rect,
        range: text::CCursorRange,
        caret_elapsed: Option<f64>,
        page: Option<TextureId>,
    ) {
        let [first, last] = range.sorted_cursors();
        let painter = ui.painter().with_clip_rect(canvas);
        if first.index != last.index {
            let uv = Rect::from_min_max(Pos2::ZERO, pos2(1.0, 1.0));
            for rect in self.rendered_selection_rects(canvas, first.index, last.index) {
                match page {
                    // Multiply the unchanged page raster instead of covering it, so every
                    // glyph keeps its color and contrast. Repainting the source texture
                    // also highlights overlapping glyph boxes only once.
                    Some(texture) => {
                        painter.with_clip_rect(rect).image(texture, canvas, uv, SELECTION_TINT);
                    }
                    None => {
                        painter.rect_filled(rect, 0.0, selection_shade());
                    }
                }
            }
        } else if let Some(elapsed) = caret_elapsed {
            let cursor = range.primary;
            let starts_soft_line = cursor.index > 0 && self.text.as_ref()
                .is_some_and(|text| text.chars().nth(cursor.index - 1) == Some('\n'));
            let point = self.word_rows.iter().find_map(|row| if starts_soft_line {
                row.start_caret(canvas, cursor.index)
            } else {
                row.empty_caret(canvas, cursor.index)
            });
            if let Some(point) = point {
                let height = (self.bounds[3] - self.bounds[1]) * canvas.height();
                let half = (height * 0.5).clamp(4.0, 10.0);
                text_selection::visuals::paint_text_cursor(ui, &painter,
                    Rect::from_min_max(point - vec2(0.0, half), point + vec2(0.0, half)), elapsed);
                return;
            }
            let next = self
                .glyph_boxes
                .iter()
                .find(|(offset, _)| *offset == cursor.index);
            let previous = self
                .glyph_boxes
                .iter()
                .rev()
                .find(|(offset, _)| *offset < cursor.index);
            let position = if cursor.prefer_next_row {
                next.or(previous)
            } else {
                previous.or(next)
            };
            if let Some((offset, bounds)) = position {
                let rect = project(canvas, *bounds);
                let x = if *offset == first.index {
                    rect.left()
                } else {
                    rect.right()
                };
                text_selection::visuals::paint_text_cursor(
                    ui, &painter,
                    Rect::from_min_max(pos2(x, rect.top()), pos2(x, rect.bottom())),
                    elapsed,
                );
            }
        }
    }

    fn raster_prefix(&self, value: &str, hangul: bool) -> usize {
        if self.baselines.is_empty() || self.glyph_boxes.is_empty() || self.fonts.is_empty()
            || self.align.iter().any(|alignment| alignment != "left") || value == self.font_reference
        {
            return 0;
        }
        let (prefix, _, suffix) = change_bounds(&self.font_reference, value);
        if value.chars().skip(prefix).take(suffix - prefix).any(|c| c == '\n') {
            return prefix;
        }
        if hangul && !self.hangul_rows.is_empty() {
            return prefix;
        }
        if hangul {
            // A later line is the first one that may reflow. Keep earlier rows
            // and their exact antialiasing and run effects from the page raster.
            return self.baselines.iter().rev().find(|mark| mark.0 <= prefix)
                .map_or(0, |mark| mark.0);
        }
        0
    }

    fn align_visible_prefix(&self, mut galley: std::sync::Arc<Galley>, prefix: usize,
                            canvas: Rect, origin: Pos2) -> std::sync::Arc<Galley> {
        let Some(saved) = self.hangul_rows.iter().find(|row| row.0 < prefix && prefix < row.end())
        else { return galley };
        let mut start = 0;
        for (index, row) in galley.rows.iter().enumerate() {
            if let Some(column) = prefix.checked_sub(start)
                && column > 0 && column < row.glyphs.len()
            {
                // The part of this row painted by egui begins at the native
                // boundary of the unchanged raster text on its left.
                let x = canvas.left() + saved.2[prefix - saved.0] * canvas.width();
                let delta = x - (origin.x + row.pos.x + row.x_offset(column));
                let galley = std::sync::Arc::make_mut(&mut galley);
                galley.rows[index].pos.x += delta;
                galley.mesh_bounds = galley.rows.iter().fold(Rect::NOTHING, |bounds, row| {
                    bounds.union(row.visuals.mesh_bounds.translate(row.pos.to_vec2()))
                });
                break;
            }
            start += row.char_count_including_newline();
        }
        galley
    }

    fn paint_raster_prefix(
        &self,
        ui: &Ui,
        canvas: Rect,
        ink_area: Rect,
        texture: TextureId,
        prefix: usize,
    ) {
        // Clip the original page texture rather than resampling a cropped copy.
        let line = |index| self.baselines.partition_point(|mark| mark.0 <= index);
        let uv = Rect::from_min_max(Pos2::ZERO, pos2(1.0, 1.0));
        for row in self
            .glyph_boxes
            .chunk_by(|(a, _), (b, _)| line(*a) == line(*b))
        {
            let end = row.partition_point(|(index, _)| *index < prefix);
            if end == 0 {
                break;
            }
            let mut ink = row[..end]
                .iter()
                .fold(Rect::NOTHING, |rect, (_, bounds)| {
                    rect.union(project(canvas, *bounds))
                })
                .expand(2.0);
            if let Some((_, next)) = row.get(end) {
                ink.max.x = ink.max.x.min(project(canvas, *next).left());
            }
            ui.painter().with_clip_rect(ink.intersect(ink_area)).image(
                texture,
                canvas,
                uv,
                Color32::WHITE,
            );
        }
    }

    fn text_layout(
        &self,
        fonts: &Fonts,
        ui: &Ui,
        value: &str,
        fallback: FontId,
        color: Color32,
        width: f32,
        scale: f32,
        aligned: bool,
        raster_prefix: usize,
        preview: Option<(&str, &[Span])>,
        sizes: &[Option<u16>],
        effects: &[RunEffects],
    ) -> std::sync::Arc<Galley> {
        let alignment = if aligned { self.align.as_slice() } else { &[] };
        let justify = !alignment.is_empty() && alignment.iter().all(|value| value == "justify");
        let (reference, spans) = preview.unwrap_or((&self.font_reference, &self.fonts));
        let galley = fonts.layout(
            ui,
            value,
            reference,
            spans,
            scale,
            fallback,
            color,
            width,
            justify,
            raster_prefix,
            sizes,
            effects,
        );
        align_galley(galley, alignment, width)
    }

    fn place_lines(
        &self,
        mut galley: std::sync::Arc<Galley>,
        value: &str,
        canvas: Rect,
        origin: Pos2,
        aligned: bool,
    ) -> std::sync::Arc<Galley> {
        if self.baselines.is_empty() {
            return galley;
        }
        let (prefix, old_suffix, new_suffix) = change_bounds(&self.font_reference, value);
        let reference_breaks: Vec<_> = self.font_reference.chars().enumerate()
            .filter_map(|(index, c)| (c == '\n').then_some(index))
            .collect();
        let moved = std::sync::Arc::make_mut(&mut galley);
        let mut offset = 0;
        let mut hard_breaks = 0;
        let mut last_delta = vec2(0.0, 0.0);
        let mut bounds = Rect::NOTHING;
        for (row_index, row) in moved.rows.iter_mut().enumerate() {
            if let Some((column, glyph)) = row
                .glyphs
                .iter()
                .enumerate()
                .find(|(_, glyph)| !glyph.chr.is_whitespace())
            {
                let index = offset + column;
                let reference_index = if index < prefix {
                    Some(index)
                } else if index >= new_suffix {
                    Some(old_suffix + index - new_suffix)
                } else {
                    None
                };
                let anchor = if row_index == 0 {
                    self.baselines.first()
                } else {
                    reference_index.and_then(|index| {
                        self.baselines.iter().find(|mark| mark.0 == index).filter(|_| {
                            reference_breaks.partition_point(|&offset| offset < index) == hard_breaks
                        })
                    })
                };
                if let Some(&(_, x, y)) = anchor {
                    let page_point = canvas.min + vec2(x * canvas.width(), y * canvas.height());
                    let delta = page_point - (origin + row.pos.to_vec2() + glyph.pos.to_vec2());
                    // Protect against ambiguous PDF glyph matches or a major reflow.
                    let limit = row.size.y * 3.0;
                    if delta.y.abs() <= limit && (aligned || delta.x.abs() <= limit) {
                        last_delta = vec2(if aligned { 0.0 } else { delta.x }, delta.y);
                    }
                }
            }
            row.pos += last_delta;
            bounds = bounds.union(row.visuals.mesh_bounds.translate(row.pos.to_vec2()));
            hard_breaks += usize::from(row.ends_with_newline);
            offset += row.glyphs.len() + usize::from(row.ends_with_newline);
        }
        moved.mesh_bounds = bounds;
        galley
    }
}

fn place_resized_lines(mut galley: std::sync::Arc<Galley>, start: usize, boundary: Vec2)
    -> std::sync::Arc<Galley>
{
    let mut row_start = 0;
    let first = galley.rows.iter().position(|row| {
        let end = row_start + row.glyphs.len() + usize::from(row.ends_with_newline);
        if end > start {
            return true;
        }
        row_start = end;
        false
    });
    if let Some(first) = first {
        let row = &galley.rows[first];
        let shift = (boundary.y - row.pos.y - row.visuals.mesh_bounds.top().min(0.0)).max(0.0);
        // Egui may measure the preceding text more narrowly than rhwp and join
        // the visual lines. Place the first visible glyph at the original left edge.
        let x_shift = row.glyphs.get(start - row_start).filter(|_| start != row_start)
            .map_or(0.0, |glyph| boundary.x - row.pos.x - glyph.pos.x);
        if shift > 0.0 || x_shift != 0.0 {
            let moved = std::sync::Arc::make_mut(&mut galley);
            moved.rows[first].pos.x += x_shift;
            for row in &mut moved.rows[first..] {
                row.pos.y += shift;
            }
            moved.rect.max.y += shift;
            moved.mesh_bounds = moved.rows.iter().fold(Rect::NOTHING, |bounds, row| {
                bounds.union(row.visuals.mesh_bounds.translate(row.pos.to_vec2()))
            });
        }
    }
    galley
}

fn align_galley(
    galley: std::sync::Arc<Galley>,
    alignment: &[String],
    width: f32,
) -> std::sync::Arc<Galley> {
    if !alignment
        .iter()
        .any(|align| matches!(align.as_str(), "center" | "right"))
    {
        return galley;
    }
    let mut moved = (*galley).clone();
    let mut paragraph = 0;
    moved.mesh_bounds = Rect::NOTHING;
    for row in &mut moved.rows {
        let free = (width - row.size.x).max(0.0);
        let offset = match alignment.get(paragraph).map(String::as_str) {
            Some("center") => free * 0.5,
            Some("right") => free,
            _ => 0.0,
        };
        row.pos.x += offset;
        moved.mesh_bounds = moved
            .mesh_bounds
            .union(row.visuals.mesh_bounds.translate(row.pos.to_vec2()));
        paragraph += usize::from(row.ends_with_newline);
    }
    moved.rect.max.x = width;
    std::sync::Arc::new(moved)
}

fn backdrop(image: &ColorImage, canvas: Rect, target: Rect) -> Color32 {
    let point = target.left_top().lerp(target.left_bottom(), 0.5) - vec2(2.0, 0.0);
    let x = ((point.x - canvas.left()) / canvas.width() * image.size[0] as f32)
        .clamp(0.0, (image.size[0] - 1) as f32) as usize;
    let y = ((point.y - canvas.top()) / canvas.height() * image.size[1] as f32)
        .clamp(0.0, (image.size[1] - 1) as f32) as usize;
    image[(x, y)]
}

#[cfg(test)]
#[test]
fn frame_trace_waits_for_a_new_egui_frame() {
    let mut editor = Editor::new(1, Id::new("trace-test"), Format::Word, "DOCX".into());
    editor.frame_trace = Some((8, json!({"page": 1})));
    editor.draft_trace = Some((9, json!({"page": 1})));

    editor.trace_drawn_frames(9);
    assert!(editor.frame_trace.is_none());
    assert!(editor.draft_trace.is_some());

    editor.trace_drawn_frames(10);
    assert!(editor.draft_trace.is_none());
}
