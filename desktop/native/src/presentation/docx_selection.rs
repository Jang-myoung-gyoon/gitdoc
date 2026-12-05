use super::{Command, Editor, Format, Object, Target, TextResume, text_id};
use eframe::egui::*;
use serde::Deserialize;
use serde_json::{Value, json};

#[derive(Deserialize)]
pub(super) struct Row(usize, f32, Vec<f32>);

impl Row {
    fn end(&self) -> usize {
        self.0 + self.2.len().saturating_sub(1)
    }

    fn caret(&self, x: f32) -> Option<text::CCursor> {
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
        let mut offset = 0;
        self.draft_rows = galley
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
                Row(start, y, columns)
            })
            .collect();
    }
}

fn current_row_index(rows: &[Row], caret: text::CCursor) -> Option<usize> {
    let contains = |row: &Row| (row.0..=row.end()).contains(&caret.index);
    if caret.prefer_next_row {
        rows.iter().rposition(contains)
    } else {
        rows.iter().position(contains)
    }
}

fn take_vertical_key(ctx: &Context) -> Option<(bool, bool)> {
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

fn vertical_direction(event: &Event) -> Option<(bool, bool)> {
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

fn hangul_rows(object: &Object) -> Vec<Row> {
    let Some(value) = object
        .text
        .as_ref()
        .filter(|_| object.target.cell.is_none())
    else {
        return Vec::new();
    };
    if value.is_empty() {
        let [left, top, _, bottom] = object.bounds;
        return vec![Row(0, (top + bottom) / 2.0, vec![left])];
    }
    object
        .rendered_rows()
        .filter_map(|row| {
            let (first, bounds) = row.first()?;
            let (last, end) = row.last()?;
            let mut positions = vec![bounds[0]; last - first + 2];
            let mut previous = bounds[0];
            let mut next = *first;
            for (offset, [left, _, right, _]) in row {
                positions[next - first..offset - first].fill(previous);
                positions[offset - first] = *left;
                positions[offset - first + 1] = *right;
                previous = *right;
                next = offset + 1;
            }
            // Use the center of the row's full ink bounds for mixed glyph sizes.
            let (top, bottom) = row
                .iter()
                .fold((bounds[1], end[3]), |(top, bottom), (_, rect)| {
                    (top.min(rect[1]), bottom.max(rect[3]))
                });
            Some(Row(*first, (top + bottom) / 2.0, positions))
        })
        .collect()
}

impl Editor {
    pub(super) fn is_docx(&self) -> bool {
        self.extension == "DOCX"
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
        let saved_rows = if edit.changed() {
            Vec::new()
        } else {
            hangul_rows(&self.objects[current])
        };
        let (rows, index) = current_row_index(&saved_rows, range.primary)
            .map(|index| (saved_rows.as_slice(), index))
            .or_else(|| {
                let rows = self.docx_selection.draft_rows.as_slice();
                Some((rows, current_row_index(rows, range.primary)?))
            })?;
        let row = &rows[index];
        let (down, shift) = take_vertical_key(ctx)?;
        let x = *self
            .docx_selection
            .x
            .get_or_insert(row.2[range.primary.index - row.0]);
        let adjacent = if down {
            index.checked_add(1)
        } else {
            index.checked_sub(1)
        };
        let target = edit.target;
        let destination = adjacent
            .and_then(|index| rows.get(index))
            .and_then(|row| row.caret(x))
            .map(|cursor| (target, cursor));
        let (target, cursor) = destination
            .or_else(|| {
                // Hangul does not support a selection spanning multiple paragraph widgets.
                if shift {
                    return None;
                }
                let nearest_row = |candidate: &Object| {
                    let rows = hangul_rows(candidate);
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
        let awaiting_layout = edit.changed() && self.docx_selection.draft_rows.is_empty();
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
