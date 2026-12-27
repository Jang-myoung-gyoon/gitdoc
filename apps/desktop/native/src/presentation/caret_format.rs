//! Read-only character format for the top toolbar.
//!
//! With a collapsed caret the toolbar shows the format of the real character
//! just before the caret in the same editing unit (paragraph or cell). At the
//! start of a unit it shows that unit's own input format, never a value left
//! over from another paragraph, cell or document. Looking up the format only
//! reads editor state: it does not touch the draft, the selection or the undo
//! history, and it never asks the bridge to render a page.

use super::Editor;
use crate::editor_fonts::{Span, style_offsets};
use eframe::egui::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Basis {
    /// The character before a collapsed caret.
    Previous,
    /// A caret at the start of its paragraph or cell.
    UnitStart,
    /// A selected range.
    Range,
}

/// `None` means the selected range mixes several values.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct CaretFormat {
    pub basis: Basis,
    pub font: Option<Option<String>>,
    pub size: Option<i32>,
    /// The inner `None` is the automatic (document default) color.
    pub color: Option<Option<[u8; 3]>>,
}

#[derive(Clone, Debug, PartialEq)]
struct Style {
    font: Option<String>,
    size: i32,
    color: Option<[u8; 3]>,
}

fn is_break(character: char) -> bool {
    matches!(character, '\n' | '\r' | '\u{000b}' | '\u{2028}' | '\u{2029}')
}

/// The index of the character whose format the caret shows, or `None` at the
/// start of the editing unit. Line breaks are skipped so a caret at the start
/// of a wrapped or soft-broken line reads the last glyph of the line above.
pub(super) fn previous_character(value: &str, caret: usize) -> Option<usize> {
    value
        .chars()
        .take(caret)
        .enumerate()
        .filter(|(_, character)| !is_break(*character))
        .map(|(index, _)| index)
        .last()
}

impl Editor {
    pub(super) fn caret_format(&self, ctx: &Context) -> Option<CaretFormat> {
        let target = self.selected?;
        let object = self.objects.iter().find(|item| item.target == target)?;
        object.text.as_ref()?;
        let draft = self.text.as_ref().filter(|edit| edit.target == target);
        let (reference, value, sizes, typing_size): (&str, &str, &[Option<u16>], Option<u16>) =
            if let Some(cell) = &self.inline_cell {
            let (original, value) = cell.texts();
            (original, value, &[], None)
        } else if let Some(edit) = draft {
            (edit.original.as_str(), edit.value.as_str(), edit.sizes.as_slice(), edit.typing_size)
        } else {
            (object.font_reference.as_str(), object.font_reference.as_str(), &[], None)
        };
        // Cell drafts use the object's spans only when they describe the same text.
        let spans: &[Span] = if reference == object.font_reference { &object.fonts } else { &[] };
        let names: &[(usize, String)] =
            if reference == object.font_reference { &object.font_names } else { &[] };
        let word_sizes_match = reference == object.font_reference;
        let source = style_offsets(reference, value);
        let length = value.chars().count();
        let [first, last] = self
            .selection(ctx)
            .unwrap_or([0, 0])
            .map(|index| index.min(length));
        let style = |index: usize| {
            let at = source(index);
            // Spans start at offset 0; the first span also covers an empty unit.
            let span = spans
                .partition_point(|span| span.0 <= at)
                .checked_sub(1)
                .and_then(|prior| spans.get(prior))
                .or_else(|| spans.first());
            let font = names
                .iter()
                .rev()
                .find(|(offset, _)| *offset <= at)
                .map(|(_, name)| name.as_str())
                .filter(|name| !name.is_empty())
                .or_else(|| {
                    span.map(|span| self.typefaces.label(&span.1)).filter(|name| !name.is_empty())
                })
                .map(str::to_owned);
            let size = sizes
                .get(index)
                .copied()
                .flatten()
                .map(i32::from)
                .or_else(|| object.word_character_size(at).filter(|_| word_sizes_match)
                    .map(|size| size.round() as i32))
                .or_else(|| span.map(|span| span.2).filter(|size| size.is_finite() && *size > 0.0)
                    .map(|size| size.round() as i32))
                .unwrap_or_else(|| object.size.round() as i32);
            // Without spans (for example a new blank paragraph) the unit's own
            // declared font and size are the explicit defaults.
            Style { font, size, color: span.and_then(|span| span.3) }
        };
        if first < last {
            let characters: Vec<char> = value.chars().collect();
            let mut styles = (first..last)
                .filter(|index| characters.get(*index).is_some_and(|c| !is_break(*c)))
                .map(&style);
            let start = styles.next().unwrap_or_else(|| style(first));
            let (mut font, mut size, mut color) =
                (Some(start.font.clone()), Some(start.size), Some(start.color));
            for next in styles {
                if font.as_ref().is_some_and(|font| *font != next.font) { font = None; }
                if size.is_some_and(|size| size != next.size) { size = None; }
                if color.is_some_and(|color| color != next.color) { color = None; }
            }
            return Some(CaretFormat { basis: Basis::Range, font, size, color });
        }
        let (basis, mut shown) = match previous_character(value, first) {
            Some(index) => (Basis::Previous, style(index)),
            // The first character carries the paragraph's input format. An
            // empty unit falls back to its own declared format or defaults.
            None => (Basis::UnitStart, style(0)),
        };
        // A size chosen at the caret applies to the next typed character.
        if let Some(size) = typing_size {
            shown.size = i32::from(size);
        }
        Some(CaretFormat {
            basis,
            font: Some(shown.font),
            size: Some(shown.size),
            color: Some(shown.color),
        })
    }

