use super::*;
use std::{sync::{Arc, mpsc}, thread};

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

    pub fn query(&self) -> &str {
        &self.find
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
        match_count: Option<usize>,
    ) -> (Option<(&'static str, Value)>, bool, bool) {
        let Some(replace) = self.mode else {
            return (None, false, false);
        };
        let mut action = None;
        let mut close = false;
        let mut query_changed = false;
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
                    query_changed = true;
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
                if let Some(count) = match_count {
                    ui.label(format!("일치 {count}개"));
                }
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
        (action, close, query_changed)
    }
}

// The rendered Word index is immutable. Each search overlays the current local
// draft without submitting it or touching the bridge's editing session.
type WordPages = Vec<Vec<(u64, String)>>;
type Draft = (Target, String);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct WordHit {
    pub page: usize,
    pub id: u64,
    pub start: usize,
    pub end: usize,
}

struct WordSearch {
    serial: u64,
    pages: Arc<WordPages>,
    page: usize,
    query: String,
    after: Option<WordHit>,
    draft: Option<Draft>,
}

impl WordSearch {
    fn run(self) -> (u64, Option<(WordHit, usize)>) {
        let mut first = None;
        let mut next = None;
        let mut passed = self.after.is_none();
        let mut count = 0;
        let query_len = self.query.chars().count();
        for (index, items) in self
            .pages
            .iter()
            .enumerate()
            .cycle()
            .skip(self.page.saturating_sub(1))
            .take(self.pages.len())
        {
            let page = index + 1;
            for (id, source) in items {
                let text = self
                    .draft
                    .as_ref()
                    .filter(|(target, _)| page == self.page && target.id == *id)
                    .map_or(source, |(_, value)| value);
                let normalized = if text.contains('\u{000b}') {
                    std::borrow::Cow::Owned(text.replace('\u{000b}', "\n"))
                } else {
                    std::borrow::Cow::Borrowed(text.as_str())
                };
                let mut previous = 0;
                let mut offset = 0;
                for (byte, _) in normalized.match_indices(&self.query) {
                    offset += normalized[previous..byte].chars().count();
                    let hit = WordHit {
                        page,
                        id: *id,
                        start: offset,
                        end: offset + query_len,
                    };
                    previous = byte;
                    count += 1;
                    first.get_or_insert(hit);
                    if passed {
                        next.get_or_insert(hit);
                    }
                    passed |= self.after == Some(hit);
                }
            }
        }
        (self.serial, next.or(first).map(|hit| (hit, count)))
    }
}

pub(super) type WordReply = (u64, Option<(WordHit, usize)>);

#[derive(Default)]
pub(super) struct WordFind {
    pages: Arc<WordPages>,
    serial: u64,
    draft: Option<Option<Draft>>,
    queued: Option<WordSearch>,
    worker: Option<mpsc::Receiver<WordReply>>,
    pub visible: Option<(WordHit, usize)>,
    pub navigating: bool,
    pub missed: bool,
    pub reveal: bool,
}

impl WordFind {
    pub fn clear(&mut self) {
        self.serial = self.serial.wrapping_add(1);
        self.queued = None;
        self.draft = None;
        self.visible = None;
        self.navigating = false;
        self.missed = false;
        self.reveal = false;
    }

    pub fn load_pages(&mut self, pages: &Value) {
        if let Ok(pages) = serde::Deserialize::deserialize(pages) {
            self.pages = Arc::new(pages);
        }
    }

    pub fn submit(&mut self, page: usize, query: String, draft: Option<Draft>) {
        self.serial = self.serial.wrapping_add(1);
        self.missed = false;
        self.draft = Some(draft.clone());
        self.queued = Some(WordSearch {
            serial: self.serial,
            pages: self.pages.clone(),
            page,
            query,
            after: self.visible.map(|(hit, _)| hit),
            draft,
        });
    }

    pub fn draft_changed(&self, text: Option<&Text>) -> bool {
        let Some(snapshot) = &self.draft else {
            return false;
        };
        match (snapshot, text.filter(|edit| edit.value != edit.original)) {
            (None, None) => false,
            (Some((target, value)), Some(edit)) => *target != edit.target || *value != edit.value,
            _ => true,
        }
    }

    pub fn advance(&mut self, ctx: &Context) -> Option<Option<(WordHit, usize)>> {
        let mut result = None;
        if let Some(worker) = &self.worker {
            match worker.try_recv() {
                Ok((serial, hit)) => {
                    if serial == self.serial {
                        result = Some(hit);
                    }
                    self.worker = None;
                }
                Err(mpsc::TryRecvError::Disconnected) => self.worker = None,
                Err(mpsc::TryRecvError::Empty) => return None,
            }
        }
        if let Some(search) = self.queued.take() {
            let (send, receive) = mpsc::channel();
            self.worker = Some(receive);
            let ctx = ctx.clone();
            thread::spawn(move || {
                let _ = send.send(search.run());
                ctx.request_repaint();
            });
        }
        result
    }

    #[cfg(test)]
    pub fn take_reply(&mut self) -> WordReply {
        self.worker
            .take()
            .unwrap()
            .recv_timeout(std::time::Duration::from_secs(5))
            .unwrap()
    }

    #[cfg(test)]
    pub fn deliver_reply(&mut self, reply: WordReply) {
        assert!(self.worker.is_none());
        let (send, receive) = mpsc::channel();
        send.send(reply).unwrap();
        self.worker = Some(receive);
    }

    pub fn paint_match(&mut self, ui: &Ui, clip: Rect, rects: impl IntoIterator<Item = Rect>) {
        let painter = ui.painter().with_clip_rect(clip);
        for rect in rects {
            if std::mem::take(&mut self.reveal) && !ui.clip_rect().contains_rect(rect) {
                ui.scroll_to_rect(rect, Some(Align::Center));
            }
            painter.rect_filled(rect, 0.0, FIND_HIGHLIGHT);
        }
    }
}

pub(super) const FIND_HIGHLIGHT: Color32 = Color32::from_rgba_premultiplied(103, 72, 0, 105);

pub(super) fn galley_match_rects(
    galley: &Galley,
    origin: Pos2,
    hit: WordHit,
) -> impl Iterator<Item = Rect> + '_ {
    let mut offset = 0;
    galley.rows.iter().filter_map(move |row| {
        let start = offset;
        offset += row.char_count_including_newline();
        let from = hit.start.saturating_sub(start);
        let to = hit
            .end
            .saturating_sub(start)
            .min(row.char_count_excluding_newline());
        (from < to).then(|| {
            Rect::from_min_max(
                origin + vec2(row.x_offset(from), row.min_y()),
                origin + vec2(row.x_offset(to), row.max_y()),
            )
        })
    })
}

#[cfg(test)]
#[test]
fn docx_find_walks_pages_and_uses_character_offsets_in_the_draft() {
    let pages = Arc::new(vec![
        vec![(10, "한 옛값".into())],
        vec![(20, "Beta".into())],
    ]);
    let first = WordHit {
        page: 1,
        id: 10,
        start: 2,
        end: 6,
    };
    let second = WordHit {
        page: 2,
        id: 20,
        start: 0,
        end: 4,
    };
    let search = |page, after| {
        WordSearch {
            serial: 1,
            pages: pages.clone(),
            page,
            query: "Beta".into(),
            after,
            draft: (page == 1).then(|| (Target { id: 10, cell: None }, "한\nBeta".into())),
        }
        .run()
        .1
    };
    assert_eq!(search(1, None), Some((first, 2)));
    assert_eq!(search(1, Some(first)), Some((second, 2)));
    assert_eq!(search(2, Some(second)), Some((second, 1)));
}
