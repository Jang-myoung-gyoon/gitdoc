//! Whole-table ⌘C/⌘X/⌘V (Ctrl on Windows) for HWP and HWPX body tables.
//!
//! A table selected as an object (its move handle or border) owns the copy and cut
//! events before the text editor sees them. A paste becomes a table only when the
//! system clipboard still ends with the marker of a fragment kept by GitDoc; other
//! clipboard text keeps the ordinary text paste of the body and of table cells.

use super::*;

/// Prefix of the final clipboard line written for a kept native table fragment.
pub(super) const MARKER: &str = "[GitDoc 표 조각 ";

pub(super) fn holds_table(text: &str) -> bool {
    text.trim_end_matches(['\r', '\n'])
        .rsplit('\n')
        .next()
        .and_then(|line| line.trim_end_matches('\r').strip_prefix(MARKER)?.strip_suffix(']'))
        .is_some_and(|token| {
            token.len() == 16 && token.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        })
}

enum Action {
    Copy,
    Cut,
    Paste(String),
}

impl Editor {
    pub(super) fn focus_table_object(&mut self, ctx: &Context) {
        if self.format != Format::Hangul || self.page_moves.selected_table().is_none() {
            return;
        }
        if let Some(edit) = self.text.take() {
            ctx.memory_mut(|memory| {
                memory.surrender_focus(text_id(self.session, self.history_page, edit.target));
            });
        }
        if let Some(cell) = self.inline_cell.take() {
            let id = cell.widget_id(self.session, &self.edit_digest);
            ctx.memory_mut(|memory| memory.surrender_focus(id));
        }
        self.selected = None;
        self.selected_table = None;
        self.selected_cell = None;
        self.cell_range_end = None;
        self.text_drag = None;
        self.hangul_draft_layout = None;
        ctx.request_repaint();
    }

    fn table_clipboard_ready(&self) -> bool {
        self.engine_ready()
            && !self.saving
            && !self.closing
            && !self.track_changes
            && self.cell_draft.is_none()
            && self.inline_cell.is_none()
            && !self
                .text
                .as_ref()
                .is_some_and(|edit| edit.changed() || edit.history.composing())
    }

    /// The table chosen as an object, not a cell or text inside it.
    fn table_object(&self) -> Option<Value> {
        (self.format == Format::Hangul && self.inline_cell.is_none() && self.selected_cell.is_none())
            .then(|| self.page_moves.selected_table())
            .flatten()
    }

    /// Takes at most one clipboard command per frame, so duplicate platform events
    /// for one keystroke never copy, cut or paste twice.
    pub(super) fn route_table_clipboard(&mut self, ctx: &Context) -> Option<Command> {
        if self.format != Format::Hangul || !ctx.input(|input| input.focused)
            || self.find_replace.field_focused(ctx, self.session)
            || self.pending_insertion.is_some() || self.grid_removal.is_some()
            || self.cell_draft.is_some() || self.toolbar_popup || Popup::is_any_open(ctx)
        {
            return None;
        }
        let object = self.table_object();
        let caret = self.text.as_ref().is_some_and(|edit| {
            let id = text_id(self.session, self.history_page, edit.target);
            ctx.memory(|memory| memory.has_focus(id) || edit.focus && memory.focused().is_none())
        }) || self.inline_cell.as_ref().is_some_and(|cell| {
            ctx.memory(|memory| memory.has_focus(cell.widget_id(self.session, &self.edit_digest)))
        });
        let mut action = None;
        let mut typed = false;
        ctx.input_mut(|input| {
            input.events.retain(|event| {
                let claimed = match event {
                    Event::Copy | Event::Cut => object.is_some(),
                    Event::Paste(text) => (object.is_some() || caret) && holds_table(text),
                    Event::Text(_) | Event::Ime(_) => {
                        typed = true;
                        false
                    }
                    Event::Key { key, pressed: true, modifiers, .. }
                        if !(modifiers.command || modifiers.ctrl) || *key == Key::Escape =>
                    {
                        typed = true;
                        false
                    }
                    _ => false,
                };
                if claimed && action.is_none() {
                    action = Some(match event {
                        Event::Copy => Action::Copy,
                        Event::Cut => Action::Cut,
                        Event::Paste(text) => Action::Paste(text.clone()),
                        _ => unreachable!(),
                    });
                }
                !claimed
            });
        });
        let Some(action) = action else {
            if typed && object.is_some() {
                self.page_moves.clear_selection();
                ctx.request_repaint();
            }
            return None;
        };
        self.table_clipboard_command(ctx, action, object)
    }

