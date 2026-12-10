use eframe::egui::*;
use serde::Deserialize;
use serde_json::{Value, json};
use std::ops::Range;

#[derive(Deserialize)]
struct Target {
    index: usize,
    text: String,
    #[serde(rename = "box")]
    bounds: [f32; 4],
    paragraph_index: Option<usize>,
    paragraph_text: Option<String>,
    fill_color: Option<String>,
    char_boxes: Option<Vec<[f32; 4]>>,
}

impl Target {
    fn original(&self, paragraph: bool) -> &str {
        if paragraph && let Some(text) = &self.paragraph_text {
            return text;
        }
        &self.text
    }

    fn recolor_boxes(&self) -> Option<&[[f32; 4]]> {
        let boxes = self.char_boxes.as_deref()?;
        parse_hex_color(self.fill_color.as_deref()?)?;
        if self.text.is_empty()
            || !self.text.is_ascii()
            || self.text.len() != boxes.len()
            || boxes.iter().any(|&[left, top, right, bottom]| {
                !(0.0 <= left
                    && left < right
                    && right <= 1.0
                    && 0.0 <= top
                    && top < bottom
                    && bottom <= 1.0)
            })
        {
            return None;
        }
        Some(boxes)
    }
}

#[derive(Default)]
pub struct PdfTextEditor {
    targets: Vec<Target>,
    loaded: bool,
    selected: Option<usize>,
    paragraph: bool,
    replacement: String,
    recolor: bool,
    color: String,
    drag_origin: Option<Pos2>,
    range: Option<Range<usize>>,
}

impl PdfTextEditor {
    pub fn load(&mut self, value: Value) {
        self.targets = serde_json::from_value(value).unwrap_or_default();
        self.selected = None;
        self.clear_range();
        self.loaded = true;
    }

    fn clear_range(&mut self) {
        self.drag_origin = None;
        self.range = None;
    }

    fn select(&mut self, index: usize) {
        if self.selected != Some(index) {
            self.clear_range();
            let target = &self.targets[index];
            let previous_paragraph = self.selected.and_then(|i| self.targets[i].paragraph_index);
            self.selected = Some(index);
            self.color = target.fill_color.clone().unwrap_or_default();
            self.paragraph &= target.paragraph_index.is_some();
            if !self.paragraph || previous_paragraph != target.paragraph_index {
                self.replacement = target.original(self.paragraph).into();
            }
        }
    }

    fn select_range(&mut self, image: &Response) {
        let primary = PointerButton::Primary;
        let dragging = image.dragged_by(primary);
        let released = image.drag_stopped_by(primary);
        if image.drag_started_by(primary) {
            self.clear_range();
            if let (Some(position), Some(delta)) =
                (image.interact_pointer_pos(), image.total_drag_delta())
            {
                self.drag_origin = Some(position - delta);
            }
        }
        if dragging || released {
            self.range = self
                .drag_origin
                .zip(image.interact_pointer_pos())
                .filter(|&(start, end)| {
                    start != end
                        && image.interact_rect.contains(start)
                        && image.interact_rect.contains(end)
                })
                .and_then(|(start, end)| {
                    let boxes = self.targets.get(self.selected?)?.recolor_boxes()?;
                    let hit = |position| {
                        boxes
                            .iter()
                            .position(|&bounds| preview_rect(image.rect, bounds).contains(position))
                    };
                    let (start, end) = (hit(start)?, hit(end)?);
                    Some(start.min(end)..start.max(end) + 1)
                });
        }
        if !dragging && self.drag_origin.take().is_some() && !released {
            self.range = None;
        }
    }

