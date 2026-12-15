use super::{Command, Editor, Format, Object, Target, TextResume, text_id};
use eframe::egui::*;
use serde::Deserialize;
use serde_json::{Value, json};

#[derive(Clone, Deserialize)]
pub(super) struct Row(pub usize, pub f32, pub Vec<f32>, #[serde(default)] pub f32);

impl Row {
    pub(super) fn end(&self) -> usize {
        self.0 + self.2.len().saturating_sub(1)
    }

    pub(super) fn caret(&self, x: f32) -> Option<text::CCursor> {
        let (column, _) = self
            .2
            .iter()
            .enumerate()
            .min_by(|(_, a), (_, b)| (*a - x).abs().total_cmp(&(*b - x).abs()))?;
        Some(text::CCursor {
            index: self.0 + column,
            prefer_next_row: column + 1 != self.2.len(),
        })
    }

    pub(super) fn hit(rows: &[Self], canvas: Rect, point: Pos2, near: bool)
        -> Option<([f32; 4], text::CCursor)>
    {
        let point = (point - canvas.min) / canvas.size();
        rows.iter().filter_map(|row| {
            let dy = (row.1 - point.y).abs() * canvas.height();
            let height = (row.3 * canvas.height()).max(8.0);
            if near && dy > height * 1.25 {
                return None;
            }
            let caret = row.caret(point.x)?;
            let dx = (row.2[caret.index - row.0] - point.x).abs() * canvas.width();
            let outside = point.x < *row.2.first()? || point.x > *row.2.last()?;
            Some(([(dy - height * 0.5).max(0.0), dy, if outside { 1.0 } else { 0.0 }, dx], caret))
        }).min_by(|(a, _), (b, _)| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal))
    }

    pub(super) fn cursor_rect(rows: &[Self], canvas: Rect, cursor: text::CCursor) -> Option<Rect> {
        let row = &rows[current_row_index(rows, cursor)?];
        let point = canvas.min + vec2(row.2[cursor.index - row.0], row.1) * canvas.size();
        let half = vec2(0.0, (row.3 * canvas.height() * 0.5).max(4.0));
        Some(Rect::from_min_max(point - half, point + half))
    }

    pub(super) fn paint(rows: &[Self], ui: &Ui, painter: &Painter, canvas: Rect,
                        range: text::CCursorRange, elapsed: Option<f64>, raster: Option<TextureId>) {
        let [first, last] = range.sorted_cursors();
        if first.index == last.index {
            if let Some(elapsed) = elapsed
                && let Some(rect) = Self::cursor_rect(rows, canvas, range.primary)
            {
                text_selection::visuals::paint_text_cursor(ui, painter, rect, elapsed);
            }
        } else if ui.visuals().selection.bg_fill != Color32::TRANSPARENT {
            for row in rows {
                let a = first.index.max(row.0);
                let b = last.index.min(row.end());
                if a < b {
                    let half = (row.3 * 0.5).max(4.0 / canvas.height());
                    let left = canvas.min + vec2(row.2[a - row.0], row.1 - half) * canvas.size();
                    let right = canvas.min + vec2(row.2[b - row.0], row.1 + half) * canvas.size();
                    let rect = Rect::from_two_pos(left, right);
                    if let Some(texture) = raster {
                        let uv = Rect::from_min_max(Pos2::ZERO, pos2(1.0, 1.0));
                        painter.with_clip_rect(rect).image(texture, canvas, uv, super::SELECTION_TINT);
                    } else {
                        painter.rect_filled(rect, 0.0, super::selection_shade());
                    }
                }
            }
        }
    }

    pub(super) fn move_vertical(rows: &[Self], range: text::CCursorRange, down: bool,
                               preferred_x: &mut Option<f32>) -> Option<text::CCursor> {
        let index = current_row_index(rows, range.primary)?;
        let row = &rows[index];
        let x = *preferred_x.get_or_insert(row.2[range.primary.index - row.0]);
        let next = if down { index + 1 } else { index.checked_sub(1)? };
        rows.get(next)?.caret(x)
    }

    pub(super) fn empty_caret(&self, canvas: Rect, index: usize) -> Option<Pos2> {
        (self.2.len() == 1).then(|| self.start_caret(canvas, index)).flatten()
    }

    pub(super) fn start_caret(&self, canvas: Rect, index: usize) -> Option<Pos2> {
        let x = *self.2.first()?;
        (self.0 == index).then(|| canvas.min + vec2(x, self.1) * canvas.size())
    }

    pub(super) fn empty_hit(&self, canvas: Rect, point: Pos2, tolerance: f32)
        -> Option<([f32; 4], text::CCursor)>
    {
        let caret = self.empty_caret(canvas, self.0)?;
        let dy = (point.y - caret.y).abs();
        (dy <= tolerance).then_some(([0.0, dy, 0.0, (point.x - caret.x).abs()],
                                    text::CCursor::new(self.0)))
    }
}

