use super::{Editor, Object, Target, Text, docx_selection, project, remap_visible_cursor, text_id};
use crate::pages::PageImage;
use eframe::egui::*;
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::HashMap;

#[derive(Clone, PartialEq)]
struct Input {
    page: usize,
    revision: String,
    target: Target,
    text: String,
    range: text::CCursorRange,
    composition: Option<[usize; 2]>,
    replacement: Option<[usize; 2]>,
}

#[derive(Deserialize)]
struct Body {
    id: u64,
    text: String,
    fragment: [usize; 2],
    hangul_rows: Vec<docx_selection::Row>,
}

struct Display {
    input: Input,
    texture: TextureHandle,
    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
    generation: u64,
    body: HashMap<u64, Body>,
    composition_rects: Vec<[f32; 4]>,
}

#[derive(Default)]
pub(super) struct NativeInputFrame {
    generation: u64,
    requested: Option<Input>,
    display: Option<Display>,
    worker_revision: Option<u64>,
    focus_left_page: bool,
    trace: Option<Value>,
}

fn native_text(value: &str) -> bool {
    value
        .chars()
        .all(|ch| ch == '\n' || !ch.is_control() && !matches!(ch, '\u{fffe}' | '\u{ffff}'))
}

/// Existing soft breaks are part of the body model. Structural changes to
/// those breaks go through the authoritative paragraph-editing route.
pub(super) fn native_replacement(edit: &Text) -> bool {
    if !native_text(&edit.value) {
        return false;
    }
    let (start, old_end, new_end) = replacement_bounds(edit);
    !edit.original
        .chars()
        .skip(start)
        .take(old_end - start)
        .any(|ch| ch == '\n')
        && !edit.value
            .chars()
            .skip(start)
            .take(new_end - start)
            .any(|ch| ch == '\n')
}

pub(super) fn matching_replacement(before: &str, after: &str, [first, last]: [usize; 2])
    -> Option<(usize, usize, usize)>
{
    let suffix = before.chars().count().checked_sub(last)?;
    let end = after.chars().count().checked_sub(suffix)?;
    (first <= last && first <= end
        && before.chars().take(first).eq(after.chars().take(first))
        && before.chars().skip(last).eq(after.chars().skip(end)))
        .then_some((first, last, end))
}

pub(super) fn replacement(edit: &Text) -> Option<[usize; 2]> {
    let range = edit.hangul_replacement?;
    if edit.original == edit.value {
        return None;
    }
    matching_replacement(&edit.original, &edit.value, range)?;
    Some(range)
}

pub(super) fn replacement_bounds(edit: &Text) -> (usize, usize, usize) {
    edit.hangul_replacement
        .and_then(|range| matching_replacement(&edit.original, &edit.value, range))
        .unwrap_or_else(|| crate::editor_fonts::change_bounds(&edit.original, &edit.value))
}

/// Anchor the edit to the widget's scalar selection before reconciling it with
/// the committed fragment. A text-only diff can shift repeated glyphs across
/// a formatting boundary.
pub(super) fn track_replacement(
    edit: &Text,
    before: &super::text_history::Snapshot,
    after: text::CCursorRange,
) -> Option<[usize; 2]> {
    if edit.original == edit.value {
        return None;
    }
    let [start, end] = before.cursor.sorted_cursors().map(|cursor| cursor.index);
    let old_len = before.value.chars().count();
    let new_len = edit.value.chars().count();
    let deletion = old_len.saturating_sub(new_len);
    let hint = if start == end && deletion > 0 {
        let first = after.primary.index;
        [first, first + deletion]
    } else {
        [start, end]
    };
    let (first, last, _) = matching_replacement(&before.value, &edit.value, hint)
        .unwrap_or_else(|| crate::editor_fonts::change_bounds(&before.value, &edit.value));
    if before.value == edit.original {
        return Some([first, last]);
    }
    let (old_first, _, old_end) = before.replacement
        .and_then(|range| matching_replacement(&edit.original, &before.value, range))
        .unwrap_or_else(|| crate::editor_fonts::change_bounds(&edit.original, &before.value));
    let unchanged_suffix = old_len - old_end.max(last);
    Some([first.min(old_first), edit.original.chars().count() - unchanged_suffix])
}

impl NativeInputFrame {
    pub(super) fn begin_target(&mut self) {
        self.requested = None;
        self.focus_left_page = false;
    }