    pub fn show(&mut self, ui: &mut Ui, preview: Option<&TextureHandle>, failed: bool) {
        if !self.loaded {
            if !failed {
                ui.label("편집할 PDF 본문을 불러오는 중…");
            }
            return;
        }
        if self.targets.is_empty() {
            ui.label("이 페이지에서 수정할 수 있는 본문 텍스트를 찾지 못했습니다.");
            return;
        }
        ui.label("페이지 또는 목록에서 수정할 본문을 선택하세요.");
        if let Some(texture) = preview {
            let image = ui.add(
                Image::new(texture)
                    .max_size(vec2(ui.available_width(), 330.0))
                    .sense(if self.recolor {
                        Sense::click_and_drag()
                    } else {
                        Sense::click()
                    }),
            );
            let bounds = |target: &Target| preview_rect(image.rect, target.bounds);
            if self.recolor {
                self.select_range(&image);
                if let Some((range, boxes)) = self.range.as_ref().zip(
                    self.selected
                        .and_then(|index| self.targets[index].recolor_boxes()),
                ) {
                    let color = ui.visuals().selection.bg_fill.gamma_multiply(0.45);
                    for &bounds in &boxes[range.clone()] {
                        ui.painter()
                            .rect_filled(preview_rect(image.rect, bounds), 0.0, color);
                    }
                }
            }
            for (index, target) in self.targets.iter().enumerate() {
                let in_paragraph = !self.recolor
                    && self.paragraph
                    && target.paragraph_index.is_some()
                    && self.selected.and_then(|i| self.targets[i].paragraph_index)
                        == target.paragraph_index;
                let color = if self.selected == Some(index) || in_paragraph {
                    ui.visuals().selection.stroke.color
                } else {
                    Color32::from_rgba_unmultiplied(53, 123, 184, 120)
                };
                ui.painter().rect_stroke(
                    bounds(target),
                    1.0,
                    Stroke::new(1.0_f32, color),
                    StrokeKind::Inside,
                );
            }
            if image.clicked()
                && let Some(position) = image.interact_pointer_pos()
            {
                let mut hits = self
                    .targets
                    .iter()
                    .enumerate()
                    .filter_map(|(index, target)| {
                        bounds(target).contains(position).then_some(index)
                    });
                if let Some(index) = hits.next()
                    && hits.next().is_none()
                {
                    self.select(index);
                }
            }
        } else if self.drag_origin.is_some() {
            self.clear_range();
        }
        let label = self
            .selected
            .map_or("본문 선택", |index| self.targets[index].text.as_str());
        let mut chosen = self.selected;
        ComboBox::from_id_salt("pdf_text_target")
            .selected_text(label.chars().take(38).collect::<String>())
            .show_ui(ui, |ui| {
                for (index, target) in self.targets.iter().enumerate() {
                    let excerpt: String = target.text.chars().take(45).collect();
                    ui.selectable_value(
                        &mut chosen,
                        Some(index),
                        format!("{} · {excerpt}", index + 1),
                    );
                }
            });
        if let Some(index) = chosen {
            self.select(index);
            let was_recolor = self.recolor;
            ui.horizontal(|ui| {
                ui.selectable_value(&mut self.recolor, false, "내용");
                ui.selectable_value(&mut self.recolor, true, "글자색");
            });
            if self.recolor != was_recolor {
                self.clear_range();
                ui.ctx().request_repaint();
            }
            let target = &self.targets[index];
            if self.recolor {
                if target.recolor_boxes().is_none() {
                    ui.label("이 본문은 글자색 범위 편집을 지원하지 않습니다.");
                    return;
                }
                if let Some(range) = &self.range {
                    ui.label(format!("선택한 글자 {}개", range.len()));
                } else {
                    ui.label("미리보기에서 색을 바꿀 글자를 드래그하세요.");
                }
                ui.horizontal(|ui| {
                    let label = ui.label("글자색 (#RRGGBB)");
                    ui.add(TextEdit::singleline(&mut self.color).desired_width(90.0))
                        .labelled_by(label.id);
                    let mut rgb = parse_hex_color(&self.color)
                        .or_else(|| target.fill_color.as_deref().and_then(parse_hex_color))
                        .unwrap_or_default();
                    let swatch = ui.color_edit_button_srgb(&mut rgb);
                    swatch.widget_info(|| {
                        WidgetInfo::labeled(WidgetType::ColorButton, true, "글자색 선택")
                    });
                    if swatch.changed() {
                        self.color = format!("#{:02X}{:02X}{:02X}", rgb[0], rgb[1], rgb[2]);
                    }
                });
                return;
            }
            if target.paragraph_index.is_some() {
                let previous = self.paragraph;
                ui.horizontal(|ui| {
                    ui.selectable_value(&mut self.paragraph, false, "한 줄");
                    ui.selectable_value(&mut self.paragraph, true, "문단");
                });
                if previous != self.paragraph {
                    self.replacement = target.original(self.paragraph).into();
                }
            }
            let label = ui.label("바꿀 본문");
            let editor = if self.paragraph {
                let rows = target.original(true).lines().count();
                ui.label(format!(
                    "{rows}줄을 유지하고 각 줄을 기존 공간 안에 맞추세요."
                ));
                TextEdit::multiline(&mut self.replacement).desired_rows(rows.min(7))
            } else {
                TextEdit::singleline(&mut self.replacement)
            };
            ui.add(editor.char_limit(2000)).labelled_by(label.id);
        }
    }

