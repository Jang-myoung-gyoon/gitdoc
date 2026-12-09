use super::{Editor, Format, button, project};
use eframe::egui::*;
use serde_json::{Value, json};

#[derive(serde::Deserialize)]
pub(super) struct PageCell {
    coordinate: [u32; 2],
    text: Option<String>,
    inline: Option<CellText>,
    #[serde(default)]
    layout: bool,
    #[serde(default)]
    split: bool,
    #[serde(rename = "box")]
    pub(super) bounds: Option<[f32; 4]>,
    span: Option<[u32; 2]>,
}

impl PageCell {
    fn name(&self) -> String {
        let [row, col] = self.coordinate;
        match self.span {
            Some([rows, columns]) => format!("{}행 {}열 · 병합 {rows}×{columns}", row + 1, col + 1),
            None => format!("{}행 {}열", row + 1, col + 1),
        }
    }
}

pub(super) struct CellPaint {
    side: &'static str,
    width: &'static str,
    style: &'static str,
    border_color: [u8; 3],
    background: [u8; 3],
}

impl Default for CellPaint {
    fn default() -> Self {
        Self {
            side: "all",
            width: "0.3",
            style: "solid",
            border_color: [0, 0, 0],
            background: [252, 232, 175],
        }
    }
}

impl CellPaint {
    fn show(&mut self, ui: &mut Ui, mut apply: impl FnMut(&str, Value)) {
        let rgb = |[r, g, b]: [u8; 3]| format!("#{r:02X}{g:02X}{b:02X}");
        ui.menu_button("셀 테두리", |ui| {
            ui.horizontal_wrapped(|ui| {
                for (label, value) in [
                    ("네 면", "all"),
                    ("왼쪽", "left"),
                    ("오른쪽", "right"),
                    ("위", "top"),
                    ("아래", "bottom"),
                ] {
                    ui.selectable_value(&mut self.side, value, label);
                }
            });
            ui.horizontal(|ui| {
                ui.selectable_value(&mut self.style, "solid", "실선");
                ui.selectable_value(&mut self.style, "none", "선 없음");
            });
            ui.add_enabled_ui(self.style == "solid", |ui| {
                ui.horizontal(|ui| {
                    for (label, value) in [
                        ("0.2 mm", "0.2"),
                        ("0.3 mm", "0.3"),
                        ("0.5 mm", "0.5"),
                        ("0.7 mm", "0.7"),
                    ] {
                        ui.selectable_value(&mut self.width, value, label);
                    }
                });
                let label = ui.label("선 색");
                ui.color_edit_button_srgb(&mut self.border_color)
                    .labelled_by(label.id);
            });
            if ui.button("테두리 적용").clicked() {
                apply(
                    "border",
                    json!({"side":self.side, "style":self.style,
                    "width":self.width, "color":rgb(self.border_color)}),
                );
                ui.close();
            }
        })
        .response
        .on_hover_text("선택 범위의 각 셀에 지정한 면의 테두리를 적용합니다.");
        ui.menu_button("셀 배경", |ui| {
            let label = ui.label("배경색");
            ui.color_edit_button_srgb(&mut self.background)
                .labelled_by(label.id);
            if ui.button("배경색 적용").clicked() {
                apply("background", json!(rgb(self.background)));
                ui.close();
            }
            if ui.button("배경 없음").clicked() {
                apply("background", Value::Null);
                ui.close();
            }
        })
        .response
        .on_hover_text("선택 범위의 각 셀에 단색 배경을 적용합니다.");
    }
}

pub(super) struct CellDraft {
    text: String,
    focus: bool,
    paste: bool,
}

#[derive(Clone, Copy)]
pub(super) enum GridRemoval {
    Row,
    Column,
}

impl GridRemoval {
    fn action(self) -> (&'static str, &'static str) {
        match self {
            Self::Row => ("줄 지우기", "row_delete"),
            Self::Column => ("칸 지우기", "col_delete"),
        }
    }
}

impl Editor {
    pub(super) fn selected_table_cell(&self) -> Option<&PageCell> {
        self.page_tables
            .get(self.selected_table?)?
            .cells
            .get(self.selected_cell?)
    }

    pub(super) fn selected_cell_bounds(&self, canvas: Rect) -> Option<Rect> {
        let first = project(canvas, self.selected_table_cell()?.bounds?);
        let end = self
            .cell_range_end
            .and_then(|index| self.page_tables.get(self.selected_table?)?.cells.get(index));
        Some(
            end.and_then(|cell| cell.bounds)
                .map_or(first, |bounds| first.union(project(canvas, bounds))),
        )
    }

    pub(super) fn select_table_at(&mut self, canvas: Rect, pointer: Option<Pos2>, extend: bool) {
        let first = self.selected_cell;
        let selected = self.selected_table;
        self.selected_table = None;
        self.selected_cell = None;
        self.cell_range_end = None;
        let Some(point) = pointer else { return };
        let mut tables = self.page_tables.iter().enumerate().filter(|(_, table)| {
            table
                .bounds
                .is_some_and(|bounds| project(canvas, bounds).contains(point))
        });
        if let Some((index, table)) = tables.next()
            && tables.next().is_none()
        {
            self.selected_table = Some(index);
            if self.toolbar_tab != super::toolbar::Tab::Table {
                self.toolbar_tab = super::toolbar::Tab::Table;
                self.toolbar_more = false;
            }
            let mut cells = table.cells.iter().enumerate().filter(|(_, cell)| {
                cell.bounds
                    .is_some_and(|bounds| project(canvas, bounds).contains(point))
            });
            if let Some((index, _)) = cells.next()
                && cells.next().is_none()
            {
                self.selected_cell = Some(index);
                if extend
                    && selected == self.selected_table
                    && let Some(anchor) = first
                    && anchor != index
                {
                    self.selected_cell = first;
                    self.cell_range_end = Some(index);
                }
            }
        }
    }

