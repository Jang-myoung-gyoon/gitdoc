//! Recognize a first-key fallback before it escapes as ordinary keyboard input.

pub(super) const TWO_SET_KOREAN: &str = "com.apple.inputmethod.Korean.2SetKorean";

#[derive(Debug, Default)]
pub(super) struct KoreanFirstKey {
    generation: u64,
    attempted: bool,
    callback: Option<Callback>,
}

#[derive(Debug)]
enum Callback {
    AwaitingInsert(char),
    InsertedJamo,
}

impl KoreanFirstKey {
    pub(super) fn begin(&mut self, characters: &str) -> u64 {
        self.invalidate();
        if !self.attempted {
            let mut chars = characters.chars();
            if let (Some(jamo @ '\u{3131}'..='\u{3163}'), None) = (chars.next(), chars.next()) {
                self.callback = Some(Callback::AwaitingInsert(jamo));
            }
        }
        self.generation
    }

    pub(super) fn insert(&mut self, text: &str) {
        if let Some(Callback::AwaitingInsert(jamo)) = self.callback.take() {
            if text.chars().eq([jamo]) {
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

#[cfg(test)]
mod tests {
    use super::*;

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