    pub fn fields(&self, page: usize) -> Option<Value> {
        let target = self.targets.get(self.selected?)?;
        if self.recolor {
            let range = self.range.as_ref()?;
            target.recolor_boxes()?;
            if self.drag_origin.is_some() {
                return None;
            }
            let color = parse_hex_color(&self.color)?;
            if color == parse_hex_color(target.fill_color.as_deref()?)? {
                return None;
            }
            return Some(json!({"operation":"recolor_text_range", "page":page,
                "index":target.index, "original":target.text, "color":self.color,
                "start":range.start, "end":range.end}));
        }
        let original = target.original(self.paragraph);
        let rows = self.replacement.split('\n');
        if self.replacement == original
            || rows.clone().count() != original.split('\n').count()
            || rows.into_iter().any(|line| line.trim().is_empty())
        {
            return None;
        }
        let (operation, index) = if self.paragraph {
            ("replace_text_paragraph", target.paragraph_index?)
        } else {
            ("replace_text_object", target.index)
        };
        Some(json!({"operation":operation, "page":page, "index":index,
                    "original":original, "replacement":self.replacement}))
    }
}

fn preview_rect(image: Rect, [left, top, right, bottom]: [f32; 4]) -> Rect {
    Rect::from_min_max(
        image.min + image.size() * vec2(left, top),
        image.min + image.size() * vec2(right, bottom),
    )
}

