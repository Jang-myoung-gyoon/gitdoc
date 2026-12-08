use super::{Editor, button};
use eframe::egui::*;
use serde_json::{Value, json};

impl Editor {
    pub(super) fn can_format_hangul(&self) -> bool {
        self.selected.is_some_and(|target| {
            let draft = self.text.as_ref().filter(|edit| edit.target == target);
            self.objects.iter().any(|object| {
                object.target == target
                    && draft.is_none_or(|edit| !edit.value.trim().is_empty())
                    && (object.hangul_format
                        || (object.text.as_deref() == Some("") && draft.is_some()))
            })
        })
    }

    pub(super) fn hangul_format_tools(
        &mut self, ui: &mut Ui, action: &mut Option<(&'static str, Value)>, expanded: bool,
    ) {
        let character_enabled = self.can_format_hangul();
        let size_enabled = character_enabled || self.text.as_ref().is_some_and(|edit| {
            self.selected == Some(edit.target)
                && self.objects.iter().any(|item| {
                    item.target == edit.target && (item.blank_caret || item.hangul_format)
                })
        });
        let current_size = self.current_text_size(ui.ctx());
        let paragraph_enabled = self.selected.is_some_and(|target| {
            self.objects.iter().any(|object| object.target == target
                && (object.hangul_paragraph_format || object.hangul_format))
        });
        let color_range = self.selection(ui.ctx()).is_some_and(|[start, end]| start < end);
        let caret_color = self.caret_text_color(ui.ctx(), ui.visuals().text_color());
        ui.horizontal_wrapped(|ui| {
                ui.strong("글자");
                self.font_picker(ui, action);
            ui.add_enabled_ui(size_enabled, |ui| {
                ui.menu_button("글자 크기", |ui| {
                    for size in [8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 32, 36, 48, 72] {
                        if ui.selectable_label(current_size == size, format!("{size} pt")).clicked() {
                            *action = Some(("size", json!(size)));
                            ui.close();
                        }
                    }
                });
            });
            ui.add_enabled_ui(character_enabled, |ui| {
                for (label, tooltip, operation) in [
                    ("B 진하게", "Ctrl/⌘+B", "bold"),
                    ("I 기울임", "Ctrl/⌘+I", "italic"),
                    ("U 밑줄", "Ctrl/⌘+U", "underline"),
                    ("취소선", "선택한 글자에 취소선을 적용합니다.", "strike"),
                ] {
                    button(ui, true, label, tooltip, || {
                        *action = Some((operation, Value::Null))
                    });
                }
                ui.add_enabled_ui(color_range, |ui| {
                    ui.menu_button(RichText::new("글자 색").color(caret_color), |ui| {
                        for (name, value) in [
                            ("검정", "000000"),
                            ("파랑", "1852A3"),
                            ("빨강", "B03040"),
                            ("초록", "24704D"),
                        ] {
                            if ui.button(name).clicked() {
                                *action = Some(("color", json!(value)));
                                ui.close();
                            }
                        }
                        ui.separator();
                        let mut rgb = [self.color.r(), self.color.g(), self.color.b()];
                        ui.color_edit_button_srgb(&mut rgb);
                        self.color = Color32::from_rgb(rgb[0], rgb[1], rgb[2]);
                        if ui.button("사용자 지정 색 적용").clicked() {
                            *action = Some(("color", json!(format!("{:02X}{:02X}{:02X}", rgb[0], rgb[1], rgb[2]))));
                            ui.close();
                        }
                    })
                    .response
                    .on_disabled_hover_text(
                        "화면에서 위치를 확인할 수 있는 본문 글자를 먼저 선택하세요.",
                    );
                });
                if !expanded {
                    return;
                }
                ui.add_enabled_ui(color_range && !self.hangul_language_fonts.is_empty(), |ui| {
                    ui.menu_button("문자별 글꼴", |ui| {
                        for (language, label) in [
                            ("hangul", "한글"),
                            ("latin", "영문"),
                            ("hanja", "한자"),
                            ("japanese", "일본어"),
                            ("other", "기타"),
                            ("symbol", "기호"),
                            ("user", "사용자"),
                        ] {
                            if let Some(faces) = self.hangul_language_fonts.get(language) {
                                ui.menu_button(label, |ui| {
                                    ScrollArea::vertical().max_height(230.0).show(ui, |ui| {
                                        for face in faces {
                                            if ui.button(face).clicked() {
                                                *action = Some((
                                                    "font_language",
                                                    json!({"language": language, "face": face}),
                                                ));
                                                ui.close();
                                            }
                                        }
                                    });
                                });
                            }
                        }
                    });
                });
                format_number_menu(ui, action, "장평", "width", &[50, 75, 90, 100, 110, 125, 150, 200], "%");
                format_number_menu(ui, action, "자간", "tracking", &[-20, -10, -5, 0, 5, 10, 20], "%");
            });
            self.caret_format_indicator(ui);
        });
        if !expanded {
            return;
        }
        ui.add_enabled_ui(paragraph_enabled, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.strong("문단");
                for (label, value) in [
                    ("양쪽", "justify"),
                    ("왼쪽", "left"),
                    ("가운데", "center"),
                    ("오른쪽", "right"),
                    ("배분", "distribute"),
                ] {
                    button(ui, true, label, "문단 정렬", || {
                        *action = Some(("align", json!(value)))
                    });
                }
                ui.menu_button("줄 간격", |ui| {
                    for value in [100, 120, 140, 160, 180, 200, 250] {
                        if ui.button(format!("{value}%")).clicked() {
                            *action = Some(("spacing", json!(value)));
                            ui.close();
                        }
                    }
                    for (label, mode) in [("고정", "fixed"), ("최소", "minimum")] {
                        ui.menu_button(label, |ui| {
                            for points in [8, 10, 12, 14, 16, 18, 20, 24, 30] {
                                if ui.button(format!("{points} pt")).clicked() {
                                    *action = Some(("spacing", json!({"mode": mode, "points": points})));
                                    ui.close();
                                }
                            }
                        });
                    }
                });
                format_number_menu(ui, action, "첫 줄 들여쓰기", "indent", &[-18, -12, -6, 0, 6, 12, 18, 24], " pt");
                format_number_menu(ui, action, "문단 위 간격", "space_before", &[0, 3, 6, 9, 12, 18, 24], " pt");
                format_number_menu(ui, action, "문단 아래 간격", "space_after", &[0, 3, 6, 9, 12, 18, 24], " pt");
            });
        });
        // Starting a selection enables the controls while the mouse is still over the page.
        // Keep the canvas in place as the hint disappears.
        ui.add_visible(
            !character_enabled && !paragraph_enabled,
            Label::new(
                RichText::new(
                    "서식을 적용할 본문 문단을 선택하세요.",
                )
                .weak(),
            ),
        );
    }
}

fn format_number_menu(
    ui: &mut Ui, action: &mut Option<(&'static str, Value)>, label: &str,
    operation: &'static str, values: &[i32], unit: &str,
) {
    ui.menu_button(label, |ui| {
        for &value in values {
            if ui.button(format!("{value}{unit}")).clicked() {
                *action = Some((operation, json!(value)));
                ui.close();
            }
        }
    });
}