pub(super) fn take_break_key(ctx: &Context) -> Option<bool> {
    ctx.input_mut(|input| {
        let index = input.events.iter().position(is_break_key)?;
        let Event::Key { modifiers, .. } = input.events.remove(index) else { unreachable!() };
        Some(modifiers.shift)
    })
}

fn is_break_key(event: &Event) -> bool {
    matches!(event, Event::Key { key: Key::Enter, pressed: true, modifiers, .. }
        if !(modifiers.alt || modifiers.command || modifiers.ctrl || modifiers.mac_cmd))
}

/// Enter without Shift. Shift+Enter stays a line break inside the paragraph.
fn is_paragraph_key(event: &Event) -> bool {
    is_break_key(event) && matches!(event, Event::Key { modifiers, .. } if !modifiers.shift)
}

fn line_break_text(event: &Event) -> Option<usize> {
    let (Event::Text(value) | Event::Paste(value) | Event::Ime(ImeEvent::Commit(value))) = event else {
        return None;
    };
    (!value.is_empty() && value.chars().all(|c| c == '\n' || c == '\r'))
        .then(|| value.replace("\r\n", "\n").chars().count())
}

fn enter_key() -> Event {
    Event::Key {
        key: Key::Enter,
        physical_key: None,
        modifiers: Modifiers::NONE,
        pressed: true,
        repeat: false,
    }
}

/// Some platforms and input methods deliver Return as newline text instead of
/// the Enter key. In a DOCX paragraph that text would be saved as `w:br`, so
/// route it through the paragraph split path. Text that only echoes a pressed
/// Enter or Shift+Enter key is dropped so a break is not applied twice.
pub(super) fn normalize_break_text(events: &mut Vec<Event>) {
    if !events.iter().any(|event| line_break_text(event).is_some()) {
        return;
    }
    let mut normalized = Vec::with_capacity(events.len());
    let mut after_enter = false;
    for event in events.drain(..) {
        if let Some(count) = line_break_text(&event) {
            normalized.extend((0..count - usize::from(after_enter)).map(|_| enter_key()));
            after_enter = false;
            continue;
        }
        after_enter = is_break_key(&event);
        normalized.push(event);
    }
    *events = normalized;
}

/// Index of an Enter key that follows IME input in the same frame. The input
/// method commits its text before Enter, but the break request waits for the
/// frame without composition events so the committed text stays in place.
fn break_after_composition(events: &[Event]) -> Option<usize> {
    let composition = events.iter().rposition(|event| matches!(event, Event::Ime(_)))?;
    let offset = events[composition..].iter().position(is_break_key)?;
    Some(composition + offset)
}

fn is_edit_input(event: &Event) -> bool {
    matches!(event, Event::Text(_) | Event::Paste(_) | Event::Cut | Event::Ime(_))
        || matches!(event, Event::Key { key: Key::Enter | Key::Backspace | Key::Delete
            | Key::ArrowLeft | Key::ArrowRight | Key::ArrowUp | Key::ArrowDown, modifiers, ..
        } if !(modifiers.alt || modifiers.command || modifiers.ctrl || modifiers.mac_cmd))
}

#[derive(Deserialize)]
pub(super) struct Neighbor {
    page: usize,
    id: u64,
    word_order: usize,
    word_rows: Vec<Row>,
}

#[derive(Clone, Copy)]
pub(super) struct Point {
    pub target: Target,
    pub order: usize,
    pub cursor: text::CCursor,
}

#[derive(Default)]
pub(super) struct Selection {
    pub span: Option<[Point; 2]>,
    pub neighbors: Vec<Neighbor>,
    pub draft_rows: Vec<Row>,
    pub deferred_input: Vec<Event>,
    pub x: Option<f32>,
    pub reveal_y: Option<f32>,
    pub break_pending: bool,
    pub break_input: Vec<Event>,
    /// Enter taken from a Hangul body paragraph before the text widget saw it.
    pub hangul_break: bool,
}