    /// The toolbar's copy and cut buttons reuse the shortcut path for a selected table.
    /// `None` leaves the button to the text editor; `Some` means the table handled it.
    pub(super) fn toolbar_table_clipboard(
        &mut self,
        ctx: &Context,
        operation: &str,
    ) -> Option<Option<Command>> {
        let action = match operation {
            "copy" => Action::Copy,
            "cut" => Action::Cut,
            _ => return None,
        };
        let object = self.table_object()?;
        Some(self.table_clipboard_command(ctx, action, Some(object)))
    }

    fn table_clipboard_command(
        &mut self,
        ctx: &Context,
        action: Action,
        object: Option<Value>,
    ) -> Option<Command> {
        ctx.request_repaint();
        if self.inline_cell.is_some() {
            self.page_moves
                .notify("표 셀 안에는 표를 붙여 넣을 수 없습니다. 본문 문단의 처음이나 끝에서 붙여 넣으세요.");
            return None;
        }
        if !self.table_clipboard_ready() {
            self.page_moves
                .notify("본문 입력을 반영하고 변경 추적을 끈 뒤 표를 복사하거나 붙여 넣으세요.");
            return None;
        }
        let digest = self.edit_digest.clone();
        let object_request = |object: Option<Value>, name: &str| {
            object.map(|mut value| {
                value["action"] = json!(name);
                value["digest"] = json!(digest);
                value
            })
        };
        let value = match action {
            Action::Copy => object_request(object, "copy")?,
            Action::Cut => object_request(object, "cut")?,
            Action::Paste(text) => {
                let destination = match &object {
                    Some(object) => json!({"table": object["address"]}),
                    None => {
                        let edit = self.text.as_ref()?;
                        match self.selection(ctx) {
                            Some([first, last]) if first == last && edit.target.cell.is_none() => {
                                self.table_paste_at_caret = true;
                                json!({"id": edit.target.id, "offset": first})
                            }
                            _ => {
                                self.page_moves.notify(
                                    "선택 영역 대신 본문 문단의 처음이나 끝에 캐럿을 두고 표를 붙여 넣으세요.",
                                );
                                return None;
                            }
                        }
                    }
                };
                json!({"action": "paste", "clipboard": text, "digest": digest, "destination": destination})
            }
        };
        Some(self.request(ctx, "table_clipboard", value))
    }

    /// Writes the kept fragment's marker text as soon as the engine reports it.
    pub(super) fn copy_table_fragment(&self, ctx: &Context, result: &Value) {
        if let Some(text) = result["table_clipboard"]["text"].as_str() {
            ctx.copy_text(text.to_owned());
        }
    }

    pub(super) fn show_table_clipboard(&mut self, result: &Value) {
        let clip = &result["table_clipboard"];
        if let Some(message) = clip["message"].as_str() {
            self.page_moves.notify(message);
        }
        if clip["action"] == "copy"
            && let Ok(address) = serde_json::from_value::<Vec<u32>>(clip["address"].clone())
        {
            self.page_moves.select_table(&address);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_trailing_marker_line_names_a_kept_table() {
        assert!(holds_table("a\tb\n[GitDoc 표 조각 0123456789abcdef]"));
        assert!(holds_table("a\tb\r\n[GitDoc 표 조각 0123456789abcdef]\r\n"));
        assert!(!holds_table("[GitDoc 표 조각 0123456789abcdef]\nexternal"));
        assert!(!holds_table("[GitDoc 표 조각 …]"));
        assert!(!holds_table("plain text"));
        assert!(!holds_table(""));
    }
}