    /// Draws the read-only format of the caret position in the ribbon.
    pub(super) fn caret_format_indicator(&self, ui: &mut Ui) {
        let format = self.caret_format(ui.ctx());
        let key = self.mark_location(ui.ctx());
        ui.ctx().data_mut(|data| data.insert_temp(shown_id(self.session), key));
        let text_color = ui.visuals().text_color();
        let mut job = text::LayoutJob::default();
        let font_id = TextStyle::Button.resolve(ui.style());
        let plain = TextFormat { font_id: font_id.clone(), color: text_color, ..Default::default() };
        let Some(format) = format else {
            job.append("서식 —", 0.0, plain);
            ui.add_sized([210.0, ui.spacing().interact_size.y], Label::new(job).truncate())
                .on_hover_text("본문 글자에 커서를 놓으면 서식이 표시됩니다.");
            return;
        };
        let font = match &format.font {
            Some(Some(name)) => name.clone(),
            Some(None) => "기본 글꼴".to_owned(),
            None => "글꼴 혼합".to_owned(),
        };
        let size = format.size.map_or("크기 혼합".to_owned(), |size| format!("{size} pt"));
        job.append(&format!("{font} · {size} · "), 0.0, plain.clone());
        let (swatch, color) = match format.color {
            Some(Some([r, g, b])) => (Color32::from_rgb(r, g, b), format!("#{r:02X}{g:02X}{b:02X}")),
            Some(None) => (text_color, "자동".to_owned()),
            None => (ui.visuals().weak_text_color(), "색 혼합".to_owned()),
        };
        job.append("■", 0.0, TextFormat { font_id, color: swatch, ..Default::default() });
        job.append(&format!(" {color}"), 0.0, plain);
        let basis = match format.basis {
            Basis::Previous => "커서 바로 앞 글자의 서식",
            Basis::UnitStart => "문단·셀 시작: 이 편집 단위의 입력 서식",
            Basis::Range => "선택 범위의 서식",
        };
        ui.add_sized([210.0, ui.spacing().interact_size.y], Label::new(job).truncate())
            .on_hover_text(format!("{basis} · 글꼴 {font} · 크기 {size} · 글자색 {color}"));
    }