impl Selection {
    pub fn range(&self, order: usize, len: usize) -> Option<text::CCursorRange> {
        let [a, b] = self.span?;
        let (first, last) = if a.order < b.order { (a, b) } else { (b, a) };
        if order < first.order || order > last.order {
            return None;
        }
        let from = if order == first.order {
            first.cursor.index
        } else {
            0
        };
        let to = if order == last.order {
            last.cursor.index
        } else {
            len
        };
        (from < to && to <= len)
            .then(|| text::CCursorRange::two(text::CCursor::new(from), text::CCursor::new(to)))
    }

    pub fn payload(&self) -> Option<Value> {
        Some(json!(
            self.span?
                .map(|point| [point.target.id, point.cursor.index as u64])
        ))
    }

    pub fn remember_draft(&mut self, galley: &Galley, origin: Pos2, canvas: Rect) {
        self.draft_rows = Self::galley_rows(galley, origin, canvas);
    }

    pub(super) fn galley_rows(galley: &Galley, origin: Pos2, canvas: Rect) -> Vec<Row> {
        let mut offset = 0;
        galley
            .rows
            .iter()
            .map(|row| {
                let start = offset;
                offset += row.char_count_including_newline();
                let y =
                    (origin.y + (row.min_y() + row.max_y()) / 2.0 - canvas.top()) / canvas.height();
                let columns = (0..=row.char_count_excluding_newline())
                    .map(|column| {
                        (origin.x + row.pos.x + row.x_offset(column) - canvas.left())
                            / canvas.width()
                    })
                    .collect();
                Row(start, y, columns, (row.max_y() - row.min_y()) / canvas.height())
            })
            .collect()
    }
}

pub(super) fn current_row_index(rows: &[Row], caret: text::CCursor) -> Option<usize> {
    let contains = |row: &Row| (row.0..=row.end()).contains(&caret.index);
    if caret.prefer_next_row {
        rows.iter().rposition(contains)
    } else {
        rows.iter().position(contains)
    }
}

pub(super) fn defer_widget_input(events: &mut Vec<Event>) -> Vec<Event> {
    let mut deferred = Vec::new();
    events.retain(|event| {
        let keyboard = matches!(event, Event::Key { .. } | Event::Text(_) | Event::Paste(_)
                               | Event::Copy | Event::Cut | Event::Ime(_));
        if keyboard {
            deferred.push(event.clone());
        }
        !keyboard
    });
    deferred
}

pub(super) fn take_vertical_key(ctx: &Context) -> Option<(bool, bool)> {
    let direction = ctx.input_mut(|input| {
        let index = input
            .events
            .iter()
            .position(|event| vertical_direction(event).is_some())?;
        vertical_direction(&input.events.remove(index))
    })?;
    // egui schedules directional focus movement before widgets consume input.
    ctx.memory_mut(|memory| memory.move_focus(FocusDirection::None));
    Some(direction)
}

pub(super) fn vertical_direction(event: &Event) -> Option<(bool, bool)> {
    match event {
        Event::Key {
            key: key @ (Key::ArrowUp | Key::ArrowDown),
            pressed: true,
            modifiers,
            ..
        } if !(modifiers.alt || modifiers.command || modifiers.ctrl || modifiers.mac_cmd) => {
            Some((*key == Key::ArrowDown, modifiers.shift))
        }
        _ => None,
    }
}

