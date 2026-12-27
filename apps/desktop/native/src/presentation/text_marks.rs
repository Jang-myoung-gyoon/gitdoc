use super::{Command, Editor, Format, Object, Target, hangul_input_frame};
use eframe::egui::*;
use serde_json::{Value, json};

pub(super) const OPERATIONS: [&str; 6] = [
    "bold",
    "italic",
    "underline",
    "strike",
    "superscript",
    "subscript",
];
const LABELS: [&str; 6] = ["진하게", "기울임", "밑줄", "취소선", "위 첨자", "아래 첨자"];
const SHORTCUTS: [&str; 3] = ["Ctrl/⌘+B", "Ctrl/⌘+I", "Ctrl/⌘+U"];
const SCRIPT: u8 = 0b110000;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct Override {
    mask: u8,
    enabled: u8,
}

impl Override {
    fn apply(self, inherited: u8) -> u8 {
        (inherited & !self.mask) | self.enabled
    }

    fn set(&mut self, bit: u8, enabled: bool) {
        let changed = if bit & SCRIPT != 0 && enabled {
            SCRIPT
        } else {
            bit
        };
        self.mask |= changed;
        self.enabled = (self.enabled & !changed) | if enabled { bit } else { 0 };
    }
}

pub(super) fn runs(marks: &[Option<Override>]) -> Vec<(usize, usize, u8, u8)> {
    let mut offset = 0;
    marks
        .chunk_by(|left, right| left == right)
        .filter_map(|group| {
            let first = offset;
            offset += group.len();
            group[0].map(|style| (first, offset, style.mask, style.enabled))
        })
        .collect()
}

#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub(super) struct Summary {
    all: u8,
    any: u8,
}

impl Summary {
    fn uniform(mask: u8) -> Self {
        Self {
            all: mask,
            any: mask,
        }
    }

    fn merge(&mut self, next: Self) {
        self.all &= next.all;
        self.any |= next.any;
    }
}

impl Object {
    fn marks_at(&self, index: usize) -> Option<u8> {
        let end = self
            .text_marks
            .partition_point(|(first, _)| *first <= index);
        Some(self.text_marks.get(end.checked_sub(1)?)?.1)
    }

    fn range_marks(&self, first: usize, last: usize) -> Option<Summary> {
        let mut summary = Summary::uniform(self.marks_at(first)?);
        let start = self
            .text_marks
            .partition_point(|(index, _)| *index <= first);
        for &(_, mask) in self.text_marks[start..]
            .iter()
            .take_while(|(index, _)| *index < last)
        {
            summary.merge(Summary::uniform(mask));
        }
        Some(summary)
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) struct Location {
    target: Target,
    range: Option<[usize; 2]>,
    span: Option<[(u64, usize); 2]>,
    draft: u64,
}

pub(super) type Cache = Option<(Location, Option<(Summary, bool)>)>;

impl Editor {
    pub(super) fn mark_location(&self, ctx: &Context) -> Option<Location> {
        Some(Location {
            target: self.selected?,
            range: self.selection(ctx),
            span: self
                .docx_selection
                .span
                .map(|span| span.map(|p| (p.target.id, p.cursor.index))),
            draft: self.text.as_ref().map_or(0, |edit| edit.mark_generation),
        })
    }

    fn mark_summary(&self, ctx: &Context) -> Option<(Summary, bool)> {
        if self.inline_cell.is_some()
            || self.selected_shape.is_some()
            || self.pending_insertion.is_some()
            || self.track_changes
            || self.text.as_ref().is_some_and(|edit| {
                edit.history.composing() || self.docx_selection.span.is_some() && edit.changed()
            })
        {
            return None;
        }
        let location = self.mark_location(ctx)?;
        if let Some((shown, summary)) = *self.mark_cache.borrow()
            && shown == location
        {
            return summary;
        }
        let summary = self.read_marks(location);
        *self.mark_cache.borrow_mut() = Some((location, summary));
        summary
    }

    pub(super) fn can_toggle_marks(&self, ctx: &Context) -> bool {
        self.mark_summary(ctx).is_some()
    }