fn parse_hex_color(value: &str) -> Option<[u8; 3]> {
    let digits = value.strip_prefix('#')?;
    if digits.len() != 6 || !digits.bytes().all(|digit| digit.is_ascii_hexdigit()) {
        return None;
    }
    let color = u32::from_str_radix(digits, 16).ok()?.to_be_bytes();
    Some([color[1], color[2], color[3]])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn can_replace_paragraph_from_second_line() {
        let mut editor = PdfTextEditor::default();
        editor.load(json!([
            {"index":3, "text":"First", "box":[0.1, 0.15, 0.5, 0.25],
             "paragraph_index":3, "paragraph_text":"First\nSecond"},
            {"index":4, "text":"Second", "box":[0.1, 0.25, 0.5, 0.35],
             "paragraph_index":3, "paragraph_text":"First\nSecond"}
        ]));
        editor.select(1);
        editor.paragraph = true;
        editor.replacement = "Only one line".into();
        assert!(editor.fields(2).is_none());
        editor.replacement = "Revised first\nSecond".into();
        editor.select(0);
        assert_eq!(
            editor.fields(2).unwrap(),
            json!({"operation":"replace_text_paragraph", "page":2, "index":3,
                   "original":"First\nSecond", "replacement":"Revised first\nSecond"})
        );
    }

    #[test]
    fn preview_drag_and_color_controls_recolor_only_selected_characters() {
        let ctx = Context::default();
        let mut editor = PdfTextEditor::default();
        let char_boxes: Vec<_> = (0..9)
            .map(|index| {
                let left = 0.1 + index as f32 * 0.04;
                [left, 0.55, left + 0.04, 0.65]
            })
            .collect();
        editor.load(json!([
            {"index": 3, "text": "Duplicate", "box": [0.1, 0.15, 0.5, 0.25], "fill_color":"#000000"},
            {"index": 7, "text": "Duplicate", "box": [0.1, 0.55, 0.5, 0.65],
             "fill_color":"#000000", "char_boxes":char_boxes}
        ]));
        let preview = ctx.load_texture(
            "fixture",
            ColorImage::filled([200, 220], Color32::WHITE),
            TextureOptions::LINEAR,
        );
        let frame = |editor: &mut PdfTextEditor, events| {
            ctx.run(
                RawInput {
                    events,
                    ..Default::default()
                },
                |ctx| {
                    CentralPanel::default().show(ctx, |ui| editor.show(ui, Some(&preview), false));
                },
            )
        };
        let output = frame(&mut editor, vec![]);
        let target_rect = |output: &FullOutput, second| {
            output
                .shapes
                .iter()
                .find_map(|shape| match &shape.shape {
                    epaint::Shape::Rect(rect)
                        if rect.stroke.color
                            == Color32::from_rgba_unmultiplied(53, 123, 184, 120)
                            && (rect.rect.center().y > 100.0) == second =>
                    {
                        Some(rect.rect)
                    }
                    _ => None,
                })
                .expect("visible target region")
        };
        let second = target_rect(&output, true);
        let first = target_rect(&output, false);
        let glyph = |index: usize| {
            pos2(
                second.left() + second.width() * (index as f32 + 0.5) / 10.0,
                second.center().y,
            )
        };
        let pointer = |pos, pressed| Event::PointerButton {
            pos,
            button: PointerButton::Primary,
            pressed,
            modifiers: Modifiers::NONE,
        };
        let click = |editor: &mut PdfTextEditor, point| {
            frame(
                editor,
                vec![Event::PointerMoved(point), pointer(point, true)],
            );
            frame(editor, vec![pointer(point, false)])
        };
        let drag = |editor: &mut PdfTextEditor, start, end| {
            frame(editor, vec![Event::PointerMoved(start)]);
            frame(editor, vec![pointer(start, true)]);
            frame(editor, vec![Event::PointerMoved(end)]);
            assert!(editor.fields(2).is_none());
            frame(editor, vec![pointer(end, false)])
        };
        let text_center = |output: FullOutput, label| {
            output
                .shapes
                .iter()
                .find_map(|shape| match &shape.shape {
                    epaint::Shape::Text(text) if text.galley.text() == label => {
                        Some(text.pos + text.galley.size() / 2.0)
                    }
                    _ => None,
                })
                .expect("visible text")
        };
        let selected = click(&mut editor, second.center());
        assert_eq!(editor.selected, Some(1));
        let color_mode = text_center(selected, "글자색");
        let color_controls = click(&mut editor, color_mode);
        assert!(editor.fields(2).is_none());
        text_center(
            color_controls,
            "미리보기에서 색을 바꿀 글자를 드래그하세요.",
        );
        let range_controls = drag(&mut editor, glyph(2), glyph(5));
        assert_eq!(editor.range, Some(2..6));
        text_center(drag(&mut editor, glyph(5), glyph(2)), "선택한 글자 4개");
        let hex_field = text_center(range_controls, "#000000");
        click(&mut editor, hex_field);
        let select_all = Event::Key {
            key: Key::A,
            physical_key: Some(Key::A),
            pressed: true,
            repeat: false,
            modifiers: Modifiers::COMMAND,
        };
        frame(
            &mut editor,
            vec![select_all.clone(), Event::Paste("#197".into())],
        );
        assert!(editor.fields(2).is_none());
        frame(
            &mut editor,
            vec![select_all, Event::Paste("#1976D2".into())],
        );
        assert_eq!(
            editor.fields(2).unwrap(),
            json!({"operation":"recolor_text_range","page":2,"index":7,
                   "original":"Duplicate","color":"#1976D2","start":2,"end":6})
        );
        drag(&mut editor, glyph(2), first.center());
        assert!(editor.fields(2).is_none());
        click(&mut editor, glyph(2));
        assert!(editor.fields(2).is_none());
        drag(&mut editor, glyph(2), glyph(5));
        assert!(editor.fields(2).is_some());
        let unsupported = click(&mut editor, first.center());
        text_center(
            unsupported,
            "이 본문은 글자색 범위 편집을 지원하지 않습니다.",
        );
        assert!(editor.range.is_none());
        assert!(editor.fields(2).is_none());
    }
}