pub(super) fn hangul_rows(object: &Object) -> Vec<Row> {
    if !object.hangul_rows.is_empty() {
        return object.hangul_rows.clone();
    }
    let Some(value) = object
        .text
        .as_ref()
        .filter(|_| object.target.cell.is_none())
    else {
        return Vec::new();
    };
    let chars: Vec<_> = value.chars().collect();
    let [left, top, _, bottom] = object.bounds;
    if object.glyph_boxes.is_empty() {
        return if chars.iter().all(|c| c.is_whitespace()) {
            vec![Row(0, (top + bottom) / 2.0, vec![left; chars.len() + 1], bottom - top)]
        } else {
            Vec::new()
        };
    }
    let mut rows = object.rendered_rows().peekable();
    let mut start = 0;
    let mut result = Vec::new();
    while let Some(row) = rows.next() {
        let &(_, first) = row.first().unwrap();
        let &(last, tail) = row.last().unwrap();
        let next = rows.peek().map_or(chars.len(), |row| row[0].0);
        let end = (last + 1..next).find(|&i| matches!(chars.get(i), Some('\n' | '\u{b}')))
            .unwrap_or(next);
        let mut positions = vec![first[0]; end - start + 1];
        let mut top = first[1];
        let mut bottom = first[3];
        let mut offset = start;
        for &(index, [left, y, right, lower]) in row {
            let x = positions[offset - start];
            for i in offset..index {
                positions[i - start] = x + (left - x) * (i - offset) as f32 / (index - offset) as f32;
            }
            positions[index - start] = left;
            positions[index + 1 - start] = right;
            top = top.min(y);
            bottom = bottom.max(lower);
            offset = index + 1;
        }
        positions[offset - start..].fill(tail[2]);
        result.push(Row(start, (top + bottom) / 2.0, positions, bottom - top));
        start = end;
        // Hard breaks consume a logical character. Soft wraps share the boundary.
        while matches!(chars.get(start), Some('\n' | '\u{b}')) {
            start += 1;
            if start < next || rows.peek().is_none() {
                let height = bottom - top;
                let y = result.last().unwrap().1 + height;
                result.push(Row(start, y, vec![first[0]], height));
            }
        }
    }
    result
}

impl Editor {
    pub(super) fn is_docx(&self) -> bool {
        self.extension == "DOCX"
    }

    pub(super) fn request_docx_break(&mut self, ctx: &Context, soft: bool, cell_edit: Option<Value>) -> Option<Command> {
        let editable = self.selected.is_some_and(|target| self.objects.iter().any(|object| {
            object.target == target && object.docx_breaks
                && (!object.in_word_cell || object.word_cell_box.is_some())
        }));
        if !editable || self.track_changes {
            self.error = Some("줄바꿈을 적용하려면 변경 추적을 끄고 편집 가능한 DOCX 본문 또는 표 셀 문단을 선택하세요.".into());
            return None;
        }
        let mut value = json!({"soft": soft, "digest": self.edit_digest});
        if let Some(draft) = cell_edit {
            value["cell_edit"] = draft;
        }
        self.docx_selection.break_pending = true;
        Some(self.request(ctx, "docx_text_break", value))
    }

    pub(super) fn docx_body_break(&mut self, ctx: &Context) -> Option<Command> {
        if !self.is_docx() || !self.engine_ready() || !self.doc_keys_available(ctx)
            || self.pending_insertion.is_some() || self.text_drag.is_some()
        {
            return None;
        }
        let edit = self.text.as_ref()?;
        let id = text_id(self.session, self.history_page, edit.target);
        if ctx.memory(|memory| memory.has_focus(id)) {
            self.selection(ctx)?;
            let soft = take_break_key(ctx)?;
            return self.request_docx_break(ctx, soft, None);
        }
        None
    }

    /// A focused Hangul body paragraph, where Enter splits the source paragraph.
    /// Table cells keep their own line-break handling.
    pub(super) fn hangul_paragraph_focused(&self, ctx: &Context) -> bool {
        self.format == Format::Hangul && self.inline_cell.is_none()
            && self.text.as_ref().is_some_and(|edit| {
                // `focus` is the pending focus request of a paragraph just entered.
                edit.target.cell.is_none() && self.selected == Some(edit.target)
                    && (edit.focus || ctx.memory(|memory| {
                        memory.has_focus(text_id(self.session, self.history_page, edit.target))
                    }))
            })
    }

    /// Request the split for an Enter taken in this frame. Other commands win;
    /// the key then waits for the next frame in front of the input after it.
    pub(super) fn hangul_body_break(&mut self, ctx: &Context, blocked: bool) -> Option<Command> {
        if !std::mem::take(&mut self.docx_selection.hangul_break) {
            return None;
        }
        if blocked || !self.engine_ready() || !self.hangul_paragraph_focused(ctx) || self.selection(ctx).is_none() {
            self.docx_selection.break_input.insert(0, enter_key());
            ctx.request_repaint();
            return None;
        }
        self.docx_selection.break_pending = true;
        if crate::bridge::tracing() && self.hangul_enter_started.is_none() {
            self.hangul_enter_started = Some(std::time::Instant::now());
        }
        Some(self.request(ctx, "hangul_text_break", json!({"digest": self.edit_digest})))
    }