    fn read_marks(&self, location: Location) -> Option<(Summary, bool)> {
        if let Some([anchor, caret]) = self.docx_selection.span {
            let (start, end) = if anchor.order < caret.order {
                (anchor, caret)
            } else {
                (caret, anchor)
            };
            // This selection can extend onto a different page. Only enable the
            // command when the whole range is available and can be edited.
            if end.order.checked_sub(start.order)? >= self.objects.len() {
                return None;
            }
            let mut summary = None::<Summary>;
            let mut visited = 0;
            for object in &self.objects {
                let Some(order) = object
                    .word_order
                    .filter(|order| (start.order..=end.order).contains(order))
                else {
                    continue;
                };
                visited += 1;
                let length = object.font_reference.chars().count();
                let first = if order == start.order {
                    start.cursor.index
                } else {
                    0
                };
                let last = if order == end.order {
                    end.cursor.index
                } else {
                    length
                };
                if first < last {
                    let next = object.range_marks(first, last)?;
                    summary = Some(summary.map_or(next, |mut prior| {
                        prior.merge(next);
                        prior
                    }));
                }
            }
            return (visited == end.order - start.order + 1).then_some((summary?, false));
        }
        let object = self
            .objects
            .iter()
            .find(|object| object.target == location.target)?;
        let draft = self
            .text
            .as_ref()
            .filter(|edit| edit.target == location.target);
        let [first, last] = location.range.unwrap_or_else(|| {
            let at = draft.and_then(|edit| edit.cursor).unwrap_or(0);
            [at, at]
        });
        if first < last
            && draft.is_none_or(|edit| edit.value == edit.original && edit.marks.is_empty())
        {
            return Some((object.range_marks(first, last)?, false));
        }
        let Some(edit) = draft else {
            return Some((Summary::uniform(object.marks_at(0)?), true));
        };
        if self.is_binary_word()
            && edit.value != edit.original
            && !edit.keeps_word_blocks()
            && first < last
        {
            return None;
        }
        let bounds =
            (edit.value != edit.original).then(|| hangul_input_frame::replacement_bounds(edit));
        let at = |index: usize| {
            let source = match bounds {
                Some((_, old_end, new_end)) if index >= new_end => old_end + index - new_end,
                Some((left, old_end, _)) if index >= left => {
                    if old_end == left {
                        left.saturating_sub(1)
                    } else {
                        left
                    }
                }
                _ => index,
            };
            let inherited = object.marks_at(source)?;
            Some(
                edit.marks
                    .get(index)
                    .copied()
                    .flatten()
                    .unwrap_or_default()
                    .apply(inherited),
            )
        };
        if first < last {
            let mut summary = Summary::uniform(at(first)?);
            for index in first + 1..last {
                summary.merge(Summary::uniform(at(index)?));
            }
            Some((summary, false))
        } else {
            let inherited = at(first.saturating_sub(1))?;
            Some((Summary::uniform(edit.typing_marks.apply(inherited)), true))
        }
    }

    pub(super) fn mark_button(&self, ui: &mut Ui, bit: usize, label: &str) -> bool {
        let summary = self.mark_summary(ui.ctx());
        let bit_mask = 1 << bit;
        let on = summary.is_some_and(|(summary, _)| summary.all & bit_mask != 0);
        let mixed = !on && summary.is_some_and(|(summary, _)| summary.any & bit_mask != 0);
        // Keep the same width across states. The glyph, fill and outline give
        // the pressed and mixed states separate cues even in monochrome.
        let selection = ui.visuals().selection;
        let foreground = if on || mixed {
            super::contrast(selection.bg_fill)
        } else {
            ui.visuals().text_color()
        };
        let text = RichText::new(label).color(foreground);
        let marker = RichText::new(if mixed { "−" } else { "✓" }).color(if on || mixed {
            foreground
        } else {
            Color32::TRANSPARENT
        });
        let mut button = Button::new((text, marker)).wrap_mode(TextWrapMode::Extend);
        if on || mixed {
            button = button
                .fill(selection.bg_fill)
                .stroke(Stroke::new(if on { 2.0 } else { 1.0 }, foreground));
        }
        let enabled = summary.is_some() && self.engine_ready() && !self.saving && !self.closing;
        let tip = if mixed {
            "일부 적용 · 선택 전체에 적용"
        } else if on {
            "해제"
        } else {
            "적용"
        };
        let mut tooltip = format!("{} {tip}", LABELS[bit]);
        if let Some(shortcut) = SHORTCUTS.get(bit) {
            tooltip.push_str(&format!(" · {shortcut}"));
        }
        let response = ui.add_enabled(enabled, button);
        ui.ctx().accesskit_node_builder(response.id, |node| {
            use accesskit::Toggled;
            node.set_label(LABELS[bit]);
            node.set_description(tooltip.clone());
            if summary.is_some() {
                node.set_toggled(if mixed {
                    Toggled::Mixed
                } else if on {
                    Toggled::True
                } else {
                    Toggled::False
                });
            }
        });
        response
            .on_hover_text(tooltip)
            .on_disabled_hover_text("서식을 적용할 수 있는 본문에 커서를 놓거나 글자를 선택하세요.")
            .clicked()
    }

    fn mark_change(&self, ctx: &Context, operation: &str) -> Option<(u8, bool, bool)> {
        let bit = 1 << OPERATIONS.iter().position(|name| *name == operation)?;
        let (summary, at_caret) = self.mark_summary(ctx)?;
        Some((bit, summary.all & bit == 0, at_caret))
    }

