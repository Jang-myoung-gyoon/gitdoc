use eframe::egui::*;
use serde_json::{Value, json};
use std::collections::BTreeMap;

struct Block {
    id: u64,
    section: String,
    text: String,
    odt: bool,
    top_level: bool,
}

pub struct Editor {
    blocks: Vec<Block>,
    changes: BTreeMap<u64, String>,
    selected: usize,
    query: String,
    formatting: BTreeMap<u64, Value>,
    commands: Vec<Value>,
    rows: u32,
    columns: u32,
}

impl Editor {
    pub fn new(data: &Value) -> Self {
        let blocks = data
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|block| {
                Some(Block {
                    id: block["id"].as_u64()?,
                    section: block["section"].as_str()?.into(),
                    text: block["text"].as_str()?.into(),
                    odt: block["format"] == "odt",
                    top_level: block["top_level"] == true,
                })
            })
            .collect();
        Self {
            blocks,
            changes: BTreeMap::new(),
            selected: 0,
            query: String::new(),
            formatting: BTreeMap::new(),
            commands: Vec::new(),
            rows: 2,
            columns: 2,
        }
    }

    pub fn has_changes(&self) -> bool {
        !self.changes.is_empty() || !self.formatting.is_empty() || !self.commands.is_empty()
    }

    fn is_odt(&self) -> bool {
        self.blocks.first().is_some_and(|block| block.odt)
    }

    pub fn replacement_fields(&self, find: &str, replacement: &str) -> Value {
        if self.is_odt() {
            json!({"operation": "edit_odt_native_text", "find": find, "replacement": replacement})
        } else {
            json!({"find": find, "replacement": replacement})
        }
    }

    pub fn fields(&self) -> Value {
        let changes: Vec<_> = self
            .blocks
            .iter()
            .filter_map(|block| {
                let update = self.changes.get(&block.id);
                let formatting = self.formatting.get(&block.id);
                if update.is_none() && formatting.is_none() {
                    return None;
                }
                let mut change = json!({"id": block.id, "text": update.unwrap_or(&block.text)});
                if let Some(formatting) = formatting {
                    change["style"] = formatting["style"].clone();
                    change["paragraph"] = formatting["paragraph"].clone();
                    if let Some(selection) = formatting.get("selection") {
                        change["selection"] = selection.clone();
                    }
                }
                Some(change)
            })
            .collect();
        let operation = if self.is_odt() && !self.changes.is_empty() {
            "edit_odt_native_text"
        } else if self.commands.is_empty() {
            "edit_blocks"
        } else {
            "edit_odt"
        };
        if self.commands.is_empty() {
            json!({"operation": operation, "changes": changes})
        } else if changes.is_empty() {
            json!({"operation": operation, "commands": self.commands})
        } else {
            json!({"operation": operation, "changes": changes, "commands": self.commands})
        }
    }

    fn odt_controls(
        &mut self,
        ui: &mut Ui,
        id: u64,
        nonempty: bool,
        top_level: bool,
        selection: Option<[usize; 2]>,
    ) {
        let format = self
            .formatting
            .entry(id)
            .or_insert_with(|| json!({"style": {}, "paragraph": {}}));
        let selection = json!(selection);
        let same_range = format["style"] == json!({}) || format["selection"] == selection;
        ui.horizontal_wrapped(|ui| {
            ui.label(if selection.is_null() { "글자 서식 · 문단 조각 전체" } else { "글자 서식 · 선택 영역" });
            for (key, label) in [
                ("bold", "굵게"),
                ("italic", "기울임"),
                ("underline", "밑줄"),
            ] {
                let style = format["style"].as_object_mut().expect("text style");
                let value = style.get(key).and_then(Value::as_bool);
                let label = match value {
                    Some(true) => format!("{label} 적용"),
                    Some(false) => format!("{label} 해제"),
                    None => label.into(),
                };
                if ui.add_enabled(nonempty && same_range, Button::new(label)).clicked() {
                    match value {
                        None => {
                            style.insert(key.into(), json!(true));
                        }
                        Some(true) => {
                            style.insert(key.into(), json!(false));
                        }
                        Some(false) => {
                            style.remove(key);
                        }
                    }
                    let target = format.as_object_mut().expect("ODT formatting");
                    if selection.is_null() || target["style"] == json!({}) {
                        target.remove("selection");
                    } else {
                        target.insert("selection".into(), selection.clone());
                    }
                }
            }
            if !same_range {
                ui.weak("이 문단 조각의 글자 서식을 저장하거나 변경을 취소한 뒤 다른 범위를 편집하세요.");
            }
        });
        ui.horizontal_wrapped(|ui| {
            let paragraph = format["paragraph"]
                .as_object_mut()
                .expect("paragraph style");
            ComboBox::from_id_salt("odt-alignment")
                .selected_text(match paragraph.get("align").and_then(Value::as_str) {
                    Some("left") => "왼쪽",
                    Some("center") => "가운데",
                    Some("right") => "오른쪽",
                    Some("justify") => "양쪽",
                    _ => "문단 정렬",
                })
                .show_ui(ui, |ui| {
                    for (value, label) in [
                        ("", "현재 정렬"),
                        ("left", "왼쪽"),
                        ("center", "가운데"),
                        ("right", "오른쪽"),
                        ("justify", "양쪽"),
                    ] {
                        let selected = paragraph.get("align").and_then(Value::as_str).unwrap_or("");
                        if ui.selectable_label(selected == value, label).clicked() {
                            if value.is_empty() {
                                paragraph.remove("align");
                            } else {
                                paragraph.insert("align".into(), json!(value));
                            }
                        }
                    }
                });
            ComboBox::from_id_salt("odt-heading")
                .selected_text(match paragraph.get("heading").and_then(Value::as_u64) {
                    Some(0) => "본문 문단",
                    Some(1) => "제목 1",
                    Some(2) => "제목 2",
                    Some(3) => "제목 3",
                    _ => "개요 수준",
                })
                .show_ui(ui, |ui| {
                    for (level, label) in ["본문 문단", "제목 1", "제목 2", "제목 3"]
                        .into_iter()
                        .enumerate()
                    {
                        let selected =
                            paragraph.get("heading").and_then(Value::as_u64) == Some(level as u64);
                        if ui.selectable_label(selected, label).clicked() {
                            paragraph.insert("heading".into(), json!(level));
                        }
                    }
                });
            let page_break = paragraph.contains_key("page_break");
            if ui
                .selectable_label(page_break, "문단 앞에서 페이지 나누기")
                .clicked()
            {
                if page_break {
                    paragraph.remove("page_break");
                } else {
                    paragraph.insert("page_break".into(), json!(true));
                }
            }
        });
        if format["style"] == json!({}) && format["paragraph"] == json!({}) {
            self.formatting.remove(&id);
        }
        ui.horizontal_wrapped(|ui| {
            if top_level {
                ui.label("행");
                ui.add(DragValue::new(&mut self.rows).range(1..=100));
                ui.label("열");
                ui.add(DragValue::new(&mut self.columns).range(1..=50));
                if ui
                    .add_enabled(self.commands.len() < 100, Button::new("표 삽입"))
                    .clicked()
                {
                    self.commands
                        .push(json!({"operation":"insert_table", "block":id,
                                              "rows":self.rows, "columns":self.columns}));
                }
            }
            for (kind, label) in [("rectangle", "사각형 삽입"), ("ellipse", "타원 삽입")] {
                if ui
                    .add_enabled(self.commands.len() < 100, Button::new(label))
                    .clicked()
                {
                    self.commands
                        .push(json!({"operation":"insert_shape", "block":id, "kind":kind,
                                              "width":"30mm", "height":"15mm", "fill":"4d79aa"}));
                }
            }
            if ui
                .add_enabled(!self.commands.is_empty(), Button::new("마지막 삽입 취소"))
                .clicked()
            {
                self.commands.pop();
            }
            if !self.commands.is_empty() {
                ui.label(format!("삽입 {}개", self.commands.len()));
            }
        });
    }

    pub fn show(&mut self, ui: &mut Ui) {
        if self.blocks.is_empty() {
            ui.weak("편집할 수 있는 본문 텍스트가 없습니다.");
            return;
        }
        ui.add(TextEdit::singleline(&mut self.query).hint_text("문단 또는 슬라이드 내용 검색"));
        let query = self.query.to_lowercase();
        ScrollArea::vertical()
            .id_salt("blocks")
            .max_height(145.0)
            .show(ui, |ui| {
                for (index, block) in self.blocks.iter().enumerate() {
                    let value = self
                        .changes
                        .get(&block.id)
                        .map_or(block.text.as_str(), String::as_str);
                    if !query.is_empty()
                        && !value.to_lowercase().contains(&query)
                        && !block.section.to_lowercase().contains(&query)
                    {
                        continue;
                    }
                    let preview: String = value.chars().take(90).collect();
                    let changed = if self.changes.contains_key(&block.id)
                        || self.formatting.contains_key(&block.id)
                    {
                        " · 수정됨"
                    } else {
                        ""
                    };
                    if ui
                        .selectable_label(
                            self.selected == index,
                            format!("{} · {}{}\n{preview}", block.section, block.id, changed),
                        )
                        .clicked()
                    {
                        self.selected = index;
                    }
                }
            });
        let block = &self.blocks[self.selected];
        let update = self
            .changes
            .entry(block.id)
            .or_insert_with(|| block.text.clone());
        ui.separator();
        let text = ui.label("본문");
        // An outside press starts moving focus to another control. Stop taking
        // body input at that press, including while the save button is held.
        let previous_focus_policy = block.odt.then(|| {
            ui.memory_mut(|memory| {
                std::mem::replace(
                    &mut memory.options.input_options.surrender_focus_on,
                    SurrenderFocusOn::Presses,
                )
            })
        });
        let output = TextEdit::multiline(update)
            .id_salt(("office-body", block.id))
            .desired_rows(4)
            .desired_width(f32::INFINITY)
            .return_key(None)
            .show(ui);
        if let Some(previous) = previous_focus_policy {
            ui.memory_mut(|memory| memory.options.input_options.surrender_focus_on = previous);
        }
        if output.response.labelled_by(text.id).changed() {
            if block.odt {
                // Formatting range offsets refer to the text at the time of formatting.
                if let Some(format) = self.formatting.get_mut(&block.id) {
                    format["style"] = json!({});
                    format
                        .as_object_mut()
                        .expect("ODT formatting")
                        .remove("selection");
                }
            } else {
                *update = update.replace(['\r', '\n', '\t'], " ");
            }
        }
        let (id, odt, top_level) = (block.id, block.odt, block.top_level);
        let unchanged = *update == block.text;
        let nonempty = !update.is_empty();
        if unchanged {
            self.changes.remove(&id);
        }
        if odt {
            let selection = output
                .cursor_range
                .or_else(|| output.state.cursor.char_range())
                .filter(|range| !range.is_empty())
                .map(|range| range.sorted_cursors().map(|cursor| cursor.index));
            self.odt_controls(ui, id, nonempty, top_level, selection);
        }
        if ui
            .add_enabled(
                !unchanged || self.formatting.contains_key(&id),
                Button::new("이 단락 변경 취소"),
            )
            .clicked()
        {
            self.changes.remove(&id);
            self.formatting.remove(&id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn odt_body_text_uses_the_preservation_gate() {
        let mut editor = Editor::new(&json!([{
            "id": 2, "section": "본문", "text": "수량 12개", "format": "odt", "top_level": true
        }]));
        editor.changes.insert(2, "수량 18개".into());
        assert_eq!(
            editor.fields(),
            json!({"operation": "edit_odt_native_text", "changes": [{"id": 2, "text": "수량 18개"}]})
        );
        assert_eq!(
            editor.replacement_fields("12", "18"),
            json!({"operation": "edit_odt_native_text", "find": "12", "replacement": "18"})
        );
        editor
            .formatting
            .insert(2, json!({"style":{"bold":true},"paragraph":{}}));
        assert_eq!(editor.fields()["operation"], "edit_odt_native_text");
        assert_eq!(editor.fields()["changes"][0]["style"]["bold"], true);
        editor.formatting.clear();
        editor
            .commands
            .push(json!({"operation":"insert_table","block":2,"rows":2,"columns":2}));
        assert_eq!(editor.fields()["operation"], "edit_odt_native_text");
        assert_eq!(editor.fields()["commands"][0]["operation"], "insert_table");
    }

    #[test]
    fn odt_editor_controls_submit_native_formatting_and_objects() {
        let ctx = Context::default();
        let mut editor = Editor::new(&json!([{
            "id": 5, "section": "본문", "text": "Before Alpha After", "format": "odt", "top_level": true
        }]));
        let frame = |editor: &mut Editor, events| {
            ctx.run(
                RawInput {
                    events,
                    ..Default::default()
                },
                |ctx| {
                    CentralPanel::default().show(ctx, |ui| editor.show(ui));
                },
            )
        };
        let click = |editor: &mut Editor, label| {
            let find = |output: FullOutput| {
                output
                    .shapes
                    .into_iter()
                    .find_map(|shape| match shape.shape {
                        epaint::Shape::Text(text) if text.galley.job.text == label => {
                            Some(text.pos + text.galley.size() / 2.0)
                        }
                        _ => None,
                    })
            };
            let point = find(frame(editor, vec![])).expect("visible control");
            for pressed in [true, false] {
                frame(
                    editor,
                    vec![
                        Event::PointerMoved(point),
                        Event::PointerButton {
                            pos: point,
                            pressed,
                            button: PointerButton::Primary,
                            modifiers: Modifiers::NONE,
                        },
                    ],
                );
            }
        };
        assert!(!editor.has_changes());
        let body = frame(&mut editor, vec![])
            .shapes
            .into_iter()
            .filter_map(|shape| match shape.shape {
                epaint::Shape::Text(text) if text.galley.job.text == "Before Alpha After" => {
                    Some(text)
                }
                _ => None,
            })
            .last()
            .expect("editable text");
        let point = |index| {
            body.pos
                + body
                    .galley
                    .pos_from_cursor(text::CCursor::new(index))
                    .center()
                    .to_vec2()
        };
        for (index, pressed) in [(12, Some(true)), (7, None), (7, Some(false))] {
            let pos = point(index);
            let mut events = vec![Event::PointerMoved(pos)];
            if let Some(pressed) = pressed {
                events.push(Event::PointerButton {
                    pos,
                    pressed,
                    button: PointerButton::Primary,
                    modifiers: Modifiers::NONE,
                });
            }
            frame(&mut editor, events);
        }
        click(&mut editor, "굵게");
        click(&mut editor, "표 삽입");
        click(&mut editor, "타원 삽입");
        assert_eq!(
            editor.fields(),
            json!({
               "operation": "edit_odt",
               "changes": [{"id":5,"text":"Before Alpha After","selection":[7,12],
                            "style":{"bold":true},"paragraph":{}}],
               "commands": [
                   {"operation":"insert_table","block":5,"rows":2,"columns":2},
                   {"operation":"insert_shape","block":5,"kind":"ellipse","width":"30mm","height":"15mm","fill":"4d79aa"}
               ]
            })
        );
        click(&mut editor, "마지막 삽입 취소");
        assert_eq!(editor.fields()["commands"].as_array().unwrap().len(), 1);
    }
}