    pub(super) fn handle_docx_break_input(&mut self, ctx: &Context) {
        if std::mem::take(&mut self.docx_selection.hangul_break) {
            // An earlier frame returned before requesting the split.
            self.docx_selection.break_input.insert(0, enter_key());
        }
        let hangul = self.hangul_paragraph_focused(ctx);
        let editing = hangul || self.is_docx() && (self.inline_cell.is_some() || self.text.as_ref().is_some_and(|edit| {
            edit.focus || ctx.memory(|memory| memory.has_focus(text_id(self.session, self.history_page, edit.target)))
        }));
        if editing {
            ctx.input_mut(|input| normalize_break_text(&mut input.events));
        }
        if self.docx_selection.break_pending {
            ctx.input_mut(|input| input.events.retain(|event| {
                let defer = is_edit_input(event);
                if defer {
                    self.docx_selection.break_input.push(event.clone());
                }
                !defer
            }));
            return;
        }
        // A deferred Hangul Enter must not reach the text widget as a line break
        // while another request runs. Replay it once the engine can split again.
        let hangul_waits = self.format == Format::Hangul && !self.engine_ready()
            && self.docx_selection.break_input.iter().any(is_paragraph_key);
        if !self.docx_selection.break_input.is_empty() && !hangul_waits {
            let mut events = std::mem::take(&mut self.docx_selection.break_input);
            if self.text.is_some() || self.inline_cell.is_some() {
                ctx.input_mut(|input| {
                    events.append(&mut input.events);
                    input.events = events;
                });
            }
        }
        let paragraph_enter = if hangul && self.engine_ready()
            && self.pending_insertion.is_none() && self.text_drag.is_none()
        {
            ctx.input(|input| input.events.iter().position(is_paragraph_key))
        } else {
            None
        };
        if editing && self.engine_ready() {
            let deferred = ctx.input_mut(|input| {
                // The next syllable may already be in this frame. Only IME
                // events through this Enter belong to the paragraph being split.
                let before_break = paragraph_enter.map_or(input.events.as_slice(), |index| {
                    &input.events[..=index]
                });
                let start = break_after_composition(before_break)?;
                let mut index = 0;
                input.events.retain(|event| {
                    let defer = index >= start && is_edit_input(event);
                    index += 1;
                    if defer {
                        self.docx_selection.break_input.push(event.clone());
                    }
                    !defer
                });
                Some(())
            });
            if deferred.is_some() {
                ctx.request_repaint();
                return;
            }
        }
        if self.is_docx() && self.engine_ready() && self.doc_keys_available(ctx)
            && self.docx_selection.span.is_none() && self.pending_insertion.is_none()
            && (self.inline_cell.is_some() || self.text.as_ref().is_some_and(|edit| {
                edit.focus || ctx.memory(|memory| memory.has_focus(text_id(self.session, self.history_page, edit.target)))
            }))
        {
            // egui can deliver several keystrokes in one frame. Keep edits
            // after Enter for the caret returned by the document engine.
            ctx.input_mut(|input| {
                let mut break_seen = false;
                input.events.retain(|event| {
                    if break_seen && is_edit_input(event) {
                        self.docx_selection.break_input.push(event.clone());
                        return false;
                    }
                    break_seen |= is_break_key(event);
                    true
                });
            });
        }
        if let Some(index) = paragraph_enter
            && self.doc_keys_available_before(ctx, Some(index))
        {
            // Take Enter before the text widget, which would insert `hp:lineBreak`.
            // Input after it waits for the caret in the new paragraph.
            ctx.input_mut(|input| {
                input.events.remove(index);
                self.docx_selection.break_input.extend(
                    input.events.extract_if(index.., |event| is_edit_input(event)),
                );
            });
            self.docx_selection.hangul_break = true;
            if crate::bridge::tracing() && self.hangul_enter_started.is_none() {
                self.hangul_enter_started = Some(std::time::Instant::now());
            }
        }
    }

    pub(super) fn docx_point(&self, target: Target, cursor: text::CCursor) -> Option<Point> {
        let order = self
            .objects
            .iter()
            .find(|object| object.target == target)?
            .word_order?;
        Some(Point {
            target,
            order,
            cursor,
        })
    }

    pub(super) fn vertical_key(&mut self, ctx: &Context) -> Option<Command> {
        if !ctx.input(|input| {
            input
                .events
                .iter()
                .any(|event| vertical_direction(event).is_some())
        }) {
            return None;
        }
        if self.format == Format::Hangul {
            self.hangul_vertical_key(ctx)
        } else {
            self.docx_vertical_key(ctx)
        }
    }

