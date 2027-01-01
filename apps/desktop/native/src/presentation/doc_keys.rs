use super::{Command, Editor, Target, text_id};
use eframe::egui::*;
use serde_json::{Value, json};

fn mac(ctx: &Context) -> bool {
    ctx.os() == os::OperatingSystem::Mac
}

pub(super) fn primary(ctx: &Context) -> Modifiers {
    if mac(ctx) {
        Modifiers::MAC_CMD
    } else {
        Modifiers::CTRL
    }
}

fn physical(actual: Modifiers, expected: Modifiers) -> bool {
    actual.alt == expected.alt
        && actual.shift == expected.shift
        && actual.ctrl == expected.ctrl
        && actual.mac_cmd == expected.mac_cmd
}

pub(super) fn take(ctx: &Context, key: Key, chord: Modifiers) -> bool {
    ctx.input_mut(|input| {
        let mut pressed = false;
        input.events.retain(|event| {
            if let Event::Key {
                key: actual,
                modifiers,
                pressed: true,
                repeat,
                ..
            } = event
                && *actual == key
                && physical(*modifiers, chord)
            {
                pressed |= !repeat;
                false
            } else {
                true
            }
        });
        pressed
    })
}

#[derive(Default)]
pub(super) struct ClipboardKeys {
    cut: bool,
    paste: bool,
}

impl ClipboardKeys {
    pub fn filter(&mut self, ctx: &Context, focused: bool) {
        let chord = primary(ctx);
        ctx.input_mut(|input| {
            if !focused || !physical(input.modifiers, chord) {
                *self = Self::default();
                return;
            }
            // egui-winit emits native clipboard events before classifying key repeats.
            input.events.retain(|event| match event {
                Event::Cut => !std::mem::replace(&mut self.cut, true),
                Event::Paste(_) => !std::mem::replace(&mut self.paste, true),
                Event::Key {
                    key: Key::X,
                    pressed: false,
                    ..
                } => {
                    self.cut = false;
                    true
                }
                Event::Key {
                    key: Key::V,
                    pressed: false,
                    ..
                } => {
                    self.paste = false;
                    true
                }
                _ => true,
            });
        });
    }
}

impl Editor {
    pub(super) fn is_binary_word(&self) -> bool {
        self.extension == "DOC"
    }

    pub(super) fn doc_keys_available(&self, ctx: &Context) -> bool {
        self.doc_keys_available_before(ctx, None)
    }

    pub(super) fn doc_keys_available_before(&self, ctx: &Context, end: Option<usize>) -> bool {
        !self.saving
            && !self.closing
            && self.cell_draft.is_none()
            && self.grid_removal.is_none()
            && !self.toolbar_popup
            && !Popup::is_any_open(ctx)
            && !self
                .text
                .as_ref()
                .is_some_and(|edit| edit.history.composing())
            && !self.find_replace.composing()
            && ctx.input(|input| {
                input.focused
                    && !input.events.iter().take(end.unwrap_or(input.events.len())).any(|event| {
                        matches!(
                            event,
                            Event::Ime(
                                ImeEvent::Enabled | ImeEvent::Preedit(_) | ImeEvent::Commit(_)
                            )
                        )
                    })
            })
    }

    pub(super) fn doc_canvas_has_focus(&self, ctx: &Context) -> bool {
        ctx.memory(|memory| match memory.focused() {
            Some(id) => self
                .text
                .as_ref()
                .is_some_and(|edit| id == text_id(self.session, self.history_page, edit.target)),
            None => true,
        })
    }

    pub(super) fn doc_history_key(&self, ctx: &Context) -> Option<bool> {
        let chord = primary(ctx);
        let undo = take(ctx, Key::Z, chord);
        let redo = take(ctx, Key::Z, chord | Modifiers::SHIFT) | take(ctx, Key::Y, chord);
        if undo {
            Some(false)
        } else {
            redo.then_some(true)
        }
    }

    pub(super) fn doc_find_key(&self, ctx: &Context) -> Option<bool> {
        let chord = primary(ctx);
        if take(ctx, Key::F, chord) {
            return Some(false);
        }
        let replace = (self.doc_canvas_has_focus(ctx) || !mac(ctx))
            && take(ctx, Key::H, Modifiers::CTRL)
            || mac(ctx) && take(ctx, Key::H, chord | Modifiers::SHIFT);
        replace.then_some(true)
    }