    pub(super) fn table_grid_tools(
        &mut self,
        ui: &mut Ui,
        action: &mut Option<(&'static str, Value)>,
    ) {
        if self.format != Format::Hangul && self.extension != "doc" {
            return;
        }
        let Some(table) = self.selected_table.and_then(|i| self.page_tables.get(i)) else {
            return;
        };
        let coordinate = self.selected_table_cell().map(|cell| cell.coordinate);
        let doc_rows = self.extension == "doc" && !table.cells.is_empty();
        let enabled = (table.editable_grid || doc_rows)
            && coordinate.is_some()
            && self.cell_range_end.is_none()
            && self.text_edit().is_none();
        ui.add_enabled_ui(enabled, |ui| {
            ui.menu_button("줄/칸 편집", |ui| {
                for (label, change) in [
                    ("위에 줄 추가", "row_above"),
                    ("아래에 줄 추가", "row_below"),
                    ("왼쪽에 칸 추가", "col_left"),
                    ("오른쪽에 칸 추가", "col_right"),
                ] {
                    let row_boundary = coordinate.and_then(|[row, _]| match change {
                        "row_above" => Some(row),
                        "row_below" => Some(row + 1),
                        _ => None,
                    });
                    let safe_row = doc_rows
                        && row_boundary.is_some_and(|boundary| {
                            table.cells.iter().all(|cell| {
                                let row = cell.coordinate[0];
                                let rows = cell.span.map_or(1, |span| span[0]);
                                boundary <= row || boundary >= row + rows
                            })
                        });
                    if ui
                        .add_enabled(table.editable_grid || safe_row, Button::new(label))
                        .clicked()
                        && let Some(coordinate) = coordinate
                    {
                        *action = Some((
                            "edit_table_grid",
                            json!({
                                "address": table.address, "coordinate": coordinate,
                                "digest": self.edit_digest, "change": change
                            }),
                        ));
                        ui.close();
                    }
                }
                ui.separator();
                for (removal, count) in [
                    (GridRemoval::Row, table.rows),
                    (GridRemoval::Column, table.columns),
                ] {
                    if ui
                        .add_enabled(
                            table.editable_grid && count > 1,
                            Button::new(removal.action().0),
                        )
                        .on_disabled_hover_text("마지막 줄이나 칸은 지울 수 없습니다.")
                        .clicked()
                    {
                        self.grid_removal = Some(removal);
                        ui.close();
                    }
                }
            })
            .response
            .on_disabled_hover_text(if !table.editable_grid && !doc_rows {
                "병합·보호 셀 또는 복잡한 표 구조가 있으면 줄과 칸을 편집할 수 없습니다."
            } else {
                "본문 입력을 먼저 반영하고 표의 셀 하나를 선택하세요."
            });
        });
    }

    pub(super) fn grid_dialog(&mut self, ctx: &Context) -> Option<super::Command> {
        let removal = self.grid_removal?;
        let selection = self
            .selected_table
            .and_then(|i| self.page_tables.get(i))
            .zip(self.selected_table_cell());
        let Some((table, cell)) = selection else {
            self.grid_removal = None;
            return None;
        };
        let (label, change) = removal.action();
        let modal = Modal::new(Id::new("hangul-grid-removal")).show(ctx, |ui| {
            ui.heading(label);
            let target = match removal {
                GridRemoval::Row => format!("{}행 전체", cell.coordinate[0] + 1),
                GridRemoval::Column => format!("{}열 전체", cell.coordinate[1] + 1),
            };
            ui.label(format!("{target}와 그 안의 셀 내용을 지웁니다."));
            ui.horizontal(|ui| (ui.button("취소").clicked(), ui.button("지우기").clicked()))
                .inner
        });
        if modal.should_close() || modal.inner.0 {
            self.grid_removal = None;
        } else if modal.inner.1 {
            let value = json!({"address": table.address, "coordinate": cell.coordinate,
                "digest": self.edit_digest, "change": change, "confirmed": true});
            self.grid_removal = None;
            return Some(self.request(ctx, "edit_table_grid", value));
        }
        None
    }

    pub(super) fn table_cell_tools(
        &mut self,
        ui: &mut Ui,
        action: &mut Option<(&'static str, Value)>,
    ) {
        if self.format != Format::Hangul && self.extension != "doc" {
            return;
        }
        let Some(table) = self.selected_table.and_then(|i| self.page_tables.get(i)) else {
            return;
        };
        ui.separator();
        ui.strong("셀 편집");
        let label = self
            .selected_table_cell()
            .map_or_else(|| "셀 선택".into(), PageCell::name);
        if table.cells.is_empty() {
            ui.add_enabled(false, Button::new(label))
                .on_disabled_hover_text("이 페이지에서 편집 가능한 셀을 찾지 못했습니다.");
            return;
        }
        ui.menu_button(label, |ui| {
            ScrollArea::vertical().max_height(220.0).show(ui, |ui| {
                for (index, cell) in table.cells.iter().enumerate() {
                    if ui
                        .selectable_label(self.selected_cell == Some(index), cell.name())
                        .clicked()
                    {
                        self.selected_cell = Some(index);
                        self.cell_range_end = None;
                        self.reveal_table = true;
                        ui.close();
                    }
                }
            });
        })
        .response
        .on_hover_text("행과 열로 셀을 선택합니다. 페이지에서 셀을 눌러 선택할 수도 있습니다.");
        let selected = self.selected_cell;
        let last = self.cell_range_end;
        let selection = selected.map(|index| &table.cells[index]);
        let editable = self.text_edit().is_none();
        if table.cells.len() > 1
            && let Some(index) = selected
        {
            ui.menu_button("범위 끝 선택", |ui| {
                ScrollArea::vertical()
                    .id_salt("range-end")
                    .max_height(200.0)
                    .show(ui, |ui| {
                        for (end, cell) in table
                            .cells
                            .iter()
                            .enumerate()
                            .filter(|(end, _)| *end != index)
                        {
                            if ui
                                .selectable_label(last == Some(end), cell.name())
                                .clicked()
                            {
                                self.cell_range_end = Some(end);
                                self.reveal_table = true;
                                ui.close();
                            }
                        }
                    });
            })
            .response
            .on_hover_text(
                "두 셀 사이의 직사각형 범위를 선택합니다. Shift를 누른 채 끝 셀을 눌러도 됩니다.",
            );
        }
        let last = self.cell_range_end.map(|index| &table.cells[index]);
        if let (Some(first), Some(last)) = (selection, last) {
            ui.label(format!("{} ↔ {}", first.name(), last.name()));
            button(
                ui,
                editable && table.editable_grid,
                "셀 합치기",
                "선택 범위의 내용을 첫 셀에 문단 순서로 합칩니다.",
                || {
                    *action = Some((
                        "edit_table_span",
                        json!({"address": table.address, "digest": self.edit_digest,
                    "coordinate": first.coordinate, "end": last.coordinate, "change": "merge"}),
                    ));
                },
            );
            if ui.button("범위 해제").clicked() {
                self.cell_range_end = None;
            }
            return;
        }
        if let Some(cell) = selection.filter(|cell| cell.span.is_some()) {
            button(
                ui,
                editable && cell.split,
                "병합 셀 나누기",
                "기존 줄·칸 경계로 나누고 내용은 왼쪽 위 셀에 둡니다.",
                || {
                    *action = Some((
                        "edit_table_span",
                        json!({"address": table.address, "digest": self.edit_digest,
                    "coordinate": cell.coordinate, "change": "split"}),
                    ));
                },
            );
            return;
        }
        let text = selection.and_then(|cell| cell.text.clone());
        button(
            ui,
            text.is_some() && self.text_edit().is_none(),
            "셀 내용 편집",
            "선택한 셀의 한 줄 텍스트를 바꿉니다. 입력 중인 본문은 먼저 반영하세요.",
            || {
                self.cell_draft = text.map(|text| CellDraft {
                    text,
                    focus: true,
                    paste: false,
                })
            },
        );
        if self.extension == "doc" {
            if let Some(cell) = selection {
                button(
                    ui,
                    editable && cell.text.is_some(),
                    "범위 붙여넣기",
                    "선택한 셀부터 탭으로 구분한 값을 넣습니다.",
                    || {
                        self.cell_draft = Some(CellDraft {
                            text: String::new(),
                            focus: true,
                            paste: true,
                        });
                    },
                );
                ui.add_enabled_ui(editable, |ui| {
                    ui.menu_button("DOC 표 속성", |ui| {
                        for (label, change, enabled) in [
                            ("내용에 맞춰 너비 계산", "fit_contents", true),
                            ("열 너비 균등 배분", "distribute", true),
                            ("선택한 행까지 머리글 반복", "repeat_headers", true),
                            ("선택한 행부터 머리글 반복 해제", "repeat_headers", false),
                            ("선택한 행을 한 페이지에 유지", "keep_row", true),
                            ("선택한 행의 페이지 분할 허용", "keep_row", false),
                            ("선택한 셀에 연한 파랑 음영 적용", "shade", true),
                            ("선택한 열 기준으로 행 정렬", "sort", true),
                            ("선택한 행 위에서 표 나누기", "split_table", true),
                        ] {
                            if ui.button(label).clicked() {
                                *action = Some((
                                    "doc_table",
                                    json!({
                                        "address": table.address, "digest": self.edit_digest,
                                        "coordinate": cell.coordinate, "change": change,
                                        "enabled": enabled, "color": "DCE8F8"
                                    }),
                                ));
                                ui.close();
                            }
                        }
                    });
                });
            }
            return;
        }
        if let Some(cell) = selection {
            let enabled = editable && table.subdivision;
            ui.add_enabled_ui(enabled, |ui| {
                ui.menu_button("행·열로 나누기", |ui| {
                    ui.label("원래 내용은 왼쪽 위 셀에 남습니다.");
                    for (index, label) in ["나눌 행 수", "나눌 열 수"].into_iter().enumerate() {
                        ui.horizontal(|ui| {
                            let title = ui.label(label);
                            ui.add(DragValue::new(&mut self.subdivision_counts[index]).range(1..=6))
                                .labelled_by(title.id);
                        });
                    }
                    let [rows, columns] = self.subdivision_counts;
                    if ui.add_enabled(rows > 1 || columns > 1, Button::new("나누기 적용"))
                        .on_hover_text("선택한 셀 안에 새 경계를 만듭니다.").clicked() {

                        *action = Some(("edit_table_subdivision", json!({
                            "address":table.address, "digest":self.edit_digest, "coordinate":cell.coordinate,
                            "rows":rows, "columns":columns
                        })));
                        ui.close();
                    }
                }).response.on_disabled_hover_text("병합·보호되지 않은 일반 표에서 한 셀을 선택하세요.");
            });
        }
    }

    pub(super) fn restore_table_selection(&mut self, selection: &Value) {
        let Ok(address) = serde_json::from_value::<Vec<u32>>(selection["address"].clone()) else {
            return;
        };
        let Ok(coordinate) = serde_json::from_value::<[u32; 2]>(selection["coordinate"].clone())
        else {
            return;
        };
        if let Some((index, table)) = self
            .page_tables
            .iter()
            .enumerate()
            .find(|(_, item)| item.address == address)
        {
            self.selected_table = Some(index);
            self.selected_cell = table
                .cells
                .iter()
                .position(|cell| cell.coordinate == coordinate);
            self.cell_range_end = serde_json::from_value::<[u32; 2]>(selection["end"].clone())
                .ok()
                .and_then(|end| table.cells.iter().position(|cell| cell.coordinate == end));
        }
    }

    pub(super) fn table_layout_tools(
        &mut self,
        ui: &mut Ui,
        action: &mut Option<(&'static str, Value)>,
    ) {
        if self.format != Format::Hangul {
            return;
        }
        let Some(table) = self
            .selected_table
            .and_then(|index| self.page_tables.get(index))
        else {
            return;
        };
        let Some(first) = self.selected_table_cell() else {
            return;
        };
        let last = self.cell_range_end.and_then(|index| table.cells.get(index));
        let mut selection = json!({"address":table.address, "digest":self.edit_digest, "coordinate":first.coordinate});
        if let Some(end) = last {
            selection["end"] = json!(end.coordinate);
        }
        let editable =
            self.text_edit().is_none() && first.layout && last.is_none_or(|cell| cell.layout);
        let mut apply = |change: &str, value: Value| {
            let mut params = selection.clone();
            params["change"] = json!(change);
            params["value"] = value;
            *action = Some(("edit_table_layout", params));
        };
        ui.separator();
        ui.strong("셀 속성");
        ui.add_enabled_ui(editable, |ui| {
            for (menu, change, items) in [
                (
                    "가로 맞춤",
                    "horizontal",
                    [("왼쪽", "left"), ("가운데", "center"), ("오른쪽", "right")],
                ),
                (
                    "세로 맞춤",
                    "vertical",
                    [("위", "TOP"), ("가운데", "CENTER"), ("아래", "BOTTOM")],
                ),
            ] {
                ui.menu_button(menu, |ui| {
                    for (label, value) in items {
                        if ui.button(label).clicked() {
                            apply(change, json!(value));
                            ui.close();
                        }
                    }
                });
            }
            self.cell_paint.show(ui, &mut apply);
            ui.add_enabled_ui(table.layout_grid, |ui| {
                ui.menu_button("셀 크기", |ui| {
                    ui.label("선택한 열과 행 전체에 적용합니다.");
                    for (index, label, button, change) in [
                        (0, "열 너비", "너비 적용", "width"),
                        (1, "최소 행 높이", "높이 적용", "height"),
                    ] {
                        ui.horizontal(|ui| {
                            let title = ui.label(label);
                            let value = &mut self.cell_dimensions_mm[index];
                            ui.add(DragValue::new(value).range(2..=180).suffix(" mm"))
                                .labelled_by(title.id);
                            if ui.button(button).clicked() {
                                apply(change, json!(*value));
                                ui.close();
                            }
                        });
                    }
                })
                .response
                .on_disabled_hover_text(
                    "셀 크기는 병합되지 않은 일반 표에서만 지정할 수 있습니다.",
                );
            });
        });
    }

    pub(super) fn cell_dialog(&mut self, ctx: &Context) -> Option<super::Command> {
        let (Some(table), Some(cell)) = (
            self.selected_table.and_then(|i| self.page_tables.get(i)),
            self.selected_table_cell(),
        ) else {
            self.cell_draft = None;
            return None;
        };
        let name = cell.name();
        let original = cell.text.clone()?;
        let (address, coordinate) = (table.address.clone(), cell.coordinate);
        let draft = self.cell_draft.as_mut()?;
        let modal = Modal::new(Id::new("paged-cell-edit")).show(ctx, |ui| {
            ui.heading(if draft.paste {
                "범위 붙여넣기"
            } else {
                "셀 내용 편집"
            });
            ui.label(name);
            if let Some(error) = &self.error {
                ui.colored_label(ui.visuals().error_fg_color, error);
            }
            let editor = if draft.paste {
                TextEdit::multiline(&mut draft.text)
                    .desired_rows(5)
                    .code_editor()
            } else {
                TextEdit::singleline(&mut draft.text)
            };
            let input = ui.add(editor.desired_width(260.0).hint_text("셀에 넣을 텍스트"));
            if std::mem::take(&mut draft.focus) {
                input.request_focus();
            }
            let changed = if draft.paste {
                !draft.text.is_empty()
            } else {
                draft.text != original
            };
            let enter =
                !draft.paste && input.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter));
            ui.horizontal(|ui| {
                let cancel = ui.button("취소").clicked();
                let apply = ui.add_enabled(changed, Button::new("셀에 적용")).clicked();
                (cancel, changed && (apply || enter))
            })
            .inner
        });
        if modal.should_close() || modal.inner.0 {
            self.cell_draft = None;
        } else if modal.inner.1 {
            let operation = if draft.paste {
                "doc_table"
            } else {
                "edit_table_cell"
            };
            let mut value = json!({"address": address, "coordinate": coordinate,
                                   "digest": self.edit_digest, "text": draft.text});
            if draft.paste {
                value["change"] = json!("paste");
            }
            return Some(self.request(ctx, operation, value));
        }
        None
    }
}

#[derive(serde::Deserialize)]
struct CellText {
    text: String,
    rows: Vec<super::docx_selection::Row>,
    ink: Option<[f32; 4]>,
    size: f32,
    word_id: Option<u64>,
}

#[derive(Clone)]
pub(super) struct CellFocus {
    address: Vec<u32>,
    coordinate: [u32; 2],
    cursor: text::CCursor,
}

#[derive(Clone, Debug, PartialEq)]
struct CellChange(usize, usize, String);

#[derive(Clone)]
struct CellSnapshot {
    value: String,
    range: text::CCursorRange,
    changes: Vec<CellChange>,
}

pub(super) struct InlineCell {
    target: CellFocus,
    original: String,
    value: String,
    selection: text::CCursorRange,
    changes: Vec<CellChange>,
    history: Vec<CellSnapshot>,
    redo: Vec<CellSnapshot>,
    focus: bool,
    composing: Option<CellSnapshot>,
    visible_rows: Vec<super::docx_selection::Row>,
    drag_anchor: Option<text::CCursor>,
    preferred_x: Option<f32>,
    deferred: Vec<Event>,
}

impl InlineCell {
    pub(super) fn widget_id(&self, session: Id, digest: &str) -> Id {
        session.with(("inline-cell", &self.target.address, self.target.coordinate, digest))
    }