    fn docx_vertical_key(&mut self, ctx: &Context) -> Option<Command> {
        if !self.is_docx()
            || !self.engine_ready()
            || !self.doc_keys_available(ctx)
            || self.pending_insertion.is_some()
            || self.text_drag.is_some()
        {
            return None;
        }
        let edit = self.text.as_ref()?;
        let id = text_id(self.session, self.history_page, edit.target);
        if !ctx.memory(|m| m.has_focus(id)) {
            return None;
        }
        let range = self.text_range(ctx)?;
        let current = self.docx_point(edit.target, range.primary)?;
        let rows: &[Row] = if edit.changed() && !self.docx_selection.draft_rows.is_empty() {
            &self.docx_selection.draft_rows
        } else {
            &self
                .objects
                .iter()
                .find(|object| object.target == current.target)?
                .word_rows
        };
        let row = &rows[current_row_index(rows, current.cursor)?];
        let current_x = row.2[range.primary.index - row.0];
        let (down, shift) = take_vertical_key(ctx)?;
        let x = *self.docx_selection.x.get_or_insert(current_x);
        let current_page = self.page;
        let same_page = self.objects.iter().filter_map(|object| {
            let order = object.word_order?;
            let rows = if object.target == current.target {
                rows
            } else {
                &object.word_rows
            };
            Some((self.page, object.target, order, rows))
        });
        let across_pages = self.docx_selection.neighbors.iter().map(|item| {
            (
                item.page,
                Target {
                    id: item.id,
                    cell: None,
                },
                item.word_order,
                item.word_rows.as_slice(),
            )
        });
        let next = same_page
            .chain(across_pages)
            .flat_map(|(page, target, order, rows)| {
                rows.iter().filter_map(move |candidate| {
                    let dy = (page as f32 - current_page as f32) + candidate.1 - row.1;
                    // Text from side-by-side cells can differ slightly in baseline.
                    if (if down { dy } else { -dy }) <= 0.003 {
                        return None;
                    }
                    let cursor = candidate.caret(x)?;
                    let dx = (candidate.2[cursor.index - candidate.0] - x).abs();
                    Some((
                        page,
                        Point {
                            target,
                            order,
                            cursor,
                        },
                        candidate.1,
                        dy.abs(),
                        dx,
                    ))
                })
            })
            .reduce(|a, b| {
                if (a.3 - b.3).abs() <= 0.004 {
                    if b.4 < a.4 { b } else { a }
                } else if b.3 < a.3 {
                    b
                } else {
                    a
                }
            });
        let Some((page, dest, y, _, _)) = next else {
            if !shift && self.docx_selection.span.take().is_some() {
                ctx.request_repaint();
            }
            return None;
        };
        let anchor = if shift {
            self.docx_selection
                .span
                .map(|[anchor, _]| anchor)
                .unwrap_or(Point {
                    cursor: range.secondary,
                    ..current
                })
        } else {
            dest
        };
        // A draft that changes the block structure can renumber later text targets.
        // Let the ordinary paragraph submission finish before leaving it.
        let changed = edit.changed();
        if changed
            && dest.target != current.target
            && (edit.original.trim().is_empty() || !edit.keeps_word_blocks())
        {
            self.error = Some("문단 입력을 먼저 반영한 뒤 다른 문단으로 이동하세요.".into());
            return None;
        }
        let span = (anchor.target != dest.target).then_some([anchor, dest]);
        let selection = if anchor.target == dest.target {
            text::CCursorRange::two(anchor.cursor, dest.cursor)
        } else {
            text::CCursorRange::one(dest.cursor)
        };
        if page == self.page {
            let command = self.move_doc_caret(ctx, dest.target, selection);
            self.docx_selection.span = span;
            self.docx_selection.reveal_y = Some(y);
            return command;
        }
        let preferred_x = self.docx_selection.x;
        let command = self.request(ctx, "page", json!(page));
        self.docx_selection.x = preferred_x;
        self.docx_selection.span = span;
        self.docx_selection.reveal_y = Some(y);
        self.next_text = Some(TextResume {
            target: dest.target,
            range: Some(selection),
            font_changed: false,
            docx_order: None,
        });
        self.pending_target = Some(dest.target);
        Some(command)
    }