    pub(super) fn doc_search_direction(&self, ctx: &Context) -> Option<bool> {
        let chord = primary(ctx);
        let query_focused = ctx.memory(|memory| memory.has_focus(self.session.with("find-text")));
        if query_focused && take(ctx, Key::Enter, Modifiers::SHIFT)
            || mac(ctx) && take(ctx, Key::G, chord | Modifiers::SHIFT)
        {
            Some(true)
        } else if query_focused && take(ctx, Key::Enter, Modifiers::NONE)
            || mac(ctx) && take(ctx, Key::G, chord)
            || !mac(ctx) && take(ctx, Key::F, chord | Modifiers::SHIFT)
        {
            Some(false)
        } else {
            None
        }
    }

    pub(super) fn doc_format_key(&self, ctx: &Context) -> Option<(&'static str, Value)> {
        let chord = primary(ctx);
        for (key, alignment) in [
            (Key::L, "left"),
            (Key::E, "center"),
            (Key::R, "right"),
            (Key::J, "justify"),
        ] {
            if take(ctx, key, chord) {
                return Some(("align", json!(alignment)));
            }
        }
        for (key, delta) in [(Key::OpenBracket, -1), (Key::CloseBracket, 1)] {
            if take(ctx, key, chord) {
                let size = self.current_text_size(ctx) + delta;
                return (6..=120).contains(&size).then(|| ("size", json!(size)));
            }
        }
        None
    }

    pub(super) fn doc_navigation_key(&self, ctx: &Context) -> Option<(Target, text::CCursorRange)> {
        let edit = self.text.as_ref()?;
        let id = text_id(self.session, self.history_page, edit.target);
        let current = self
            .objects
            .iter()
            .find(|object| object.target == edit.target)?;
        let chord = primary(ctx);

        if let Some([table, cell]) = current.word_cell
            && ctx.memory(|m| m.has_focus(id) || m.had_focus_last_frame(id))
        {
            for (modifiers, next) in [
                (Modifiers::NONE, cell.checked_add(1)),
                (Modifiers::SHIFT, cell.checked_sub(1)),
            ] {
                if let Some(next) = next
                    && let Some(object) = self
                        .objects
                        .iter()
                        .find(|o| o.word_cell == Some([table, next]))
                    && let Some(value) = &object.text
                    && take(ctx, Key::Tab, modifiers)
                {
                    ctx.memory_mut(|m| m.move_focus(FocusDirection::None));
                    return Some((object.target, cursors(0, value.chars().count())));
                }
            }
        }

        if !ctx.memory(|m| m.has_focus(id)) {
            return None;
        }
        let range = self.text_range(ctx)?;
        let end = edit.value.chars().count();
        for (key, down) in [(Key::ArrowUp, false), (Key::ArrowDown, true)] {
            if take(ctx, key, chord | Modifiers::SHIFT) {
                return Some((
                    edit.target,
                    cursors(range.secondary.index, if down { end } else { 0 }),
                ));
            }
            if take(ctx, key, chord) {
                let cursor = if down { end } else { 0 };
                if (!down || mac(ctx)) && range.primary.index != cursor {
                    return Some((edit.target, cursors(cursor, cursor)));
                }
                let neighbor = current.word_paragraph.and_then(|index| {
                    if down {
                        index.checked_add(1)
                    } else {
                        index.checked_sub(1)
                    }
                });
                if let Some(index) = neighbor
                    && let Some(object) = self
                        .objects
                        .iter()
                        .find(|o| o.word_paragraph == Some(index))
                {
                    let next = if down && mac(ctx) {
                        object.text.as_ref()?.chars().count()
                    } else {
                        0
                    };
                    return Some((object.target, cursors(next, next)));
                }
                return Some((edit.target, cursors(cursor, cursor)));
            }
        }
        None
    }

    pub(super) fn move_doc_caret(
        &mut self,
        ctx: &Context,
        target: Target,
        range: text::CCursorRange,
    ) -> Option<Command> {
        self.reveal = Some(target);
        let command = self.select(ctx, Some(target), false, None);
        if let Some(edit) = self.text.as_mut().filter(|edit| edit.target == target) {
            edit.cursor = None;
            edit.rendered_range = Some(range);
            edit.font_selection = None;
            edit.typing_size = None;
            edit.clear_typing_marks();
            edit.history.break_group();
            edit.focus = true;
            self.focus_text(ctx);
            ctx.request_repaint();
        } else if let Some(resume) = &mut self.next_text {
            resume.range = Some(range);
        }
        command
    }
}

fn cursors(anchor: usize, caret: usize) -> text::CCursorRange {
    text::CCursorRange::two(text::CCursor::new(anchor), text::CCursor::new(caret))
}