    pub(super) fn clear(&mut self) {
        self.requested = None;
        self.display = None;
        self.trace = None;
        self.focus_left_page = false;
    }

    pub(super) fn accepts(edit: &Text, object: &Object) -> bool {
        object.native_body
            && edit.sizes.is_empty()
            && edit.typing_size.is_none()
            && native_replacement(edit)
    }

    fn display(&self, page: usize, revision: &str, edit: &Text) -> Option<&Display> {
        self.display.as_ref().filter(|display| {
            display.input.page == page
                && display.input.revision == revision
                && display.input.target == edit.target
                && native_replacement(edit)
                && edit.sizes.is_empty()
                && edit.typing_size.is_none()
        })
    }

    pub(super) fn texture(&self, page: usize, revision: &str, edit: &Text) -> Option<TextureId> {
        Some(self.display(page, revision, edit)?.texture.id())
    }

    pub(super) fn geometry<'a>(
        &'a self,
        page: usize,
        revision: &str,
        edit: &Text,
        object: &'a Object,
    ) -> Option<(&'a str, &'a [docx_selection::Row])> {
        if !object.native_body || object.target.cell.is_some() {
            return None;
        }
        let display = self.display(page, revision, edit)?;
        let Some(body) = display.body.get(&object.target.id) else {
            return Some(("", &[]));
        };
        let value = if object.target == edit.target {
            &display.input.text
        } else {
            &object.font_reference
        };
        Some((value, &body.hangul_rows))
    }

    pub(super) fn reset_for_page(&mut self, result: &Value) {
        self.clear();
        self.worker_revision = result["native_frame"]["worker_revision"].as_u64();
    }

    pub(super) fn trace_display(&mut self, texture: TextureId) -> Option<Value> {
        self.display
            .as_ref()
            .filter(|display| display.texture.id() == texture)?;
        self.trace.take()
    }

    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
    pub(super) fn draft_generation(&self, texture: TextureId) -> Option<u64> {
        self.display.as_ref().filter(|display| display.texture.id() == texture)
            .map(|display| display.generation)
    }

    pub(super) fn focus_left_page(&self, edit: &Text) -> bool {
        self.focus_left_page && self.requested.as_ref().is_some_and(|input| {
            input.target == edit.target && input.text == edit.value
                && Some(input.range) == edit.rendered_range
        })
    }

    pub(super) fn paint(
        &self,
        ui: &Ui,
        canvas: Rect,
        texture: TextureId,
        page: usize,
        revision: &str,
        edit: &Text,
        object: &Object,
        elapsed: Option<f64>,
        reveal: bool,
        paragraph_marks: bool,
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        evidence: Option<(&crate::hangul_display_qa::FramePaint, u64, usize)>,
    ) -> Option<Rect> {
        let range = edit.rendered_range?;
        // The widget may have changed the input after this frame's texture was
        // chosen. Use the geometry of the raster actually painted this frame.
        let displayed = self.display.as_ref().filter(|display| {
            display.texture.id() == texture && display.input.page == page
                && display.input.revision == revision && display.input.target == edit.target
        });
        let geometry = displayed.and_then(|display| display.body.get(&edit.target.id).map(
            |body| (display.input.text.as_str(), body.hangul_rows.as_slice())
        ));
        let saved;
        let (visible, rows) = match geometry {
            Some(geometry) => geometry,
            None => {
                saved = docx_selection::hangul_rows(object);
                (&object.font_reference[..], &saved[..])
            }
        };
        let range = text::CCursorRange::two(
            remap_visible_cursor(&edit.value, visible, range.secondary),
            remap_visible_cursor(&edit.value, visible, range.primary),
        );
        let painter = ui.painter().with_clip_rect(canvas);
        let caret = docx_selection::Row::cursor_rect(rows, canvas, range.primary);
        if let Some(rect) = caret {
            ui.ctx().output_mut(|output| {
                if let Some(ime) = &mut output.ime {
                    ime.rect = canvas.intersect(ui.clip_rect());
                    ime.cursor_rect = rect;
                }
            });
        }
        if reveal && let Some(rect) = caret.filter(|rect| !ui.clip_rect().contains_rect(*rect)) {
            ui.scroll_to_rect(rect, Some(Align::Center));
        }
        if paragraph_marks {
            let breaks = visible
                .chars()
                .enumerate()
                .filter_map(|(index, ch)| (ch == '\n').then_some((index, "↵")));
            for (index, symbol) in breaks.chain([(visible.chars().count(), "¶")]) {
                let cursor = text::CCursor {
                    index,
                    prefer_next_row: false,
                };
                if let Some(rect) = docx_selection::Row::cursor_rect(rows, canvas, cursor) {
                    super::paint_paragraph_mark(&painter, rect.right_center(), symbol);
                }
            }
        }
        let composing = edit.history.composing();
        if composing {
            if let Some(display) = displayed
                && display.input.composition.is_some()
                && display.input.text == edit.value
            {
                for bounds in &display.composition_rects {
                    let rect = project(canvas, *bounds);
                    painter.line_segment(
                        [rect.left_bottom(), rect.right_bottom()],
                        Stroke::new(1.0_f32, Color32::BLACK),
                    );
                }
            }
        }
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        let shape_start = evidence.map(|_| crate::hangul_display_qa::shape_boundary(&painter));
        if composing {
            if let (Some(rect), Some(elapsed)) = (caret, elapsed) {
                text_selection::visuals::paint_text_cursor(ui, &painter, rect, elapsed);
            }
        } else {
            docx_selection::Row::paint(rows, ui, &painter, canvas, range, elapsed, Some(texture));
        }
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        if let (Some((evidence, epoch, slot)), Some(start)) = (evidence, shape_start)
            && crate::hangul_display_qa::has_visible_shape(&painter, start)
        {
            // Geometry may come from the committed object even when the
            // texture came from a draft. Preserve that provenance separately.
            let draft = displayed.filter(|_| geometry.is_some()).map_or(0, |frame| frame.generation);
            let source = crate::hangul_display_qa::body_revision(epoch, draft);
            evidence.cursor(source, slot, range, composing);
        }
        elapsed.filter(|_| range.is_empty()).and(caret)
    }
}