    fn hangul_vertical_key(&mut self, ctx: &Context) -> Option<Command> {
        if !self.engine_ready()
            || !self.doc_keys_available(ctx)
            || self.pending_insertion.is_some()
            || self.text_drag.is_some()
        {
            return None;
        }
        let edit = self.text.as_ref()?;
        let id = text_id(self.session, self.history_page, edit.target);
        if !ctx.memory(|m| m.has_focus(id)) {
            return None;
        }
        let range = self.text_range(ctx)?;
        let current = self
            .objects
            .iter()
            .position(|object| object.target == edit.target)?;
        let visible = self.hangul_text_rows(&self.objects[current]);
        let visual_range = self.hangul_visual_range(&self.objects[current], range);
        current_row_index(&visible, visual_range.primary)?;
        let (down, shift) = take_vertical_key(ctx)?;
        let target = edit.target;
        let mut preferred_x = self.docx_selection.x;
        let destination = Row::move_vertical(&visible, visual_range, down, &mut preferred_x)
            .map(|cursor| (target, self.hangul_input_cursor(&self.objects[current], cursor)));
        self.docx_selection.x = preferred_x;
        let x = preferred_x?;
        let (target, cursor) = destination
            .or_else(|| {
                // Hangul does not support a selection spanning multiple paragraph widgets.
                if shift {
                    return None;
                }
                let nearest_row = |candidate: &Object| {
                    let rows = self.hangul_text_rows(candidate);
                    let row = if down { rows.first() } else { rows.last() }?;
                    Some((candidate.target, row.caret(x)?))
                };
                if down {
                    self.objects[current + 1..].iter().find_map(nearest_row)
                } else {
                    self.objects[..current].iter().rev().find_map(nearest_row)
                }
            })
            .unwrap_or((target, range.primary));
        let anchor = if shift { range.secondary } else { cursor };
        self.move_doc_caret(ctx, target, text::CCursorRange::two(anchor, cursor))
    }

    // Keep the event suffix in order when movement needs the post-edit layout
    // or when a paragraph change has to be painted before it can accept input.
    pub(super) fn prepare_vertical_input(&mut self, ctx: &Context) {
        if !(self.format == Format::Hangul || self.is_docx()) {
            return;
        }
        let deferred = &mut self.docx_selection.deferred_input;
        let Some(edit) = self.text.as_ref() else {
            deferred.clear();
            return;
        };
        let id = text_id(self.session, self.history_page, edit.target);
        if self.saving
            || self.closing
            || self.inline_cell.is_some()
            || self.cell_draft.is_some()
            || self.grid_removal.is_some()
            || self.toolbar_popup
            || Popup::is_any_open(ctx)
            || self.pending_insertion.is_some()
            || !ctx.input(|input| input.focused)
            || (!edit.focus && !ctx.memory(|memory| memory.has_focus(id)))
        {
            deferred.clear();
            return;
        }
        let waiting = self.waiting;
        let awaiting_layout = self.format != Format::Hangul
            && edit.changed() && self.docx_selection.draft_rows.is_empty();
        let mut composing = edit.history.composing();
        let mut edited = false;
        let mut ime_vertical_key = false;
        ctx.input_mut(|input| {
            if waiting && !deferred.is_empty() {
                deferred.append(&mut input.events);
                return;
            }
            input.events.splice(..0, std::mem::take(deferred));
            let mut split = None;
            let mut index = 0;
            input.events.retain(|event| {
                if split.is_some() {
                    return true;
                }
                if vertical_direction(event).is_some() {
                    if composing {
                        ime_vertical_key = true;
                        return false;
                    }
                    // Process earlier edits before using their new cursor and layout.
                    // A ready move owns this frame, including when it changes widgets.
                    let ready = !(edited || awaiting_layout || edit.focus || waiting);
                    split = Some(index + usize::from(ready));
                }
                match event {
                    Event::Ime(ImeEvent::Enabled | ImeEvent::Preedit(_)) => {
                        composing = true;
                        edited = true;
                    }
                    Event::Ime(ImeEvent::Commit(_) | ImeEvent::Disabled) => {
                        composing = false;
                        edited = true;
                    }
                    Event::PointerButton { button: PointerButton::Primary, pressed: true, .. }
                        if self.format == Format::Hangul =>
                    {
                        edited = true;
                    }
                    Event::Text(_)
                    | Event::Paste(_)
                    | Event::Cut
                    | Event::Key {
                        pressed: true,
                        key:
                            Key::Backspace
                            | Key::Delete
                            | Key::Enter
                            | Key::ArrowLeft
                            | Key::ArrowRight
                            | Key::Home
                            | Key::End,
                        ..
                    } => {
                        edited = true;
                    }
                    _ => {}
                }
                index += 1;
                true
            });
            if let Some(index) = split {
                *deferred = input.events.split_off(index);
                // Raw input already updated the pressed keys. These releases have no widget action.
                deferred.retain(|event| {
                    !matches!(
                        event,
                        Event::Key {
                            key: Key::ArrowUp | Key::ArrowDown,
                            pressed: false,
                            ..
                        }
                    )
                });
            }
        });
        if edited {
            self.docx_selection.x = None;
        }

        if ime_vertical_key || !deferred.is_empty() {
            ctx.memory_mut(|memory| memory.move_focus(FocusDirection::None));
        }
        if !deferred.is_empty() && !waiting {
            ctx.request_repaint();
        }
    }