    pub(super) fn changed(&self) -> bool {
        self.value != self.original
    }

    pub(super) fn request(&self, digest: &str) -> Value {
        let changes: Vec<_> = self.changes.iter().map(|CellChange(start, end, text)| {
            json!([start, end, text])
        }).collect();
        json!({"address": self.target.address, "coordinate": self.target.coordinate,
               "text": self.value, "changes": changes, "digest": digest})
    }

    fn snapshot(&self) -> CellSnapshot {
        CellSnapshot { value: self.value.clone(), range: self.selection, changes: self.changes.clone() }
    }

    pub(super) fn can_step(&self, redo: bool) -> bool {
        self.composing.is_none() && if redo { !self.redo.is_empty() } else { !self.history.is_empty() }
    }

    pub(super) fn step(&mut self, redo: bool) {
        let before = self.snapshot();
        let next = if redo {
            self.redo.pop().inspect(|_| self.history.push(before))
        } else {
            self.history.pop().inspect(|_| self.redo.push(before))
        };
        if let Some(snapshot) = next {
            self.value = snapshot.value;
            self.selection = snapshot.range;
            self.changes = snapshot.changes;
            self.focus = true;
        }
    }

    pub(super) fn selected_range(&self) -> [usize; 2] {
        self.selection.sorted_cursors().map(|cursor| cursor.index)
    }

