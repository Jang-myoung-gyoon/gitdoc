use super::{Editor, Format, button};
use eframe::egui::*;
use serde_json::{Value, json};

#[derive(serde::Deserialize)]
pub(super) struct PageShape {
    pub(super) address: Vec<u32>,
    character: Option<usize>,
    pub(super) kind: String,
    pub(super) size: [u32; 2],
    pub(super) move_up: bool,
    pub(super) move_down: bool,
    pub(super) resize: bool,
    #[serde(default)]
    pub(super) crop: [u32; 4],
    #[serde(default)]
    pub(super) xy: [u32; 2],
}

impl PageShape {
    fn name(&self) -> &str {
        match self.kind.as_str() {
            "rectangle" => "사각형",
            "ellipse" => "타원",
            "triangle" => "삼각형",
            "arrow" => "화살표",
            "picture" => "그림",
            _ => "다각형",
        }
    }

    fn location(&self, format: Format) -> String {
        match self.address.as_slice() {
            [section, paragraph, index] if format == Format::Hangul => {
                let position = match self.character {
                    Some(0) => "문단 시작".into(),
                    Some(offset) => format!("{offset}번째 글자 뒤"),
                    None => "문단 안".into(),
                };
                format!(
                    "구역 {} · 문단 {} · 도형 {} · {position}",
                    section + 1,
                    paragraph + 1,
                    index + 1
                )
            }
            [section, paragraph] if format == Format::Hangul => {
                format!("구역 {} · 문단 {}", section + 1, paragraph + 1)
            }
            [1, paragraph, index] => format!("본문 문단 {} · 개체 {}", paragraph + 1, index + 1),
            [_, paragraph] => format!("본문 문단 {}", paragraph + 1),
            _ => "위치 확인 필요".into(),
        }
    }
}

impl Editor {
    pub(super) fn paged_shape_tools(&mut self, ui: &mut Ui, action: &mut Option<(&str, Value)>) {
        if self.page_shapes.is_empty() {
            return;
        }
        ui.horizontal_wrapped(|ui| {
            ui.strong(if self.format == Format::Word {
                "도형 서식"
            } else {
                "도형 도구"
            });
            ui.menu_button("도형 선택", |ui| {
                ScrollArea::vertical().max_height(240.0).show(ui, |ui| {
                    for (index, shape) in self.page_shapes.iter().enumerate() {
                        let label = format!(
                            "{} · {} · {}×{} mm",
                            shape.name(),
                            shape.location(self.format),
                            shape.size[0],
                            shape.size[1]
                        );
                        if ui
                            .selectable_label(self.selected_shape == Some(index), label)
                            .clicked()
                        {
                            self.selected_shape = Some(index);
                            self.toolbar_tab = super::toolbar::Tab::Shape;
                            self.toolbar_more = false;
                            self.selected_table = None;
                            self.shape_size = shape.size;
                            self.doc_picture_xy = shape.xy;
                            self.doc_picture_crop = shape.crop;
                            if self.text_edit().is_none() {
                                self.text = None;
                                self.selected = None;
                            }
                            ui.close();
                        }
                    }
                });
            })
            .response
            .on_hover_text("문단과 글자 위치, 크기로 본문의 도형을 구분합니다.");

            let Some(shape) = self
                .selected_shape
                .and_then(|index| self.page_shapes.get(index))
            else {
                return;
            };
            if shape.kind == "picture" {
                let address = shape.address.clone();
                self.doc_picture_tools(ui, action, &address);
                return;
            }
            let shape_value = json!({"address": shape.address, "digest": self.edit_digest});
            let ready = self.text_edit().is_none();
            ui.label(format!(
                "{} · {}",
                shape.name(),
                shape.location(self.format)
            ));
            if self.extension == "DOCX" {
                ui.add_enabled_ui(ready && self.docx_commands_ready(), |ui| {
                    for (title, command) in [("채우기", "shape_fill"), ("윤곽선", "shape_outline")] {
                        ui.menu_button(title, |ui| {
                            for (label, value) in [("파랑", "2B65A6"), ("회색", "777777"), ("빨강", "B73636")] {
                                if ui.button(label).clicked() {
                                    *action = Some(("docx_command", json!({
                                        "command": command, "address": shape.address,
                                        "value": value, "digest": self.edit_digest,
                                    })));
                                    ui.close();
                                }
                            }
                        });
                    }
                });
            }
            let move_tools = |ui: &mut Ui, action: &mut Option<(&str, Value)>| {
                ui.separator();
                ui.label("배치");
                let inline = shape.address.len() == 3;
                let (back, forward, help) = if inline {
                    (
                        "← 한 글자 앞",
                        "→ 한 글자 뒤",
                        "선택한 도형을 같은 문단 안에서 한 글자 옮깁니다. 다른 개체나 특수 문자 구간은 넘을 수 없습니다.",
                    )
                } else {
                    (
                        "↑ 문단 위로",
                        "↓ 문단 아래로",
                        "이웃 문단과 도형의 순서를 바꿉니다.",
                    )
                };
                for (enabled, label, name) in [
                    (shape.move_up, back, "shape_up"),
                    (shape.move_down, forward, "shape_down"),
                ] {
                    button(ui, ready && enabled, label, help, || {
                        *action = Some((name, shape_value.clone()))
                    });
                }
            };
            let size = &mut self.shape_size;
            let mut size_tools = |ui: &mut Ui, action: &mut Option<(&str, Value)>| {
                ui.separator();
                ui.label("크기");
                ui.add_enabled_ui(ready && shape.resize, |ui| {
                    let width = ui.label("너비");
                    ui.add(DragValue::new(&mut size[0]).range(2..=180).suffix(" mm"))
                        .labelled_by(width.id)
                        .on_hover_text("도형 너비 · 2–180 mm");
                    let height = ui.label("높이");
                    ui.add(DragValue::new(&mut size[1]).range(2..=250).suffix(" mm"))
                        .labelled_by(height.id)
                        .on_hover_text("도형 높이 · 2–250 mm");
                    button(
                        ui,
                        *size != shape.size,
                        "크기 적용",
                        "너비와 높이를 선택한 도형에 적용합니다.",
                        || {
                            let mut payload = shape_value.clone();
                            payload["size"] = json!(size);
                            *action = Some(("shape_size", payload));
                        },
                    );
                });
            };
            if self.format == Format::Word {
                move_tools(ui, action);
                size_tools(ui, action);
            } else {
                size_tools(ui, action);
                move_tools(ui, action);
            }
            if self.extension == "doc" {
                ui.add_enabled_ui(ready, |ui| {
                    ui.menu_button("도형 색", |ui| {
                        for (label, fill, outline) in [
                            ("파란색", "DCE8F8", "23456A"),
                            ("녹색", "D6EDDB", "1B633D"),
                            ("주황색", "FCE0C6", "8A3D18"),
                        ] {
                            if ui.button(label).clicked() {
                                let mut value = shape_value.clone();
                                value["colors"] = json!({"fill": fill, "outline": outline});
                                *action = Some(("doc_shape_color", value));
                                ui.close();
                            }
                        }
                    });
                });
            }
            ui.separator();
            button(
                ui,
                ready,
                "도형 삭제",
                "선택한 도형을 삭제합니다. 저장 전 실행 취소할 수 있습니다.",
                || {
                    *action = Some(("delete_shape", shape_value));
                },
            );
        });
    }
}

