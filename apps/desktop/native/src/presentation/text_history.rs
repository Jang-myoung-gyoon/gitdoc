use eframe::egui::{Event, ImeEvent, Key, text::CCursorRange};
use std::collections::VecDeque;

const MAX_STEPS: usize = 100;
const MAX_DOCUMENT_STEPS: usize = 23;

#[derive(Clone)]
pub(super) struct Snapshot {
    pub value: String,
    pub cursor: CCursorRange,
    pub sizes: Vec<Option<u16>>,
    pub marks: Vec<Option<super::text_marks::Override>>,
    pub typing_marks: super::text_marks::Override,
    pub replacement: Option<[usize; 2]>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Word,
    Separator,
    Separate,
}

struct Step {
    before: Snapshot,
    after: Snapshot,
    kind: Kind,
}

#[derive(Default)]
pub(super) struct History {
    undo: VecDeque<Step>,
    redo: Vec<Step>,
    composition: Option<Snapshot>,
    join_typing: bool,
}

impl History {
    pub fn can_step(&self, redo: bool) -> bool {
        if redo {
            !self.redo.is_empty()
        } else {
            !self.undo.is_empty()
        }
    }

    pub fn step(&mut self, redo: bool) -> Option<Snapshot> {
        self.join_typing = false;
        if redo {
            let step = self.redo.pop()?;
            let snapshot = step.after.clone();
            self.undo.push_back(step);
            Some(snapshot)
        } else {
            let step = self.undo.pop_back()?;
            let snapshot = step.before.clone();
            self.redo.push(step);
            Some(snapshot)
        }
    }

    pub fn composing(&self) -> bool {
        self.composition.is_some()
    }

    pub(super) fn composition(&self) -> Option<&Snapshot> {
        self.composition.as_ref()
    }

    pub(super) fn cancel_composition(&mut self) -> Option<Snapshot> {
        self.composition.take()
    }

    pub fn break_group(&mut self) {
        self.join_typing = false;
    }

    pub fn restore_checkpoint(&mut self, mut previous: Self) {
        if self.undo.is_empty() && self.redo.is_empty() && self.composition.is_none() {
            *self = previous;
            self.break_group();
            return;
        }
        previous.undo.append(&mut self.undo);
        let excess = previous.undo.len().saturating_sub(MAX_STEPS);
        previous.undo.drain(..excess);
        self.undo = previous.undo;
        self.break_group();
    }

    pub fn committed_steps(&self, original: &str) -> Vec<serde_json::Value> {
        let mut steps = self
            .undo
            .iter()
            .skip(self.undo.len().saturating_sub(MAX_DOCUMENT_STEPS))
            .filter(|step| step.before.value != step.after.value
                || step.before.sizes != step.after.sizes || step.before.marks != step.after.marks)
            .peekable();
        if steps
            .peek()
            .is_some_and(|step| step.before.value == original && step.before.sizes.is_empty() && step.before.marks.is_empty())
        {
            steps.next();
        }
        steps.map(|step| {
            let before = &step.before;
            if before.sizes.is_empty() && before.marks.is_empty() {
                serde_json::json!(before.value)
            } else {
                serde_json::json!({"text": before.value, "sizes": super::text_sizes::runs(&before.sizes),
                    "marks": super::text_marks::runs(&before.marks)})
            }
        }).collect()
    }

    pub fn record(&mut self, mut before: Snapshot, after: Snapshot, events: &[Event]) {
        let mut typing = false;
        let mut separate = false;
        for event in events {
            match event {
                Event::Ime(ImeEvent::Preedit(value)) if !value.is_empty() => {
                    self.composition.get_or_insert_with(|| before.clone());
                }
                Event::Ime(ImeEvent::Commit(_)) => {
                    if let Some(original) = self.composition.take() {
                        before = original;
                    }
                    typing = true;
                }
                Event::Ime(ImeEvent::Disabled) => {
                    if let Some(original) = self.composition.take() {
                        before = original;
                    }
                }
                Event::Text(_) => typing = true,
                Event::Paste(_)
                | Event::Cut
                | Event::Key {
                    key: Key::Enter | Key::Backspace | Key::Delete,
                    pressed: true,
                    ..
                } => {
                    separate = true;
                }
                _ => {}
            }
        }
        if self.composing() {
            return;
        }
        if before.value == after.value && before.sizes == after.sizes && before.marks == after.marks {
            if before.cursor != after.cursor {
                self.join_typing = false;
                return;
            }
            if before.typing_marks == after.typing_marks {
                return;
            }
        }
        let kind = if typing && !separate {
            typing_kind(&before, &after)
        } else {
            Kind::Separate
        };
        self.redo.clear();
        if self.join_typing
            && kind != Kind::Separate
            && let Some(step) = self.undo.back_mut()
            && step.kind == kind
            && step.after.cursor == before.cursor
            && step.after.value == before.value
            && step.after.sizes == before.sizes
            && step.after.marks == before.marks
            && step.after.typing_marks == before.typing_marks
        {
            step.after = after;
        } else {
            self.undo.push_back(Step {
                before,
                after,
                kind,
            });
            if self.undo.len() > MAX_STEPS {
                self.undo.pop_front();
            }
        }
        self.join_typing = kind != Kind::Separate;
    }
}

fn typing_kind(before: &Snapshot, after: &Snapshot) -> Kind {
    if !before.cursor.is_empty() || !after.cursor.is_empty() {
        return Kind::Separate;
    }
    let start = before.cursor.primary.index;
    let end = after.cursor.primary.index;
    if end <= start || after.value.chars().count() != before.value.chars().count() + end - start {
        return Kind::Separate;
    }
    let mut inserted = after.value.chars().skip(start).take(end - start);
    if inserted.clone().all(char::is_alphanumeric) {
        Kind::Word
    } else if inserted.all(|ch| !ch.is_alphanumeric() && ch != '\n' && ch != '\r') {
        Kind::Separator
    } else {
        Kind::Separate
    }
}