    /// The loaded cell text and the current draft, for read-only format lookups.
    pub(super) fn texts(&self) -> (&str, &str) {
        (&self.original, &self.value)
    }

    pub(super) fn refocus(&mut self) {
        self.focus = true;
    }

    pub(super) fn composing(&self) -> bool {
        self.composing.is_some()
    }
}

fn cell_key_filter() -> EventFilter {
    EventFilter { tab: true, horizontal_arrows: true, vertical_arrows: true, escape: false }
}

fn owned_cell_key(event: &Event) -> bool {
    matches!(event, Event::Key {
        key: Key::ArrowLeft | Key::ArrowRight | Key::ArrowUp | Key::ArrowDown | Key::Tab,
        pressed: true, ..
    })
}

fn changed_span(before: &CellSnapshot, after: &str, cursor: usize) -> CellChange {
    let old: Vec<_> = before.value.chars().collect();
    let new: Vec<_> = after.chars().collect();
    // Limit the common edges to the selected range and resulting caret. Repeated
    // characters can belong to different runs and must keep their own formatting.
    let [first, last] = before.range.sorted_cursors().map(|cursor| cursor.index);
    let start = old.iter().zip(&new).take(first.min(cursor)).take_while(|(a, b)| a == b).count();
    let suffix = old[start..].iter().rev().zip(new[start..].iter().rev())
        .take((old.len() - last.min(old.len())).min(new.len() - cursor.min(new.len())))
        .take_while(|(a, b)| a == b).count();
    CellChange(start, old.len() - suffix, new[start..new.len() - suffix].iter().collect())
}

impl Editor {
    pub(super) fn inline_supported(&self) -> bool {
        self.is_docx() || self.format == Format::Hangul
    }

