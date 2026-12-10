use super::{cell_position, column_name, rows, text};
use eframe::egui::*;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

type Cell = (usize, usize);
const LIMIT: usize = 1000;
const CELL_WIDTH: f32 = 104.0;
const CELL_HEIGHT: f32 = 25.0;
const WINDOW: Cell = (32, 12);

fn address((row, col): Cell) -> String {
    format!("{}{}", column_name(col), row + 1)
}

#[derive(Clone, Copy)]
struct Range {
    start: Cell,
    end: Cell,
}

impl Range {
    fn new(a: Cell, b: Cell) -> Self {
        Self {
            start: (a.0.min(b.0), a.1.min(b.1)),
            end: (a.0.max(b.0), a.1.max(b.1)),
        }
    }

    fn parse(value: &str) -> Option<Self> {
        let (first, last) = value.split_once(':').unwrap_or((value, value));
        Some(Self::new(cell_position(first)?, cell_position(last)?))
    }

    fn contains(self, (row, col): Cell) -> bool {
        self.rows().contains(&row) && self.columns().contains(&col)
    }

    fn rows(self) -> std::ops::RangeInclusive<usize> {
        self.start.0..=self.end.0
    }

    fn columns(self) -> std::ops::RangeInclusive<usize> {
        self.start.1..=self.end.1
    }

    fn size(self) -> usize {
        (self.end.0 - self.start.0 + 1).saturating_mul(self.end.1 - self.start.1 + 1)
    }

