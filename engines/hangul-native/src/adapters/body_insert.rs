//! Scalar insertion in a body paragraph with existing in-paragraph breaks.
use rhwp::model::{control::Control, paragraph::Paragraph};

fn ordinary_char(c: char) -> bool {
    !c.is_control()
        && !matches!(
            c,
            '\u{2028}' | '\u{2029}' | '\u{fffc}' | '\u{fffe}' | '\u{ffff}'
        )
}

pub(super) fn preserves_breaks(original: &str, first: usize, last: usize, inserted: &str) -> bool {
    inserted.chars().all(ordinary_char)
        && original.chars().all(|c| c == '\n' || ordinary_char(c))
        && !original.chars().skip(first).take(last - first).any(|c| c == '\n')
}

pub(super) fn has_scalar_addresses(paragraph: &Paragraph) -> bool {
    paragraph.controls.is_empty() && has_contiguous_text(paragraph, 0, 0)
}

pub(super) fn has_paragraph_break_addresses(paragraph: &Paragraph, first_in_section: bool) -> bool {
    if paragraph.controls.is_empty() {
        return has_scalar_addresses(paragraph);
    }
    // Section and column definitions use control code 2 and occupy eight UTF-16
    // slots each. Accept them only before the visible text of the first paragraph.
    first_in_section
        && paragraph.controls.iter().all(|control| {
            matches!(control, Control::SectionDef(_) | Control::ColumnDef(_))
        })
        && has_contiguous_text(paragraph, 8 * paragraph.controls.len() as u32, 1 << 2)
}

fn has_contiguous_text(paragraph: &Paragraph, mut offset: u32, allowed_controls: u32) -> bool {
    // Some controls are absent from text. The HWP header may mark the existing
    // LF (10) and the paragraph terminator (13).
    const LINE_AND_PARAGRAPH_END: u32 = (1 << 10) | (1 << 13);
    paragraph.control_mask & !(LINE_AND_PARAGRAPH_END | allowed_controls) == 0
        && paragraph.field_ranges.is_empty()
        && paragraph.orphan_field_ends.is_empty()
        && paragraph.range_tags.is_empty()
        && paragraph.tab_extended.is_empty()
        && paragraph.title_marks.is_empty()
        && paragraph.markpen_marks.is_empty()
        && paragraph.char_offsets.len() == paragraph.text.chars().count()
        && paragraph
            .text
            .chars()
            .zip(&paragraph.char_offsets)
            .all(|(c, &at)| {
                let expected = offset;
                offset += c.len_utf16() as u32;
                at == expected
            })
        // Also reject slots after the last visible character.
        && paragraph.char_count == offset + 1
}

pub(super) fn character_styles(paragraph: &Paragraph) -> impl Iterator<Item = Option<u32>> + '_ {
    let mut shapes = paragraph.char_shapes.iter().peekable();
    let mut style = shapes.peek().map(|shape| shape.char_shape_id);
    paragraph.char_offsets.iter().map(move |offset| {
        while let Some(shape) = shapes.next_if(|shape| shape.start_pos <= *offset) {
            style = Some(shape.char_shape_id);
        }
        style
    })
}

pub(super) fn preserves_styles(
    paragraph: &Paragraph,
    original: &[Option<u32>],
    first: usize,
    last: usize,
    inserted: usize,
) -> bool {
    if !has_scalar_addresses(paragraph) {
        return false;
    }
    let end = first + inserted;
    let styles = character_styles(paragraph).collect::<Vec<_>>();
    // At a run boundary the engine can inherit either surviving neighbor's style.
    end <= styles.len()
        && styles[..first].iter().eq(&original[..first])
        && styles[end..].iter().eq(&original[last..])
        && styles[first..end]
            .iter()
            .all(|style| first.checked_sub(1).and_then(|at| original.get(at)) == Some(style)
                || original.get(last) == Some(style))
}

#[cfg(test)]
mod tests {
    use super::*;
    use rhwp::model::paragraph::CharShapeRef;

    #[test]
    fn edits_can_touch_both_sides_but_cannot_replace_a_break() {
        let original = "가B1\n다E2";
        assert!(preserves_breaks(original, 1, 1, "X"));
        assert!(preserves_breaks(original, 5, 5, "한"));
        assert!(preserves_breaks(original, 3, 3, ""));
        assert!(preserves_breaks(original, 3, 3, "X"));
        assert!(preserves_breaks(original, 4, 4, "X"));
        assert!(preserves_breaks(original, 1, 3, "X"));
        assert!(!preserves_breaks(original, 2, 5, "X"));
        assert!(!preserves_breaks("가B\t1\n다E2", 1, 1, "X"));
        for control in ['\n', '\t', '\r', '\u{2028}', '\u{2029}', '\u{fffc}'] {
            assert!(!preserves_breaks(original, 1, 1, &control.to_string()));
        }
    }

    #[test]
    fn text_with_a_hidden_utf16_slot_has_no_scalar_address() {
        let mut paragraph = Paragraph {
            text: "가😀\nX".into(),
            char_offsets: vec![0, 1, 3, 4],
            char_count: 6,
            control_mask: 1 << 10,
            ..Default::default()
        };
        assert!(has_scalar_addresses(&paragraph));
        paragraph.char_count += 8;
        assert!(!has_scalar_addresses(&paragraph));
        paragraph.char_count -= 8;
        paragraph.control_mask |= 1 << 11;
        assert!(!has_scalar_addresses(&paragraph));
        paragraph.control_mask = 1 << 10;
        paragraph.char_offsets[3] += 8;
        assert!(!has_scalar_addresses(&paragraph));
    }

    #[test]
    fn breaks_and_existing_glyphs_keep_their_styles() {
        let mut after = Paragraph {
            text: "가Xb\n다".into(),
            char_count: 6,
            char_offsets: vec![0, 1, 2, 3, 4],
            char_shapes: vec![
                CharShapeRef {
                    start_pos: 0,
                    char_shape_id: 1,
                },
                CharShapeRef {
                    start_pos: 2,
                    char_shape_id: 2,
                },
                CharShapeRef {
                    start_pos: 4,
                    char_shape_id: 3,
                },
            ],
            ..Default::default()
        };
        let original = [Some(1), Some(2), Some(2), Some(3)];
        assert!(preserves_styles(&after, &original, 1, 1, 1));
        after.char_shapes[2].start_pos = 3;
        assert!(!preserves_styles(&after, &original, 1, 1, 1));
    }
}