impl Editor {
    fn native_draft_input(&self, ctx: &Context) -> Option<Input> {
        if !self.engine_ready() || self.saving || self.closing || self.inline_cell.is_some() {
            return None;
        }
        let edit = self.text.as_ref()?;
        let object = self
            .objects
            .iter()
            .find(|object| object.target == edit.target)?;
        if self.patched.contains(&edit.target) || !NativeInputFrame::accepts(edit, object) {
            return None;
        }
        let range = edit.rendered_range.or_else(|| {
            TextEdit::load_state(ctx, text_id(self.session, self.history_page, edit.target))
                .and_then(|state| state.cursor.char_range())
        })?;
        let [first, last] = range.sorted_cursors();
        Some(Input {
            page: self.page,
            revision: self.edit_digest.clone(),
            target: edit.target,
            text: edit.value.clone(),
            range,
            replacement: replacement(edit),
            composition: edit
                .history
                .composing()
                .then_some([first.index, last.index]),
        })
    }

    pub(crate) fn hangul_draft_request(&mut self, ctx: &Context) -> Option<Value> {
        let Some(input) = self.native_draft_input(ctx) else {
            if !self.waiting && !self.saving {
                self.native_input_frame.clear();
            }
            return None;
        };
        let state = &mut self.native_input_frame;
        if state.requested.as_ref() == Some(&input)
            || state.requested.is_none()
                && self.text.as_ref().is_some_and(|edit| !edit.changed())
                && input.composition.is_none()
        {
            return None;
        }
        state.generation += 1;
        state.focus_left_page = false;
        let [first, last] = input.range.sorted_cursors();
        let request = json!({
            "number": input.page, "revision": input.revision,
            "draft_generation": state.generation, "target": input.target.json(), "text": input.text,
            "selection": [first.index, last.index], "focus": input.range.primary.index,
            "composition": input.composition, "follow_caret": false,
            "replacement": input.replacement,
        });
        state.requested = Some(input);
        Some(request)
    }

