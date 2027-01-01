//! Keeps the operating system input method in step with the editor's IME session.
//!
//! winit turns the IME off by clearing only its own marked text. The macOS input
//! source keeps the abandoned composition, so after Undo or refocus 2-Set Korean can
//! deliver the next jamo as separate characters (ㄱㅏ instead of 가) until the user
//! switches input sources. Whenever GitDoc rewrites the text under the caret (Undo or
//! Redo), or an IME session ends while the input method still shows marked text, the
//! OS composition is discarded so the next keystroke starts a fresh syllable.
//!
//! A composition that the input method or winit ends while the editor keeps the IME
//! on is not discarded. winit can send a bare `Disabled` in the middle of the first
//! syllable after it records the input source, while the input method is still
//! composing; a discard then would commit ㄱ alone before k arrives.
//!
//! An IME session that ends without marked text has nothing to discard. Body caret
//! clicks in Hangul documents keep the IME on (see `keep_ime_through_caret_click`),
//! but other pointer-owned frames, such as table cell clicks, can still turn it off
//! briefly. `discardMarkedText` reaches the out-of-process input method
//! asynchronously, so a needless discard can land after the next key has already
//! started a syllable and split it (ㄱ is committed alone and ㅏ starts a new one).

use eframe::egui::{Context, Event, Id, ImeEvent};

const STATE: &str = "gitdoc-ime-reset";

/// IME state of one frame: whether the editor asked the OS for an input method,
/// whether the input method reported live marked text, and whether the editor
/// rewrote its buffer (Undo/Redo).
#[derive(Clone, Copy, Default, Debug, PartialEq, Eq)]
pub(crate) struct Session {
    allowed: bool,
    requested: bool,
    marked: bool,
}

impl Session {
    /// Follows the marked text the OS input method reported this frame.
    pub(crate) fn follow(&mut self, marked: Option<bool>) {
        if let Some(marked) = marked {
            self.marked = marked;
        }
    }

    /// Advances to the next frame and reports whether the OS composition must be dropped.
    pub(crate) fn advance(&mut self, allowed: bool) -> bool {
        let abandoned = self.allowed && !allowed && self.marked;
        let discard = std::mem::take(&mut self.requested) || abandoned;
        self.allowed = allowed;
        if discard {
            self.marked = false;
        }
        discard
    }
}

/// Marked-text state after `events`, or `None` if they do not change it.
fn marked_after(events: &[Event]) -> Option<bool> {
    events.iter().fold(None, |marked, event| match event {
        Event::Ime(ImeEvent::Preedit(text)) => Some(!text.is_empty()),
        Event::Ime(ImeEvent::Commit(_) | ImeEvent::Disabled) => Some(false),
        _ => marked,
    })
}

fn id() -> Id {
    Id::new(STATE)
}

/// Asks for the OS composition to be discarded at the end of this frame.
pub(crate) fn request(ctx: &Context) {
    ctx.data_mut(|data| data.get_temp_mut_or_default::<Session>(id()).requested = true);
}

/// Whether a discard has been requested for the end of the current frame.
#[cfg(test)]
pub(crate) fn requested(ctx: &Context) -> bool {
    ctx.data(|data| data.get_temp::<Session>(id()).is_some_and(|session| session.requested))
}

#[cfg(target_os = "macos")]
fn hangul_body_id() -> Id {
    Id::new("gitdoc-hangul-native-body-ime")
}

#[cfg(target_os = "macos")]
fn hangul_click_id() -> Id {
    Id::new("gitdoc-hangul-body-click-area")
}