impl Editor {
    fn doc_picture_tools(
        &mut self,
        ui: &mut Ui,
        action: &mut Option<(&str, Value)>,
        address: &[u32],
    ) {
        let ready = self.text_edit().is_none();
        let mut request = |change: &str, fields: Value| {
            let mut payload =
                json!({"address": address, "digest": self.edit_digest, "change": change});
            if let Some(fields) = fields.as_object() {
                for (key, value) in fields {
                    payload[key] = value.clone();
                }
            }
            *action = Some(("doc_picture", payload));
        };
        ui.add_enabled_ui(ready, |ui| {
            ui.menu_button("그림 편집", |ui| {
                if ui.button("교체").clicked()
                    && let Some(file) = rfd::FileDialog::new()
                        .add_filter("PNG / JPEG", &["png", "jpg", "jpeg"])
                        .pick_file()
                {
                    request("replace", json!({"file": file}));
                    ui.close();
                }
                if ui.button("삭제").clicked() {
                    request("delete", Value::Null);
                    ui.close();
                }
                ui.horizontal(|ui| {
                    let label = ui.label("비율 유지 너비");
                    ui.add(
                        DragValue::new(&mut self.shape_size[0])
                            .range(2..=180)
                            .suffix(" mm"),
                    )
                    .labelled_by(label.id);
                    if ui.button("크기 적용").clicked() {
                        request("size", json!({"width": self.shape_size[0]}));
                        ui.close();
                    }
                });
            });
            ui.menu_button("그림 자르기", |ui| {
                for (index, label) in ["왼쪽", "위", "오른쪽", "아래"].into_iter().enumerate()
                {
                    ui.horizontal(|ui| {
                        let label = ui.label(label);
                        ui.add(
                            DragValue::new(&mut self.doc_picture_crop[index])
                                .range(0..=40)
                                .suffix(" %"),
                        )
                        .labelled_by(label.id);
                    });
                }
                if ui.button("자르기 적용").clicked() {
                    request("crop", json!({"crop": self.doc_picture_crop}));
                    ui.close();
                }
            });
            ui.menu_button("그림 배치", |ui| {
                for (index, label) in ["페이지 왼쪽에서", "페이지 위쪽에서"]
                    .into_iter()
                    .enumerate()
                {
                    ui.horizontal(|ui| {
                        let label = ui.label(label);
                        ui.add(
                            DragValue::new(&mut self.doc_picture_xy[index])
                                .range(0..=if index == 0 { 150 } else { 220 })
                                .suffix(" mm"),
                        )
                        .labelled_by(label.id);
                    });
                }
                for (label, mode) in [
                    ("글자처럼", "inline"),
                    ("사각형 줄 바꿈", "square"),
                    ("본문 뒤", "behind"),
                    ("본문 앞", "front"),
                ] {
                    if ui.button(label).clicked() {
                        request("position", json!({"mode": mode, "xy": self.doc_picture_xy}));
                        ui.close();
                    }
                }
            });
        });
    }
}