    fn cell_focus_at(&self, canvas: Rect, point: Pos2) -> Option<CellFocus> {
        let table = self.page_tables.get(self.selected_table?)?;
        let cell = self.selected_table_cell()?;
        let layout = cell.inline.as_ref()?;
        let (_, cursor) = super::docx_selection::Row::hit(&layout.rows, canvas, point, false)?;
        Some(CellFocus { address: table.address.clone(), coordinate: cell.coordinate, cursor })
    }

    pub(super) fn track_hangul_cell_pointer(&mut self, ui: &Ui, canvas: Rect) -> bool {
        if self.format != Format::Hangul || !self.engine_ready() || self.track_changes
            || self.saving || self.closing
            || self.inline_cell.as_ref().is_some_and(InlineCell::composing)
        {
            return false;
        }
        let (point, pressed, down, shift) = ui.input(|input| (
            input.pointer.interact_pos(),
            input.pointer.button_pressed(PointerButton::Primary),
            input.pointer.button_down(PointerButton::Primary),
            input.modifiers.shift,
        ));
        let Some(point) = point else { return false };
        if pressed && ui.rect_contains_pointer(canvas)
            && self.inline_cell.is_none() && self.text_edit().is_none() && !shift
            && self.page_tables.iter().any(|table| {
                table.bounds.is_some_and(|bounds| project(canvas, bounds).shrink(1.5).contains(point))
                    && table.cells.iter().any(|cell| cell.inline.is_some()
                        && cell.bounds.is_some_and(|bounds| project(canvas, bounds).contains(point)))
            })
        {
            self.select_table_at(canvas, Some(point), false);
            let inside = self.selected_table.and_then(|index| self.page_tables.get(index))
                .and_then(|table| table.bounds)
                .is_some_and(|bounds| project(canvas, bounds).shrink(1.5).contains(point));
            if inside && let Some(target) = self.cell_focus_at(canvas, point) {
                self.focus_inline(target);
            }
        }
        let Some(edit) = &mut self.inline_cell else { return false };
        let Some(cell) = self.page_tables.iter().find(|table| table.address == edit.target.address)
            .and_then(|table| table.cells.iter().find(|cell| cell.coordinate == edit.target.coordinate))
        else { return false };
        let Some(layout) = &cell.inline else { return false };
        let rows = if edit.visible_rows.is_empty() { &layout.rows } else { &edit.visible_rows };
        if let Some((_, cursor)) = super::docx_selection::Row::hit(rows, canvas, point, false) {
            if pressed && ui.rect_contains_pointer(canvas)
                && cell.bounds.is_some_and(|bounds| project(canvas, bounds).contains(point))
            {
                edit.drag_anchor = Some(if shift { edit.selection.secondary } else { cursor });
                edit.preferred_x = None;
            }
            if let Some(anchor) = edit.drag_anchor {
                edit.selection = text::CCursorRange::two(anchor, cursor);
                edit.focus = true;
                if !down {
                    edit.drag_anchor = None;
                    ui.ctx().request_repaint();
                }
                return true;
            }
        }
        false
    }