    pub(super) fn apply_caret_mark(&mut self, ctx: &Context, operation: &str) -> bool {
        if let Some((bit, enabled, true)) = self.mark_change(ctx, operation) {
            return self.set_typing_mark(ctx, bit, enabled);
        }
        false
    }

    pub(super) fn apply_mark(&mut self, ctx: &Context, operation: &str) -> Option<Command> {
        let (bit, enabled, at_caret) = self.mark_change(ctx, operation)?;
        if at_caret {
            self.set_typing_mark(ctx, bit, enabled);
            None
        } else {
            Some(self.request(ctx, operation, json!(enabled)))
        }
    }

    fn set_typing_mark(&mut self, ctx: &Context, bit: u8, enabled: bool) -> bool {
        if self.text.is_none() {
            let Some(target) = self.selected else { return false };
            self.start_text(target, Some(0));
        }
        let range = self.text_range(ctx);
        let Some(edit) = self.text.as_mut() else { return false };
        let range = range.unwrap_or_else(|| {
            text::CCursorRange::one(text::CCursor::new(edit.cursor.unwrap_or(0)))
        });
        let before = edit.mark_snapshot(range);
        edit.typing_marks.set(bit, enabled);
        edit.mark_generation += 1;
        edit.history.break_group();
        let after = edit.mark_snapshot(range);
        edit.history.record(before, after, &[]);
        self.focus_text(ctx);
        ctx.request_repaint();
        true
    }

    pub(super) fn paged_marks(&self) -> bool {
        matches!(self.format, Format::Word | Format::Hangul)
    }
}

impl super::Text {
    pub(super) fn mark_snapshot(
        &self,
        cursor: text::CCursorRange,
    ) -> super::text_history::Snapshot {
        super::text_history::Snapshot {
            value: self.value.clone(),
            cursor,
            sizes: self.sizes.clone(),
            replacement: self.hangul_replacement,
            marks: self.marks.clone(),
            typing_marks: self.typing_marks,
        }
    }

    pub(super) fn clear_typing_marks(&mut self) {
        if self.typing_marks != Override::default() {
            self.typing_marks = Override::default();
            self.mark_generation += 1;
        }
    }

    pub(super) fn has_typing_marks(&self) -> bool {
        self.typing_marks != Override::default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::presentation::text_sizes;

    #[test]
    fn toggle_state_at_caret_uses_unit_style_and_pending_input() {
        let ctx = Context::default();
        for (format, extension) in [
            (Format::Hangul, "HWP"),
            (Format::Hangul, "HWPX"),
            (Format::Word, "DOCX"),
        ] {
            for bit in 0..4 {
                let mut editor = Editor::new(1, Id::new(extension), format, extension.into());
                editor.waiting = false;
                let mask = 1 << bit;
                editor.objects = [
                    json!({"id": 1, "box": [0.0, 0.0, 1.0, 1.0], "text": "가A나B다",
                           "text_marks": [[0, 0], [1, mask], [3, 0]]}),
                    json!({"id": 2, "box": [0.0, 0.0, 1.0, 1.0], "text": "",
                           "text_marks": [[0, mask]]}),
                ]
                .iter()
                .map(|item| Object::read(item).unwrap())
                .collect();
                let first = editor.objects[0].target;
                editor.start_text(first, Some(0));
                for (at, enabled) in [
                    (0, false),
                    (1, false),
                    (2, true),
                    (3, true),
                    (4, false),
                    (5, false),
                ] {
                    editor.text.as_mut().unwrap().rendered_range =
                        Some(text::CCursorRange::one(text::CCursor::new(at)));
                    assert_eq!(
                        editor.mark_summary(&ctx),
                        Some((Summary::uniform(if enabled { mask } else { 0 }), true))
                    );
                }
                let blank = editor.objects[1].target;
                editor.start_text(blank, Some(0));
                assert_eq!(
                    editor.mark_summary(&ctx),
                    Some((Summary::uniform(mask), true))
                );
                assert!(editor.apply_mark(&ctx, OPERATIONS[bit]).is_none());
                assert_eq!(editor.mark_summary(&ctx), Some((Summary::uniform(0), true)));
                assert!(!editor.changed());
                assert!(editor.step_history(&ctx, false).is_none());
                assert_eq!(
                    editor.mark_summary(&ctx),
                    Some((Summary::uniform(mask), true))
                );
                assert!(editor.step_history(&ctx, true).is_none());
                assert_eq!(editor.mark_summary(&ctx), Some((Summary::uniform(0), true)));

                let edit = editor.text.as_mut().unwrap();
                edit.marks =
                    text_sizes::remap("", "한", &[], Some([0, 0]), Some(edit.typing_marks));
                edit.value = "한".into();
                edit.mark_generation += 1;
                assert_eq!(edit.request()["marks"], json!([[0, 1, mask, 0]]));
                assert_eq!(editor.mark_summary(&ctx), Some((Summary::uniform(0), true)));
            }
        }
    }
}
