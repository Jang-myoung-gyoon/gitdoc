use super::{Editor, Format, button};
use eframe::egui::*;
use serde_json::{Value, json};

type Action = (&'static str, Value);

#[derive(Clone, Copy, Default, PartialEq)]
pub(super) enum Tab {
    #[default]
    Edit,
    Format,
    Insert,
    Slide,
    Review,
    Table,
    Shape,
}

impl Editor {
    pub(super) fn tool(&mut self, ui: &mut Ui) -> Option<Action> {
        let mut action = None;
        let compact = ui.available_width() < 660.0;
        let slide_table = self.format == Format::Slides
            && self.selected.is_some_and(|target| {
                self.objects
                    .iter()
                    .any(|item| item.target.id == target.id && item.target.cell.is_some())
            });
        let slide_shape = self.format == Format::Slides && self.selected.is_some() && !slide_table;
        let table = !self.page_tables.is_empty() || slide_table;
        let shape = self.selected_shape.is_some() || slide_shape;
        let tabs = [
            (Tab::Edit, "편집", true),
            (Tab::Format, "서식", self.format == Format::Hangul),
            (
                Tab::Insert,
                if self.format == Format::Hangul {
                    "입력"
                } else {
                    "삽입"
                },
                true,
            ),
            (Tab::Slide, "슬라이드", self.format == Format::Slides),
            (Tab::Review, "검토", self.extension == "DOCX"),
            (Tab::Table, "표 레이아웃", table),
            (Tab::Shape, "개체 배치", shape),
        ];
        if !tabs
            .iter()
            .any(|(tab, _, visible)| *tab == self.toolbar_tab && *visible)
        {
            self.toolbar_tab = Tab::Edit;
            self.toolbar_more = false;
        }
        ui.add_enabled_ui(self.engine_ready(), |ui| {
            ui.horizontal_wrapped(|ui| {
                for (tab, label, visible) in tabs {
                    if visible
                        && ui
                            .selectable_label(self.toolbar_tab == tab, label)
                            .clicked()
                    {
                        self.toolbar_tab = tab;
                        self.toolbar_more = false;
                    }
                }
            });
            ui.separator();
            match self.toolbar_tab {
                Tab::Edit => {
                    ui.horizontal_wrapped(|ui| {
                        self.clipboard_tools(ui, &mut action);
                        ui.separator();
                        if self.format != Format::Hangul {
                            self.office_character_tools(ui, &mut action);
                        }
                    });
                    if self.format == Format::Hangul {
                        self.hangul_format_tools(ui, &mut action, false);
                    } else if self.expand_tools(ui, compact) {
                        self.office_paragraph_tools(ui, &mut action);
                    }
                }
                Tab::Format => {
                    let expanded = self.expand_tools(ui, compact);
                    self.hangul_format_tools(ui, &mut action, expanded);
                }
                Tab::Insert => {
                    self.insertion_tools(ui, &mut action);
                    if self.format == Format::Slides && self.expand_tools(ui, compact) {
                        ui.horizontal_wrapped(|ui| self.slide_insert_tools(ui, &mut action));
                    } else if self.format != Format::Slides && !self.page_shapes.is_empty() {
                        self.paged_shape_tools(ui, &mut action);
                    }
                }
                Tab::Slide => {
                    let expanded = self.expand_tools(ui, compact);
                    ui.horizontal_wrapped(|ui| self.slide_tools(ui, &mut action, expanded));
                }
                Tab::Review => {
                    if ui
                        .add_enabled(!self.changed(), Button::new("변경 추적 검토"))
                        .on_disabled_hover_text("수정안을 먼저 저장하세요.")
                        .clicked()
                    {
                        action = Some(("review_docx", Value::Null));
                    }
                }
                Tab::Table => {
                    if slide_table {
                        ui.horizontal_wrapped(|ui| {
                            self.office_character_tools(ui, &mut action);
                            button(
                                ui,
                                self.text_edit().is_none(),
                                "표 전체 삭제",
                                "선택한 표 삭제",
                                || {
                                    action = Some(("delete_object", Value::Null));
                                },
                            );
                        });
                    } else {
                        ui.horizontal_wrapped(|ui| self.table_tools(ui, &mut action));
                    }
                }
                Tab::Shape => {
                    if self.format == Format::Slides {
                        let expanded = self.expand_tools(ui, compact);
                        ui.horizontal_wrapped(|ui| {
                            self.slide_shape_tools(ui, &mut action, expanded)
                        });
                    } else {
                        self.paged_shape_tools(ui, &mut action);
                    }
                }
            }
        });
        action
    }

    fn expand_tools(&mut self, ui: &mut Ui, compact: bool) -> bool {
        if !compact {
            return true;
        }
        ui.toggle_value(&mut self.toolbar_more, "더보기");
        self.toolbar_more
    }

    fn clipboard_tools(&self, ui: &mut Ui, action: &mut Option<Action>) {
        for (label, shortcut, operation) in [
            ("잘라내기", "Ctrl/⌘+X", "cut"),
            ("복사", "Ctrl/⌘+C", "copy"),
            ("붙여넣기", "Ctrl/⌘+V", "paste"),
        ] {
            button(ui, self.text.is_some(), label, shortcut, || {
                *action = Some((operation, Value::Null));
            });
        }
    }

    fn has_selected_text(&self) -> bool {
        self.selected.is_some_and(|target| {
            self.objects
                .iter()
                .any(|item| item.target == target && item.text.is_some())
        })
    }

    fn office_character_tools(&mut self, ui: &mut Ui, action: &mut Option<Action>) {
        let text = self.has_selected_text();
        self.font_picker(ui, action);
        ui.add_enabled_ui(text, |ui| {
            let size_button = ui.add_sized(
                [36.0, ui.spacing().interact_size.y],
                Button::new(self.font_size.to_string()).truncate(),
            );
            Popup::menu(&size_button).show(|ui| {
                for value in [
                    8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 44, 54, 72, 96, 120,
                ] {
                    if ui.button(value.to_string()).clicked() {
                        self.font_size = value;
                        *action = Some(("size", json!(value)));
                        ui.close();
                    }
                }
            });
            size_button.on_hover_text("글자 크기");
            for (label, tip, op) in [
                ("B", "굵게 · Cmd/Ctrl+B", "bold"),
                ("I", "기울임 · Cmd/Ctrl+I", "italic"),
                ("U", "밑줄 · Cmd/Ctrl+U", "underline"),
            ] {
                if ui
                    .button(RichText::new(label).strong())
                    .on_hover_text(tip)
                    .clicked()
                {
                    *action = Some((op, Value::Null));
                }
            }
            for (label, color, operation) in [
                ("글자색", &mut self.color, "color"),
                ("강조색", &mut self.highlight, "highlight"),
            ] {
                if operation == "highlight" && self.format == Format::Word {
                    continue;
                }
                ui.menu_button(RichText::new(label).color(*color), |ui| {
                    for (name, value) in [
                        ("검정", Color32::BLACK),
                        ("흰색", Color32::WHITE),
                        ("파랑", Color32::from_rgb(30, 89, 181)),
                        ("빨강", Color32::from_rgb(206, 43, 56)),
                        ("노랑", Color32::YELLOW),
                        ("초록", Color32::from_rgb(29, 128, 83)),
                    ] {
                        if ui.button(name).clicked() {
                            *color = value;
                            *action = Some((
                                operation,
                                json!(format!(
                                    "{:02X}{:02X}{:02X}",
                                    value.r(),
                                    value.g(),
                                    value.b()
                                )),
                            ));
                            ui.close();
                        }
                    }
                });
            }
        });
    }

    fn office_paragraph_tools(&self, ui: &mut Ui, action: &mut Option<Action>) {
        ui.add_enabled_ui(self.has_selected_text(), |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.strong("문단");
                for (label, value) in [
                    ("왼쪽", "left"),
                    ("가운데", "center"),
                    ("오른쪽", "right"),
                    ("양쪽", "justify"),
                ] {
                    button(ui, true, label, "문단 정렬", || {
                        *action = Some(("align", json!(value)))
                    });
                }
                if self.format != Format::Slides {
                    return;
                }
                button(ui, true, "• 목록", "글머리 기호", || {
                    *action = Some(("bullet", Value::Null))
                });
                button(ui, true, "1. 목록", "번호 매기기", || {
                    *action = Some(("number", Value::Null))
                });
                button(ui, true, "내어쓰기", "내어쓰기", || {
                    *action = Some(("indent", json!(-1)))
                });
                button(ui, true, "들여쓰기", "들여쓰기", || {
                    *action = Some(("indent", json!(1)))
                });
                ui.menu_button("줄 간격", |ui| {
                    for value in ["1", "1.5", "2"] {
                        if ui.button(value).clicked() {
                            *action = Some(("spacing", json!(value)));
                            ui.close();
                        }
                    }
                });
            });
        });
    }

    fn slide_tools(&self, ui: &mut Ui, action: &mut Option<Action>, expanded: bool) {
        button(
            ui,
            self.count > 0,
            "＋ 새 슬라이드",
            "현재 슬라이드 뒤에 삽입",
            || *action = Some(("new_slide", Value::Null)),
        );
        button(
            ui,
            self.count > 0,
            "복제",
            "현재 슬라이드 복제",
            || *action = Some(("duplicate_slide", Value::Null)),
        );
        if !expanded {
            return;
        }
        for (enabled, label, operation) in [
            (self.page > 1, "한 장 앞으로", "slide_earlier"),
            (self.page < self.count, "한 장 뒤로", "slide_later"),
        ] {
            button(ui, enabled, label, "슬라이드 순서 변경", || {
                *action = Some((operation, Value::Null));
            });
        }
        button(
            ui,
            self.count > 1,
            "삭제",
            "현재 슬라이드 삭제",
            || *action = Some(("delete_slide", Value::Null)),
        );
    }

    fn slide_insert_tools(&mut self, ui: &mut Ui, action: &mut Option<Action>) {
        button(
            ui,
            self.count > 0,
            "텍스트 상자",
            "텍스트 상자 삽입",
            || *action = Some(("textbox", Value::Null)),
        );
        button(
            ui,
            self.count > 0,
            "이미지",
            "PNG 또는 JPEG 삽입",
            || {
                if let Some(image) = rfd::FileDialog::new()
                    .add_filter("이미지", &["png", "jpg", "jpeg"])
                    .pick_file()
                {
                    *action = Some(("image", json!(image)));
                }
            },
        );
    }

    fn slide_shape_tools(&self, ui: &mut Ui, action: &mut Option<Action>, expanded: bool) {
        let object = self.selected.is_some();
        let group = self.selected.is_some_and(|target| {
            self.objects
                .iter()
                .any(|item| item.target == target && item.group)
        });
        let root_objects = self.multiple.iter().all(|id| {
            self.objects
                .iter()
                .any(|item| item.target.id == *id && item.parent.is_none())
        });
        ui.add_enabled_ui(object, |ui| {
            ui.menu_button("정렬", |ui| {
                for (label, value) in [
                    ("왼쪽", "left"),
                    ("가로 가운데", "horizontal"),
                    ("오른쪽", "right"),
                    ("위", "top"),
                    ("세로 가운데", "vertical"),
                    ("아래", "bottom"),
                ] {
                    if ui.button(label).clicked() {
                        *action = Some(("align_object", json!(value)));
                        ui.close();
                    }
                }
            });
        });
        button(
            ui,
            object,
            "앞으로",
            "선택한 개체를 한 단계 앞으로",
            || *action = Some(("forward", Value::Null)),
        );
        button(
            ui,
            object,
            "뒤로",
            "선택한 개체를 한 단계 뒤로",
            || *action = Some(("backward", Value::Null)),
        );
        button(
            ui,
            self.multiple.len() >= 2 && root_objects,
            "그룹",
            "Shift+클릭으로 개체를 여러 개 선택",
            || *action = Some(("group", Value::Null)),
        );
        if !expanded {
            return;
        }
        ui.add_enabled_ui(object, |ui| {
            ui.menu_button("맨 앞·맨 뒤", |ui| {
                for (label, operation) in [("맨 앞으로", "front"), ("맨 뒤로", "back")] {
                    if ui.button(label).clicked() {
                        *action = Some((operation, Value::Null));
                        ui.close();
                    }
                }
            });
        });
        button(
            ui,
            group,
            "그룹 해제",
            "선택한 그룹 해제",
            || *action = Some(("ungroup", Value::Null)),
        );
    }
}