    /// Caret moves change no draft state, so the ribbon drawn above the page in
    /// the same frame can lag one frame behind. Ask egui for one more paint
    /// (not a page render) when the caret moved after the ribbon was drawn.
    pub(super) fn refresh_caret_format(&self, ctx: &Context) {
        // Take the key so a hidden or collapsed ribbon never keeps repainting.
        let shown = ctx.data_mut(|data| data.remove_temp::<ShownKey>(shown_id(self.session)));
        if shown.is_some_and(|shown| shown != self.mark_location(ctx)) {
            ctx.request_repaint();
        }
    }

    /// The color the "글자색" control shows: the caret character's color when
    /// it is known, otherwise the last color chosen in this editor.
    pub(super) fn caret_text_color(&self, ctx: &Context, fallback: Color32) -> Color32 {
        match self.caret_format(ctx).and_then(|format| format.color) {
            Some(Some([r, g, b])) => Color32::from_rgb(r, g, b),
            Some(None) => ctx.style().visuals.text_color(),
            None => fallback,
        }
    }
}

type ShownKey = Option<super::text_marks::Location>;

fn shown_id(session: Id) -> Id {
    session.with("caret-format-shown")
}

#[cfg(test)]
mod tests {
    use super::super::{Editor, Format, Object};
    use super::{Basis, CaretFormat, previous_character};
    use eframe::egui::{Context, Id, text};
    use serde_json::json;

    fn editor() -> Editor {
        let mut editor = Editor::new(1, Id::new("caret-format"), Format::Hangul, "HWPX".into());
        editor.waiting = false;
        for item in [
            // 한글 바탕 10pt 검정 | 영문 Arial 14pt 빨강 | 숫자 Courier 8pt 자동
            json!({"id": 1, "box": [0.1, 0.1, 0.9, 0.2], "text": "가나AB12", "size": 10,
                   "fonts": [[0, "Batang", 10, [0, 0, 0]], [2, "Arial", 14, [255, 0, 0]],
                             [4, "Courier", 8, null]]}),
            json!({"id": 2, "box": [0.1, 0.3, 0.9, 0.4], "text": "", "size": 11}),
            json!({"id": 3, "box": [0.1, 0.5, 0.9, 0.6], "text": "AB\u{000b}CD", "size": 9,
                   "fonts": [[0, "Arial", 9, null], [3, "Georgia", 20, [0, 0, 255]]]}),
        ] {
            editor.objects.push(Object::read(&item).unwrap());
        }
        editor
    }

    fn at(editor: &mut Editor, id: u64, range: [usize; 2]) -> CaretFormat {
        let target = editor.objects.iter().find(|item| item.target.id == id).unwrap().target;
        if editor.text.as_ref().is_none_or(|edit| edit.target != target) {
            editor.start_text(target, Some(range[1]));
        }
        editor.text.as_mut().unwrap().rendered_range = Some(text::CCursorRange::two(
            text::CCursor::new(range[0]), text::CCursor::new(range[1]),
        ));
        editor.caret_format(&Context::default()).unwrap()
    }

    fn shown(format: &CaretFormat) -> (Basis, Option<&str>, i32, Option<[u8; 3]>) {
        (format.basis, format.font.as_ref().unwrap().as_deref(), format.size.unwrap(),
         format.color.unwrap())
    }

    #[test]
    fn doc_size_display_uses_declared_points_across_a_render_change() {
        let mut editor = Editor::new(1, Id::new("doc-declared-size"), Format::Word, "DOC".into());
        for rendered in [15, 14] {
            editor.objects = vec![Object::read(&json!({
                "id": 1, "box": [0.1, 0.1, 0.9, 0.2], "text": "가A나",
                "fonts": [[0, "NanumMyeongjo", rendered, null]],
                "word_character_sizes": [[0, 12], [1, 14], [2, 16]]
            })).unwrap()];
            assert_eq!(at(&mut editor, 1, [1, 2]).size, Some(14));
            assert_eq!(editor.current_text_size(&Context::default()), 14);
            assert_eq!(at(&mut editor, 1, [3, 3]).size, Some(16));
        }
    }

