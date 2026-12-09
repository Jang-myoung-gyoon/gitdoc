//! Keeps the operating system input method in step with the editor's IME session.
//!
//! winit turns the IME off by clearing only its own marked text. The macOS input
//! source keeps the abandoned composition, so after Undo or refocus 2-Set Korean can
//! deliver the next jamo as separate characters (ㄱㅏ instead of 가) until the user
//! switches input sources. Whenever GitDoc ends an IME session or rewrites the text
//! under the caret, the OS composition is discarded so the next keystroke starts a
//! fresh syllable.

use eframe::egui::{Context, Id};

const STATE: &str = "gitdoc-ime-reset";

/// IME state of one frame: whether the editor asked the OS for an input method,
/// and whether the editor rewrote its buffer (Undo/Redo, cancelled composition).
#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub(crate) struct Session {
    allowed: bool,
    requested: bool,
}

impl Session {
    /// Advances to the next frame and reports whether the OS composition must be dropped.
    pub(crate) fn advance(&mut self, allowed: bool) -> bool {
        let discard = std::mem::take(&mut self.requested) || self.allowed && !allowed;
        self.allowed = allowed;
        discard
    }
}

fn id() -> Id {
    Id::new(STATE)
}

/// Asks for the OS composition to be discarded at the end of this frame.
pub(crate) fn request(ctx: &Context) {
    ctx.data_mut(|data| data.get_temp_mut_or_default::<Session>(id()).requested = true);
}

/// Call once at the end of each frame, after every widget has published its IME output.
pub(crate) fn finish_frame(ctx: &Context) {
    let allowed = ctx.output(|output| output.ime.is_some());
    let discard = ctx.data_mut(|data| data.get_temp_mut_or_default::<Session>(id()).advance(allowed));
    if discard {
        discard_marked_text();
    }
}

#[cfg(target_os = "macos")]
#[allow(unused_unsafe)]
fn discard_marked_text() {
    use objc2::MainThreadMarker;
    use objc2_app_kit::NSTextInputContext;
    // eframe runs `update` on the main thread; elsewhere there is no input context to reset.
    let Some(main) = MainThreadMarker::new() else { return };
    // SAFETY: both messages are sent on the main thread to AppKit's own input context
    // and take no arguments. Newer objc2-app-kit releases mark them safe.
    unsafe {
        if let Some(context) = NSTextInputContext::currentInputContext(main) {
            context.discardMarkedText();
        }
    }
}

#[cfg(not(target_os = "macos"))]
fn discard_marked_text() {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ending_an_ime_session_discards_the_os_composition_once() {
        let mut session = Session::default();
        assert!(!session.advance(false), "never enabled");
        assert!(!session.advance(true), "enabling keeps the composition");
        assert!(!session.advance(true), "an ongoing session is untouched");
        assert!(session.advance(false), "winit only clears its own marked text");
        assert!(!session.advance(false), "discard once per session end");
        assert!(!session.advance(true), "refocus starts from a clean input method");
    }

    #[test]
    fn rewriting_the_buffer_discards_the_os_composition_while_focused() {
        let ctx = Context::default();
        let mut discarded = Vec::new();
        for (allowed, rewrite) in [(true, false), (true, true), (true, false)] {
            let _ = ctx.run(Default::default(), |ctx| {
                if allowed {
                    ctx.output_mut(|output| output.ime = Some(eframe::egui::output::IMEOutput {
                        rect: eframe::egui::Rect::NOTHING,
                        cursor_rect: eframe::egui::Rect::NOTHING,
                    }));
                }
                if rewrite {
                    request(ctx);
                }
                let mut probe = ctx.data_mut(|data| *data.get_temp_mut_or_default::<Session>(id()));
                discarded.push(probe.advance(ctx.output(|output| output.ime.is_some())));
                finish_frame(ctx);
            });
        }
        assert_eq!(discarded, [false, true, false]);
    }
}