/// Remembers the visible canvas for a native press that precedes the next egui pass.
#[cfg(target_os = "macos")]
pub(crate) fn register_hangul_body_click_area(ui: &eframe::egui::Ui, canvas: eframe::egui::Rect) {
    let rect = canvas.intersect(ui.clip_rect());
    if rect.is_positive() {
        let ctx = ui.ctx();
        let pass = ctx.cumulative_pass_nr();
        let transform = ctx.layer_transform_to_global(ui.layer_id()).unwrap_or_default();
        let rect = transform * rect;
        ctx.data_mut(|data| {
            use eframe::egui::{LayerId, Rect};
            let regions = data.get_temp_mut_or_insert_with::<(u64, Vec<(LayerId, Rect)>)>(
                hangul_click_id(), || (pass, Vec::new()),
            );
            if regions.0 != pass {
                regions.0 = pass;
                regions.1.clear();
            }
            regions.1.push((ui.layer_id(), rect));
        });
    }
}

#[cfg(target_os = "macos")]
fn update_hangul_body_click_area(ctx: &Context) -> bool {
    use eframe::egui::{LayerId, Rect};

    let regions: Option<(u64, Vec<(LayerId, Rect)>)> =
        ctx.data_mut(|data| data.remove_temp(hangul_click_id()));
    let scale = f64::from(ctx.pixels_per_point());
    let areas = regions
        .filter(|(pass, _)| *pass == ctx.cumulative_pass_nr()
            && ctx.input(|input| input.focused) && !eframe::egui::Popup::is_any_open(ctx))
        .into_iter().flat_map(|(_, regions)| regions)
        .filter(|(layer, _)| ctx.memory(|memory| memory.allows_interaction(*layer)))
        .map(|(_, rect)| {
            [rect.left(), rect.top(), rect.right(), rect.bottom()].map(|point| f64::from(point) * scale)
        }).collect();
    winit::platform::macos::update_korean_body_click_areas(areas)
}

/// Allows the macOS backend to retry the first key in an HWP/HWPX or Rust DOCX body.
#[cfg(target_os = "macos")]
pub(crate) fn accept_hangul_body_input(ctx: &Context) {
    let pass = ctx.cumulative_pass_nr();
    ctx.data_mut(|data| data.insert_temp(hangul_body_id(), pass));
}

#[cfg(target_os = "macos")]
pub(crate) fn hangul_body_accepts_input(ctx: &Context) -> bool {
    ctx.input(|input| input.focused)
        && ctx.data(|data| data.get_temp(hangul_body_id())) == Some(ctx.cumulative_pass_nr())
}

