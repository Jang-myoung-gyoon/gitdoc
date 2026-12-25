//! Recognize a first-key fallback before it escapes as ordinary keyboard input.

pub(super) const TWO_SET_KOREAN: &str = "com.apple.inputmethod.Korean.2SetKorean";

pub(super) fn body_click_contains([left, top, right, bottom]: [f64; 4], [x, y]: [f64; 2]) -> bool {
    left <= x && x < right && top <= y && y < bottom
}

#[derive(Debug, Default)]
pub(super) struct KoreanFirstKey {
    generation: u64,
    attempted: bool,
    callback: Option<Callback>,
}

#[derive(Debug)]
enum Callback {
    AwaitingInsert(Option<char>),
    InsertedJamo,
}

impl KoreanFirstKey {
    pub(super) fn begin(&mut self, characters: &str) -> u64 {
        self.invalidate();
        if !self.attempted {
            let mut chars = characters.chars();
            if let (Some(key), None) = (chars.next(), chars.next()) {
                if is_jamo(key) {
                    self.callback = Some(Callback::AwaitingInsert(Some(key)));
                } else if key.is_ascii_alphabetic() {
                    // Some AppKit input sessions put the Latin key in NSEvent
                    // and supply the compatibility Jamo only in insertText.
                    self.callback = Some(Callback::AwaitingInsert(None));
                }
            }
        }
        self.generation
    }

    pub(super) fn insert(&mut self, text: &str) {
        if let Some(Callback::AwaitingInsert(expected)) = self.callback.take() {
            let mut chars = text.chars();
            if let (Some(jamo), None) = (chars.next(), chars.next()) {
                if !is_jamo(jamo) || expected.is_some_and(|key| key != jamo) {
                    return;
                }
                self.callback = Some(Callback::InsertedJamo);
            }
        }
    }

    pub(super) fn other_callback(&mut self) {
        self.callback = None;
    }

    pub(super) fn finish(&mut self, generation: u64, same_context: bool) -> bool {
        if generation != self.generation {
            return false;
        }
        let matching_insert = matches!(self.callback.take(), Some(Callback::InsertedJamo));
        if matching_insert && same_context {
            self.attempted = true;
            return true;
        }
        false
    }

    // A nested key event invalidates the outer callback batch.
    pub(super) fn invalidate(&mut self) {
        self.generation = self.generation.wrapping_add(1);
        self.callback = None;
    }

    pub(super) fn reset(&mut self) {
        self.invalidate();
        self.attempted = false;
    }
}

fn is_jamo(value: char) -> bool {
    ('\u{3131}'..='\u{3163}').contains(&value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn body_click_scope_uses_the_visible_pixel_bounds() {
        let canvas = [210.0, 150.0, 880.0, 720.0];
        assert!(body_click_contains(canvas, [300.0, 250.0]));
        for outside in [[209.0, 250.0], [300.0, 149.0], [880.0, 250.0], [300.0, 720.0]] {
            assert!(!body_click_contains(canvas, outside));
        }
    }

    #[test]
    fn retries_only_one_matching_first_key_insert() {
        let mut first = KoreanFirstKey::default();
        for retry in [true, false] {
            let r = first.begin("ㄱ");
            first.insert("ㄱ");
            assert_eq!(first.finish(r, true), retry);
        }
        first.reset();
        let r = first.begin("ㄱ");
        first.insert("ㄱ");
        assert!(first.finish(r, true));
    }

    #[test]
    fn leaves_native_preedit_and_other_inserts_alone() {
        for inserts in [&[][..], &["ㅏ"][..], &["ㄱ", "ㄱ"][..], &["ㄱㅏ"][..]] {
            let mut first = KoreanFirstKey::default();
            let r = first.begin("ㄱ");
            for text in inserts {
                first.insert(text);
            }
            assert!(!first.finish(r, true));
        }

        let mut first = KoreanFirstKey::default();
        let r = first.begin("ㄱ");
        first.insert("ㄱ");
        first.other_callback(); // AppKit also supplied marked text.
        assert!(!first.finish(r, true));

        let ascii = first.begin("r");
        first.insert("r");
        assert!(!first.finish(ascii, true));
    }

    #[test]
    fn recognizes_jamo_delivered_only_by_the_insert_callback() {
        let mut first = KoreanFirstKey::default();
        let r = first.begin("r");
        first.insert("ㄱ");
        assert!(first.finish(r, true));

        first.reset();
        let r = first.begin("r");
        first.insert("가");
        assert!(!first.finish(r, true));
    }

    #[test]
    fn changing_context_prevents_replay() {
        let mut first = KoreanFirstKey::default();
        let r = first.begin("ㄱ");
        first.insert("ㄱ");
        assert!(!first.finish(r, false));

        let r = first.begin("ㄱ");
        first.insert("ㄱ");
        let nested = first.begin("ㅏ");
        first.insert("ㅏ");
        assert!(!first.finish(r, true));
        assert!(first.finish(nested, true));
    }
}