    pub(super) fn focus_inline(&mut self, target: CellFocus) {
        self.restore_table_selection(&json!({"address":target.address,"coordinate":target.coordinate}));
        let Some(layout) = self.selected_table_cell().and_then(|cell| cell.inline.as_ref()) else {
            self.error = Some("이 화면에서 편집할 셀의 위치를 확인할 수 없습니다.".into());
            return;
        };
        let original = layout.text.clone();
        let word_id = layout.word_id;
        let cursor = text::CCursor {
            index: target.cursor.index.min(original.chars().count()), ..target.cursor
        };
        self.error = None;
        self.text = None;
        self.selected = word_id.map(|id| super::Target { id, cell: None });
        self.docx_selection.span = None;
        self.inline_cell = Some(InlineCell {
            target, original: original.clone(), value: original,
            selection: text::CCursorRange::one(cursor),
            history: Vec::new(), redo: Vec::new(), changes: Vec::new(),
            focus: true, composing: None, visible_rows: Vec::new(), drag_anchor: None,
            preferred_x: None, deferred: Vec::new(),
        });
    }

    pub(super) fn click_inline_cell(
        &mut self, ui: &Ui, canvas: Rect, point: Pos2, extend: bool,
    ) -> (bool, Option<super::Command>) {
        let in_table = self.page_tables.iter().any(|table| table.bounds
            .is_some_and(|bounds| project(canvas, bounds).contains(point)));
        if in_table {
            self.select_table_at(canvas, Some(point), extend);
        }
        // Keep the outside frame available for table selection and movement. A
        // shared edge between cells still requires an unambiguous cell hit.
        let table_frame = self.selected_table.and_then(|index| self.page_tables.get(index))
            .and_then(|table| table.bounds)
            .is_some_and(|bounds| !project(canvas, bounds).shrink(1.5).contains(point));
        if table_frame && !extend {
            self.selected_cell = None;
        }
        if !in_table && self.inline_cell.is_none() {
            self.select_table_at(canvas, None, false);
            return (false, None);
        }
        let target = if in_table && !extend && !self.track_changes {
            self.cell_focus_at(canvas, point)
        } else {
            None
        };
        if self.inline_cell.as_ref().is_some_and(InlineCell::changed) {
            return (true, self.finish_inline(ui.ctx(), target));
        }
        self.inline_cell = None;
        if let Some(target) = target {
            if self.text_edit().is_some() {
                let command = self.select(ui.ctx(), None, false, None);
                self.next_cell = Some(target);
                return (true, command);
            }
            self.focus_inline(target);
            ui.ctx().request_repaint();
        } else if in_table && !extend && !table_frame {
            if self.is_docx() && self.objects.iter().any(|item| item.word_cell_box
                .is_some_and(|bounds| project(canvas, bounds).contains(point)))
            {
                return (false, None);
            }
            if self.track_changes && self.selected_table_cell().is_some_and(|cell| cell.inline.is_some()) {
                // Retain Word's tracked text editing path for supported existing text.
                return (false, None);
            }
            self.error = Some("병합·보호·중첩되었거나 위치가 모호한 셀은 직접 입력할 수 없습니다.".into());
        }
        (in_table, None)
    }

    fn adjacent_cell(&self, backwards: bool) -> Option<CellFocus> {
        let edit = self.inline_cell.as_ref()?;
        let table = self.page_tables.iter().find(|table| table.address == edit.target.address)?;
        let [row, col] = edit.target.coordinate;
        let coordinate = if backwards {
            if col > 0 { [row, col - 1] } else { [row.checked_sub(1)?, table.columns.checked_sub(1)?] }
        } else if col + 1 < table.columns {
            [row, col + 1]
        } else if row + 1 < table.rows {
            [row + 1, 0]
        } else {
            return None;
        };
        let cell = table.cells.iter().find(|cell| cell.coordinate == coordinate)?;
        cell.inline.as_ref()?;
        Some(CellFocus { address: table.address.clone(), coordinate, cursor: text::CCursor::new(0) })
    }