/// Call once at the end of each frame, after every widget has published its IME output.
pub(crate) fn finish_frame(ctx: &Context) {
    let allowed = ctx.output(|output| output.ime.is_some());
    #[cfg(target_os = "macos")]
    let early_click = {
        let early_click = update_hangul_body_click_area(ctx);
        winit::platform::macos::set_korean_first_key_retry(allowed && hangul_body_accepts_input(ctx));
        if early_click && !allowed {
            // egui-winit last saw IME off, so it won't send a redundant disable.
            ctx.send_viewport_cmd(eframe::egui::ViewportCommand::IMEAllowed(false));
        }
        early_click
    };
    #[cfg(not(target_os = "macos"))]
    let early_click = false;
    // Raw events still hold IME input that widgets consumed or deferred this frame.
    let marked = ctx.input(|input| marked_after(&input.raw.events));
    let discard = ctx.data_mut(|data| {
        let session = data.get_temp_mut_or_default::<Session>(id());
        session.follow(marked);
        session.allowed |= early_click;
        session.advance(allowed)
    });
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
    use eframe::egui::RawInput;

    fn preedit(text: &str) -> Event {
        Event::Ime(ImeEvent::Preedit(text.into()))
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn hangul_first_key_retry_requires_the_current_focused_body() {
        let ctx = Context::default();
        let _ = ctx.run(RawInput::default(), |ctx| {
            assert!(!hangul_body_accepts_input(ctx));
            accept_hangul_body_input(ctx);
            assert!(hangul_body_accepts_input(ctx));
        });
        let _ = ctx.run(RawInput::default(), |ctx| {
            assert!(!hangul_body_accepts_input(ctx));
        });
        let _ = ctx.run(RawInput { focused: false, ..Default::default() }, |ctx| {
            accept_hangul_body_input(ctx);
            assert!(!hangul_body_accepts_input(ctx));
        });
    }

    #[test]
    fn ending_an_ime_session_discards_an_abandoned_composition_once() {
        let mut session = Session::default();
        assert!(!session.advance(false), "never enabled");
        assert!(!session.advance(true), "enabling keeps the composition");
        session.follow(marked_after(&[Event::Ime(ImeEvent::Enabled), preedit("ㄱ")]));
        assert!(!session.advance(true), "an ongoing session is untouched");
        assert!(session.advance(false), "winit only clears its own marked text");
        session.follow(marked_after(&[Event::Ime(ImeEvent::Disabled)]));
        assert!(!session.advance(false), "discard once per session end");
        assert!(!session.advance(true), "refocus starts from a clean input method");
    }

    #[test]
    fn first_click_into_a_document_keeps_the_next_syllable_whole() {
        // The editor focuses its caret, a click turns the IME off while the pointer
        // places the caret, and the IME comes back before the first key. No marked
        // text exists, so the input method must not get a late discard that would
        // split the hardware r then k into ㄱ and ㅏ.
        let mut session = Session::default();
        let mut discarded = Vec::new();
        for (allowed, events) in [
            (true, vec![]),
            (false, vec![]),
            (false, vec![]),
            (true, vec![]),
            (true, vec![Event::Ime(ImeEvent::Enabled), preedit("ㄱ")]),
            (true, vec![preedit("가")]),
            (true, vec![preedit(""), Event::Ime(ImeEvent::Commit("가".into())),
                        Event::Ime(ImeEvent::Disabled)]),
            (false, vec![]),
        ] {
            session.follow(marked_after(&events));
            discarded.push(session.advance(allowed));
        }
        assert_eq!(discarded, [false; 8]);
    }

    #[test]
    fn marked_text_follows_the_last_ime_event_of_the_frame() {
        assert_eq!(marked_after(&[]), None);
        assert_eq!(marked_after(&[Event::Ime(ImeEvent::Enabled)]), None);
        assert_eq!(marked_after(&[preedit("ㄱ")]), Some(true));
        assert_eq!(marked_after(&[preedit("ㄱ"), preedit("")]), Some(false));
        assert_eq!(marked_after(&[Event::Ime(ImeEvent::Commit("가".into())), preedit("ㄴ")]), Some(true));
        assert_eq!(marked_after(&[preedit("가"), Event::Ime(ImeEvent::Disabled)]), Some(false));
    }

    #[test]
    fn frames_discard_only_rewrites_and_abandoned_compositions() {
        let ctx = Context::default();
        let mut discarded = Vec::new();
        for (allowed, rewrite, events) in [
            (true, false, vec![]),
            (true, true, vec![]),
            (true, false, vec![]),
            (false, false, vec![]),
            (true, false, vec![Event::Ime(ImeEvent::Enabled), preedit("ㄱ")]),
            (false, false, vec![]),
            (false, false, vec![Event::Ime(ImeEvent::Disabled)]),
        ] {
            let input = RawInput { events, ..Default::default() };
            let _ = ctx.run(input, |ctx| {
                if allowed {
                    ctx.output_mut(|output| output.ime = Some(eframe::egui::output::IMEOutput {
                        rect: eframe::egui::Rect::NOTHING,
                        cursor_rect: eframe::egui::Rect::NOTHING,
                    }));
                }
                if rewrite {
                    request(ctx);
                }
                let marked = ctx.input(|input| marked_after(&input.raw.events));
                let mut probe = ctx.data_mut(|data| *data.get_temp_mut_or_default::<Session>(id()));
                probe.follow(marked);
                discarded.push(probe.advance(ctx.output(|output| output.ime.is_some())));
                finish_frame(ctx);
            });
        }
        assert_eq!(discarded, [false, true, false, false, false, true, false]);
    }
}