    pub(super) fn docx_guard_span_input(&mut self, ctx: &Context) {
        if self.docx_selection.span.is_none()
            || !self.doc_keys_available(ctx)
            || !self.doc_canvas_has_focus(ctx)
        {
            return;
        }
        if ctx.input(|input| {
            input.events.iter().any(|event| {
                matches!(
                    event,
                    Event::Key {
                        key: Key::ArrowLeft | Key::ArrowRight | Key::Home | Key::End,
                        pressed: true,
                        ..
                    }
                )
            })
        }) {
            self.docx_selection.span = None;
            return;
        }
        let suppressed = ctx.input_mut(|input| {
            let count = input.events.len();
            input.events.retain(|event| {
                !matches!(
                    event,
                    Event::Text(_)
                        | Event::Paste(_)
                        | Event::Cut
                        | Event::Copy
                        | Event::Key {
                            key: Key::Backspace | Key::Delete | Key::Enter,
                            pressed: true,
                            ..
                        }
                )
            });
            input.events.len() != count
        });
        if suppressed {
            self.error =
                Some("여러 문단을 선택한 상태에서는 글자색을 적용하거나 선택을 해제하세요.".into());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(modifiers: Modifiers) -> Event {
        Event::Key { key: Key::Enter, physical_key: None, modifiers, pressed: true, repeat: false }
    }

    fn breaks(events: &[Event]) -> Vec<bool> {
        events.iter().filter_map(|event| match event {
            Event::Key { key: Key::Enter, pressed: true, modifiers, .. } => Some(modifiers.shift),
            _ => None,
        }).collect()
    }

    #[test]
    fn newline_text_becomes_paragraph_enter() {
        for text in ["\r", "\n", "\r\n"] {
            for event in [Event::Text(text.into()), Event::Paste(text.into()),
                          Event::Ime(ImeEvent::Commit(text.into()))] {
                let mut events = vec![Event::Text("a".into()), event, Event::Text("b".into())];
                normalize_break_text(&mut events);
                assert_eq!(breaks(&events), [false], "{text:?}");
                assert!(matches!(&events[0], Event::Text(value) if value == "a"));
                assert!(matches!(&events[2], Event::Text(value) if value == "b"));
            }
        }
        let mut events = vec![Event::Text("\n\r\n".into())];
        normalize_break_text(&mut events);
        assert_eq!(breaks(&events), [false, false]);
    }

    #[test]
    fn newline_echo_of_enter_keeps_one_break_kind() {
        for modifiers in [Modifiers::NONE, Modifiers::SHIFT] {
            let mut events = vec![key(modifiers), Event::Text("\r".into())];
            normalize_break_text(&mut events);
            assert_eq!(breaks(&events), [modifiers.shift]);
            assert_eq!(events.len(), 1);
        }
    }

    #[test]
    fn mixed_text_keeps_its_line_breaks() {
        let mut events = vec![Event::Paste("a\nb".into())];
        normalize_break_text(&mut events);
        assert!(matches!(&events[..], [Event::Paste(value)] if value == "a\nb"));
    }

    #[test]
    fn enter_after_ime_commit_waits_for_the_committed_text() {
        let events = [Event::Ime(ImeEvent::Commit("한".into())), key(Modifiers::NONE), Event::Text("x".into())];
        assert_eq!(break_after_composition(&events), Some(1));
        assert_eq!(break_after_composition(&[key(Modifiers::NONE), Event::Ime(ImeEvent::Preedit("ㄱ".into()))]), None);
        assert_eq!(break_after_composition(&[key(Modifiers::NONE)]), None);
    }
}