    fn cells(self) -> impl Iterator<Item = Cell> {
        self.rows()
            .flat_map(move |row| self.columns().map(move |col| (row, col)))
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct Input {
    kind: &'static str,
    value: String,
}

impl Input {
    fn new(kind: &'static str, value: impl Into<String>) -> Self {
        Self {
            kind,
            value: value.into(),
        }
    }

    fn original(cell: &Value) -> Self {
        if let Some(formula) = cell[1].as_str() {
            Self::new("formula", format!("={formula}"))
        } else if let Some(value) = cell[0].as_str() {
            Self::new(
                if cell[3] == "number" {
                    "number"
                } else {
                    "text"
                },
                value,
            )
        } else {
            Self::new("clear", "")
        }
    }

    fn typed(value: String, delimited: bool) -> Self {
        if !delimited && let Some(literal) = value.strip_prefix('\'') {
            return Self::new("text", literal);
        }
        let kind = if value.is_empty() {
            "clear"
        } else if delimited {
            "text"
        } else if value.starts_with('=') {
            "formula"
        } else {
            // Keep identifiers such as 0012 and long digit strings as entered.
            let digits = value.trim_start_matches(['+', '-']);
            let significant = digits.split(['e', 'E']).next().unwrap_or(digits);
            if !(digits.starts_with('0')
                && digits.as_bytes().get(1).is_some_and(u8::is_ascii_digit))
                && significant.bytes().filter(u8::is_ascii_digit).count() <= 15
                && value.parse::<f64>().is_ok_and(f64::is_finite)
            {
                "number"
            } else {
                "text"
            }
        };
        Self::new(kind, value)
    }
}

struct Sheet {
    data: Value,
    merges: Vec<Range>,
    restricted: Vec<Range>,
}

impl Sheet {
    fn new(data: Value) -> Self {
        let ranges = |key| {
            rows(&data[key])
                .iter()
                .filter_map(|r| Range::parse(text(r)))
                .collect()
        };
        Self {
            merges: ranges("merges"),
            restricted: ranges("formula_ranges"),
            data,
        }
    }
    fn name(&self) -> &str {
        text(&self.data["name"])
    }
    fn raw(&self, cell: Cell) -> &Value {
        &self.data["cells"][address(cell)]
    }
    fn merged(&self, cell: Cell) -> Option<Range> {
        self.merges
            .iter()
            .copied()
            .find(|range| range.contains(cell))
    }
    fn can_edit(&self, cell: Cell) -> bool {
        self.data["protected"] != true
            && self.merged(cell).is_none_or(|range| range.start == cell)
            && !self.restricted.iter().any(|range| range.contains(cell))
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum EditLocation {
    Cell,
    Formula,
}

struct Draft {
    location: EditLocation,
    value: String,
}

type ChangeKey = (usize, Cell);
type Changes = BTreeMap<ChangeKey, Input>;
type Delta = Vec<(ChangeKey, Option<Input>)>;

pub(super) enum Command {
    Close,
    Paste { cell: String, clipboard: String },
    Preview { changes: Value, generation: u64 },
    Save(Value),
}

pub(super) struct Editor {
    extension: String,
    sheets: Vec<Sheet>,
    tab: usize,
    active: Cell,
    extent: Cell,
    start: Cell,
    select_visible: bool,
    address: String,
    draft: Option<Draft>,
    edit_focus: bool,
    focus_grid: bool,
    focused_cell: Option<Id>,
    changes: Changes,
    undo: Vec<Delta>,
    redo: Vec<Delta>,
    pilot_cells: BTreeSet<Cell>,
    generation: u64,
    preview_needed: bool,
    confirmed: Value,
    waiting: bool,
    discard: bool,
    error: String,
    initial: (Option<String>, Cell),
    edit_on_open: bool,
}

impl Editor {
    pub(super) fn new(
        extension: String,
        sheet: Option<String>,
        cell: Option<Cell>,
        edit_on_open: bool,
    ) -> Self {
        Self {
            extension,
            sheets: Vec::new(),
            tab: 0,
            active: (0, 0),
            extent: (0, 0),
            start: (0, 0),
            select_visible: false,
            address: String::new(),
            draft: None,
            edit_focus: false,
            focus_grid: false,
            focused_cell: None,
            changes: Changes::new(),
            undo: Vec::new(),
            redo: Vec::new(),
            pilot_cells: BTreeSet::new(),
            generation: 0,
            preview_needed: false,
            confirmed: Value::Null,
            waiting: true,
            discard: false,
            error: String::new(),
            initial: (sheet, cell.unwrap_or((0, 0))),
            edit_on_open,
        }
    }

    pub(super) fn load(&mut self, data: Value) {
        self.waiting = false;
        let sheets = if data.is_array() {
            &data
        } else {
            &data["sheets"]
        };
        self.sheets = rows(sheets).iter().cloned().map(Sheet::new).collect();
        self.pilot_cells = rows(&data["pilot_cells"])
            .iter()
            .filter_map(|cell| cell_position(text(cell)))
            .collect();
        if self.sheets.is_empty() {
            self.error = "표시할 시트가 없습니다.".into();
            return;
        }
        self.tab = self
            .sheets
            .iter()
            .position(|s| Some(s.name()) == self.initial.0.as_deref())
            .unwrap_or(0);
        self.select(self.initial.1, false);
        if self.edit_on_open {
            self.begin_edit(EditLocation::Cell, None);
        }
    }

    pub(super) fn fail(&mut self, error: String) {
        self.waiting = false;
        self.error = error;
        self.focus_grid = !self.sheets.is_empty();
    }

    pub(super) fn destination(&self) -> (Option<String>, Option<String>) {
        (
            self.sheets
                .get(self.tab)
                .map(|sheet| sheet.name().to_owned()),
            Some(address(self.active)),
        )
    }

    fn limit(&self) -> Cell {
        if self.extension == "xls" {
            (65535, 255)
        } else {
            (1048575, 16383)
        }
    }

    fn delimited(&self) -> bool {
        matches!(self.extension.as_str(), "csv" | "tsv")
    }

    fn sheet(&self) -> &Sheet {
        &self.sheets[self.tab]
    }

    fn range(&self) -> Range {
        Range::new(self.active, self.extent)
    }

    fn input(&self, cell: Cell) -> Input {
        self.changes
            .get(&(self.tab, cell))
            .cloned()
            .unwrap_or_else(|| Input::original(self.sheet().raw(cell)))
    }

    fn ensure_visible(&mut self, cell: Cell) {
        let limit = self.limit();
        if cell.0 < self.start.0 || cell.0 >= self.start.0 + WINDOW.0 {
            self.start.0 = cell.0.min(limit.0 + 1 - WINDOW.0);
        }
        if cell.1 < self.start.1 || cell.1 >= self.start.1 + WINDOW.1 {
            self.start.1 = cell.1.min(limit.1 + 1 - WINDOW.1);
        }
        self.select_visible = true;
    }

    fn select(&mut self, cell: Cell, extend: bool) {
        let limit = self.limit();
        let cell = (cell.0.min(limit.0), cell.1.min(limit.1));
        let cell = self.sheet().merged(cell).map_or(cell, |range| range.start);
        if !extend {
            self.active = cell;
        }
        self.extent = cell;
        self.address = address(self.active);
        self.ensure_visible(cell);
        self.focus_grid = true;
    }

    fn select_range(&mut self, range: Range) {
        self.select(range.start, false);
        self.extent = range.end;
        if range.size() > 1 {
            self.address = format!("{}:{}", address(range.start), address(range.end));
        }
    }

    fn move_cell(&mut self, row_delta: isize, col_delta: isize, extend: bool) {
        let cell = if extend { self.extent } else { self.active };
        let merge = self.sheet().merged(cell).unwrap_or(Range::new(cell, cell));
        let row = if row_delta > 0 {
            merge.end.0
        } else {
            merge.start.0
        };
        let col = if col_delta > 0 {
            merge.end.1
        } else {
            merge.start.1
        };
        self.select(
            (
                row.saturating_add_signed(row_delta),
                col.saturating_add_signed(col_delta),
            ),
            extend,
        );
    }

    fn stage(&mut self, edits: impl IntoIterator<Item = (Cell, Input)>) -> bool {
        let mut delta = Vec::new();
        let limit = self.limit();
        for (cell, input) in edits {
            if cell.0 > limit.0 || cell.1 > limit.1 || !self.sheet().can_edit(cell) {
                self.error = format!(
                    "{} 셀은 이 형식 또는 선택 범위에서 편집할 수 없습니다.",
                    address(cell)
                );
                return false;
            }
            if input.value.chars().count() > 10_000
                || input.kind == "formula" && input.value[1..].trim().is_empty()
            {
                self.error = format!("{}의 입력 길이 또는 수식을 확인하세요.", address(cell));
                return false;
            }
            let key = (self.tab, cell);
            let previous = self.changes.get(&key).cloned();
            let original = Input::original(self.sheet().raw(cell));
            let next = (input != original && !(input.kind == "clear" && original.value.is_empty()))
                .then_some(input);
            if previous != next {
                delta.push((key, previous, next));
            }
        }
        let total = self.changes.len() as isize
            + delta
                .iter()
                .map(|(_, old, new)| isize::from(new.is_some()) - isize::from(old.is_some()))
                .sum::<isize>();
        if total > LIMIT as isize {
            self.error = "수정안 한 건에는 최대 1,000개 셀을 저장할 수 있습니다.".into();
            return false;
        }
        if !delta.is_empty() {
            let mut undo = Vec::new();
            for (key, previous, next) in delta {
                self.set_change(key, next);
                undo.push((key, previous));
            }
            self.undo.push(undo);
            self.redo.clear();
            self.invalidate_preview();
        }
        self.error.clear();
        true
    }

    fn set_change(&mut self, key: ChangeKey, value: Option<Input>) {
        if let Some(value) = value {
            self.changes.insert(key, value);
        } else {
            self.changes.remove(&key);
        }
    }

    fn history(&mut self, redo: bool) {
        let (source, target) = if redo {
            (&mut self.redo, &mut self.undo)
        } else {
            (&mut self.undo, &mut self.redo)
        };
        if let Some(delta) = source.pop() {
            target.push(
                delta
                    .iter()
                    .map(|(key, _)| (*key, self.changes.get(key).cloned()))
                    .collect(),
            );
            for (key, value) in delta {
                self.set_change(key, value);
            }
            self.invalidate_preview();
            self.error.clear();
        }
    }

    fn invalidate_preview(&mut self) {
        self.generation += 1;
        self.confirmed = Value::Null;
        self.preview_needed = !self.pilot_cells.is_empty();
    }

    fn preview(&mut self) -> Option<Command> {
        if !std::mem::take(&mut self.preview_needed) || !(1..=128).contains(&self.changes.len()) {
            return None;
        }
        let mut top_left = (usize::MAX, usize::MAX);
        let mut bottom_right = (0, 0);
        for (&(tab, cell), input) in &self.changes {
            if tab != 0
                || !self.pilot_cells.contains(&cell)
                || !matches!(input.kind, "text" | "number")
            {
                return None;
            }
            top_left = (top_left.0.min(cell.0), top_left.1.min(cell.1));
            bottom_right = (bottom_right.0.max(cell.0), bottom_right.1.max(cell.1));
        }
        (Range::new(top_left, bottom_right).size() == self.changes.len()).then(|| {
            Command::Preview {
                changes: self.worksheet_changes(),
                generation: self.generation,
            }
        })
    }

    pub(super) fn previewed(&mut self, data: Value) {
        if !self.waiting && data["generation"].as_u64() == Some(self.generation) {
            self.confirmed = data["values"].clone();
        }
    }

    fn begin_edit(&mut self, location: EditLocation, replacement: Option<String>) {
        if self.range().size() != 1 || !self.sheet().can_edit(self.active) {
            return;
        }
        let value = replacement.unwrap_or_else(|| self.input(self.active).value);
        self.draft = Some(Draft { location, value });
        self.edit_focus = true;
        self.error.clear();
        self.ensure_visible(self.active);
    }

    fn commit(&mut self) -> bool {
        let Some(draft) = self.draft.take() else {
            return true;
        };
        let valid = draft.value == self.input(self.active).value
            || self.stage([(
                self.active,
                Input::typed(draft.value.clone(), self.delimited()),
            )]);
        if valid {
            self.focus_grid = true;
        } else {
            self.draft = Some(draft);
            self.edit_focus = true;
        }
        valid
    }

    fn clipboard(&self) -> String {
        self.range()
            .rows()
            .map(|row| {
                let line = self
                    .range()
                    .columns()
                    .map(|col| {
                        let value = self.input((row, col)).value;
                        if value.contains(['"', '\t', '\r', '\n']) {
                            format!("\"{}\"", value.replace('"', "\"\""))
                        } else {
                            value
                        }
                    })
                    .collect::<Vec<_>>()
                    .join("\t");
                if line.is_empty() { "\"\"".into() } else { line }
            })
            .collect::<Vec<_>>()
            .join("\n")
    }

    fn paste(&mut self, clipboard: String) -> Option<Command> {
        if clipboard.is_empty() || !self.sheet().can_edit(self.range().start) {
            return None;
        }
        self.waiting = true;
        Some(Command::Paste {
            cell: address(self.range().start),
            clipboard,
        })
    }

    pub(super) fn pasted(&mut self, result: Value) {
        self.waiting = false;
        let cells = rows(&result)
            .iter()
            .filter_map(|entry| {
                let cell = cell_position(text(&entry[0]))?;
                let input = Input::new(
                    if entry[1] == "clear" { "clear" } else { "text" },
                    text(&entry[2]),
                );
                Some((cell, input))
            })
            .collect::<Vec<_>>();
        self.stage(cells);
        self.focus_grid = true;
    }

    fn save(&mut self) -> Option<Command> {
        if !self.commit() || self.changes.is_empty() {
            return None;
        }
        self.waiting = true;
        Some(Command::Save(self.worksheet_changes()))
    }

    fn worksheet_changes(&self) -> Value {
        Value::Array(self.changes.iter().map(|(&(tab, cell), input)| {
            json!({"sheet": self.sheets[tab].name(), "cell": address(cell), "value_kind": input.kind, "value": input.value})
        }).collect())
    }

    fn clear(&mut self) {
        let range = self.range();
        if self.clearable() {
            self.stage(range.cells().map(|cell| (cell, Input::new("clear", ""))));
        }
    }

    fn clearable(&self) -> bool {
        let range = self.range();
        range.size() <= LIMIT && range.cells().all(|cell| self.sheet().can_edit(cell))
    }

    fn handle_keys(&mut self, ui: &Ui, name_id: Id) -> Option<Command> {
        let focused = ui.memory(|mem| mem.focused());
        let draft = self.draft.as_ref();
        let in_grid = draft.is_none() && focused.is_some() && focused == self.focused_cell;
        let key = |modifiers, key| ui.input_mut(|i| i.consume_key(modifiers, key));
        if focused == Some(name_id) && key(Modifiers::NONE, Key::Enter) {
            self.jump();
            return None;
        }
        if draft.is_some() && focused != Some(name_id) {
            if key(Modifiers::NONE, Key::Escape) {
                self.draft = None;
                self.focus_grid = true;
            } else if let Some((row, col)) = finish_key(ui) {
                if self.commit() {
                    self.move_cell(row, col, false);
                }
            }
        } else if in_grid {
            let clipboard = ui.input_mut(|input| {
                let index = input
                    .events
                    .iter()
                    .position(|event| matches!(event, Event::Paste(_)))?;
                match input.events.remove(index) {
                    Event::Paste(text) => Some(text),
                    _ => unreachable!(),
                }
            });
            if let Some(clipboard) = clipboard {
                return self.paste(clipboard);
            }
        }
        if key(Modifiers::COMMAND, Key::S) {
            return self.save();
        }
        if !in_grid {
            return None;
        }
        if key(Modifiers::NONE, Key::Escape) {
            ui.memory_mut(|mem| mem.request_focus(name_id));
        } else if key(Modifiers::COMMAND | Modifiers::SHIFT, Key::Z)
            || key(Modifiers::COMMAND, Key::Y)
        {
            self.history(true);
        } else if key(Modifiers::COMMAND, Key::Z) {
            self.history(false);
        } else if key(Modifiers::NONE, Key::F2) {
            self.begin_edit(EditLocation::Cell, None);
        } else if key(Modifiers::NONE, Key::Delete) || key(Modifiers::NONE, Key::Backspace) {
            self.clear();
        } else if let Some((row, col)) = finish_key(ui) {
            self.move_cell(row, col, false);
        } else if let Some((row, col, extend)) = arrow_key(ui) {
            self.move_cell(row, col, extend);
        } else if ui.input(|i| i.events.contains(&Event::Copy)) && self.range().size() <= LIMIT {
            ui.ctx().copy_text(self.clipboard());
        } else if self.range().size() == 1 && self.sheet().can_edit(self.active) {
            let replacement = ui.input_mut(|input| {
                let index = input
                    .events
                    .iter()
                    .position(|event| matches!(event, Event::Text(_)))?;
                match input.events.remove(index) {
                    Event::Text(text) => Some(text),
                    _ => unreachable!(),
                }
            });
            if replacement.is_some() {
                self.begin_edit(EditLocation::Cell, replacement);
            }
        }
        None
    }

    fn jump(&mut self) {
        let limit = self.limit();
        match Range::parse(&self.address.trim().to_uppercase()) {
            Some(range) if range.end.0 <= limit.0 && range.end.1 <= limit.1 => {
                if self.commit() {
                    self.select_range(range);
                    self.error.clear();
                }
            }
            _ => self.error = "A1 또는 A1:B3처럼 시트 범위 안의 주소를 입력하세요.".into(),
        }
    }

    pub(super) fn show(&mut self, ui: &mut Ui, title: &str, review: bool) -> Option<Command> {
        let mut command = None;
        if self.discard {
            Modal::new(ui.id().with("worksheet-discard")).show(ui.ctx(), |ui| {
                ui.label("저장하지 않은 셀 변경을 버리시겠습니까?");
                ui.horizontal(|ui| {
                    if ui.button("계속 편집").clicked() {
                        self.discard = false;
                    }
                    if ui.button("변경 버리기").clicked() {
                        command = Some(Command::Close);
                    }
                });
            });
            return command;
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    !self.waiting || self.sheets.is_empty(),
                    Button::new("← 시트 보기"),
                )
                .clicked()
            {
                if self.changes.is_empty()
                    && self
                        .draft
                        .as_ref()
                        .is_none_or(|draft| draft.value == self.input(self.active).value)
                {
                    command = Some(Command::Close);
                } else {
                    self.discard = true;
                }
            }
            ui.heading(title);
            ui.weak(self.extension.to_uppercase());
        });
        if !self.error.is_empty() {
            ui.colored_label(ui.visuals().error_fg_color, &self.error);
        }
        if self.sheets.is_empty() {
            if self.waiting {
                ui.spinner();
            }
            return command;
        }
        if command.is_some() || self.discard {
            return command;
        }
        let name_id = ui.id().with("worksheet-name");
        if !self.waiting {
            command = self.handle_keys(ui, name_id);
            if command.is_some() {
                return command;
            }
        }
        ui.add_enabled_ui(!self.waiting, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.strong("홈");
                ui.separator();
                let editing = self.draft.is_some();
                let size = self.range().size();
                let can_edit = self.sheet().can_edit(self.active);
                if ui
                    .add_enabled(!editing && size == 1 && can_edit, Button::new("셀 편집"))
                    .clicked()
                {
                    self.begin_edit(EditLocation::Cell, None);
                }
                if ui
                    .add_enabled(!editing && size <= LIMIT, Button::new("복사"))
                    .clicked()
                {
                    ui.ctx().copy_text(self.clipboard());
                    self.focus_grid = true;
                }
                if ui
                    .add_enabled(
                        !editing && self.sheet().can_edit(self.range().start),
                        Button::new("붙여넣기"),
                    )
                    .clicked()
                {
                    self.focus_grid = true;
                    ui.ctx().send_viewport_cmd(ViewportCommand::RequestPaste);
                }
                if ui
                    .add_enabled(!editing && self.clearable(), Button::new("비우기"))
                    .clicked()
                {
                    self.clear();
                    self.focus_grid = true;
                }
                if ui
                    .add_enabled(!editing && !self.undo.is_empty(), Button::new("실행 취소"))
                    .clicked()
                {
                    self.history(false);
                    self.focus_grid = true;
                }
                if ui
                    .add_enabled(!editing && !self.redo.is_empty(), Button::new("다시 실행"))
                    .clicked()
                {
                    self.history(true);
                    self.focus_grid = true;
                }
                let save_label = if review {
                    "검토용으로 저장"
                } else {
                    "수정안 저장"
                };
                if ui
                    .add_enabled(
                        !self.changes.is_empty()
                            || self
                                .draft
                                .as_ref()
                                .is_some_and(|draft| draft.value != self.input(self.active).value),
                        Button::new(save_label),
                    )
                    .clicked()
                {
                    command = self.save();
                }
                if size > LIMIT {
                    ui.weak("복사·비우기는 최대 1,000개 셀");
                }
                if !self.changes.is_empty() {
                    ui.weak(format!("{}개 셀 변경", self.changes.len()));
                }
            });
            ui.separator();
            ui.horizontal(|ui| {
                let name = ui.label("이름 상자");
                ui.add(
                    TextEdit::singleline(&mut self.address)
                        .id(name_id)
                        .desired_width(88.0),
                )
                .labelled_by(name.id);
                if ui.button("이동").clicked() {
                    self.jump();
                }
                let label = ui.label("수식 입력줄");
                let can_edit = self.range().size() == 1 && self.sheet().can_edit(self.active);
                let from_cell = self
                    .draft
                    .as_ref()
                    .filter(|draft| draft.location == EditLocation::Cell);
                let mut value = from_cell.map_or_else(
                    || self.input(self.active).value,
                    |draft| draft.value.clone(),
                );
                let formula = self
                    .draft
                    .as_mut()
                    .filter(|draft| draft.location == EditLocation::Formula);
                let editing_formula = formula.is_some();
                let formula = formula.map_or(&mut value, |draft| &mut draft.value);
                let response = ui
                    .add_enabled(
                        can_edit,
                        TextEdit::singleline(formula).desired_width(ui.available_width().max(45.0)),
                    )
                    .labelled_by(label.id);
                if !editing_formula
                    && (response.gained_focus() || response.clicked() || response.changed())
                    && self.commit()
                {
                    self.begin_edit(EditLocation::Formula, Some(value));
                    self.edit_focus = false;
                    self.focus_grid = false;
                    response.request_focus();
                }
                if self
                    .draft
                    .as_ref()
                    .is_some_and(|draft| draft.location == EditLocation::Formula)
                {
                    if self.edit_focus {
                        response.request_focus();
                        self.edit_focus = false;
                    }
                    self.lock_keys(ui, response.id);
                }
            });
            ui.separator();
            self.grid(ui);
            ui.separator();
            ScrollArea::horizontal()
                .id_salt("worksheet-tabs")
                .show(ui, |ui| {
                    ui.horizontal(|ui| {
                        let mut next = self.tab;
                        for (index, sheet) in self.sheets.iter().enumerate() {
                            if ui
                                .selectable_label(index == self.tab, sheet.name())
                                .clicked()
                            {
                                next = index;
                            }
                        }
                        if self.tab != next && self.commit() {
                            self.tab = next;
                            self.start = (0, 0);
                            self.select((0, 0), false);
                        }
                    });
                });
        });
        command.or_else(|| self.preview())
    }

    fn lock_keys(&self, ui: &Ui, id: Id) {
        ui.memory_mut(|mem| {
            mem.set_focus_lock_filter(
                id,
                EventFilter {
                    tab: true,
                    horizontal_arrows: true,
                    vertical_arrows: true,
                    escape: true,
                },
            )
        });
    }

    fn grid(&mut self, ui: &mut Ui) {
        let mut selection = None;
        let range = self.range();
        let limit = self.limit();
        let seek = self.select_visible;
        let visible = |cell: Cell| {
            (self.start.0..self.start.0 + WINDOW.0).contains(&cell.0)
                && (self.start.1..self.start.1 + WINDOW.1).contains(&cell.1)
        };
        let target = if visible(self.active) {
            self.active
        } else {
            self.extent
        };
        let reveal = if visible(self.extent) {
            self.extent
        } else {
            self.active
        };
        let mut focused_cell = None;
        let max_height = (ui.available_height() - 47.0).max(80.0);
        ScrollArea::both()
            .id_salt("worksheet-grid")
            .auto_shrink([false, false])
            .max_height(max_height)
            .show(ui, |ui| {
                Grid::new(("worksheet-cells", self.tab))
                    .spacing([2.0, 2.0])
                    .striped(true)
                    .show(ui, |ui| {
                        ui.label("");
                        for col in self.start.1..self.start.1 + WINDOW.1 {
                            let selected = range.columns().contains(&col);
                            if ui
                                .add_sized(
                                    [CELL_WIDTH, CELL_HEIGHT],
                                    Button::selectable(selected, column_name(col)),
                                )
                                .on_hover_text("열 선택")
                                .clicked()
                            {
                                selection =
                                    Some((Range::new((0, col), (limit.0, col)), false, false));
                            }
                        }
                        ui.end_row();
                        for row in self.start.0..self.start.0 + WINDOW.0 {
                            let selected = range.rows().contains(&row);
                            if ui
                                .add_sized(
                                    [54.0, CELL_HEIGHT],
                                    Button::selectable(selected, format!("{}", row + 1)),
                                )
                                .on_hover_text("행 선택")
                                .clicked()
                            {
                                selection =
                                    Some((Range::new((row, 0), (row, limit.1)), false, false));
                            }
                            for col in self.start.1..self.start.1 + WINDOW.1 {
                                let cell = (row, col);
                                let addr = address(cell);
                                let inline = cell == self.active
                                    && self
                                        .draft
                                        .as_ref()
                                        .is_some_and(|draft| draft.location == EditLocation::Cell);
                                let response = if inline {
                                    let draft = self.draft.as_mut().unwrap();
                                    let response = ui.add_sized(
                                        [CELL_WIDTH, CELL_HEIGHT],
                                        TextEdit::singleline(&mut draft.value)
                                            .desired_width(CELL_WIDTH),
                                    );
                                    if self.edit_focus {
                                        response.request_focus();
                                        self.edit_focus = false;
                                    }
                                    self.lock_keys(ui, response.id);
                                    response
                                } else {
                                    let raw = self.sheet().raw(cell);
                                    let staged = self.changes.get(&(self.tab, cell));
                                    let shown = staged.map_or_else(
                                        || {
                                            raw[0]
                                                .as_str()
                                                .map(str::to_owned)
                                                .unwrap_or_else(|| Input::original(raw).value)
                                        },
                                        |input| {
                                            self.confirmed[&addr]
                                                .as_str()
                                                .unwrap_or(&input.value)
                                                .to_owned()
                                        },
                                    );
                                    let full = format!("{addr} {shown}");
                                    let mut label = RichText::new(if shown.is_empty() {
                                        " ".into()
                                    } else {
                                        shown
                                    });
                                    if raw[2]["bold"] == true {
                                        label = label.strong();
                                    }
                                    if raw[2]["italic"] == true {
                                        label = label.italics();
                                    }
                                    let response = ui
                                        .add_sized(
                                            [CELL_WIDTH, CELL_HEIGHT],
                                            Button::selectable(range.contains(cell), label)
                                                .truncate(),
                                        )
                                        .on_hover_text(&full);
                                    response.widget_info(|| {
                                        WidgetInfo::selected(
                                            WidgetType::Button,
                                            true,
                                            range.contains(cell),
                                            full.clone(),
                                        )
                                    });
                                    if response.clicked() || response.double_clicked() {
                                        let extend = ui.input(|i| i.modifiers.shift);
                                        selection = Some((
                                            Range::new(cell, cell),
                                            extend,
                                            response.double_clicked(),
                                        ));
                                    }
                                    if cell == target {
                                        if self.focus_grid {
                                            response.request_focus();
                                        }
                                        self.lock_keys(ui, response.id);
                                        focused_cell = Some(response.id);
                                    } else if response.has_focus()
                                        && !self.focus_grid
                                        && self.draft.is_none()
                                    {
                                        selection = Some((Range::new(cell, cell), false, false));
                                    }
                                    response
                                };
                                if seek && cell == reveal {
                                    response.scroll_to_me(None);
                                }
                            }
                            ui.end_row();
                        }
                    });
            });
        self.focus_grid = false;
        self.focused_cell = focused_cell;
        self.select_visible = false;
        if let Some((range, extend, edit)) = selection
            && self.commit()
        {
            if range.size() == 1 {
                self.select(range.start, extend);
            } else {
                self.select_range(range);
            }
            if edit {
                self.begin_edit(EditLocation::Cell, None);
            }
            ui.ctx().request_repaint();
        }
    }
}