    pub(super) fn resume_inline(&mut self) {
        self.next_cell = self.inline_cell.as_ref().map(|edit| CellFocus {
            cursor: edit.selection.primary, ..edit.target.clone()
        });
    }

    pub(super) fn finish_inline(
        &mut self, ctx: &Context, target: Option<CellFocus>,
    ) -> Option<super::Command> {
        let edit = self.inline_cell.as_ref()?;
        if edit.composing() {
            return None;
        }
        if edit.changed() {
            let selection = json!({"address":edit.target.address,"coordinate":edit.target.coordinate});
            let value = edit.request(&self.edit_digest);
            self.restore_table_selection(&selection);
            self.next_cell = target;
            return Some(self.request(ctx, "edit_inline_cell", value));
        }
        self.inline_cell = None;
        if let Some(target) = target {
            self.focus_inline(target);
            self.reveal_table = true;
        }
        ctx.request_repaint();
        None
    }

    pub(super) fn draw_inline_cell(&mut self, ui: &mut Ui, canvas: Rect, mapped_pointer: bool) -> Option<super::Command> {
        let ready = self.engine_ready() && !self.closing;
        let docx = self.is_docx();
        let hangul = self.format == Format::Hangul;
        use super::docx_selection::{Row, Selection, defer_widget_input, take_vertical_key, vertical_direction};
        let edit = self.inline_cell.as_mut()?;
        // A save requested during composition must let the platform deliver its final event.
        let ready = ready && (!self.saving || edit.composing());
        let table = self.page_tables.iter().find(|table| table.address == edit.target.address)?;
        let cell = table.cells.iter().find(|cell| cell.coordinate == edit.target.coordinate)?;
        let layout = cell.inline.as_ref()?;
        let bounds = project(canvas, cell.bounds?);
        let Row(_, y, xs, _) = layout.rows.first()?;
        let x = canvas.left() + xs.first()? * canvas.width();
        let size = layout.size * canvas.width() / self.width;
        let start = pos2(x, (canvas.top() + y * canvas.height() - size * 0.6).max(bounds.top()));
        let editor = Rect::from_min_max(start, bounds.right_bottom());
        let id = edit.widget_id(self.session, &self.edit_digest);
        let ctx = ui.ctx().clone();
        if ready && std::mem::take(&mut edit.focus) {
            let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
            state.cursor.set_char_range(Some(edit.selection));
            state.store(&ctx, id);
            ctx.memory_mut(|memory| {
                memory.request_focus(id);
                // A pointer-mapped frame shows the widget without interaction, so
                // it cannot lock its keys itself before the next keyboard frame.
                memory.set_focus_lock_filter(id, cell_key_filter());
            });
        }
        if ready && ctx.memory(|memory| memory.has_focus(id) || memory.had_focus_last_frame(id))
            && ctx.input(|input| input.events.iter().any(owned_cell_key))
        {
            // The cell editor owns arrows and Tab. egui schedules directional focus
            // movement from raw input, which would leave the next arrow unhandled.
            ctx.memory_mut(|memory| memory.move_focus(FocusDirection::None));
        }
        if hangul && ready {
            // Process at most one vertical key against the last painted layout.
            // Text and IME input earlier in the event stream must paint first.
            let mut move_key = false;
            ctx.input_mut(|input| {
                if mapped_pointer {
                    edit.deferred.extend(defer_widget_input(&mut input.events));
                    return;
                }
                input.events.splice(..0, std::mem::take(&mut edit.deferred));
                let mut earlier_edit = false;
                let mut composing = edit.composing();
                input.events.retain(|event| {
                    if vertical_direction(event).is_some() && composing {
                        return false;
                    }
                    match event {
                        Event::Ime(ImeEvent::Enabled | ImeEvent::Preedit(_)) => composing = true,
                        Event::Ime(ImeEvent::Commit(_) | ImeEvent::Disabled) => composing = false,
                        _ => {}
                    }
                    true
                });
                let mut split = None;
                for (index, event) in input.events.iter().enumerate() {
                    if vertical_direction(event).is_some() {
                        move_key = !earlier_edit;
                        split = Some(index + usize::from(move_key));
                        break;
                    }
                    if matches!(event, Event::Text(_) | Event::Paste(_) | Event::Ime(_) | Event::Cut
                                | Event::Key { pressed: true, .. }) {
                        earlier_edit = true;
                        edit.preferred_x = None;
                    }
                }
                if let Some(index) = split {
                    edit.deferred = input.events.split_off(index);
                }
            });
            if move_key && let Some((down, shift)) = take_vertical_key(&ctx) {
                let rows = if edit.visible_rows.is_empty() { &layout.rows } else { &edit.visible_rows };
                if let Some(cursor) = Row::move_vertical(rows, edit.selection, down, &mut edit.preferred_x) {
                    let anchor = if shift { edit.selection.secondary } else { cursor };
                    edit.selection = text::CCursorRange::two(anchor, cursor);
                    let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
                    state.cursor.set_char_range(Some(edit.selection));
                    state.store(&ctx, id);
                }
            }
            if !edit.deferred.is_empty() && !mapped_pointer {
                ctx.request_repaint();
            }
        }
        let before = edit.snapshot();
        let mut tab = None;
        let mut finish = false;
        let mut text_break = None;
        let mut cancel = false;
        let mut composed = false;
        let mut abandoned = false;
        if ready && ctx.memory(|memory| memory.has_focus(id) || memory.had_focus_last_frame(id)) {
            ctx.input_mut(|input| {
                let mut ime_input = false;
                for event in &input.events {
                    match event {
                        Event::Ime(ImeEvent::Preedit(value)) => {
                            if !value.is_empty() {
                                edit.composing.get_or_insert_with(|| before.clone());
                            }
                            ime_input = true;
                        }
                        Event::Ime(ImeEvent::Commit(value)) => {
                            composed = !value.is_empty();
                            abandoned = !composed;
                            ime_input = true;
                        }
                        Event::Ime(ImeEvent::Disabled) => { abandoned = !composed; }
                        _ => {}
                    }
                }
                if !ime_input && !edit.composing() {
                    tab = if input.consume_key(Modifiers::SHIFT, Key::Tab) { Some(true) }
                        else if input.consume_key(Modifiers::NONE, Key::Tab) { Some(false) }
                        else { None };
                    if !docx {
                        finish = input.consume_key(Modifiers::NONE, Key::Enter);
                    }
                }
                if !ime_input {
                    cancel = input.consume_key(Modifiers::NONE, Key::Escape);
                }
            });
            if docx && !composed && !abandoned && !edit.composing() {
                text_break = super::docx_selection::take_break_key(&ctx);
            }
        }
        if cancel {
            ctx.memory_mut(|memory| memory.surrender_focus(id));
            self.inline_cell = None;
            self.selected = None;
            self.error = None;
            return None;
        }
        let paint = ui.painter().with_clip_rect(bounds);
        let background = self.pixels.as_ref().map_or(Color32::WHITE, |image| {
            super::backdrop(image, canvas, layout.ink.map_or(editor, |ink| project(canvas, ink)))
        });
        let erase = layout.ink.map(|ink| project(canvas, ink).expand(1.0));
        let background_shape = paint.add(Shape::Noop);
        let original = &edit.original;
        let foreground = super::contrast(background);
        let font_id = FontId::proportional(size);
        let layer = ui.layer_id();
        let first_shape = ctx.graphics(|layers| layers.get(layer).map_or(0, |list| list.next_idx().0));
        let layout_width = std::cell::Cell::new(editor.width());
        let mut layouter = |ui: &Ui, value: &dyn TextBuffer, width: f32| {
            layout_width.set(width);
            let color = if value.as_str() == original { Color32::TRANSPARENT } else { foreground };
            ui.fonts_mut(|fonts| fonts.layout(value.as_str().to_owned(), font_id.clone(), color, width))
        };
        let output = ui.scope_builder(UiBuilder::new().max_rect(editor), |ui| {
            ui.set_clip_rect(ui.clip_rect().intersect(bounds));
            if !ready { ui.disable(); }
            let widget = TextEdit::multiline(&mut edit.value)
                .id(id)
                .font(font_id.clone())
                .text_color(foreground)
                .margin(Margin::ZERO)
                .desired_width(editor.width())
                .desired_rows(1)
                .frame(false)
                .return_key(None)
                .lock_focus(true)
                .char_limit(20000);
            if hangul {
                ui.visuals_mut().selection.bg_fill = Color32::TRANSPARENT;
                ui.visuals_mut().selection.stroke.color = Color32::PLACEHOLDER;
                ui.visuals_mut().text_cursor.stroke = Stroke::NONE;
                widget.interactive(!mapped_pointer).layouter(&mut layouter).show(ui)
            } else {
                widget.show(ui)
            }
        }).inner;
        if hangul && ready && !mapped_pointer {
            super::hangul_pages::keep_ime_on_clipped_page(ui, &output);
        }
        if hangul && output.cursor_range.is_some_and(|range| !range.is_empty()) {
            let clean = layouter(ui, &edit.value, layout_width.get());
            super::restore_galley_paint(&ctx, layer, first_shape, &output.galley, clean);
        }
        if let Some(erase) = erase
            && (!hangul || edit.changed())
        {
            paint.set(background_shape, Shape::rect_filled(erase, 0.0, background));
        }
        if !mapped_pointer && let Some(range) = output.cursor_range {
            edit.selection = range;
        }
        if hangul {
            edit.visible_rows = if edit.changed() {
                Selection::galley_rows(&output.galley, output.galley_pos, canvas)
            } else {
                Vec::new()
            };
            let rows = if edit.visible_rows.is_empty() { &layout.rows } else { &edit.visible_rows };
            Row::paint(rows, ui, &paint, canvas, edit.selection,
                       (ready && (mapped_pointer || output.response.has_focus())).then_some(0.0), None);
            if mapped_pointer {
                edit.focus = true;
            }
        }
        if abandoned && let Some(snapshot) = edit.composing.take() {
            edit.value = snapshot.value;
            edit.selection = snapshot.range;
            edit.focus = true;
        }
        if composed || edit.composing.is_none() && !abandoned {
            let checkpoint = edit.composing.take().unwrap_or(before);
            if checkpoint.value != edit.value {
                edit.changes.push(changed_span(&checkpoint, &edit.value, edit.selection.primary.index));
                edit.history.push(checkpoint);
                edit.redo.clear();
            }
        }
        if edit.value.contains(['\n', '\r', '\t']) {
            edit.step(false);
            ctx.request_repaint();
            self.error = Some("표 셀에는 한 문단의 텍스트를 입력하세요.".into());
        }
        if let Some(backwards) = tab {
            if let Some(target) = self.adjacent_cell(backwards) {
                return self.finish_inline(&ctx, Some(target));
            }
            self.error = Some("이 방향에 같은 표에서 편집할 수 있는 인접 셀이 없습니다.".into());
        } else if let Some(soft) = text_break {
            let draft = edit.changed().then(|| edit.request(&self.edit_digest));
            return self.request_docx_break(&ctx, soft, draft);
        } else if finish {
            return self.finish_inline(&ctx, None);
        }
        None
    }
}
