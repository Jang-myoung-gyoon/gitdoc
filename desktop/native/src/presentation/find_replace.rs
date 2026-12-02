use super::*;

#[derive(Default)]
pub(super) struct FindReplace {
    mode: Option<bool>,
    find: String,
    replacement: String,
    pub hit: Option<usize>,
    pub applied: bool,
    focus: bool,
    composing: bool,
    suppress_enter: bool,
}

pub(crate) fn shortcut(ctx: &Context) -> Option<bool> {
    ctx.input_mut(|input| {
        let mut action = None;
        input.events.retain(|event| {
            if let Event::Key {
                key,
                modifiers,
                pressed: true,
                ..
            } = event
                && !modifiers.alt
            {
                let find =
                    *key == Key::F && !modifiers.shift && (modifiers.ctrl || modifiers.command);
                let replace = *key == Key::H
                    && (modifiers.ctrl && !modifiers.shift || modifiers.command && modifiers.shift);
                if find || replace {
                    action = Some(replace);
                    return false;
                }
            }
            true
        });
        action
    })
}

impl FindReplace {
    pub fn update_composition(&mut self, ctx: &Context, session: Id) {
        self.suppress_enter = false;
        if !self.field_focused(ctx, session) {
            self.composing = false;
            return;
        }
        ctx.input(|input| {
            for event in &input.events {
                let Event::Ime(ime) = event else { continue };
                self.suppress_enter = true;
                match ime {
                    ImeEvent::Preedit(text) => self.composing = !text.is_empty(),
                    ImeEvent::Commit(_) | ImeEvent::Disabled => self.composing = false,
                    ImeEvent::Enabled => {}
                }
            }
        });
        self.suppress_enter |= self.composing;
    }

    pub fn composing(&self) -> bool {
        self.composing
    }

    pub fn has_query(&self) -> bool {
        !self.find.is_empty()
    }

    pub fn search_value(&self, previous: bool) -> Value {
        json!({"find": self.find, "after": self.hit, "previous": previous})
    }

    pub fn open(&mut self, replace: bool) {
        self.mode = Some(replace);
        self.focus = true;
    }

    pub fn close_on_escape(&mut self, ctx: &Context) -> bool {
        if self.mode.is_some()
            && ctx.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape))
        {
            self.mode = None;
            return true;
        }
        false
    }

    pub fn field_focused(&self, ctx: &Context, session: Id) -> bool {
        self.mode.is_some()
            && ctx.memory(|memory| {
                memory.has_focus(session.with("find-text"))
                    || memory.has_focus(session.with("replacement-text"))
            })
    }

    pub fn show(
        &mut self,
        ui: &mut Ui,
        session: Id,
        waiting: bool,
        replace_current: bool,
    ) -> (Option<(&'static str, Value)>, bool) {
        let Some(replace) = self.mode else {
            return (None, false);
        };
        let mut action = None;
        let mut close = false;
        ui.add_enabled_ui(!waiting, |ui| {
            ui.horizontal_wrapped(|ui| {
                let label = ui.label("찾을 문구");
                let field = ui
                    .add(
                        TextEdit::singleline(&mut self.find)
                            .id(session.with("find-text"))
                            .desired_width(180.0)
                            .char_limit(300),
                    )
                    .labelled_by(label.id);
                if !waiting && std::mem::take(&mut self.focus) {
                    field.request_focus();
                }
                if field.changed() {
                    self.hit = None;
                    self.applied = false;
                }
                let enter = !self.suppress_enter
                    && field.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter));
                if ui
                    .add_enabled(!self.find.is_empty(), Button::new("다음 찾기"))
                    .clicked()
                    || (enter && !self.find.is_empty())
                {
                    self.focus = true;
                    action = Some(("find", json!({"find":self.find, "after":self.hit})));
                }
                if !replace && ui.button("바꾸기").clicked() {
                    self.mode = Some(true);
                }
                close = ui.button("닫기").clicked();
            });
            if replace && !close {
                ui.horizontal_wrapped(|ui| {
                    let label = ui.label("바꿀 문구");
                    let field = ui
                        .add(
                            TextEdit::singleline(&mut self.replacement)
                                .id(session.with("replacement-text"))
                                .desired_width(180.0)
                                .char_limit(2000),
                        )
                        .labelled_by(label.id);
                    if field.changed() {
                        self.applied = false;
                    }
                    let changed = !self.find.is_empty() && self.find != self.replacement;
                    if replace_current && ui.add_enabled(
                        changed && self.hit.is_some(), Button::new("현재 일치 바꾸기"),
                    ).clicked() {
                        action = Some((
                            "replace_current",
                            json!({"find":self.find, "replacement":self.replacement}),
                        ));
                    }
                    if ui
                        .add_enabled(
                            changed,
                            Button::new("모두 바꾸기"),
                        )
                        .clicked()
                    {
                        action = Some((
                            "replace_all",
                            json!({"find":self.find, "replacement":self.replacement}),
                        ));
                    }
                });
            }
            if self.applied {
                ui.weak("모두 바꾸기를 적용했습니다.");
            }
        });
        if close {
            self.mode = None;
        }
        (action, close)
    }
}