    #[test]
    fn collapsed_caret_reads_the_character_before_it_in_the_same_unit() {
        let mut editor = editor();
        let ctx = Context::default();
        assert_eq!(shown(&at(&mut editor, 1, [0, 0])), (Basis::UnitStart, Some("Batang"), 10, Some([0, 0, 0])));
        // A format boundary shows the character before the caret.
        assert_eq!(shown(&at(&mut editor, 1, [2, 2])), (Basis::Previous, Some("Batang"), 10, Some([0, 0, 0])));
        assert_eq!(shown(&at(&mut editor, 1, [3, 3])), (Basis::Previous, Some("Arial"), 14, Some([255, 0, 0])));
        assert_eq!(shown(&at(&mut editor, 1, [6, 6])), (Basis::Previous, Some("Courier"), 8, None));
        assert_eq!(editor.current_text_size(&ctx), 8);
        // Typed text inherits the character before it, like the draft renderer.
        editor.text.as_mut().unwrap().value = "가나AXB12".into();
        assert_eq!(shown(&at(&mut editor, 1, [4, 4])), (Basis::Previous, Some("Arial"), 14, Some([255, 0, 0])));
        // A size chosen at the caret is the explicit format of the next character.
        editor.text.as_mut().unwrap().typing_size = Some(30);
        assert_eq!(at(&mut editor, 1, [4, 4]).size, Some(30));
        assert_eq!(editor.current_text_size(&ctx), 30);
    }

    #[test]
    fn unit_start_never_borrows_the_previous_unit_and_line_breaks_keep_the_glyph() {
        let mut editor = editor();
        at(&mut editor, 1, [6, 6]);
        let blank = at(&mut editor, 2, [0, 0]);
        assert_eq!(shown(&blank), (Basis::UnitStart, None, 11, None));
        assert_eq!(editor.current_text_size(&Context::default()), 11);
        // After a soft line break the caret still reads the last glyph above.
        assert_eq!(shown(&at(&mut editor, 3, [3, 3])), (Basis::Previous, Some("Arial"), 9, None));
        assert_eq!(shown(&at(&mut editor, 3, [4, 4])), (Basis::Previous, Some("Georgia"), 20, Some([0, 0, 255])));
    }

    #[test]
    fn ranges_report_common_values_and_mark_mixed_ones() {
        let mut editor = editor();
        let mixed = at(&mut editor, 1, [1, 3]);
        assert_eq!((mixed.basis, mixed.font, mixed.size, mixed.color), (Basis::Range, None, None, None));
        assert_eq!(shown(&at(&mut editor, 1, [2, 4])), (Basis::Range, Some("Arial"), 14, Some([255, 0, 0])));
        // Reading the format leaves the draft and its history untouched.
        let edit = editor.text.as_ref().unwrap();
        assert_eq!(edit.value, edit.original);
        assert!(!edit.changed());
    }

    #[test]
    fn previous_character_skips_line_breaks_and_stops_at_the_unit_start() {
        assert_eq!(previous_character("가A1", 0), None);
        assert_eq!(previous_character("가A1", 1), Some(0));
        assert_eq!(previous_character("가A1", 3), Some(2));
        assert_eq!(previous_character("ab\ncd", 3), Some(1));
        assert_eq!(previous_character("\n\nx", 2), None);
        // A combining mark belongs to the glyph before it.
        assert_eq!(previous_character("e\u{301}x", 2), Some(1));
        // Decomposed Hangul jamo are separate characters of one syllable.
        assert_eq!(previous_character("\u{1112}\u{1161}\u{11ab}", 3), Some(2));
    }
}