    pub(crate) fn apply_hangul_draft(
        &mut self,
        ctx: &Context,
        value: &Value,
        pixels: Option<PageImage>,
    ) {
        let Some(input) = self.native_draft_input(ctx) else {
            return;
        };
        let state = &mut self.native_input_frame;
        let frame = &value["native_frame"];
        let page = json!(input.page);
        let revision = json!(input.revision);
        let generation = json!(state.generation);
        if state.requested.as_ref() != Some(&input)
            || value["target"] != input.target.json()
            || value["request_page"] != page
            || value["edit_digest"] != revision
            || value["draft_generation"] != generation
        {
            return;
        }
        if value["draft_rejected"] == true {
            if let Some(object) = self
                .objects
                .iter_mut()
                .find(|object| object.target == input.target)
            {
                object.native_body = false;
            }
            state.clear();
            ctx.request_repaint();
            return;
        }
        if value["page"] != page
            || frame["page"] != page
            || frame["revision"] != revision
            || state.worker_revision.is_none()
            || frame["worker_revision"].as_u64() != state.worker_revision
            || frame["draft_generation"] != generation
        {
            return;
        }
        let Some(pixels) = pixels else { return };
        let Ok(body_rows) = serde_json::from_value::<Vec<Body>>(value["body"].clone()) else {
            return;
        };
        let Some(focus_page) = frame["focus"]["page"].as_u64() else {
            return;
        };
        if focus_page != input.page as u64 {
            state.focus_left_page = true;
            ctx.request_repaint();
            return;
        }
        let composition_rects =
            serde_json::from_value(frame["composition"]["rects"].clone()).unwrap_or_default();
        let objects: HashMap<_, _> = self
            .objects
            .iter()
            .filter(|object| object.native_body)
            .map(|object| (object.target.id, object))
            .collect();
        let mut body = HashMap::new();
        for mut paragraph in body_rows {
            let Some(object) = objects.get(&paragraph.id) else {
                continue;
            };
            let visible = if object.target == input.target {
                &input.text
            } else {
                &object.font_reference
            };
            let start = object.hangul_fragment_start;
            let limit = visible.chars().count();
            if !paragraph
                .text
                .chars()
                .skip(start)
                .take(limit)
                .eq(visible.chars())
            {
                if object.target == input.target {
                    return;
                }
                continue;
            }
            // Worker rows use offsets into the whole paragraph. The editor
            // addresses the committed fragment on this page.
            paragraph.hangul_rows.retain_mut(|row| {
                if row.end() < start.max(paragraph.fragment[0])
                    || row.0 > (start + limit).min(paragraph.fragment[1])
                    || !row.1.is_finite() || !row.3.is_finite()
                    || row.2.iter().any(|stop| !stop.is_finite())
                {
                    return false;
                }
                row.2.truncate(start + limit - row.0 + 1);
                row.2.drain(..start.saturating_sub(row.0));
                row.0 = row.0.saturating_sub(start);
                !row.2.is_empty()
            });
            body.insert(paragraph.id, paragraph);
        }
        if body.get(&input.target.id).is_none_or(|body| body.hangul_rows.is_empty()) {
            return;
        }
        let texture = ctx.load_texture(
            "hangul-native-draft",
            ImageData::Color(pixels),
            TextureOptions::LINEAR,
        );
        state.display = Some(Display {
            input,
            texture,
            #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
            generation: state.generation,
            body,
            composition_rects,
        });
        let trace = json!({"trace":value["trace"], "edit_digest":value["edit_digest"],
            "page":value["page"], "draft_generation":generation});
        crate::bridge::trace_frame("shell_native_draft_queued", &trace, 0.0);
        state.trace = Some(trace);
        ctx.request_repaint();
    }
}

