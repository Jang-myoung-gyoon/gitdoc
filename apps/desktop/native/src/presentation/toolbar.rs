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
    View,
    Table,
    Shape,
    Layout,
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
            (Tab::Layout, "페이지 설정", self.extension == "DOCX"),
            (Tab::View, "보기", true),
            (Tab::Review, "검토", matches!(self.extension.as_str(), "DOC" | "DOCX" | "DOCM")),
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
        Frame::new()
            .fill(Color32::from_rgb(232, 240, 241))
            .corner_radius(5)
            .inner_margin(Margin::symmetric(5, 3))
            .show(ui, |ui| {
                ui.set_min_width(ui.available_width());
                ui.horizontal_wrapped(|ui| {
                    for (tab, label, visible) in tabs {
                        if !visible {
                            continue;
                        }
                        let active = self.toolbar_tab == tab;
                        let title = RichText::new(label).color(if active {
                            Color32::from_rgb(13, 83, 74)
                        } else {
                            Color32::from_rgb(46, 62, 71)
                        });
                        let button = if active {
                            Button::new(title.strong())
                                .fill(Color32::WHITE)
                                .stroke(Stroke::new(1.0_f32, Color32::from_rgb(130, 177, 171)))
                        } else {
                            Button::new(title).frame(false)
                        };
                        if ui.add(button.min_size(vec2(54.0, 24.0))).clicked() {
                            self.toolbar_tab = tab;
                            self.toolbar_collapsed = false;
                            self.toolbar_more = false;
                        }
                    }
                    if ui.button(if self.toolbar_collapsed { "도구 펼치기" } else { "도구 접기" }).clicked() {
                        self.toolbar_collapsed = !self.toolbar_collapsed;
                    }
                });
            });
        if self.toolbar_collapsed {
            return None;
        }
        ui.add_enabled_ui(self.engine_ready() || self.toolbar_tab == Tab::View, |ui| {
            match self.toolbar_tab {
                Tab::Edit => {
                    ui.horizontal_wrapped(|ui| {
                        self.clipboard_tools(ui, &mut action);
                        if self.format != Format::Hangul {
                            ui.separator();
                            self.office_character_tools(ui, &mut action);
                        }
                    });
                    if self.format == Format::Hangul {
                        self.hangul_format_tools(ui, &mut action, false);
                    } else if self.expand_tools(ui, compact) {
                        self.office_paragraph_tools(ui, &mut action);
                        if self.extension == "DOCX" {
                            self.docx_format_tools(ui, &mut action);
                        }
                    }
                }
                Tab::Format => {
                    let expanded = self.expand_tools(ui, compact);
                    self.hangul_format_tools(ui, &mut action, expanded);
                }
                Tab::Insert => {
                    self.insertion_tools(ui, &mut action);
                    if self.extension == "DOCX" {
                        self.docx_insert_tools(ui, &mut action);
                    }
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
                Tab::View => self.view_tools(ui),
                Tab::Layout => {
                    ui.add_enabled_ui(self.docx_commands_ready(), |ui| {
                        ui.horizontal_wrapped(|ui| {
                            self.docx_menu(ui, &mut action, "방향", &[
                                ("세로", "portrait"), ("가로", "landscape"),
                            ]);
                            self.docx_menu(ui, &mut action, "용지 크기", &[("A4", "a4"), ("Letter", "letter")]);
                            self.docx_menu(ui, &mut action, "여백", &[
                                ("표준 (1인치)", "normal_margins"), ("좁게 (0.5인치)", "narrow_margins"),
                            ]);
                            self.docx_menu(ui, &mut action, "단", &[("한 단", "one_column"), ("두 단", "two_columns")]);
                        });
                    }).response.on_hover_text("여러 구역이 있는 문서는 편집할 구역의 본문 문단을 선택하세요.");
                }
                Tab::Review => {
                    if matches!(self.extension.as_str(), "DOC" | "DOCX") && ui
                        .selectable_label(self.track_changes, "변경 추적")
                        .on_hover_text(if self.extension == "DOC" {
                            "본문에 입력하거나 삭제한 일반 텍스트를 DOC 변경으로 기록합니다."
                        } else {
                            "이 편집 세션에서 본문에 입력하거나 삭제한 텍스트를 DOCX 변경으로 기록합니다."
                        })
                        .clicked()
                    {
                        action = Some(("track_changes", json!(!self.track_changes)));
                    }
                    if ui
                        .add_enabled(!self.changed(), Button::new("변경 추적 검토"))
                        .on_disabled_hover_text("수정안을 먼저 저장하세요.")
                        .clicked()
                    {
                        action = Some(("review_docx", Value::Null));
                    }
                    let range = self.selection(ui.ctx()).is_some_and(|[a, b]| a < b);
                    ui.add_enabled_ui(range && self.has_selected_text() && self.docx_commands_ready(), |ui| {
                        self.docx_named_tools(ui, &mut action, "본문 메모", &[("메모 추가", "comment")], 500);
                    });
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

    fn docx_menu(&self, ui: &mut Ui, action: &mut Option<Action>, title: &str, options: &[(&str, &str)]) {
        ui.menu_button(title, |ui| {
            for (label, command) in options {
                if ui.button(*label).clicked() {
                    *action = Some(("docx_command", json!({"command": command, "digest": self.edit_digest})));
                    ui.close();
                }
            }
        });
    }

    fn docx_format_tools(&self, ui: &mut Ui, action: &mut Option<Action>) {
        ui.add_enabled_ui(self.has_selected_text() && self.docx_commands_ready(), |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.add_enabled_ui(self.selection(ui.ctx()).is_some_and(|[a, b]| a < b), |ui| {
                    self.docx_menu(ui, action, "글자 효과", &[
                        ("취소선", "strike"), ("취소선 없애기", "no_strike"),
                        ("노란색 강조", "highlight"), ("강조 없애기", "no_highlight"),
                        ("위 첨자", "superscript"), ("아래 첨자", "subscript"), ("기준선", "baseline"),
                    ]);
                    self.docx_named_tools(ui, action, "책갈피와 내부 링크", &[
                        ("책갈피 만들기", "bookmark"), ("기존 책갈피에 링크", "bookmark_link"),
                    ], 40);
                });
                self.docx_menu(ui, action, "문단 스타일", &[
                    ("표준", "normal"), ("제목 1", "heading1"), ("제목 2", "heading2"),
                ]);
                self.docx_menu(ui, action, "목록", &[
                    ("글머리표", "bullet_list"), ("번호 목록", "numbered_list"),
                    ("1부터 다시 시작", "restart_numbered_list"), ("목록 해제", "remove_list"),
                ]);
                self.docx_menu(ui, action, "줄 간격", &[
                    ("1줄", "single"), ("1.5줄", "one_and_half"), ("2줄", "double"),
                ]);
                self.docx_menu(ui, action, "들여쓰기·장식", &[
                    ("첫 줄 들여쓰기", "first_line_indent"), ("첫 줄 들여쓰기 없애기", "no_first_line_indent"),
                    ("문단 음영", "shading"), ("음영 없애기", "no_shading"),
                    ("아래쪽 테두리", "bottom_border"), ("아래쪽 테두리 없애기", "no_bottom_border"),
                ]);
                self.docx_menu(ui, action, "페이지 흐름", &[
                    ("다음 문단과 함께", "keep_next"), ("다음 문단과 분리 허용", "release_next"),
                    ("문단의 줄을 함께", "keep_lines"), ("문단 줄 분리 허용", "release_lines"),
                    ("한 줄만 남기지 않음", "widow_control"), ("한 줄만 남기기 허용", "no_widow_control"),
                ]);
            });
        }).response.on_hover_text("입력 중인 본문을 먼저 반영하세요. 글자 효과는 범위를 선택하세요.");
    }

    fn docx_insert_tools(&self, ui: &mut Ui, action: &mut Option<Action>) {
        ui.add_enabled_ui(self.has_insertion_caret(ui.ctx()) && self.docx_commands_ready(), |ui| {
            ui.horizontal_wrapped(|ui| {
                self.docx_menu(ui, action, "나누기", &[("페이지 나누기", "page_break"), ("단 나누기", "column_break")]);
                self.docx_menu(ui, action, "페이지 필드", &[("현재 페이지", "page_number"), ("전체 페이지 수", "page_count")]);
                self.docx_named_tools(ui, action, "병합 필드", &[("삽입", "merge_field")], 64);
                self.docx_named_tools(ui, action, "각주와 미주", &[
                    ("각주 삽입", "footnote"), ("미주 삽입", "endnote"),
                ], 500);
                if ui.button("로컬 그림").clicked()
                    && let Some(path) = rfd::FileDialog::new().add_filter("PNG · JPEG", &["png", "jpg", "jpeg"]).pick_file()
                {
                    *action = Some(("docx_command", json!({"command": "image", "value": path, "digest": self.edit_digest})));
                }
            });
        }).response.on_hover_text("입력 내용을 반영한 뒤 DOCX 본문에 커서를 놓으세요.");
    }

    fn docx_named_tools(
        &self, ui: &mut Ui, action: &mut Option<Action>, title: &str, options: &[(&str, &str)], limit: usize,
    ) {
        ui.menu_button(title, |ui| {
            let id = ui.id().with(title);
            let mut name = ui.data(|data| data.get_temp::<String>(id)).unwrap_or_default();
            ui.label(if limit == 500 { "내용" } else { "이름" });
            ui.add(TextEdit::singleline(&mut name).char_limit(limit));
            for (label, command) in options {
                if ui.add_enabled(!name.is_empty(), Button::new(*label)).clicked() {
                    *action = Some(("docx_command", json!({"command": command, "value": name, "digest": self.edit_digest})));
                    name.clear();
                    ui.close();
                }
            }
            ui.data_mut(|data| data.insert_temp(id, name));
        });
    }

    fn expand_tools(&mut self, ui: &mut Ui, compact: bool) -> bool {
        if !compact {
            return true;
        }
        ui.toggle_value(&mut self.toolbar_more, "더보기");
        self.toolbar_more
    }

    fn view_tools(&mut self, ui: &mut Ui) {
        ui.horizontal_wrapped(|ui| {
            if self.extension == "DOC"
                && ribbon_button(ui, "▤", "제목 탐색", self.show_word_headings).clicked()
            {
                self.show_word_headings = !self.show_word_headings;
                self.show_navigator = true;
            }
            if ribbon_button(ui, "▤", "탐색 영역", self.show_navigator).clicked() {
                self.show_navigator = !self.show_navigator;
            }
            if ribbon_button(ui, "▣", "쪽 윤곽", self.show_page_outline).clicked() {
                self.show_page_outline = !self.show_page_outline;
            }
            if ribbon_button(ui, "¶", "문단 부호", self.show_paragraph_marks)
                .on_hover_text("편집 가능 텍스트의 끝과 입력한 줄바꿈 표시").clicked() {
                self.show_paragraph_marks = !self.show_paragraph_marks;
            }
            let fullscreen = ui.input(|input| input.viewport().fullscreen.unwrap_or(false));
            if ribbon_button(ui, "⛶", "전체 화면", fullscreen).clicked() {
                ui.ctx().send_viewport_cmd(ViewportCommand::Fullscreen(!fullscreen));
            }
            ui.separator();
            ComboBox::from_id_salt("ribbon-zoom")
                .selected_text(format!("확대 {:.0}%", self.zoom))
                .show_ui(ui, |ui| {
                    for zoom in [50.0, 75.0, 100.0, 125.0, 150.0, 200.0] {
                        ui.selectable_value(&mut self.zoom, zoom, format!("{zoom:.0}%"));
                    }
                });
        });
    }

    fn clipboard_tools(&self, ui: &mut Ui, action: &mut Option<Action>) {
        ui.add_enabled_ui(self.text.is_some(), |ui| {
            if self.extension == "DOC" {
                let selection = self.selection(ui.ctx());
                let stable = self.text_edit().is_none();
                ui.menu_button("서식 포함 클립보드", |ui| {
                    if ui.add_enabled(stable && selection.is_some_and(|[start, end]| start < end),
                        Button::new("선택한 글자 복사")).clicked()
                    {
                        *action = Some(("word_copy_text", Value::Null));
                        ui.close();
                    }
                    ui.add_enabled_ui(stable && selection.is_some() && self.word_text_copied, |ui| {
                        for (label, value) in [
                            ("원본 런 서식 유지", "source"),
                            ("대상 서식과 병합", "merge"),
                            ("텍스트만 붙여넣기", "text"),
                        ] {
                            if ui.button(label).clicked() {
                                *action = Some(("word_paste_text", json!(value)));
                                ui.close();
                            }
                        }
                    });
                }).response.on_hover_text("현재 문서의 이 편집 창에서 복사하고 붙여넣기");
            }
            for (icon, label, shortcut, operation) in [
                ("✂", "잘라내기", "Ctrl/⌘+X", "cut"),
                ("▧", "복사", "Ctrl/⌘+C", "copy"),
                ("▣", "붙여넣기", "Ctrl/⌘+V", "paste"),
                ("▥", "전체 선택", "Ctrl/⌘+A · 현재 편집 영역", "select_all"),
            ] {
                if ribbon_button(ui, icon, label, false).on_hover_text(shortcut).clicked() {
                    *action = Some((operation, Value::Null));
                }
            }
        });
    }

    pub(super) fn has_selected_text(&self) -> bool {
        self.selected.is_some_and(|target| {
            self.objects
                .iter()
                .any(|item| item.target == target && item.text.is_some())
        })
    }

    fn office_character_tools(&mut self, ui: &mut Ui, action: &mut Option<Action>) {
        let text = self.has_selected_text();
        let legacy = self.extension == "DOC";
        self.font_picker(ui, action);
        let current_size = self.current_text_size(ui.ctx());
        let caret_color = self.caret_text_color(ui.ctx(), self.color);
        ui.add_enabled_ui(text, |ui| {
            let size_button = ui.add_sized(
                [36.0, ui.spacing().interact_size.y],
                Button::new(current_size.to_string()).truncate(),
            );
            Popup::menu(&size_button).show(|ui| {
                for value in [
                    8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 44, 54, 72, 96, 120,
                ] {
                    if ui.selectable_label(value == current_size, value.to_string()).clicked() {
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
            if self.extension == "DOCM" {
                for (label, tip, operation) in [
                    ("S", "취소선", "strike"),
                    ("X²", "위 첨자", "superscript"),
                    ("X₂", "아래 첨자", "subscript"),
                ] {
                    if ui.button(label).on_hover_text(tip).clicked() {
                        *action = Some((operation, Value::Null));
                    }
                }
            }
            if legacy {
                ui.menu_button("글자 효과", |ui| {
                    for (label, operation, value) in [
                        ("취소선", "strike", Value::Null),
                        ("위 첨자", "word_script", json!("superscript")),
                        ("아래 첨자", "word_script", json!("subscript")),
                        ("첨자 해제", "word_script", json!("baseline")),
                        ("직접 글자 서식 지우기", "word_clear", Value::Null),
                    ] {
                        if ui.button(label).clicked() {
                            *action = Some((operation, value));
                            ui.close();
                        }
                    }
                });
                menu_options(ui, action, "강조색", "word_highlight", [
                    ("노랑", json!("yellow")), ("초록", json!("green")), ("하늘", json!("cyan")),
                    ("자홍", json!("magenta")), ("파랑", json!("blue")), ("빨강", json!("red")),
                    ("강조 없음", json!("none")),
                ]);
                let range = self.selection(ui.ctx()).is_some_and(|[first, last]| first < last);
                let stable = self.text_edit().is_none();
                ui.add_enabled_ui(range && stable, |ui| {
                    menu_options(ui, action, "대소문자 변환", "word_case", [
                        ("대문자로", json!("upper")), ("소문자로", json!("lower")),
                    ]);
                });
                ui.menu_button("서식 복사", |ui| {
                    for (enabled, label, operation) in [
                        (range && stable, "선택 범위 서식 복사", "word_copy_format"),
                        (range && self.word_format_copied, "선택 범위에 서식 적용", "word_paste_format"),
                    ] {
                        if ui.add_enabled(enabled, Button::new(label)).clicked() {
                            *action = Some((operation, Value::Null));
                            ui.close();
                        }
                    }
                });
            }
            for (label, color, operation) in [
                ("글자색", &mut self.color, "color"),
                ("강조색", &mut self.highlight, "highlight"),
            ] {
                if operation == "highlight" && self.format == Format::Word && self.extension != "DOCM" {
                    continue;
                }
                let shown = if operation == "color" { caret_color } else { *color };
                ui.menu_button(RichText::new(label).color(shown), |ui| {
                    if operation == "highlight" && self.extension == "DOCM" && ui.button("없음").clicked() {
                        *action = Some((operation, json!("none")));
                        ui.close();
                    }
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
        self.caret_format_indicator(ui);
    }

    fn office_paragraph_tools(&mut self, ui: &mut Ui, action: &mut Option<Action>) {
        if self.extension == "DOC" {
            ui.add_enabled_ui(self.text_edit().is_none(), |ui| {
                ui.menu_button("문서 기본 글꼴", |ui| {
                    let label = ui.label("글꼴 이름");
                    ui.add(TextEdit::singleline(&mut self.word_default_font).char_limit(120))
                        .labelled_by(label.id);
                    let font = self.word_default_font.trim();
                    if ui.add_enabled(!font.is_empty(), Button::new("기본 글꼴 적용")).clicked() {
                        *action = Some(("word_defaults", json!({"property":"font", "value":font})));
                        ui.close();
                    }
                });
                menu_options(ui, action, "문서 기본 간격", "word_defaults", [
                    ("문단 위 간격 0 pt", json!({"property":"space_before", "value":0})),
                    ("문단 위 간격 6 pt", json!({"property":"space_before", "value":6})),
                    ("문단 위 간격 12 pt", json!({"property":"space_before", "value":12})),
                    ("문단 아래 간격 0 pt", json!({"property":"space_after", "value":0})),
                    ("문단 아래 간격 6 pt", json!({"property":"space_after", "value":6})),
                    ("문단 아래 간격 12 pt", json!({"property":"space_after", "value":12})),
                    ("줄 간격 1줄", json!({"property":"line_spacing", "value":240})),
                    ("줄 간격 1.5줄", json!({"property":"line_spacing", "value":360})),
                    ("줄 간격 2줄", json!({"property":"line_spacing", "value":480})),
                ]);
            });
        }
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
                if self.extension == "DOCM" {
                    ui.menu_button("간격과 들여쓰기", |ui| {
                        for (label, key, points) in [
                            ("위 간격", "space_before", [0, 6, 12]),
                            ("아래 간격", "space_after", [0, 6, 12]),
                            ("왼쪽 들여쓰기", "indent_left", [0, 18, 36]),
                            ("오른쪽 들여쓰기", "indent_right", [0, 18, 36]),
                            ("첫 줄 들여쓰기·내어쓰기", "first_line", [-18, 0, 18]),
                        ] {
                            ui.menu_button(label, |ui| {
                                for point in points {
                                    if ui.button(format!("{point} pt")).clicked() {
                                        *action = Some(("word_paragraph", json!({(key): point * 20})));
                                        ui.close();
                                    }
                                }
                            });
                        }
                        ui.menu_button("줄 간격", |ui| {
                            for (label, line) in [("1", 240), ("1.5", 360), ("2", 480)] {
                                if ui.button(label).clicked() {
                                    *action = Some(("word_paragraph", json!({"line_spacing":line})));
                                    ui.close();
                                }
                            }
                        });
                    });
                    ui.menu_button("페이지 흐름", |ui| {
                        for (label, key) in [
                            ("문단 앞에서 페이지 나누기", "page_break_before"),
                            ("다음 문단과 함께", "keep_next"),
                            ("문단 줄 함께", "keep_lines"),
                            ("홀로 남은 줄 방지", "widow_control"),
                        ] {
                            ui.menu_button(label, |ui| {
                                for (label, enabled) in [("켜기", true), ("끄기", false)] {
                                    if ui.button(label).clicked() {
                                        *action = Some(("word_paragraph", json!({(key): enabled})));
                                        ui.close();
                                    }
                                }
                            });
                        }
                    });
                }
                if self.extension == "DOC" {
                    self.legacy_paragraph_tools(ui, action);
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

    fn legacy_paragraph_tools(&mut self, ui: &mut Ui, action: &mut Option<Action>) {
        menu_options(ui, action, "목록", "word_list", [
            ("글머리표", json!("bullet")), ("번호 매기기", json!("decimal")),
            ("1부터 다시 시작", json!("restart")), ("목록 해제", json!("remove")),
        ]);
        ui.add_enabled_ui(!self.word_styles.is_empty(), |ui| {
            ui.menu_button("문단 스타일", |ui| {
                ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                    for style in &self.word_styles {
                        if ui.button(&style.name).clicked() {
                            *action = Some(("word_style", json!(style.id)));
                            ui.close();
                        }
                    }
                });
                ui.separator();
                let label = ui.label("문단 스타일 이름");
                ui.add(TextEdit::singleline(&mut self.word_style_name).char_limit(60))
                    .labelled_by(label.id);
                let name = self.word_style_name.trim();
                for (label, mode) in [("현재 문단에서 만들기", "create"), ("현재 문단으로 갱신", "update")] {
                    if ui.add_enabled(!name.is_empty(), Button::new(label)).clicked() {
                        *action = Some(("word_style_define", json!({"mode":mode, "name":name})));
                        ui.close();
                    }
                }
            });
        });
        ui.menu_button("간격·들여쓰기", |ui| {
            for (label, property, values) in [
                ("줄 간격", "line_spacing", &[("1줄", 240), ("1.5줄", 360), ("2줄", 480)][..]),
                ("문단 위 간격", "space_before", &[("0 pt", 0), ("6 pt", 6), ("12 pt", 12), ("18 pt", 18)]),
                ("문단 아래 간격", "space_after", &[("0 pt", 0), ("6 pt", 6), ("12 pt", 12), ("18 pt", 18)]),
                ("왼쪽 들여쓰기", "left_indent", &[("0 pt", 0), ("18 pt", 18), ("36 pt", 36)]),
                ("오른쪽 들여쓰기", "right_indent", &[("0 pt", 0), ("18 pt", 18), ("36 pt", 36)]),
                ("첫 줄", "first_line", &[("기본", 0), ("들여쓰기 18 pt", 18), ("내어쓰기 18 pt", -18)]),
                ("오른쪽 탭", "right_tab", &[("72 pt", 72), ("144 pt", 144), ("216 pt", 216)]),
            ] {
                menu_options(ui, action, label, "word_paragraph", values.iter().map(|(name, value)|
                    (*name, json!({"property":property, "value":value}))));
                if action.is_some() {
                    ui.close();
                }
            }
        });
        menu_options(ui, action, "문단 방향", "word_paragraph", [
            ("왼쪽에서 오른쪽", json!({"property":"direction", "value":"ltr"})),
            ("오른쪽에서 왼쪽", json!({"property":"direction", "value":"rtl"})),
        ]);
        ui.menu_button("테두리·음영", |ui| {
            for (label, property, value) in [
                ("아래쪽 테두리", "bottom_border", json!(true)),
                ("아래쪽 테두리 없음", "bottom_border", json!(false)),
                ("노란 음영", "shading", json!("FFF2CC")),
                ("파란 음영", "shading", json!("DDEBF7")),
                ("음영 없음", "shading", json!("clear")),
            ] {
                if ui.button(label).clicked() {
                    *action = Some(("word_paragraph", json!({"property":property, "value":value})));
                    ui.close();
                }
            }
        });
        ui.menu_button("문단 페이지 흐름", |ui| {
            for (label, property) in [
                ("다음 문단과 함께", "keep_next"),
                ("문단 나누지 않기", "keep_lines"),
                ("고아·과부 방지", "widow_control"),
            ] {
                menu_options(ui, action, label, "word_paragraph", [("설정", true), ("해제", false)]
                    .map(|(name, value)| (name, json!({"property":property, "value":value}))));
                if action.is_some() {
                    ui.close();
                }
            }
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

fn ribbon_button(ui: &mut Ui, icon: &str, label: &str, active: bool) -> Response {
    let (rect, response) = ui.allocate_exact_size(vec2(66.0, 42.0), Sense::click());
    response.widget_info(|| WidgetInfo::labeled(WidgetType::Button, ui.is_enabled(), label));
    let style = ui.style().interact_selectable(&response, active);
    let painter = ui.painter();
    painter.rect(rect, 5, style.weak_bg_fill, style.bg_stroke, StrokeKind::Inside);
    painter.text(
        rect.center_top() + vec2(0.0, 11.0), Align2::CENTER_CENTER, icon,
        FontId::proportional(16.0), style.text_color(),
    );
    painter.text(
        rect.center_bottom() - vec2(0.0, 11.0), Align2::CENTER_CENTER, label,
        FontId::proportional(12.0), style.text_color(),
    );
    response
}

fn menu_options<'a>(
    ui: &mut Ui, action: &mut Option<Action>, label: &str, operation: &'static str,
    options: impl IntoIterator<Item = (&'a str, Value)>,
) {
    ui.menu_button(label, |ui| {
        for (label, value) in options {
            if ui.button(label).clicked() {
                *action = Some((operation, value));
                ui.close();
            }
        }
    });
}