fn finish_key(ui: &Ui) -> Option<(isize, isize)> {
    for (key, row, col) in [(Key::Enter, 1, 0), (Key::Tab, 0, 1)] {
        // Check Shift first because egui's consume_key permits extra Shift modifiers.
        for (modifiers, direction) in [(Modifiers::SHIFT, -1), (Modifiers::NONE, 1)] {
            if ui.input_mut(|i| i.consume_key(modifiers, key)) {
                return Some((row * direction, col * direction));
            }
        }
    }
    None
}

fn arrow_key(ui: &Ui) -> Option<(isize, isize, bool)> {
    for (key, row, col) in [
        (Key::ArrowUp, -1, 0),
        (Key::ArrowDown, 1, 0),
        (Key::ArrowLeft, 0, -1),
        (Key::ArrowRight, 0, 1),
    ] {
        for (modifiers, extend) in [(Modifiers::SHIFT, true), (Modifiers::NONE, false)] {
            if ui.input_mut(|i| i.consume_key(modifiers, key)) {
                return Some((row, col, extend));
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn editor() -> Editor {
        let mut editor = Editor::new("xlsx".into(), None, None, false);
        editor.load(json!([
            {"name":"Inputs", "cells":{"A1":["12",null,{},"number"],"B1":["24","A1*2",{},"text"]}, "merges":[]},
            {"name":"Notes", "cells":{}, "merges":["C3:D4"]}
        ]));
        editor
    }

    fn press(key: Key, modifiers: Modifiers) -> Event {
        Event::Key {
            key,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers,
        }
    }

    fn frame(editor: &mut Editor, ctx: &Context, events: Vec<Event>) -> Option<Command> {
        rendered_frame(editor, ctx, events).0
    }

    fn rendered_frame(
        editor: &mut Editor,
        ctx: &Context,
        events: Vec<Event>,
    ) -> (Option<Command>, FullOutput) {
        let mut command = None;
        let output = ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(500.0, 520.0))),
                events,
                ..Default::default()
            },
            |ctx| {
                CentralPanel::default().show(ctx, |ui| {
                    command = editor.show(ui, "Synthetic workbook", true)
                });
            },
        );
        (command, output)
    }

    fn text_rect(output: &FullOutput, label: &str) -> Rect {
        output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                epaint::Shape::Text(text) if text.galley.text() == label => {
                    Some(text.galley.mesh_bounds.translate(text.pos.to_vec2()))
                }
                _ => None,
            })
            .unwrap_or_else(|| panic!("missing text {label:?}"))
    }

    #[test]
    fn pilot_draft_confirmation_and_history_use_the_same_grid_layout() {
        let ctx = Context::default();
        let mut editor = Editor::new("xlsx".into(), None, None, false);
        editor.load(json!({
            "pilot_cells": ["A1", "B1", "C1"],
            "sheets": [{"name":"Inputs", "cells":{
                "A1":["3",null,{},"number"], "B1":["old",null,{},"text"], "C1":["keep",null,{},"text"]
            }, "merges":[]}]
        }));
        frame(&mut editor, &ctx, vec![]);
        let (_, baseline) = rendered_frame(&mut editor, &ctx, vec![]);
        let neighbor = text_rect(&baseline, "keep");
        frame(&mut editor, &ctx, vec![Event::Text("7".into())]);
        let (
            Some(Command::Preview {
                changes,
                generation,
            }),
            draft,
        ) = rendered_frame(&mut editor, &ctx, vec![press(Key::Enter, Modifiers::NONE)])
        else {
            panic!("expected a preview request on commit");
        };
        assert_eq!(changes[0]["value"], "7");
        assert_eq!(text_rect(&draft, "keep").min.x, neighbor.min.x);
        editor.previewed(json!({"generation":generation,"values":{"A1":"7"}}));
        let (_, confirmed) = rendered_frame(&mut editor, &ctx, vec![]);
        assert_eq!(text_rect(&draft, "7"), text_rect(&confirmed, "7"));
        assert_eq!(text_rect(&draft, "keep"), text_rect(&confirmed, "keep"));
        frame(&mut editor, &ctx, vec![press(Key::Z, Modifiers::COMMAND)]);
        editor.previewed(json!({"generation":generation,"values":{"A1":"wrong"}}));
        assert!(editor.confirmed.is_null());
        assert_eq!(editor.input((0, 0)).value, "3");
        let redo = frame(
            &mut editor,
            &ctx,
            vec![press(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)],
        );
        assert!(
            matches!(redo, Some(Command::Preview { changes: new, generation: id })
            if id > generation && new == changes)
        );
        assert!(matches!(editor.save(), Some(Command::Save(batch)) if batch == changes));
    }

    #[test]
    fn narrow_grid_keys_switch_between_cell_navigation_and_text_editing() {
        let ctx = Context::default();
        let mut editor = editor();
        frame(&mut editor, &ctx, vec![]);
        assert_eq!(ctx.memory(|m| m.focused()), editor.focused_cell);
        frame(
            &mut editor,
            &ctx,
            vec![press(Key::ArrowRight, Modifiers::SHIFT)],
        );
        assert_eq!(editor.range().size(), 2);
        frame(
            &mut editor,
            &ctx,
            vec![press(Key::ArrowRight, Modifiers::NONE)],
        );
        assert_eq!(editor.active, (0, 1));
        frame(&mut editor, &ctx, vec![press(Key::F2, Modifiers::NONE)]);
        assert_eq!(editor.draft.as_ref().unwrap().value, "=A1*2");
        frame(
            &mut editor,
            &ctx,
            vec![press(Key::ArrowLeft, Modifiers::NONE)],
        );
        assert_eq!(editor.active, (0, 1));
        frame(&mut editor, &ctx, vec![Event::Text("0".into())]);
        assert_ne!(editor.draft.as_ref().unwrap().value, "=A1*2");
        frame(&mut editor, &ctx, vec![press(Key::Escape, Modifiers::NONE)]);
        assert!(editor.draft.is_none());
        assert_eq!(editor.input((0, 1)).value, "=A1*2");
        frame(&mut editor, &ctx, vec![press(Key::Enter, Modifiers::NONE)]);
        assert_eq!(editor.active, (1, 1));
        frame(&mut editor, &ctx, vec![Event::Text("7".into())]);
        frame(&mut editor, &ctx, vec![press(Key::Tab, Modifiers::NONE)]);
        assert_eq!(editor.active, (1, 2));
        assert_eq!(editor.input((1, 1)), Input::new("number", "7"));
        frame(&mut editor, &ctx, vec![press(Key::Tab, Modifiers::SHIFT)]);
        assert_eq!(editor.active, (1, 1));
    }

    #[test]
    fn delimited_grid_undo_and_save_preserve_literal_multiline_fields() {
        for extension in ["csv", "tsv"] {
            let ctx = Context::default();
            let mut editor = Editor::new(extension.into(), None, None, false);
            editor.load(json!([{
                "name": "데이터", "cells": {
                    "A1": ["00123", null, {}, "text"],
                    "B1": ["neighbor", null, {}, "text"],
                    "A2": ["below", null, {}, "text"]
                }
            }]));
            frame(&mut editor, &ctx, vec![]);
            let (_, baseline) = rendered_frame(&mut editor, &ctx, vec![]);
            let neighbor = text_rect(&baseline, "neighbor");
            let below = text_rect(&baseline, "below");
            let value = "=literal\r\n\"quoted\"\tfield\r";
            let clipboard = format!("\"{}\"", value.replace('"', "\"\""));
            let command = frame(&mut editor, &ctx, vec![Event::Paste(clipboard.clone())]);
            assert!(
                matches!(command, Some(Command::Paste { cell, clipboard: sent })
                if cell == "A1" && sent == clipboard)
            );
            let parsed = json!([["A1", "text", value]]);
            editor.pasted(parsed.clone());
            let (_, pasted) = rendered_frame(&mut editor, &ctx, vec![]);
            assert_eq!(text_rect(&pasted, "neighbor"), neighbor, "{extension}");
            assert_eq!(text_rect(&pasted, "below"), below, "{extension}");
            assert_eq!(editor.input((0, 0)), Input::new("text", value));
            let (_, undone) =
                rendered_frame(&mut editor, &ctx, vec![press(Key::Z, Modifiers::COMMAND)]);
            assert_eq!(
                text_rect(&undone, "00123"),
                text_rect(&baseline, "00123"),
                "{extension}"
            );
            assert_eq!(editor.input((0, 0)), Input::new("text", "00123"));
            assert!(editor.save().is_none());
            editor.pasted(parsed);
            assert_eq!(editor.input((0, 1)), Input::new("text", "neighbor"));
            assert!(
                matches!(editor.save(), Some(Command::Save(changes)) if changes == json!([
                    {"sheet":"데이터","cell":"A1","value_kind":"text","value":value}
                ]))
            );
        }
    }

    #[test]
    fn ooxml_edit_undo_redo_and_save_only_target_the_visible_cell() {
        for extension in ["xlsx", "xlsm"] {
            let ctx = Context::default();
            let mut editor = Editor::new(extension.into(), None, None, false);
            editor.load(json!([
                {"name":"Inputs", "cells":{"A1":["3",null,{},"number"], "B1":[null,"Hidden!A1+VeryHidden!A1+Protected!A1",{},"text"]}},
                {"name":"Protected", "protected":true, "cells":{"A1":["20",null,{},"number"]}}
            ]));
            frame(&mut editor, &ctx, vec![]);
            frame(&mut editor, &ctx, vec![Event::Text("7".into())]);
            frame(&mut editor, &ctx, vec![press(Key::Enter, Modifiers::NONE)]);
            assert_eq!(editor.input((0, 0)), Input::new("number", "7"));
            frame(&mut editor, &ctx, vec![press(Key::Z, Modifiers::COMMAND)]);
            assert_eq!(editor.input((0, 0)), Input::new("number", "3"));
            frame(
                &mut editor,
                &ctx,
                vec![press(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)],
            );
            assert_eq!(editor.input((0, 0)), Input::new("number", "7"));
            assert_eq!(
                editor.input((0, 1)),
                Input::new("formula", "=Hidden!A1+VeryHidden!A1+Protected!A1")
            );
            editor.tab = 1;
            assert!(!editor.stage([((0, 0), Input::new("number", "8"))]));
            assert_eq!(editor.input((0, 0)), Input::new("number", "20"));
            assert!(matches!(
                frame(&mut editor, &ctx, vec![press(Key::S, Modifiers::COMMAND)]),
                Some(Command::Save(changes)) if changes == json!([
                    {"sheet":"Inputs","cell":"A1","value_kind":"number","value":"7"}
                ])
            ));
        }
    }

    #[test]
    fn paste_undo_restores_formula_and_number_and_save_includes_only_current_changes() {
        let ctx = Context::default();
        let mut editor = editor();
        frame(&mut editor, &ctx, vec![]);
        let command = frame(&mut editor, &ctx, vec![Event::Paste("one\ttwo".into())]);
        assert!(
            matches!(command, Some(Command::Paste { cell, clipboard }) if cell == "A1" && clipboard == "one\ttwo")
        );
        editor.pasted(json!([["A1", "text", "one"], ["B1", "text", "two"]]));
        frame(&mut editor, &ctx, vec![]);
        assert_eq!(editor.input((0, 1)), Input::new("text", "two"));
        frame(&mut editor, &ctx, vec![press(Key::Z, Modifiers::COMMAND)]);
        assert_eq!(editor.input((0, 0)), Input::new("number", "12"));
        assert_eq!(editor.input((0, 1)), Input::new("formula", "=A1*2"));
        assert!(editor.changes.is_empty());
        frame(
            &mut editor,
            &ctx,
            vec![press(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)],
        );
        assert_eq!(editor.input((0, 0)), Input::new("text", "one"));
        assert_eq!(editor.input((0, 1)), Input::new("text", "two"));
        frame(&mut editor, &ctx, vec![press(Key::Z, Modifiers::COMMAND)]);
        editor.tab = 1;
        assert!(!editor.stage([
            ((0, 0), Input::new("text", "partial")),
            ((2, 3), Input::new("text", "blocked"))
        ]));
        assert!(editor.changes.is_empty());
        assert!(editor.stage([((0, 0), Input::new("text", "saved"))]));
        assert!(editor.redo.is_empty());
        assert!(
            matches!(editor.save(), Some(Command::Save(changes)) if changes == json!([
                {"sheet":"Notes","cell":"A1","value_kind":"text","value":"saved"}
            ]))
        );
    }
}