pub(super) fn ime_cancelled(events: &[Event]) -> bool {
    events
        .iter()
        .any(|event| match event {
            Event::Ime(ImeEvent::Disabled) => true,
            Event::Ime(ImeEvent::Commit(value) | ImeEvent::Preedit(value)) => value.is_empty(),
            _ => false,
        })
        && !events.iter().any(|event| match event {
            Event::Ime(ImeEvent::Commit(value) | ImeEvent::Preedit(value)) => !value.is_empty(),
            _ => false,
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    const TARGET: Target = Target { id: 7, cell: None };

    fn object() -> Object {
        Object::read(&json!({
            "id": TARGET.id, "box": [0.0, 0.0, 1.0, 1.0], "text": "가나", "native_body": true,
            "hangul_rows": [[0, 0.2, [0.1, 0.15, 0.2], 0.05]],
        })).unwrap()
    }

    fn edit(range: Option<text::CCursorRange>) -> Text {
        Text {
            target: TARGET,
            original: "가나".into(),
            value: "가나".into(),
            focus: true,
            cursor: None,
            rendered_range: range,
            caret_since: 0.0,
            font_selection: None,
            sizes: Vec::new(),
            typing_size: None,
            marks: Vec::new(),
            typing_marks: Default::default(),
            mark_generation: 0,
            hangul_replacement: None,
            history: Default::default(),
        }
    }

    /// A draft raster whose rows sit at a different x than the committed object.
    fn frame(ctx: &Context) -> NativeInputFrame {
        let texture = ctx.load_texture("draft", ColorImage::new([1, 1], vec![Color32::WHITE]),
                                       TextureOptions::LINEAR);
        let range = text::CCursorRange::one(text::CCursor::new(1));
        let body = Body {
            id: TARGET.id, text: "가나".into(), fragment: [0, 2],
            hangul_rows: vec![docx_selection::Row(0, 0.2, vec![0.5, 0.55, 0.6], 0.05)],
        };
        NativeInputFrame {
            generation: 3,
            display: Some(Display {
                input: Input {
                    page: 1, revision: "r".into(), target: TARGET, text: "가나".into(), range,
                    composition: None, replacement: None,
                },
                texture,
                #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                generation: 3,
                body: HashMap::from([(TARGET.id, body)]),
                composition_rects: Vec::new(),
            }),
            ..Default::default()
        }
    }

    fn paint(ctx: &Context, frame: &NativeInputFrame, texture: TextureId, edit: &Text,
             elapsed: Option<f64>) -> Option<Rect> {
        let canvas = Rect::from_min_size(pos2(10.0, 10.0), vec2(100.0, 100.0));
        let object = object();
        let mut caret = None;
        let _ = ctx.run(RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(800.0, 700.0))),
            ..Default::default()
        }, |ctx| {
            CentralPanel::default().show(ctx, |ui| {
                caret = frame.paint(ui, canvas, texture, 1, "r", edit, &object, elapsed, false, false,
                    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                    None,
                );
            });
        });
        caret
    }

    #[test]
    fn paint_reports_the_collapsed_caret_from_the_painted_raster_geometry() {
        let ctx = Context::default();
        let frame = frame(&ctx);
        let draft = frame.display.as_ref().unwrap().texture.id();
        let collapsed = edit(Some(text::CCursorRange::one(text::CCursor::new(1))));

        // The Enter frame check needs the caret painted with the draft raster.
        let caret = paint(&ctx, &frame, draft, &collapsed, Some(0.0)).unwrap();
        assert!((caret.center().x - 65.0).abs() < 0.01, "{caret:?}");
        // A committed page raster keeps the committed object geometry.
        let committed = ctx.load_texture("page", ColorImage::new([1, 1], vec![Color32::WHITE]),
                                         TextureOptions::LINEAR);
        let caret = paint(&ctx, &frame, committed.id(), &collapsed, Some(0.0)).unwrap();
        assert!((caret.center().x - 25.0).abs() < 0.01, "{caret:?}");
    }

    #[test]
    fn paint_reports_no_caret_when_none_is_drawn() {
        let ctx = Context::default();
        let frame = frame(&ctx);
        let draft = frame.display.as_ref().unwrap().texture.id();
        let collapsed = edit(Some(text::CCursorRange::one(text::CCursor::new(1))));
        let selection = edit(Some(text::CCursorRange::two(text::CCursor::new(0), text::CCursor::new(2))));

        assert!(paint(&ctx, &frame, draft, &collapsed, None).is_none());
        assert!(paint(&ctx, &frame, draft, &selection, Some(0.0)).is_none());
        assert!(paint(&ctx, &frame, draft, &edit(None), Some(0.0)).is_none());
    }

    #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
    #[test]
    fn draft_generation_follows_only_the_displayed_draft_texture() {
        let ctx = Context::default();
        let frame = frame(&ctx);
        let draft = frame.display.as_ref().unwrap().texture.id();
        let other = ctx.load_texture("page", ColorImage::new([1, 1], vec![Color32::WHITE]),
                                     TextureOptions::LINEAR);
        assert_eq!(frame.draft_generation(draft), Some(3));
        assert_eq!(frame.draft_generation(other.id()), None);
        assert_eq!(crate::hangul_display_qa::body_revision(5, 3) & 0xff, 3);
    }
}
