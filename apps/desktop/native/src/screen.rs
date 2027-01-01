use crate::{
    Destination,
    agent_setup::AgentSetup,
    bridge::{Bridge, Message, Reply},
    bug_report::{self, BugReport},
    office_editor::Editor,
    pages::paint_visible_texture,
    paper::{self, PaperRow},
    paper_text::{self, Lines},
    pdf_objects::PdfObjects,
    pdf_text_tools::PdfTextEditor,
    presentation,
    updates::Updates,
};
use eframe::egui::*;
use eframe::emath::GuiRounding;
use serde_json::{Value, json};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    path::{Path, PathBuf},
};

#[path = "worksheet.rs"]
mod worksheet;
#[cfg(all(test, target_os = "macos"))]
#[path = "worksheet_integration.rs"]
mod worksheet_integration;

fn rows(value: &Value) -> &[Value] {
    value.as_array().map_or(&[], Vec::as_slice)
}
fn text(value: &Value) -> &str {
    value.as_str().unwrap_or("")
}
fn id(value: &Value) -> i64 {
    value.as_i64().unwrap_or(0)
}
fn count(value: &Value) -> usize {
    value.as_u64().unwrap_or(0) as usize
}
fn status(value: &Value) -> &'static str {
    match text(value) {
        "pending" => "검토 대기",
        "rejected" => "반려",
        _ => "확정",
    }
}

fn library_heading(ui: &mut Ui) -> (Response, Response) {
    ui.heading("문서함");
    ui.horizontal_wrapped(|ui| {
        (
            ui.button("＋ 문서 등록")
                .on_hover_text("파일을 선택해 문서함에 등록합니다."),
            ui.button("＋ 새 문서")
                .on_hover_text("빈 문서나 Word 서식 파일에서 새 문서를 만듭니다."),
        )
    })
    .inner
}

fn status_bar(ctx: &Context, notice: &str, error: bool) {
    TopBottomPanel::bottom("status").show(ctx, |ui| {
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.spacing_mut().item_spacing.x = 8.0;
            ui.add(
                Label::new(
                    RichText::new(concat!("GitDoc v", env!("CARGO_PKG_VERSION")))
                        .small()
                        .weak(),
                )
                .extend(),
            );
            if !notice.is_empty() {
                let color = if error {
                    Color32::from_rgb(164, 47, 43)
                } else {
                    Color32::DARK_GRAY
                };
                ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                    ui.add(Label::new(RichText::new(notice).color(color)).truncate());
                });
            }
        });
    });
}

/// macOS keeps the reader until the native Hangul worker returns its first frame.
fn native_hangul(extension: &str) -> bool {
    cfg!(target_os = "macos") && matches!(extension, "hwp" | "hwpx")
}

fn cell_editable(extension: &str) -> bool {
    matches!(extension, "xls" | "xlsx" | "xlsm" | "ods" | "csv" | "tsv")
}

fn odt_body_view(ui: &mut Ui, paragraphs: &[Value]) {
    ui.weak("ODT 본문 · 읽기 전용");
    ScrollArea::vertical().id_salt("odt-body").show(ui, |ui| {
        if paragraphs.iter().all(|paragraph| text(paragraph).trim().is_empty()) {
            ui.weak("표시할 본문 텍스트가 없습니다.");
        } else {
            let body = paragraphs.iter().map(text).collect::<Vec<_>>().join("\n\n");
            ui.add(Label::new(body).wrap().selectable(true));
        }
    });
}

fn blank_format(ui: &mut Ui, format: &mut String) {
    ui.label("파일 형식");
    ComboBox::from_id_salt("blank-format")
        .height(380.0)
        .selected_text(format.to_ascii_uppercase())
        .show_ui(ui, |ui| {
            for (extension, label) in [
                ("docx", "DOCX · 문서"),
                ("pptx", "PPTX · 프레젠테이션"),
                ("xlsx", "XLSX · 스프레드시트"),
                ("pdf", "PDF · 페이지"),
                ("hwp", "HWP · 한글"),
                ("hwpx", "HWPX · 한글"),
                ("odt", "ODT · 문서"),
                ("docm", "DOCM · 문서"),
                ("ppt", "PPT · 프레젠테이션"),
                ("odp", "ODP · 프레젠테이션"),
                ("pptm", "PPTM · 프레젠테이션"),
                ("xls", "XLS · 스프레드시트"),
                ("ods", "ODS · 스프레드시트"),
                ("xlsm", "XLSM · 스프레드시트"),
                ("csv", "CSV · 쉼표로 구분된 표"),
                ("tsv", "TSV · 탭으로 구분된 표"),
            ] {
                ui.selectable_value(format, extension.into(), label);
            }
        });
    if matches!(format.as_str(), "hwp" | "hwpx") {
        ui.weak("한글 빈 문서를 만들려면 rhwp 0.9.0 이상이 필요합니다.");
    } else if matches!(format.as_str(), "ppt" | "xls" | "ods" | "odp") {
        ui.weak("이 형식으로 만들려면 LibreOffice가 필요합니다.");
    }
}

fn saved_message(result: &Value) -> &'static str {
    if result["status"] == "pending" {
        "수정안을 검토 대기로 저장했습니다."
    } else {
        "새 버전을 확정해 저장했습니다."
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Action {
    Register,
    CreateBlank,
    Branch,
    SplitBranch,
    Submit,
    Edit,
    Approve,
    Reject,
    Restore,
    Rewind,
    Merge,
}

struct Form {
    action: Action,
    title: &'static str,
    values: Value,
    name: String,
    reason: String,
    file: Option<PathBuf>,
    mode: String,
    kind: String,
    find: String,
    replacement: String,
    page: usize,
    page_destination: String,
    selected_pdf_pages: BTreeSet<usize>,
    separate_pdf_pages: bool,
    annotation_format: &'static str,
    pdf_image_page: usize,
    pdf_images: Option<Value>,
    pdf_image: Option<usize>,
    submitting: bool,
    confirmed: bool,
    error: Option<String>,
    office: Option<Editor>,
    pdf_text: Option<PdfTextEditor>,
    pdf_objects: Option<PdfObjects>,
    docx_changes: Option<Value>,
    docx_change: Option<i64>,
    find_mode: bool,
    focus_find: bool,
    save_pressed: bool,
}

impl Form {
    fn new(action: Action, title: &'static str, values: Value) -> Self {
        Self {
            action,
            title,
            values,
            name: String::new(),
            reason: String::new(),
            file: None,
            mode: String::new(),
            kind: "text".into(),
            find: String::new(),
            replacement: String::new(),
            page: 1,
            page_destination: String::new(),
            selected_pdf_pages: BTreeSet::new(),
            separate_pdf_pages: false,
            annotation_format: "txt",
            pdf_image_page: 1,
            pdf_images: None,
            pdf_image: None,
            submitting: false,
            confirmed: false,
            error: None,
            office: None,
            pdf_text: None,
            pdf_objects: None,
            docx_changes: None,
            docx_change: None,
            find_mode: false,
            focus_find: false,
            save_pressed: false,
        }
    }
    fn needs_file(&self) -> bool {
        matches!(self.action, Action::Register | Action::Submit)
            || self.action == Action::Merge && self.values["conflict"] == true
    }

    fn is_pdf_export(&self) -> bool {
        self.mode == "page" && matches!(self.kind.as_str(), "extract" | "image" | "annotations")
    }
}

#[derive(serde::Deserialize)]
struct PageMark {
    #[serde(rename = "box")]
    bounds: [f32; 4],
}

#[derive(Default)]
struct PagePreview {
    textures: Vec<Option<TextureHandle>>,
    regions: Vec<[f32; 4]>,
    marks: Option<Vec<[Option<PageMark>; 2]>>,
    notes: Vec<String>,
    footer_only: bool,
    text: Option<Vec<Lines>>,
}

/// Page number, link area, target page number and target point. Coordinates are page fractions.
type BookmarkLink = (usize, [f32; 4], usize, [f32; 2]);

/// Where to scroll inside the page selected by `page_jump`.
struct LinkTarget {
    side: usize,
    top: f32,
    /// Distance from the first page's left edge, set when the target is outside the horizontal view.
    left: Option<f32>,
}

#[derive(Default)]
struct Pane {
    data: Value,
    links: Vec<Vec<BookmarkLink>>,
    link_target: Option<LinkTarget>,
    doc_body_draft: Option<String>,
    ratios: Vec<Vec<f32>>,
    page_pairs: Vec<Vec<Option<usize>>>,
    previews: HashMap<usize, Option<PagePreview>>,
    index: Vec<(usize, usize)>,
    indexed_through: usize,
    index_failures: usize,
    footer_pages: usize,
    indexing: bool,
    seek: Option<((usize, Option<usize>), bool)>,
    page: usize,
    selected_region: Option<(usize, usize)>,
    page_jump: Option<usize>,
    follow_region: bool,
    paper_offset: Option<f32>,
    text_request: Option<usize>,
    text_selection: Option<paper_text::Selection>,
    scroll_to: bool,
    sheet: usize,
    cell: String,
    jump_cell: String,
    sheets: Vec<String>,
    sheet_changes: Vec<(String, String)>,
    changed_cells: HashMap<String, HashSet<String>>,
    table_start: usize,
}

struct CommittedCanvas {
    version: i64,
    page: usize,
    texture: TextureHandle,
}

pub struct GitDoc {
    bridge: Bridge,
    updates: Updates,
    agent_setup: AgentSetup,
    bug_report: BugReport,
    brand_icon: TextureHandle,
    busy: usize,
    epoch: u64,
    doc: i64,
    branch: String,
    workspace: String,
    review_enabled: bool,
    changing_review: bool,
    library: Value,
    detail: Value,
    ids: Vec<i64>,
    selection: Destination,
    query: String,
    notice: String,
    error: bool,
    pane: Pane,
    form: Option<Form>,
    deck: Option<presentation::Editor>,
    opening_canvas: Option<presentation::Editor>,
    canvas_generation: u64,
    committed_canvas: Option<CommittedCanvas>,
    worksheet: Option<worksheet::Editor>,
    zoom: f32,
    show_diff: bool,
    list_changes: bool,
    compare_base: i64,
    comparison_anchor: Option<i64>,
    branch_target: String,
    comparison: Value,
}

impl GitDoc {
    pub fn new(
        bridge: Bridge,
        destination: Result<Destination, String>,
        updates: Updates,
        brand_icon: TextureHandle,
    ) -> Self {
        let mut app = Self {
            bridge,
            updates,
            agent_setup: AgentSetup::default(),
            bug_report: BugReport::default(),
            brand_icon,
            busy: 0,
            epoch: 0,
            doc: 0,
            branch: "main".into(),
            workspace: String::new(),
            review_enabled: false,
            changing_review: false,
            library: Value::Null,
            detail: Value::Null,
            ids: vec![],
            selection: Destination::default(),
            query: String::new(),
            notice: String::new(),
            error: false,
            pane: Pane::default(),
            form: None,
            deck: None,
            opening_canvas: None,
            canvas_generation: 0,
            committed_canvas: None,
            worksheet: None,
            zoom: 100.0,
            show_diff: false,
            list_changes: false,
            compare_base: 0,
            comparison_anchor: None,
            branch_target: String::new(),
            comparison: Value::Null,
        };
        app.request("workspace", 0, json!({}));
        app.refresh();
        match destination {
            Ok(place) => {
                if let Some(doc) = place.doc {
                    app.open_doc(doc, place);
                }
            }
            Err(error) => app.notify(error, true),
        }
        app
    }

    fn notify(&mut self, message: impl Into<String>, error: bool) {
        self.notice = message.into();
        self.error = error;
    }
    fn request(&mut self, op: &'static str, scope: u64, params: Value) -> bool {
        // Editors report their own failures, so an earlier result must not stay beside them.
        if matches!(op, "edit_contents" | "edit" | "deck_save" | "sheet_save" | "doc_body_save") {
            self.notify("", false);
        }
        if self.bridge.send.send(Message { op, scope, params }).is_ok() {
            if !matches!(op, "page" | "changes" | "page_text" | "deck_open" | "deck_close") {
                self.busy += 1;
            }
            true
        } else {
            self.notify("문서 처리 엔진이 연결되지 않았습니다.", true);
            false
        }
    }
    fn request_bug_report(&mut self, (op, params): bug_report::Request) {
        if self
            .bridge
            .send
            .send(Message {
                op,
                scope: 0,
                params,
            })
            .is_err()
        {
            self.bug_report.connection_failed();
        }
    }
    fn refresh(&mut self) {
        self.request("library", 0, json!({"query":self.query}));
    }
    fn head(&self) -> i64 {
        id(&self.detail["branch"]["head_id"])
    }
    fn open_doc(&mut self, doc: i64, place: Destination) {
        self.notify("", false);
        self.cancel_canvas_open();
        self.committed_canvas = None;
        self.doc = doc;
        self.branch = place.branch.clone().unwrap_or_else(|| "main".into());
        self.selection = place;
        self.epoch += 1;
        self.ids.clear();
        self.detail = Value::Null;
        self.comparison = Value::Null;
        self.pane = Pane::default();
        self.zoom = 100.0;
        self.request(
            "detail",
            self.epoch,
            json!({"doc":doc,"branch":self.selection.branch,"version":self.selection.ids.last()}),
        );
    }

    fn record(&self, version: i64) -> Option<&Value> {
        rows(&self.detail["versions"])
            .iter()
            .find(|row| id(&row["id"]) == version)
    }

    fn open_view(&mut self, ids: Vec<i64>, place: Destination) {
        self.cancel_canvas_open();
        if self.committed_canvas.as_ref().is_some_and(|preview| ids.last() != Some(&preview.version)) {
            self.committed_canvas = None;
        }
        self.epoch += 1;
        self.ids = ids;
        self.selection = place;
        self.pane = Pane::default();
        self.list_changes = false;
        self.request(
            "view",
            self.epoch,
            json!({"doc":self.doc,"ids":self.ids,
            "mode": if self.selection.pages {"pages"} else {"auto"}, "row_key":self.selection.row_key}),
        );
    }
    fn previous_version(&self, version: i64) -> i64 {
        self.record(version).map_or(0, |row| id(&row["base_id"]))
    }

    fn display(&mut self, version: i64, base: Option<i64>) {
        self.comparison = Value::Null;
        let page = if base.is_none() && self.ids.len() == 2 {
            self.target_page()
        } else {
            self.pane.page
        };
        let ids = match base {
            Some(base) => vec![base, version],
            None => vec![version],
        };
        self.open_view(
            ids,
            Destination {
                pages: self.selection.pages,
                page,
                row_key: self.selection.row_key.clone(),
                ..Default::default()
            },
        );
    }

    fn target_page(&self) -> usize {
        let side = self.ids.len().saturating_sub(1);
        let prior = self.pane.page.min(self.pane.page_pairs.len());
        self.pane.page_pairs[..prior]
            .iter()
            .rev()
            .find_map(|pair| pair.get(side).copied().flatten())
            .unwrap_or_else(|| self.committed_canvas.as_ref().map_or(1, |preview| preview.page))
    }

    fn select_version(&mut self, version: i64, pending: bool) {
        if self.ids.last() == Some(&version) {
            return;
        }
        let previous = self.previous_version(version);
        let base = if let Some(anchor) = self.comparison_anchor {
            [
                anchor,
                previous,
                self.ids.last().copied().unwrap_or(0),
                self.head(),
            ]
            .into_iter()
            .find(|&candidate| candidate > 0 && candidate != version)
        } else {
            (pending && previous > 0).then_some(previous)
        };
        self.display(version, base);
    }
    fn go_to_page(&mut self, page: usize, highlight: Option<usize>) {
        let total = count(&self.pane.data["pages"]);
        if total > 0 {
            let page = page.clamp(1, total);
            self.pane.page = page;
            self.pane.selected_region = highlight.map(|region| (page, region));
            self.pane.page_jump = Some(page);
            self.pane.link_target = None;
            self.pane.follow_region = false;
            self.pane.seek = None;
        }
    }

    fn request_page(&mut self, page: usize) {
        let comparable = rows(&self.pane.data["counts"]).iter().all(|n| count(n) > 0);
        if self.request(
            "page",
            self.epoch,
            json!({"doc":self.doc,"ids":self.ids,"number":page,"comparable":comparable,
                "pages":self.pane.page_pairs.get(page - 1),
                "footer":self.pane.data["footers"][page - 1], "reused": self.pane.data["reused"][page - 1],
                "substitute_fonts":self.pane.data["substitute_fonts"],
                "native_hangul":self.pane.data["native_hangul"],
                "delimited_pages":self.pane.data["delimited_pages"],
                "text_comparison":self.pane.data["text_comparison"],
                "recorded":self.pane.data["sources"][page - 1] == "recorded",
                "paths":self.pane.data["paths"],"pdfium_directory":self.pane.data["pdfium_directory"],
                "pdf_notes":self.pane.data["pdf_notes"]}),
        ) {
            self.pane.previews.insert(page, None);
        }
    }

    fn open_form(&mut self, action: Action, title: &'static str, values: Value) {
        self.cancel_canvas_open();
        self.form = Some(Form::new(action, title, values));
    }
    fn edit_form(&mut self, edit_cell: bool) {
        let extension = self.record(self.head()).map_or("", |row| text(&row["extension"]));
        if cell_editable(extension) {
            let extension = extension.to_owned();
            let sheet = self.pane.sheets.get(self.pane.sheet).cloned();
            let cell = cell_position(&self.pane.cell);
            self.epoch += 1;
            if self.request("sheet_open", self.epoch, json!({"doc": self.doc, "version": self.head(), "pilot": true})) {
                self.worksheet = Some(worksheet::Editor::new(extension, sheet, cell, edit_cell));
            }
        } else {
            self.open_editor();
        }
    }

    fn open_editor(&mut self) {
        let page = self.target_page();
        if !self.open_canvas_editor(page, true) {
            self.open_editor_form();
        }
    }

    fn open_canvas_editor(&mut self, page: usize, from_reader: bool) -> bool {
        let extension = self.record(self.head()).map(|row| text(&row["extension"])).unwrap_or("");
        let format = match extension {
            "pptx" => Some(presentation::Format::Slides),
            "doc" | "docx" | "docm" => Some(presentation::Format::Word),
            "hwp" | "hwpx" => Some(presentation::Format::Hangul),
            _ => None,
        };
        let Some(format) = format else { return false };
        if self.opening_canvas.is_some() || self.deck.is_some() {
            return true;
        }
        let keep_reader = native_hangul(extension)
            || (from_reader && matches!(extension, "docx" | "hwpx"));
        let label = extension.to_ascii_uppercase();
        self.canvas_generation += 1;
        let args = json!({"doc": self.doc, "branch": self.branch, "base": self.head(), "number": page});
        if !self.request("deck_open", self.canvas_generation, args) {
            return keep_reader;
        }
        let editor = presentation::Editor::new(
            page, Id::new(("canvas", self.canvas_generation)), format, label,
        );
        if keep_reader {
            if self.error {
                self.notify("", false);
            }
            self.opening_canvas = Some(editor);
        } else {
            self.deck = Some(editor);
        }
        true
    }

    fn cancel_canvas_open(&mut self) {
        if self.opening_canvas.take().is_some() {
            // The bridge handles requests in order. Close this session before a new open.
            self.request("deck_close", self.canvas_generation, json!({}));
        }
    }

    fn cancel_canvas_open_on_escape(&mut self, ctx: &Context) {
        if self.opening_canvas.is_some()
            && ctx.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape))
        {
            self.cancel_canvas_open();
        }
    }

    fn open_pdf_text(&mut self) {
        let page = self.target_page();
        self.open_form(
            Action::Edit,
            "PDF 본문 수정",
            json!({"doc":self.doc,"branch":self.branch,"base":self.head()}),
        );
        if let Some(form) = &mut self.form {
            form.mode = "pdf_text".into();
            form.page = page;
            form.pdf_text = Some(PdfTextEditor::default());
        }
        self.request(
            "pdf_text_targets",
            self.epoch,
            json!({"doc":self.doc,"version":self.head(),"page":page}),
        );
    }

    fn open_pdf_objects(&mut self) {
        let page = self.target_page();
        let editor = PdfObjects::new();
        let scope = editor.scope();
        self.open_form(
            Action::Edit,
            "PDF 개체 편집",
            json!({"doc":self.doc,"branch":self.branch,"base":self.head()}),
        );
        if let Some(form) = &mut self.form {
            form.mode = "pdf_objects".into();
            form.page = page;
            form.pdf_objects = Some(editor);
        }
        if !self.request("pdf_objects", scope, json!({"doc":self.doc,"version":self.head(),"page":page}))
            && let Some(editor) = self.form.as_mut().and_then(|form| form.pdf_objects.as_mut())
        {
            editor.request_failed(self.notice.clone());
        }
    }

    fn open_docx_review(&mut self) {
        let head = self.head();
        let title = if self.record(head).is_some_and(|row| row["extension"] == "doc") {
            "DOC 변경 추적 검토"
        } else {
            "DOCX 변경 추적 검토"
        };
        self.open_form(
            Action::Edit,
            title,
            json!({"doc":self.doc,"branch":self.branch,"base":head}),
        );
        if let Some(form) = &mut self.form {
            form.mode = "docx_review".into();
            form.kind = "accept".into();
        }
        if !self.request(
            "docx_revision_targets",
            self.epoch,
            json!({"doc":self.doc,"version":head}),
        ) && let Some(form) = &mut self.form
        {
            form.error = Some(self.notice.clone());
        }
    }

    fn open_editor_form(&mut self) {
        let page = self.target_page();
        let extension = self
            .record(self.head())
            .map(|row| text(&row["extension"]))
            .unwrap_or("");
        let mode = match extension {
            "docx" | "pptx" | "docm" | "pptm" | "ppt" | "odt" | "odp" => "blocks",
            "pdf" => "page",
            _ => return,
        };
        let open_blocks = mode == "blocks";
        self.open_form(
            Action::Edit,
            match mode {
                "page" => "PDF 페이지 도구",
                _ => "텍스트 수정",
            },
            json!({"doc":self.doc,"branch":self.branch,"base":self.head()}),
        );
        if let Some(form) = &mut self.form {
            form.mode = mode.into();
            form.page = page;
            if mode == "page" {
                form.selected_pdf_pages.insert(page);
                form.pdf_image_page = page;
            }
        }
        if open_blocks {
            self.request(
                "edit_contents",
                self.epoch,
                json!({"doc":self.doc, "version":self.head()}),
            );
        }
    }
    fn register_form(&mut self, path: Option<PathBuf>) {
        if let Some(path) = path.or_else(document_file) {
            self.open_form(Action::Register, "문서 등록", json!({}));
            if let Some(form) = &mut self.form {
                form.name = path
                    .file_stem()
                    .and_then(|v| v.to_str())
                    .unwrap_or("")
                    .into();
                form.file = Some(path);
            }
        }
    }

    fn receive(&mut self, ctx: &Context, frame: Option<&eframe::Frame>, reply: Reply) {
        if reply.op.starts_with("agent_setup_") {
            self.agent_setup.receive(reply.op, reply.result);
            return;
        }
        if reply.op.starts_with("bug_report_") {
            self.bug_report.receive(reply.op, reply.result);
            return;
        }
        if !matches!(reply.op, "page" | "changes" | "page_text" | "deck_open" | "deck_close") {
            self.busy = self.busy.saturating_sub(1);
        }
        if reply.op == "desktop_review" {
            self.changing_review = false;
            match reply.result {
                Ok(value) => self.review_enabled = value == true,
                Err(error) => self.notify(error, true),
            }
            return;
        }
        if reply.op == "pdf_objects" {
            if let Some(editor) = self.form.as_mut().and_then(|form| form.pdf_objects.as_mut())
                && editor.scope() == reply.scope
            {
                editor.load(ctx, reply.result, reply.images.into_iter().next().flatten());
            }
            return;
        }
        let wanted = match reply.op {
            "deck_open" | "deck_page" | "deck_save" | "deck_font_preview" | "deck_hangul_draft" | "hangul_page_preview" => {
                reply.scope == self.canvas_generation
            }
            "deck_close" => return,
            "page" | "detail" | "view" | "changes" | "page_text" | "branch_compare"
            | "edit_contents" | "pdf_text_targets" | "docx_revision_targets"
            | "sheet_open" | "sheet_paste" | "sheet_preview" | "sheet_save" | "doc_body_save" => {
                reply.scope == self.epoch
            }
            _ => true,
        };
        if !wanted {
            return;
        }
        if reply.op == "sheet_preview" {
            if let (Some(editor), Ok(data)) = (&mut self.worksheet, reply.result) {
                editor.previewed(data);
            }
            return;
        }
        if matches!(reply.op, "sheet_open" | "sheet_paste" | "sheet_save") {
            let Some(editor) = &mut self.worksheet else { return };
            match reply.result {
                Err(error) => editor.fail(error),
                Ok(data) if reply.op == "sheet_open" => editor.load(data),
                Ok(data) if reply.op == "sheet_paste" => editor.pasted(data),
                Ok(version) => {
                    let (sheet, cell) = editor.destination();
                    let place = Destination {
                        ids: vec![self.head(), id(&version["id"])],
                        branch: Some(self.branch.clone()),
                        sheet,
                        cell,
                        ..Default::default()
                    };
                    self.worksheet = None;
                    self.refresh();
                    self.open_doc(self.doc, place);
                    self.notify(saved_message(&version), false);
                }
            }
            return;
        }
        if reply.op == "pdf_image_targets" {
            if reply.scope == self.epoch
                && let Some(form) = self.form.as_mut().filter(|form| form.mode == "page" && form.kind == "image")
            {
                match reply.result {
                    Ok(images) => {
                        form.pdf_image = (rows(&images).len() == 1).then_some(0);
                        form.pdf_images = Some(images);
                    }
                    Err(error) => form.error = Some(error),
                }
            }
            return;
        }
        if reply.op == "deck_hangul_draft" {
            if let (Some(deck), Ok(value)) = (&mut self.deck, reply.result) {
                deck.apply_hangul_draft(ctx, &value, reply.images.into_iter().next().flatten());
            }
            return;
        }
        if reply.op == "deck_font_preview" {
            if let Some(deck) = &mut self.deck
                && let Some(font) = reply.preview_font
            {
                deck.show_font_preview(ctx, font);
            }
            return;
        }
        if reply.op == "hangul_page_preview" {
            if let Some(deck) = &mut self.deck {
                deck.hangul_preview_reply(ctx, reply.result, reply.images.into_iter().next().flatten());
            }
            return;
        }
        if reply.op == "deck_open" && let Some(mut editor) = self.opening_canvas.take() {
            let image = reply.images.into_iter().next().flatten();
            match reply.result.and_then(|value| editor.update_background(ctx, &value, image)) {
                Ok(()) => self.deck = Some(editor),
                Err(error) => {
                    self.request("deck_close", self.canvas_generation, json!({}));
                    self.notify(error, true);
                }
            }
            return;
        }
        if matches!(reply.op, "deck_open" | "deck_page" | "deck_save") {
            let head = self.head();
            let Some(deck) = &mut self.deck else { return };
            let result = reply.result;
            if reply.op == "deck_save" {
                match result {
                    Ok(version) => {
                        let saved_id = id(&version["id"]);
                        let page = version["preview_page"].as_u64().map_or(deck.page, |page| page as usize);
                        let place = Destination {
                            ids: vec![head, saved_id],
                            branch: Some(self.branch.clone()),
                            page,
                            ..Default::default()
                        };
                        deck.release_fonts(ctx);
                        self.deck = None;
                        self.refresh();
                        self.open_doc(self.doc, place);
                        self.committed_canvas = reply.images.into_iter().next().flatten().map(|pixels| CommittedCanvas {
                            version: saved_id,
                            page,
                            texture: ctx.load_texture("saved canvas", pixels, TextureOptions::LINEAR),
                        });
                        self.notify(saved_message(&version), false);
                    }
                    Err(error) => deck.set_error(error),
                }
            } else if let Err(error) = result.and_then(|value| deck.update_background(
                ctx, &value, reply.images.into_iter().next().flatten(),
            )) {
                deck.set_error(error);
            }
            return;
        }
        if reply.op == "page_text" {
            self.pane.text_request = None;
            if let Some(preview) = reply
                .page
                .and_then(|page| self.pane.previews.get_mut(&page))
                .and_then(Option::as_mut)
            {
                preview.text = Some(
                    reply
                        .result
                        .ok()
                        .and_then(|value| serde_json::from_value(value).ok())
                        .unwrap_or_default(),
                );
            }
            return;
        }
        if reply.op == "page"
            && !reply
                .page
                .is_some_and(|number| self.pane.previews.contains_key(&number))
        {
            return;
        }
        let result = match reply.result {
            Ok(result) => result,
            Err(error) => {
                if let Some(number) = reply.page.filter(|_| reply.op == "page") {
                    self.pane
                        .previews
                        .insert(number, Some(PagePreview::default()));
                }
                if reply.op == "changes" {
                    self.pane.indexing = false;
                    self.pane.seek = None;
                    let pages = count(&self.pane.data["pages"]);
                    self.pane.index_failures += pages.saturating_sub(self.pane.indexed_through);
                    self.pane.indexed_through = pages;
                }
                if matches!(
                    reply.op,
                    "edit" | "rewind" | "edit_contents" | "create_blank" | "create_from_template" | "pdf_text_targets"
                    | "docx_revision_targets" | "split_branch" | "save_pdf_pages" | "save_separate_pdf_pages" | "save_pdf_image" | "save_pdf_annotations"
                ) && let Some(form) = self
                    .form
                    .as_mut()
                    .filter(|form| form.submitting || form.mode == "blocks"
                        || (reply.op == "docx_revision_targets" && form.mode == "docx_review"))
                {
                    form.submitting = false;
                    form.error = Some(error);
                    return;
                }
                self.notify(error, true);
                return;
            }
        };
        match reply.op {
            "pdf_text_targets" => {
                if let Some(editor) = self.form.as_mut().and_then(|form| form.pdf_text.as_mut()) {
                    editor.load(result);
                }
            }
            "edit_contents" => {
                if let Some(form) = self.form.as_mut().filter(|form| form.mode == "blocks") {
                    form.office = Some(Editor::new(&result));
                }
            }
            "docx_revision_targets" => {
                if let Some(form) = self.form.as_mut().filter(|form| form.mode == "docx_review") {
                    form.docx_changes = Some(result);
                }
            }
            "workspace" => {
                self.review_enabled = result["desktop_review"] == true;
                let workspace_id = text(&result["workspace_id"]);
                self.workspace = format!(
                    "{} · {}",
                    text(&result["workspace_name"]),
                    workspace_id.get(..8).unwrap_or(workspace_id)
                );
            }
            "library" => self.library = result,
            "detail" => {
                self.detail = result;
                self.branch = text(&self.detail["branch"]["name"]).to_owned();
                let mut place = std::mem::take(&mut self.selection);
                let mut ids = std::mem::take(&mut place.ids);
                if ids.is_empty() {
                    ids.push(self.head());
                }
                if ids.first() == Some(&0) {
                    ids[0] = self
                        .record(ids[1])
                        .map(|v| id(&v["base_id"]))
                        .filter(|n| *n > 0)
                        .unwrap_or(self.head());
                }
                self.comparison_anchor = (ids.len() == 2 && ids[0] != ids[1]).then(|| ids[0]);
                self.compare_base = self.comparison_anchor.unwrap_or_else(|| {
                    let previous = self.previous_version(ids[0]);
                    if previous > 0 { previous } else { self.head() }
                });
                self.branch_target = rows(&self.detail["branches"])
                    .iter()
                    .map(|row| text(&row["name"]))
                    .find(|name| *name != self.branch)
                    .unwrap_or("")
                    .into();
                let native = self.record(self.head()).is_some_and(|row| native_hangul(text(&row["extension"])));
                if place.edit_new && native {
                    // A refused edit leaves the new document readable.
                    self.open_view(ids, Destination { edit_new: false, ..place });
                    self.open_canvas_editor(1, false);
                } else if place.edit_new && self.open_canvas_editor(1, false) {
                    self.ids = ids;
                    self.selection = Destination { edit_new: false, ..place };
                } else {
                    self.open_view(ids, place);
                }
            }
            "doc_body_save" => {
                self.refresh();
                self.open_doc(
                    self.doc,
                    Destination {
                        ids: vec![id(&result["id"])],
                        branch: Some(self.branch.clone()),
                        ..Default::default()
                    },
                );
                self.notify(saved_message(&result), false);
            }
            "view" => {
                self.pane.data = result;
                if let Some(books) = self.pane.data["books"].as_array() {
                    for book in books {
                        for sheet in rows(book) {
                            let key = text(&sheet["name"]).to_owned();
                            if !self.pane.sheets.contains(&key) {
                                self.pane.sheets.push(key);
                            }
                        }
                    }
                    // Prefer an explicit destination, then the workbook's stored active sheet.
                    let target = self
                        .selection
                        .sheet
                        .clone()
                        .or_else(|| self.pane.data["active_sheet"].as_str().map(str::to_owned));
                    if let Some(sheet) = target {
                        self.pane.sheet = self
                            .pane
                            .sheets
                            .iter()
                            .position(|name| *name == sheet)
                            .unwrap_or(0);
                    }
                    self.pane.cell = self.selection.cell.clone().unwrap_or_default();
                    self.pane.jump_cell = self.pane.cell.clone();
                    self.pane.table_start =
                        cell_position(&self.pane.cell).map_or(0, |(row, _)| row.saturating_sub(3));
                    self.pane.sheet_changes = sheet_changes(books, &self.pane.sheets);
                    for (sheet, address) in &self.pane.sheet_changes {
                        self.pane
                            .changed_cells
                            .entry(sheet.clone())
                            .or_default()
                            .insert(address.clone());
                    }
                } else if count(&self.pane.data["pages"]) > 0 {
                    self.pane.ratios = serde_json::from_value(self.pane.data["ratios"].clone())
                        .unwrap_or_default();
                    self.pane.page_pairs =
                        serde_json::from_value(self.pane.data["pairs"].clone()).unwrap_or_default();
                    self.pane.links =
                        serde_json::from_value(self.pane.data["links"].clone()).unwrap_or_default();
                    let saved_page = self.committed_canvas.as_ref().and_then(|preview| {
                        self.pane.page_pairs.iter().position(|pair| pair.last() == Some(&Some(preview.page)))
                            .map(|index| index + 1)
                    });
                    self.go_to_page(saved_page.unwrap_or(self.selection.page.max(1)), self.selection.change);
                } else if let Some(fault) = rows(&self.pane.data["faults"]).first() {
                    self.notify(text(fault).to_owned(), true);
                }
            }
            "page" => {
                let Some(number) = reply.page else { return };
                let textures = reply
                    .images
                    .into_iter()
                    .enumerate()
                    .map(|(side, image)| {
                        image.map(|color| {
                            ctx.load_texture(
                                format!("page-{number}-{side}"),
                                color,
                                TextureOptions::LINEAR,
                            )
                        })
                    })
                    .collect();
                self.pane.previews.insert(
                    number,
                    Some(PagePreview {
                        textures,
                        regions: serde_json::from_value(result["regions"].clone())
                            .unwrap_or_default(),
                        marks: serde_json::from_value(result["marks"].clone()).unwrap_or(None),
                        notes: serde_json::from_value(result["notes"].clone()).unwrap_or_default(),
                        footer_only: result["footer_only"] == true,
                        text: None,
                    }),
                );
                if self.pane.follow_region
                    && self
                        .pane
                        .selected_region
                        .is_some_and(|(page, _)| page == number)
                {
                    self.pane.page_jump = Some(number);
                    self.pane.follow_region = false;
                }
            }
            "changes" => {
                self.pane.indexing = false;
                let Some(number) = reply.page else { return };
                self.pane.indexed_through = number;
                if result.is_null() {
                    self.pane.index_failures += 1;
                } else {
                    self.pane
                        .index
                        .extend((0..count(&result["count"])).map(|delta| (number, delta)));
                    self.pane.footer_pages += usize::from(result["footer_only"] == true);
                }
                if let Some((last, forward)) = self.pane.seek.take() {
                    self.seek_pages(last, forward);
                }
            }
            "branch_compare" => {
                let ids = vec![id(&result["base"]), id(&result["target"])];
                self.comparison_anchor = (ids[0] != ids[1]).then(|| ids[0]);
                self.comparison = result;
                self.open_view(ids, Destination::default());
            }
            "create_blank" | "create_from_template" => {
                self.form = None;
                self.query.clear();
                self.refresh();
                self.open_doc(id(&result["document_id"]), Destination {
                    edit_new: true,
                    ..Default::default()
                });
                self.notify(if reply.op == "create_from_template" {
                    "서식 파일에서 새 DOCX를 만들었습니다."
                } else {
                    "빈 문서를 만들었습니다."
                }, false);
            }
            "register" => {
                self.query.clear();
                self.refresh();
                self.open_doc(id(&result), Destination::default());
                self.notify("문서를 등록했습니다.", false);
            }
            "branch" => {
                self.open_doc(
                    self.doc,
                    Destination {
                        branch: Some(text(&result).into()),
                        ..Default::default()
                    },
                );
                self.notify("브랜치를 만들었습니다.", false);
            }
            "split_branch" => {
                self.form = None;
                self.refresh();
                self.open_doc(id(&result["document_id"]), Destination::default());
                self.notify("선택한 브랜치를 새 문서로 분리했습니다.", false);
            }
            "submit" | "edit" => {
                if reply.op == "edit"
                    && self.form.as_ref().is_some_and(|form| form.mode == "docx_review")
                    && let Some(mut deck) = self.deck.take()
                {
                    deck.release_fonts(ctx);
                    self.request("deck_close", self.canvas_generation, json!({}));
                }
                if reply.op != "submit" {
                    self.form = None;
                }
                let place = Destination {
                    ids: vec![self.head(), id(&result["id"])],
                    branch: Some(self.branch.clone()),
                    ..Default::default()
                };
                self.refresh();
                self.open_doc(self.doc, place);
                self.notify(saved_message(&result), false);
            }
            "review" | "restore" | "merge" => {
                self.refresh();
                self.open_doc(
                    self.doc,
                    Destination {
                        branch: Some(self.branch.clone()),
                        ..Default::default()
                    },
                );
                self.notify("버전 이력을 갱신했습니다.", false);
            }
            "rewind" => {
                self.form = None;
                self.refresh();
                self.open_doc(
                    self.doc,
                    Destination {
                        branch: Some(self.branch.clone()),
                        ..Default::default()
                    },
                );
                self.notify(
                    format!(
                        "커밋 {}건을 되돌렸습니다. 복구 브랜치 {}",
                        count(&result["removed_commits"]),
                        text(&result["recovery_branch"])
                    ),
                    false,
                );
            }
            "browser" => {
                if result["opened"] == true {
                    self.notify("브라우저에서 문서를 열었습니다.", false);
                } else {
                    ctx.copy_text(text(&result["browser_url"]).to_owned());
                    self.notify("같은 작업 공간의 웹 주소를 복사했습니다.", false);
                }
            }
            "print" => {
                let Some(frame) = frame else { return };
                match crate::printing::print(
                    text(&result["path"]),
                    text(&result["title"]),
                    text(&result["pdfium_directory"]),
                    frame,
                ) {
                    Ok(true) => self.notify("인쇄 작업을 보냈습니다.", false),
                    Ok(false) => self.notify("", false),
                    Err(error) => self.notify(error, true),
                }
            }
            "save" => self.notify(
                format!("{} 파일을 저장했습니다.", text(&result).to_uppercase()),
                false,
            ),
            "save_pdf_pages" => {
                self.form = None;
                self.notify(format!("선택한 {}쪽을 PDF로 저장했습니다.", count(&result)), false);
            }
            "save_separate_pdf_pages" => {
                self.form = None;
                self.notify(format!("PDF 파일 {}개를 저장했습니다.", count(&result)), false);
            }
            "save_pdf_image" => {
                self.form = None;
                self.notify("내장 이미지를 PNG로 저장했습니다.", false);
            }
            "save_pdf_annotations" => {
                self.form = None;
                self.notify(format!("주석 요약을 {}로 저장했습니다.", text(&result).to_uppercase()), false);
            }
            _ => {}
        }
    }

    fn title(&mut self, ctx: &Context) {
        TopBottomPanel::top("title").show(ctx, |ui| {
            ui.add_space(5.0);
            ui.horizontal(|ui| {
                ui.image((self.brand_icon.id(), vec2(24.0, 24.0)));
                ui.heading("GitDoc");
                ui.separator();
                ui.label(&self.workspace);
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if bug_report::report_button(ui).clicked()
                        && let Some(request) = self.bug_report.prepare()
                    {
                        self.request_bug_report(request);
                    }
                    if self.deck.is_some() || self.worksheet.is_some() {
                        return;
                    }
                    ui.menu_button("설정", |ui| {
                        let mut review = self.review_enabled;
                        let response = ui.add_enabled(
                            !self.changing_review,
                            Checkbox::new(&mut review, "수정안 검토 사용"),
                        );
                        if response.changed() {
                            self.changing_review =
                                self.request("desktop_review", 0, json!({"enabled":review}));
                        }
                        ui.weak("켜면 새 수정안에 승인 또는 반려가 필요합니다.");
                        ui.separator();
                        self.updates.control(ui);
                        if ui.button("에이전트 연결…").clicked() {
                            self.agent_setup.open = true;
                            ui.close();
                        }
                    });
                    if ui.button("＋ 문서 등록").clicked() {
                        self.register_form(None);
                    }
                    if ui.button("새로 고침").clicked() {
                        self.request("workspace", 0, json!({}));
                        self.refresh();
                        if self.doc > 0 {
                            self.open_doc(
                                self.doc,
                                Destination {
                                    branch: Some(self.branch.clone()),
                                    ids: self.ids.clone(),
                                    page: self.pane.page,
                                    change: self.pane.selected_region.map(|(_, change)| change),
                                    sheet: self.pane.sheets.get(self.pane.sheet).cloned(),
                                    cell: Some(self.pane.cell.clone()),
                                    ..self.selection.clone()
                                },
                            );
                        }
                    }
                    if ui.button("웹 문서함 링크 복사").clicked() {
                        self.request("browser", 0, json!({"open_tab":false}));
                    }
                    if self.busy > 0 {
                        ui.spinner();
                    }
                });
            });
            ui.add_space(5.0);
        });
    }
    fn sidebar(&mut self, ctx: &Context) {
        let mut chosen = 0;
        let mut branch = None;
        let mut selected = None;
        let mut rewind = None;
        let mut origin = None;
        SidePanel::left("library")
            .resizable(true)
            .default_width(290.0)
            .width_range(220.0..=425.0)
            .show(ctx, |ui| {
                if self.deck.is_some() || self.worksheet.is_some() {
                    ui.disable();
                }
                let (register, blank) = library_heading(ui);
                if register.clicked() {
                    self.register_form(None);
                }
                if blank.clicked() {
                    self.open_form(Action::CreateBlank, "새 문서", json!({}));
                    if let Some(form) = &mut self.form {
                        form.kind = "docx".into();
                    }
                }
                let search =
                    ui.add(TextEdit::singleline(&mut self.query).hint_text("제목 또는 파일명"));
                if search.changed() {
                    self.refresh();
                }
                ScrollArea::vertical()
                    .id_salt("documents")
                    .max_height((ui.available_height() * 0.44).max(105.0))
                    .show(ui, |ui| {
                        for doc in rows(&self.library) {
                            let doc_id = id(&doc["id"]);
                            let label =
                                format!("{}  {}", text(&doc["title"]), text(&doc["version_label"]));
                            if ui.selectable_label(doc_id == self.doc, label).clicked() {
                                chosen = doc_id;
                            }
                        }
                        if rows(&self.library).is_empty() {
                            ui.weak("문서가 없습니다.");
                        }
                    });
                if self.doc <= 0 || self.detail.is_null() {
                    return;
                }
                ui.separator();
                ui.heading("브랜치");
                ui.horizontal_wrapped(|ui| {
                    ComboBox::from_id_salt("branches")
                        .selected_text(&self.branch)
                        .show_ui(ui, |ui| {
                            for row in rows(&self.detail["branches"]) {
                                let name = text(&row["name"]);
                                if ui.selectable_label(name == self.branch, name).clicked()
                                    && name != self.branch
                                {
                                    branch = Some(name.to_owned());
                                }
                            }
                        });
                    if ui.button("＋ 브랜치 만들기").clicked() {
                        let selected = self
                            .ids
                            .last()
                            .copied()
                            .and_then(|id| self.record(id))
                            .filter(|row| row["status"] == "approved")
                            .map_or(self.head(), |row| id(&row["id"]));
                        self.open_form(
                            Action::Branch,
                            "브랜치 만들기",
                            json!({"doc":self.doc,"start":selected}),
                        );
                    }
                });
                let branch_record = &self.detail["branch"];
                if self.branch != "main" {
                    let pending = rows(&self.detail["branches"])
                        .iter().find(|row| row["id"] == branch_record["id"])
                        .is_some_and(|row| count(&row["pending"]) > 0);
                    if ui.add_enabled(!pending, Button::new("새 문서로 분리…"))
                        .on_hover_text("현재 브랜치를 독립 문서의 main으로 옮깁니다.")
                        .on_disabled_hover_text("검토 대기 중인 수정안을 먼저 승인하거나 반려하세요.")
                        .clicked()
                    {
                        self.open_form(Action::SplitBranch, "새 문서로 분리", json!({
                            "document_id": self.doc, "name": self.branch,
                            "branch_id": id(&branch_record["id"]), "expected_head": self.head(),
                            "source_title": self.detail["title"], "source_version": branch_record["version_label"]
                        }));
                    }
                }
                let split = &self.detail["split_origin"];
                if id(&split["source_document_id"]) > 0 {
                    ui.label(format!("분리 출처 · {} / {} · {}",
                        text(&split["source_title"]), text(&split["source_branch"]),
                        text(&split["source_version_label"])));
                    if ui.link("분리 전 버전 보기").clicked() {
                        origin = Some((id(&split["source_document_id"]), id(&split["source_head_id"])));
                    }
                }
                if rows(&self.detail["branches"]).len() > 1 {
                    ui.horizontal_wrapped(|ui| {
                        ComboBox::from_id_salt("merge-branch")
                            .selected_text(&self.branch_target)
                            .show_ui(ui, |ui| {
                                for b in rows(&self.detail["branches"]) {
                                    let name = text(&b["name"]);
                                    if name != self.branch {
                                        ui.selectable_value(
                                            &mut self.branch_target,
                                            name.to_owned(),
                                            name,
                                        );
                                    }
                                }
                            });
                        if !self.branch_target.is_empty() && ui.button("브랜치 대조").clicked() {
                            self.request(
                                "branch_compare",
                                self.epoch,
                                json!({"doc": self.doc, "target": self.branch, "source": self.branch_target}),
                            );
                        }
                    });
                }
                ui.separator();
                ui.horizontal_wrapped(|ui| {
                    ui.heading("버전 이력");
                    if ui.button("수정안 제출").clicked() {
                        self.open_form(
                            Action::Submit,
                            "수정안 제출",
                            json!({"doc":self.doc,"branch":self.branch,"base":self.head()}),
                        );
                    }
                });
                ScrollArea::vertical().id_salt("history").show(ui, |ui| {
                    for version in rows(&self.detail["versions"]) {
                        let v = id(&version["id"]);
                        let badge = if v == self.head() {
                            "최신"
                        } else {
                            status(&version["status"])
                        };
                        let mut label = format!(
                            "{}  ·  {}\n{}",
                            text(&version["version_label"]),
                            badge,
                            text(&version["reason"])
                        );
                        let inserted = count(&version["page_insert_count"]);
                        if inserted > 0 {
                            label.push_str(&format!(
                                "\nGitDoc 편집 기록 · {}쪽부터 {inserted}장 삽입",
                                count(&version["page_insert_before"])
                            ));
                        }
                        if count(&version["page_delete_at"]) > 0 {
                            label.push_str(&format!("\nGitDoc 편집 기록 · {}쪽 삭제", count(&version["page_delete_at"])));
                        }
                        let selected_now = self.ids.last() == Some(&v);
                        let response = if version["status"] == "pending" {
                            let (fill, text) = if ui.visuals().dark_mode {
                                (Color32::from_rgb(81, 58, 24), Color32::from_rgb(255, 225, 156))
                            } else {
                                (Color32::from_rgb(255, 240, 200), Color32::from_rgb(93, 56, 12))
                            };
                            let stroke = if selected_now {
                                Stroke::new(1.4_f32, ui.visuals().selection.stroke.color)
                            } else {
                                Stroke::NONE
                            };
                            ui.add(Button::new(RichText::new(label).color(text)).fill(fill).stroke(stroke).wrap())
                        } else {
                            ui.selectable_label(selected_now, label)
                        };
                        if response.clicked() {
                            selected = Some((v, version["status"] == "pending"));
                        }
                        if rows(&self.detail["first_parents"]).iter().any(|entry| id(entry) == v) {
                            let parent = id(&version["base_id"]);
                            response.context_menu(|ui| {
                                if v != self.head() && ui.button("이 버전까지 되돌리기…").clicked() {
                                    rewind = Some((v, "이 버전까지 되돌리기"));
                                    ui.close();
                                }
                                if parent > 0 && ui.button("이 커밋부터 제거…").clicked() {
                                    rewind = Some((parent, "이 커밋부터 제거"));
                                    ui.close();
                                }
                            });
                        }
                    }
                });
            });
        if let Some((version, title)) = rewind {
            let label = self
                .record(version)
                .map_or("", |row| text(&row["version_label"]))
                .to_owned();
            self.open_form(Action::Rewind, title, json!({
                "doc":self.doc, "branch":self.branch, "version":version, "base":self.head(), "label":label
            }));
        } else if let Some((doc, version)) = origin {
            self.open_doc(
                doc,
                Destination {
                    ids: vec![version],
                    ..Default::default()
                },
            );
        } else if chosen > 0 {
            self.open_doc(chosen, Destination::default());
        } else if let Some(branch) = branch {
            self.open_doc(
                self.doc,
                Destination {
                    branch: Some(branch),
                    ..Default::default()
                },
            );
        } else if let Some((version, compare)) = selected {
            self.select_version(version, compare);
        }
    }
    fn save_as(&mut self, selected: i64, filename: &str, format: &str) {
        let suggested = Path::new(filename).with_extension(format);
        let Some(path) = rfd::FileDialog::new()
            .set_file_name(suggested.to_string_lossy())
            .add_filter(format.to_uppercase(), &[format])
            .save_file()
        else {
            return;
        };
        if !path
            .extension()
            .and_then(|ext| ext.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case(format))
        {
            self.notify(format!(".{format} 확장자로 저장하세요."), true);
            return;
        }
        self.request(
            "save",
            0,
            json!({"doc": self.doc, "version": selected, "path": path, "format": format}),
        );
    }

    fn right_header(&mut self, ui: &mut Ui) {
        let selected = self.ids.last().copied().unwrap_or(0);
        let row = self.record(selected);
        let base = row.map_or(0, |v| id(&v["base_id"]));
        let approved = row.is_some_and(|v| v["status"] == "approved");
        let pending = row.is_some_and(|v| v["status"] == "pending");
        let filename = text(&self.pane.data["filename"]).to_owned();
        let formats = rows(&self.pane.data["save_as"]).to_vec();
        let extension = row.map_or("", |v| text(&v["extension"])).to_owned();
        ui.heading(RichText::new(text(&self.detail["title"])).size(23.0));
        ui.horizontal_wrapped(|ui|{
            ui.label(format!("{}  ·  {}",self.branch,rows(&self.pane.data["versions"]).iter().map(text).collect::<Vec<_>>().join(" → ")));
            if !formats.is_empty() {
                ui.menu_button("저장", |ui| {
                    if matches!(extension.as_str(), "csv" | "tsv") {
                        ui.label(concat!(
                            "CSV·TSV는 데이터 시트의 필드 텍스트를 저장합니다. ",
                            "수식, 서식, 차트, 매크로와 다른 시트는 저장할 수 없습니다."
                        ));
                    }
                    for (index, format) in formats.iter().map(text).enumerate() {
                        let label = if index == 0 {
                            format!("원본 ({})", format.to_uppercase())
                        } else {
                            format.to_uppercase()
                        };
                        if ui.button(label).clicked() {
                            ui.close();
                            self.save_as(selected, &filename, format);
                        }
                    }
                });
            }
            if ui.add_enabled(selected > 0 && self.busy == 0, Button::new("인쇄")).clicked() {
                self.notify("인쇄용 문서를 준비하는 중입니다.", false);
                self.request("print", 0, json!({"doc":self.doc, "version":selected}));
            }
            let can_open_web = selected > 0 && self.busy == 0;
            let open_web = ui.add_enabled(can_open_web, Button::new("브라우저에서 보기")).clicked();
            let copy_web = ui.add_enabled(can_open_web, Button::new("웹 링크 복사")).clicked();
            if open_web || copy_web {
                let sheet = self.pane.sheets.get(self.pane.sheet);
                let cell = sheet.and((!self.pane.cell.is_empty()).then_some(&self.pane.cell));
                let change = self.pane.selected_region.filter(|&(page, _)| {
                    page == self.pane.page
                }).map(|(_, change)| change + 1);
                self.request("browser", 0, json!({"doc":self.doc, "ids":self.ids, "branch":self.branch,
                    "page":(self.pane.page > 0).then_some(self.pane.page), "change":change,
                    "sheet":sheet, "cell":cell, "row_key":self.pane.data["row_key"],
                    "pages":self.selection.pages, "open_tab":open_web}));
            }
            let edit_label = match extension.as_str() {
                // The installed-app QA gate replaces the converted canvas with the native body editor.
                "doc" if self.pane.data.is_null() || self.pane.data["doc_body_editable"].is_boolean() => None,
                "pptx" => Some("슬라이드 편집"),
                "ppt" | "pptm" | "odp" => Some("슬라이드 텍스트 편집"),
                "doc" | "docx" | "docm" | "odt" | "hwp" | "hwpx" => Some("본문 편집"),
                extension if cell_editable(extension) => Some("셀 수정"),
                "pdf" => Some("페이지 도구"),
                _ => None,
            };
            if let Some(label) = edit_label
                && ui.add_enabled(
                    selected > 0 && selected == self.head() && self.opening_canvas.is_none()
                        && (!cell_editable(&extension) || self.busy == 0)
                        && !(matches!(extension.as_str(), "csv" | "tsv") && self.pane.data["row_key"].is_string()),
                    Button::new(label)
                ).clicked()
            {
                self.edit_form(false);
            }
            if extension == "pdf"
                && ui.add_enabled(selected > 0 && selected == self.head(), Button::new("본문 수정")).clicked()
            {
                self.open_pdf_text();
            }
            if extension == "pdf"
                && ui.add_enabled(selected > 0 && selected == self.head(), Button::new("개체 편집")).clicked()
            {
                self.open_pdf_objects();
            }
            if matches!(extension.as_str(), "docx" | "docm")
                && ui.add_enabled(selected > 0 && selected == self.head(), Button::new("텍스트 수정")).clicked()
            {
                self.open_editor_form();
            }
            if matches!(extension.as_str(), "doc" | "docx" | "docm")
                && ui.add_enabled(selected > 0 && selected == self.head(), Button::new("변경 추적 검토")).clicked()
            {
                self.open_docx_review();
            }
            if ui.add_enabled(approved && selected!=self.head(),Button::new("이 버전 복원")).clicked() {
                self.open_form(Action::Restore,"이 버전 복원",json!({"doc":self.doc,"branch":self.branch,"base":self.head(),"version":selected}));
            }
        });
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    selected > 0 && self.ids.len() == 2,
                    Button::new("한 버전 보기"),
                )
                .clicked()
            {
                self.comparison_anchor = None;
                self.display(selected, None);
            }
            let choice = self
                .record(self.compare_base)
                .map_or("기준 버전", |v| text(&v["version_label"]))
                .to_owned();
            ComboBox::from_id_salt("compare-base")
                .selected_text(choice)
                .show_ui(ui, |ui| {
                    for version in rows(&self.detail["versions"]) {
                        let value = id(&version["id"]);
                        ui.selectable_value(
                            &mut self.compare_base,
                            value,
                            text(&version["version_label"]),
                        );
                    }
                });
            if ui
                .add_enabled(
                    selected > 0 && self.compare_base > 0 && self.compare_base != selected,
                    Button::new("두 버전 비교"),
                )
                .clicked()
            {
                self.comparison_anchor = Some(self.compare_base);
                self.display(selected, self.comparison_anchor);
            }
            if ui
                .add_enabled(
                    base > 0 && self.ids.as_slice() != [base, selected],
                    Button::new("이전본과 비교"),
                )
                .clicked()
            {
                self.compare_base = base;
                self.comparison_anchor = Some(base);
                self.display(selected, self.comparison_anchor);
            }
        });
        if pending || !self.comparison.is_null() {
            ui.horizontal_wrapped(|ui|{
                if pending {
                    let correct_base=self.ids.as_slice()==[base,selected] && base==self.head();
                    if ui.add_enabled(correct_base,Button::new("승인")).clicked() {
                        self.open_form(Action::Approve,"수정안 승인",json!({"doc":self.doc,"version":selected,"base":base,"action":"approve"}));
                    }
                    if ui.button("반려").clicked() {
                        self.open_form(Action::Reject,"수정안 반려",json!({"doc":self.doc,"version":selected,"base":base,"action":"reject"}));
                    }
                    if !correct_base { ui.weak("승인하려면 최신 확정본과 수정안을 비교하세요."); }
                }
                if !self.comparison.is_null() {
                    let state=text(&self.comparison["state"]);
                    ui.label(format!("공통 조상 {}",text(&self.comparison["ancestor"])));
                    if state=="conflict" { ui.weak("충돌 해결본을 제출해야 합니다."); }
                    if ui.add_enabled(state!="merged",Button::new("병합")).clicked() {
                        self.open_form(Action::Merge,"브랜치 병합",json!({"doc":self.doc,"target":self.branch,
                            "source":self.comparison["source"],"base":self.comparison["base"],"head":self.comparison["target"],"conflict":state=="conflict"}));
                    }
                }
            });
        }
        ui.separator();
    }
    fn doc_body(&mut self, ui: &mut Ui) {
        let original = text(&self.pane.data["doc_body"]);
        let note = text(&self.pane.data["doc_body_note"]);
        let base = self.head();
        let can_edit = self.pane.data["doc_body_editable"] == true && self.ids == [base];
        if let Some(draft) = &mut self.pane.doc_body_draft {
            let mut save = false;
            let mut cancel = false;
            ui.horizontal(|ui| {
                save = ui
                    .add_enabled(
                        can_edit && self.busy == 0 && original != draft,
                        Button::new("DOC 새 버전 저장"),
                    )
                    .clicked();
                cancel = ui.add_enabled(self.busy == 0, Button::new("취소")).clicked();
            });
            ui.label("한 곳의 영문·숫자만 같은 길이로 바꾸세요.");
            ScrollArea::both().id_salt("doc-body-edit").show(ui, |ui| {
                ui.add_enabled(self.busy == 0, TextEdit::multiline(draft).code_editor());
            });
            if save {
                let args = json!({"doc":self.doc, "branch":self.branch, "base":base, "body":draft});
                self.request("doc_body_save", self.epoch, args);
            } else if cancel {
                self.pane.doc_body_draft = None;
            }
        } else {
            if can_edit
                && ui
                    .add_enabled(self.busy == 0, Button::new("DOC 본문 바꾸기 (QA)"))
                    .clicked()
            {
                self.pane.doc_body_draft = Some(original.to_owned());
            } else if !can_edit {
                ui.weak("DOC 본문 · 읽기 전용");
            }
            ScrollArea::both().id_salt("doc-body-preview").show(ui, |ui| {
                if !note.is_empty() {
                    ui.label(note);
                } else if original.trim().is_empty() {
                    ui.weak("표시할 본문 텍스트가 없습니다.");
                } else {
                    ui.add(Label::new(RichText::new(original).monospace()).extend().selectable(true));
                }
            });
        }
    }

    /// Slides the bridge read without a converter. They carry text and no page images.
    fn slides(&self, ui: &mut Ui) {
        let data = &self.pane.data;
        let decks = rows(&data["slides"]);
        let comparison = decks.len() == 2;
        let aligned: Vec<(Vec<Option<&Value>>, bool)> = if data["slide_pairs"].is_array() {
            let find = |side: usize, number: &Value| {
                rows(&decks[side]).iter().find(|slide| slide["number"] == *number)
            };
            rows(&data["slide_pairs"]).iter().map(|pair| {
                let sides = if comparison {
                    vec![find(0, &pair["left"]), find(1, &pair["right"])]
                } else {
                    vec![find(0, &pair["right"])]
                };
                (sides, pair["changed"] == true)
            }).collect()
        } else {
            // ODP slides carry no stable ID, so they align by position.
            let total = decks.iter().map(|deck| rows(deck).len()).max().unwrap_or(0);
            (0..total).map(|index| {
                let sides: Vec<_> = decks.iter().map(|deck| rows(deck).get(index)).collect();
                let changed = comparison && sides[0] != sides[1];
                (sides, changed)
            }).collect()
        };
        ui.weak("슬라이드의 텍스트만 표시합니다.");
        ScrollArea::vertical().id_salt("slides").auto_shrink([false, false]).show(ui, |ui| {
            for (index, (sides, changed)) in aligned.iter().enumerate() {
                ui.push_id(index, |ui| {
                    ui.columns(sides.len(), |columns| {
                        for (side, ui) in columns.iter_mut().enumerate() {
                            let version = text(&data["versions"][side]);
                            let Some(slide) = sides[side] else {
                                ui.strong(version);
                                ui.weak("이 버전에 대응하는 슬라이드가 없습니다.");
                                continue;
                            };
                            let hidden = if slide["hidden"] == true { " · 숨김" } else { "" };
                            let change = if *changed { " · 변경" } else { "" };
                            ui.strong(format!(
                                "{version} · 슬라이드 {}{hidden}{change}", count(&slide["number"])
                            ));
                            let body = text(&slide["text"]);
                            if body.is_empty() {
                                ui.weak("텍스트가 없습니다.");
                            } else {
                                ui.add(Label::new(body).wrap().selectable(true));
                            }
                        }
                    });
                });
                ui.separator();
            }
        });
    }

    fn pager(&mut self, ui: &mut Ui) {
        if self.pane.data["doc_body"].is_string() || self.pane.data["doc_body_note"].is_string() {
            self.doc_body(ui);
            return;
        }
        let pages = count(&self.pane.data["pages"]);
        if pages == 0 {
            self.show_committed_canvas(ui);
            return;
        }
        let comparison =
            self.ids.len() == 2 && rows(&self.pane.data["counts"]).iter().all(|n| count(n) > 0);
        let mut page = self.pane.page.max(1);
        let selected_region = self
            .pane
            .selected_region
            .filter(|&(number, _)| number == page)
            .map(|(_, region)| region);
        let current = (page, selected_region);
        ui.horizontal_wrapped(|ui| {
            if ui.add_enabled(page > 1, Button::new("◀ 이전 쪽")).clicked() {
                self.go_to_page(page - 1, None);
            }
            if ui.add(DragValue::new(&mut page).range(1..=pages)).changed() {
                self.go_to_page(page, None);
            }
            ui.label(if self.ids.len() == 2 {
                format!("/ {pages} · 비교 위치")
            } else {
                format!("/ {pages}")
            });
            if ui
                .add_enabled(page < pages, Button::new("다음 쪽 ▶"))
                .clicked()
            {
                self.go_to_page(page + 1, None);
            }
            ui.separator();
            if ui
                .add(
                    Slider::new(&mut self.zoom, 50.0..=200.0)
                        .suffix("%")
                        .text("확대"),
                )
                .changed()
            {
                self.go_to_page(page, selected_region);
            }
        });
        if comparison {
            ui.horizontal_wrapped(|ui| {
                if ui.button("이전 변경").clicked() {
                    self.seek_pages(current, false);
                }
                if ui.button("다음 변경").clicked() {
                    self.seek_pages(current, true);
                }
                if let Some(delta) = selected_region {
                    ui.label(format!("이 페이지의 변경 {}", delta + 1));
                }
                if self.pane.indexed_through < pages {
                    ui.label(format!(
                        "전체 변경 확인 중 · {} / {pages}쪽",
                        self.pane.indexed_through
                    ));
                } else if self.pane.index_failures == 0 {
                    ui.label(format!("전체 변경 {}건", self.pane.index.len()));
                } else {
                    ui.label(format!(
                        "전체 변경 {}건 · 확인 실패 {}쪽",
                        self.pane.index.len(),
                        self.pane.index_failures
                    ));
                }
                if self.pane.footer_pages > 0 && self.pane.indexed_through == pages {
                    ui.label(format!("하단 표시만 변경 {}쪽", self.pane.footer_pages));
                }
                ui.checkbox(&mut self.list_changes, "변경 목록");
            });
            if self.list_changes {
                let mut selected = None;
                ScrollArea::vertical()
                    .id_salt("change-list")
                    .max_height(116.0)
                    .show(ui, |ui| {
                        if self.pane.index.is_empty() && self.pane.indexed_through == pages {
                            ui.weak("표시할 변경이 없습니다.");
                        }
                        for &(p, delta) in &self.pane.index {
                            if ui
                                .selectable_label(
                                    current == (p, Some(delta)),
                                    self.change_label(p, delta),
                                )
                                .clicked()
                            {
                                selected = Some((p, delta));
                            }
                        }
                    });
                if let Some((p, delta)) = selected {
                    self.pane.seek = None;
                    self.go_to_page(p, Some(delta));
                }
            }
        }
        self.continuous_pages(ui, pages);
        if comparison
            && self.pane.indexed_through < pages
            && self.pane.previews.values().all(Option::is_some)
        {
            let before = self.pane.indexed_through;
            self.request_index();
            if self.pane.indexed_through != before {
                ui.ctx().request_repaint();
            }
        }
    }

    fn continuous_pages(&mut self, ui: &mut Ui, pages: usize) {
        let gap = 12.0;
        let side_count = self.ids.len();
        let available = (ui.available_width() - 32.0).max(0.0);
        let width = ((available - gap * (side_count - 1) as f32) / side_count as f32)
            .clamp(160.0, 790.0)
            * self.zoom
            / 100.0;
        let span = width * side_count as f32 + gap * (side_count - 1) as f32;
        let paper = paper::layout(&self.pane.ratios, &self.pane.page_pairs, width);
        let height = paper[pages - 1].bottom;
        let left = ((available - span) / 2.0).max(0.0);
        let jump = self.pane.page_jump.take();
        let link_target = self.pane.link_target.take();
        let mut area = ScrollArea::both()
            .id_salt("paper")
            .scroll_source(
                scroll_area::ScrollSource::SCROLL_BAR | scroll_area::ScrollSource::MOUSE_WHEEL,
            )
            .auto_shrink([false, false]);
        if let Some(number) = jump {
            let row = &paper[number - 1];
            let mut offset = row.top;
            let region = self
                .pane
                .selected_region
                .filter(|&(page, _)| page == number);
            if let Some((_, change)) = region {
                if let Some(preview) = self.pane.previews.get(&number).and_then(Option::as_ref) {
                    if let Some((region, height)) = preview.regions.get(change).zip(
                        preview.marks.as_ref().and_then(|marks| {
                            let [base, target] = marks.get(change)?;
                            row.heights[usize::from(target.is_some())]
                                .filter(|_| base.is_some() || target.is_some())
                        }).or_else(|| {
                            preview.textures.iter().zip(row.heights)
                                .find_map(|(texture, height)| texture.as_ref().and(height))
                        }),
                    ) {
                        offset += paper::HEADER + (region[1] + region[3]) * height / 2.0
                            - ui.available_height() / 2.0;
                    }
                } else {
                    self.pane.follow_region = true;
                }
            }
            if let Some(target) = link_target
                && let Some(page_height) = row.heights[target.side]
            {
                offset += paper::HEADER + target.top * page_height - 8.0;
                if let Some(x) = target.left {
                    area = area.horizontal_scroll_offset(
                        (left + x - 32.0).clamp(0.0, (left + span - ui.available_width()).max(0.0)),
                    );
                }
            }
            area = area.vertical_scroll_offset(
                offset.clamp(0.0, (height - ui.available_height()).max(0.0)),
            );
        }
        let viewport = area.show_viewport(ui, |ui, viewport| {
            let origin = ui.cursor().min;
            ui.set_min_size(vec2(span + left, height));
            let visible = paper::visible(&paper, viewport.top(), viewport.bottom());
            for index in visible.clone() {
                self.draw_paper_row(
                    ui,
                    origin + vec2(left, 0.0),
                    &paper[index],
                    index + 1,
                    width,
                    gap,
                );
            }
            (visible, viewport)
        });
        let (visible, bounds) = viewport.inner;
        let offset = bounds.top();
        if jump.is_none()
            && self
                .pane
                .paper_offset
                .is_some_and(|previous| (offset - previous).abs() > 0.5)
        {
            let focus = offset + bounds.height().min(56.0);
            let near_end = offset > 0.0 && bounds.bottom() >= height - 1.0;
            let page = if near_end {
                pages
            } else {
                paper.partition_point(|row| row.top <= focus).max(1)
            };
            if self.pane.page != page {
                self.pane.page = page;
                self.pane.selected_region = None;
                self.pane.follow_region = false;
                self.pane.seek = None;
                ui.ctx().request_repaint();
            }
        }
        self.pane.paper_offset = Some(offset);

        if self.pane.text_request.is_none()
            && let Some(page) = std::iter::once(self.pane.page)
                .chain(visible.clone().map(|index| index + 1))
                .find(|page| self.pane.previews.get(page).and_then(Option::as_ref).is_some_and(|preview| {
                    preview.text.is_none() && preview.textures.iter().any(Option::is_some)
                }))
            && self.request("page_text", self.epoch, json!({
                "number":page, "pages":self.pane.page_pairs[page - 1], "paths":self.pane.data["paths"]
            }))
        {
            self.pane.text_request = Some(page);
        }
        let order = paper::render_order(visible, pages, self.pane.page);
        self.pane.previews.retain(|number, preview| {
            preview.is_none() || order.clone().any(|page| page == *number)
        });
        // Re-evaluate priorities after every reply, so a jump never queues behind a set of neighbors.
        if self.pane.previews.values().all(Option::is_some)
            && let Some(page) = order
                .into_iter()
                .find(|page| !self.pane.previews.contains_key(page))
        {
            self.request_page(page);
        }
    }

    fn draw_paper_row(
        &mut self,
        ui: &mut Ui,
        origin: Pos2,
        row: &PaperRow,
        number: usize,
        width: f32,
        gap: f32,
    ) {
        let preview = self.pane.previews.get(&number).and_then(Option::as_ref);
        let pair = &self.pane.page_pairs[number - 1];
        let gap_label = self.page_gap(number);
        let mut followed = None;
        for side in 0..self.ids.len() {
            let missing = pair[side].is_none()
                && self.ids.len() == 2
                && rows(&self.pane.data["counts"]).iter().all(|n| count(n) > 0);
            let start = origin + vec2(side as f32 * (width + gap), row.top);
            let header = Rect::from_min_size(start, vec2(width, paper::HEADER));
            ui.scope_builder(
                UiBuilder::new()
                    .id_salt(("page-header", number, side))
                    .max_rect(header),
                |ui| {
                    ui.horizontal(|ui| {
                        let version = text(&self.pane.data["versions"][side]);
                        if let Some(page) = pair[side] {
                            ui.strong(format!("{version} · {page}쪽"));
                            if let Some(label) = gap_label {
                                ui.strong(label);
                            } else if preview.is_some_and(|page| page.footer_only) {
                                ui.weak("하단 표시만 변경");
                            }
                        } else {
                            ui.strong(version);
                            if missing {
                                ui.strong("페이지 없음");
                            }
                        }
                        if side == 0
                            && let Some(preview) = preview.filter(|page| !page.notes.is_empty())
                        {
                            ui.menu_button("페이지 메모", |ui| {
                                for note in &preview.notes {
                                    ui.label(note);
                                }
                            });
                        }
                    });
                },
            );
            let page_origin = start + vec2(0.0, paper::HEADER);
            let page_height = if missing {
                row.heights[1 - side]
            } else {
                row.heights[side]
            };
            let rect = Rect::from_min_size(page_origin, vec2(width, page_height.unwrap_or(36.0)));
            let image = rect.round_to_pixels(ui.pixels_per_point());
            if let Some((preview, texture)) =
                preview.and_then(|page| Some((page, page.textures.get(side)?.as_ref()?)))
            {
                paint_visible_texture(ui, texture.id(), image);
                let shade = if side == 0 {
                    Color32::from_rgba_unmultiplied(207, 49, 65, 59)
                } else {
                    Color32::from_rgba_unmultiplied(30, 169, 112, 59)
                };
                for (index, region) in preview.regions.iter().enumerate() {
                    let region = match &preview.marks {
                        Some(marks) => {
                            let Some(mark) = marks.get(index).and_then(|entry| entry[side].as_ref()) else {
                                continue;
                            };
                            &mark.bounds
                        }
                        None => region,
                    };
                    let bounds = Rect::from_min_max(
                        image.min + vec2(region[0] * image.width(), region[1] * image.height()),
                        image.min + vec2(region[2] * image.width(), region[3] * image.height()),
                    );
                    ui.painter().rect_filled(bounds, 0.0, shade);
                    if self.pane.selected_region == Some((number, index)) {
                        ui.painter().rect_stroke(
                            bounds,
                            0.0,
                            Stroke::new(2.0_f32, Color32::from_rgb(31, 102, 174)),
                            StrokeKind::Inside,
                        );
                    }
                }
                if let Some(lines) = preview.text.as_ref().and_then(|sides| sides.get(side)) {
                    paper_text::interact(
                        ui,
                        image,
                        number,
                        side,
                        lines,
                        &mut self.pane.text_selection,
                    );
                }
                // Added after the text layer so a click reaches the link; drags still select text.
                let links = self.pane.links.get(side).into_iter().flatten().enumerate();
                for (index, &(_, area, target, [x, top])) in
                    links.filter(|(_, link)| pair[side] == Some(link.0))
                {
                    let response = ui
                        .interact(
                            paper_text::page_box(image, area),
                            ui.id().with(("bookmark-link", number, side, index)),
                            Sense::click(),
                        )
                        .on_hover_cursor(CursorIcon::PointingHand);
                    if response.clicked() {
                        let x = image.left() + x * image.width();
                        let hidden = !ui.clip_rect().x_range().contains(x);
                        let left = hidden.then_some(x - origin.x);
                        followed = Some((target, LinkTarget { side, top, left }));
                    }
                }
            } else if let Some(saved) = self.committed_canvas.as_ref().filter(|saved| {
                self.ids[side] == saved.version && pair[side] == Some(saved.page)
            }) {
                paint_visible_texture(ui, saved.texture.id(), image);
            } else {
                ui.painter()
                    .rect_filled(rect, 0.0, ui.visuals().faint_bg_color);
                if missing {
                    ui.painter().rect_stroke(
                        rect,
                        6.0,
                        Stroke::new(1.0_f32, ui.visuals().widgets.noninteractive.bg_stroke.color),
                        StrokeKind::Inside,
                    );
                }
                let fault = text(&self.pane.data["faults"][side]);
                let message = if !fault.is_empty() {
                    fault
                } else if row.heights[side].is_none() {
                    "이 버전에 대응하는 페이지가 없습니다."
                } else if preview.is_none() {
                    "페이지 불러오는 중…"
                } else {
                    "이 쪽을 표시할 수 없습니다."
                };
                let label = Rect::from_min_size(rect.min, vec2(width, 28.0));
                ui.put(label, Label::new(RichText::new(message).weak()).truncate());
            }
        }
        if let Some((page, target)) = followed
            && let Some(index) = self.pane.page_pairs.iter()
                .position(|pair| pair.get(target.side) == Some(&Some(page)))
        {
            self.go_to_page(index + 1, None);
            self.pane.link_target = Some(target);
            ui.ctx().request_repaint();
        }
    }

    fn page_gap(&self, number: usize) -> Option<&'static str> {
        let pair = self.pane.page_pairs.get(number - 1)?;
        if self.ids.len() != 2 || !rows(&self.pane.data["counts"]).iter().all(|n| count(n) > 0) {
            return None;
        }
        let source = &self.pane.data["sources"][number - 1];
        if source == "reordered" {
            return Some("슬라이드 순서 변경");
        }
        match (pair.as_slice(), source == "recorded") {
            ([None, Some(_)], true) => Some("삽입 · GitDoc 편집 기록"),
            ([Some(_), None], true) => Some("삭제 · GitDoc 편집 기록"),
            ([None, Some(_)], false) if self.pane.data["text_comparison"] != true => {
                Some("삽입 · 자동 판정")
            }
            ([Some(_), None], false) if self.pane.data["text_comparison"] != true => {
                Some("삭제 · 자동 판정")
            }
            _ => None,
        }
    }

    fn change_label(&self, number: usize, delta: usize) -> String {
        let page = self.pane.page_pairs[number - 1]
            .iter()
            .rev()
            .flatten()
            .next()
            .copied()
            .unwrap_or(number);
        match self.page_gap(number) {
            Some(label) => format!("{page}쪽 · {label}"),
            None => format!("{page}쪽 · 변경 {}", delta + 1),
        }
    }

    fn request_index(&mut self) {
        if self.pane.indexing {
            return;
        }
        let total = count(&self.pane.data["pages"]);
        while self.pane.indexed_through < total
            && self.pane.data["reused"][self.pane.indexed_through] == true
        {
            self.pane.indexed_through += 1;
        }
        if self.pane.indexed_through == total {
            if let Some((last, forward)) = self.pane.seek.take() {
                self.seek_pages(last, forward);
            }
            return;
        }
        let number = self.pane.indexed_through + 1;
        self.pane.indexing = self.request(
            "changes",
            self.epoch,
            json!({"number":number, "pages":self.pane.page_pairs.get(number - 1), "paths":self.pane.data["paths"],
                "footer":self.pane.data["footers"][number - 1],
                "substitute_fonts":self.pane.data["substitute_fonts"],
                "delimited_pages":self.pane.data["delimited_pages"],
                "text_comparison":self.pane.data["text_comparison"],
                "recorded":self.pane.data["sources"][number - 1] == "recorded",
                "pdfium_directory":self.pane.data["pdfium_directory"]}),
        );
    }

    fn seek_pages(&mut self, last: (usize, Option<usize>), forward: bool) {
        let indexed = self.pane.indexed_through;
        let complete = indexed >= count(&self.pane.data["pages"]);
        if !forward && indexed < last.0 && !complete {
            self.pane.seek = Some((last, forward));
            return;
        }
        let index = &self.pane.index;
        let chosen = if forward {
            index
                .iter()
                .find(|p| last.1.map_or(p.0 >= last.0, |delta| **p > (last.0, delta)))
        } else {
            index
                .iter()
                .rev()
                .find(|p| last.1.map_or(p.0 <= last.0, |delta| **p < (last.0, delta)))
        };
        if let Some(&(page, delta)) = chosen {
            self.go_to_page(page, Some(delta));
        } else if forward && !complete {
            self.pane.seek = Some((last, forward));
            return;
        } else {
            self.notify("더 이동할 변경이 없습니다.", false);
        }
        self.pane.seek = None;
    }

    fn sheets(&mut self, ui: &mut Ui) {
        let is_table = self.pane.data["delimited"] == true;
        if !is_table {
            ui.horizontal_wrapped(|ui| {
                for (i, name) in self.pane.sheets.iter().enumerate() {
                    if ui.selectable_label(i == self.pane.sheet, name).clicked() {
                        self.pane.sheet = i;
                        self.pane.cell.clear();
                        self.pane.jump_cell.clear();
                    }
                }
            });
        }
        let name = self
            .pane
            .sheets
            .get(self.pane.sheet)
            .cloned()
            .unwrap_or_default();
        if is_table && self.ids.len() == 2 {
            let selected = self.pane.data["row_key"].as_str();
            let mut key = selected.map(str::to_owned);
            ui.horizontal(|ui| {
                ui.label("행 맞추기");
                ComboBox::from_id_salt("row-key")
                    .selected_text(selected.unwrap_or("행 번호"))
                    .show_ui(ui, |ui| {
                        ui.selectable_value(&mut key, None, "행 번호");
                        for name in rows(&self.pane.data["row_keys"])
                            .iter()
                            .filter_map(Value::as_str)
                        {
                            ui.selectable_value(&mut key, Some(name.into()), name);
                        }
                    });
            });
            if key.as_deref() != selected {
                self.open_view(
                    self.ids.clone(),
                    Destination {
                        row_key: key,
                        ..Default::default()
                    },
                );
                return;
            }
        }
        ui.horizontal(|ui| {
            let input = ui.add(
                TextEdit::singleline(&mut self.pane.jump_cell)
                    .hint_text("A1")
                    .desired_width(62.0),
            );
            if ui.button("셀 이동").clicked()
                || input.lost_focus() && ui.input(|i| i.key_pressed(Key::Enter))
            {
                let test = self.pane.jump_cell.trim().to_uppercase();
                if let Some((row, _)) = cell_position(&test) {
                    self.pane.cell = test;
                    self.pane.table_start = row.saturating_sub(3);
                    self.pane.scroll_to = true;
                }
            }
            if self.ids.len() == 2 {
                if ui.button("이전 변경").clicked() {
                    self.seek_sheets(false);
                }
                if ui.button("다음 변경").clicked() {
                    self.seek_sheets(true);
                }
                ui.checkbox(&mut self.list_changes, "변경 목록");
            }
        });
        if self.list_changes && self.ids.len() == 2 {
            let mut selected = None;
            ScrollArea::vertical()
                .id_salt("sheet-changes")
                .max_height(100.0)
                .show(ui, |ui| {
                    if self.pane.sheet_changes.is_empty() {
                        ui.weak("변경이 없습니다.");
                    }
                    for (tab, addr) in &self.pane.sheet_changes {
                        let label = if addr.is_empty() {
                            format!("{tab} · 시트 추가 또는 삭제")
                        } else {
                            format!("{tab} · {addr}")
                        };
                        if ui.button(label).clicked() {
                            selected = Some((tab.clone(), addr.clone()));
                        }
                    }
                });
            if let Some((tab, addr)) = selected {
                self.select_cell(&tab, &addr);
            }
        }
        let name = self.pane.sheets.get(self.pane.sheet).unwrap_or(&name);
        let mut cell = None;
        let mut edit_cell = false;
        let can_edit_cell = self.busy == 0 && self.ids.last() == Some(&self.head())
            && self
                .record(self.head())
                .is_some_and(|record| cell_editable(text(&record["extension"])))
            && !self.pane.data["row_key"].is_string();
        let start = if self.pane.scroll_to {
            cell_position(&self.pane.cell).unwrap_or_default()
        } else {
            cell_position(&self.pane.jump_cell).unwrap_or_default()
        };
        const ROWS_PER_WINDOW: usize = 32;
        let mut row_start = start.0.saturating_sub(3);
        let col_start = start.1.saturating_sub(2);
        let mut row_end = (row_start + ROWS_PER_WINDOW).min(1048576);
        let mut col_end = (col_start + 10).min(16384);
        if is_table {
            let tables = rows(&self.pane.data["books"])
                .iter()
                .filter_map(|book| rows(book).first());
            let row_count = tables
                .clone()
                .map(|table| count(&table["row_count"]))
                .max()
                .unwrap_or(0);
            let col_count = tables
                .map(|table| count(&table["column_count"]))
                .max()
                .unwrap_or(0);
            ui.horizontal(|ui| {
                if ui
                    .add_enabled(self.pane.table_start > 0, Button::new("이전 행"))
                    .clicked()
                {
                    self.pane.table_start = self.pane.table_start.saturating_sub(ROWS_PER_WINDOW);
                }
                if ui
                    .add_enabled(
                        self.pane.table_start + ROWS_PER_WINDOW < row_count,
                        Button::new("다음 행"),
                    )
                    .clicked()
                {
                    self.pane.table_start += ROWS_PER_WINDOW;
                }
            });
            row_start = self.pane.table_start.min(row_count.saturating_sub(1));
            row_end = (row_start + ROWS_PER_WINDOW).min(row_count);
            col_end = col_end.min(col_count);
        }
        let changes = self.pane.changed_cells.get(name);
        ScrollArea::both()
            .id_salt("worksheet")
            .auto_shrink([false, false])
            .show(ui, |ui| {
                ui.horizontal_top(|ui| {
                    for (side, book) in rows(&self.pane.data["books"]).iter().enumerate() {
                        ui.vertical(|ui| {
                            ui.strong(text(&self.pane.data["versions"][side]));
                            let sheet =
                                rows(book).iter().find(|sheet| text(&sheet["name"]) == name);
                            if let Some(sheet) = sheet {
                                Grid::new(("sheet", side))
                                    .striped(true)
                                    .min_col_width(76.0)
                                    .show(ui, |ui| {
                                        ui.weak("");
                                        for column in col_start..col_end {
                                            ui.strong(column_name(column));
                                        }
                                        ui.end_row();
                                        for row in row_start..row_end {
                                            ui.weak(format!("{}", row + 1));
                                            for col in col_start..col_end {
                                                let addr =
                                                    format!("{}{}", column_name(col), row + 1);
                                                let cell_value = &sheet["cells"][&addr];
                                                let val = text(&cell_value[0]);
                                                let value = if val.is_empty()
                                                    && !text(&cell_value[1]).is_empty()
                                                {
                                                    format!("={}", text(&cell_value[1]))
                                                } else {
                                                    val.to_owned()
                                                };
                                                let changed = changes.is_some_and(|locations| {
                                                    locations.contains(&addr)
                                                });
                                                let mut label =
                                                    RichText::new(if value.is_empty() {
                                                        " ".into()
                                                    } else {
                                                        value
                                                    });
                                                if cell_value[2]["bold"] == true {
                                                    label = label.strong();
                                                }
                                                if changed {
                                                    label = label.background_color(if side == 0 {
                                                        Color32::from_rgb(250, 213, 217)
                                                    } else {
                                                        Color32::from_rgb(212, 243, 226)
                                                    });
                                                }
                                                let response = ui
                                                    .add_sized(
                                                        [84.0, 22.0],
                                                        Button::selectable(
                                                            self.pane.cell == addr,
                                                            label,
                                                        ),
                                                    )
                                                    .on_hover_text(&addr);
                                                if response.double_clicked()
                                                    && can_edit_cell
                                                    && side + 1 == self.ids.len()
                                                {
                                                    edit_cell = true;
                                                    cell = Some(addr);
                                                } else if response.clicked() {
                                                    cell = Some(addr);
                                                }
                                            }
                                            ui.end_row();
                                        }
                                    });
                            } else {
                                ui.weak("이 버전에는 시트가 없습니다.");
                            }
                        });
                    }
                });
            });
        if let Some(addr) = cell {
            self.pane.cell = addr;
            if edit_cell {
                self.edit_form(true);
            }
        }
        self.pane.scroll_to = false;
    }
    fn select_cell(&mut self, name: &str, address: &str) {
        if let Some(sheet) = self.pane.sheets.iter().position(|tab| tab == name) {
            self.pane.sheet = sheet;
            self.pane.cell = address.into();
            self.pane.jump_cell = address.into();
            self.pane.table_start =
                cell_position(address).map_or(0, |(row, _)| row.saturating_sub(3));
            self.pane.scroll_to = true;
        }
    }
    fn seek_sheets(&mut self, forward: bool) {
        let name = self.pane.sheets.get(self.pane.sheet);
        let changes = &self.pane.sheet_changes;
        let current = changes
            .iter()
            .position(|(tab, cell)| Some(tab) == name && cell == &self.pane.cell);
        let next = if forward {
            current.map_or(Some(0), |n| n.checked_add(1))
        } else {
            current.map_or(changes.len().checked_sub(1), |n| n.checked_sub(1))
        };
        if let Some((sheet, address)) = next.and_then(|index| changes.get(index)).cloned() {
            self.select_cell(&sheet, &address);
        } else {
            self.notify("더 이동할 변경이 없습니다.", false);
        }
    }
    fn show_committed_canvas(&self, ui: &mut Ui) {
        if let Some(preview) = &self.committed_canvas {
            ScrollArea::both().id_salt("saved-canvas").show(ui, |ui| {
                let width = ui.available_width().min(790.0);
                ui.add(Image::new(&preview.texture).max_width(width));
            });
        }
    }

    fn central(&mut self, ctx: &Context) {
        CentralPanel::default().show(ctx, |ui| {
            if self.doc == 0 || self.detail.is_null() {
                if self.committed_canvas.is_some() {
                    self.show_committed_canvas(ui);
                    return;
                }
                ui.vertical_centered(|ui| {
                    ui.add_space(96.0);
                    ui.heading("문서를 선택하세요");
                    ui.weak("문서함에서 원본과 버전 이력을 확인할 수 있습니다.");
                    if ui.button("파일 선택").clicked() {
                        self.register_form(None);
                    }
                });
                return;
            }
            if let Some(editor) = &mut self.worksheet {
                let command = editor.show(ui, text(&self.detail["title"]), self.review_enabled);
                let request = match command {
                    Some(worksheet::Command::Close) => {
                        let (sheet, cell) = editor.destination();
                        if let (Some(sheet), Some(cell)) = (sheet, cell) {
                            self.select_cell(&sheet, &cell);
                        }
                        self.worksheet = None;
                        None
                    }
                    Some(worksheet::Command::Paste { cell, clipboard }) => {
                        Some(("sheet_paste", json!({"anchor":cell,"text":clipboard})))
                    }
                    Some(worksheet::Command::Preview { changes, generation }) => Some((
                        "sheet_preview", json!({"doc":self.doc,"base":self.head(),"changes":changes,"generation":generation}),
                    )),
                    Some(worksheet::Command::Save(changes)) => Some((
                        "sheet_save", json!({"doc":self.doc,"branch":self.branch,"base":self.head(),"changes":changes}),
                    )),
                    None => None,
                };
                if let Some((operation, args)) = request
                    && !self.request(operation, self.epoch, args)
                    && let Some(editor) = &mut self.worksheet
                {
                    editor.fail(self.notice.clone());
                }
                return;
            }
            if let Some(deck) = &mut self.deck {
                #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
                crate::hangul_display_qa::select_editor(self.doc);
                let title = text(&self.detail["title"]);
                let version = rows(&self.detail["versions"])
                    .iter()
                    .find(|row| id(&row["id"]) == id(&self.detail["branch"]["head_id"]))
                    .map_or("", |row| text(&row["version_label"]));
                let version = format!("{}  ·  {version}", self.branch);
                if self.form.as_ref().is_some_and(|form| form.mode == "docx_review") {
                    deck.show_behind_review(ui, title, &version);
                    return;
                }
                let command = deck.show(ui, title, &version);
                match command {
                    Some(presentation::Command::Close) => {
                        let page = deck.viewport_page();
                        deck.release_fonts(ctx);
                        self.deck = None;
                        self.request("deck_close", self.canvas_generation, json!({}));
                        let place = Destination {
                            page,
                            ..self.selection.clone()
                        };
                        self.open_view(self.ids.clone(), place);
                    }
                    Some(presentation::Command::ReviewDocx) => self.open_docx_review(),
                    Some(cmd) => {
                        let (operation, args) = match cmd {
                            presentation::Command::Page(args) => ("deck_page", args),
                            presentation::Command::Save(args) => ("deck_save", args),
                            presentation::Command::Close | presentation::Command::ReviewDocx => unreachable!(),
                        };
                        let mut args = args;
                        if operation == "deck_save" && deck.keeps_committed_preview() {
                            args["include_preview"] = json!(true);
                        }
                        let args = deck.sequence_request(args);
                        if operation == "deck_page" && args["operation"] == "font"
                            && deck.needs_font_preview()
                            && let Some(family) = args["value"].as_str()
                        {
                            self.request("deck_font_preview", self.canvas_generation, json!({"family": family}));
                        }
                        if !self.request(operation, self.canvas_generation, args)
                            && let Some(deck) = &mut self.deck
                        {
                            deck.set_error(self.notice.clone());
                        }
                    }
                    None => {
                        if let Some(params) = deck.hangul_draft_request(ui.ctx()) {
                            let _ = self.bridge.send.send(Message {
                                op: "deck_hangul_draft", scope: self.canvas_generation, params,
                            });
                        } else if let Some(params) = deck.hangul_preview_request() {
                            let _ = self.bridge.send.send(Message {
                                op: "hangul_page_preview", scope: self.canvas_generation, params,
                            });
                        } else if let Some(params) = deck.preview_request() {
                            let _ = self.bridge.send.send(Message {
                                op: "deck_previews", scope: self.canvas_generation, params,
                            });
                        }
                    }
                }
                return;
            }
            if self.opening_canvas.is_some() {
                self.cancel_canvas_open_on_escape(ctx);
                if self.opening_canvas.is_some() {
                    ui.horizontal(|ui| {
                        ui.spinner();
                        ui.label("본문 편집을 준비하는 중…");
                        if ui.button("취소").on_hover_text("Esc").clicked() {
                            self.cancel_canvas_open();
                        }
                        if ui.button("편집 종료").clicked() {
                            self.cancel_canvas_open();
                        }
                    });
                }
            }
            self.right_header(ui);
            let text_only = self.pane.data["text_only"] == true;
            let odt_comparison = self.pane.data["odt_comparison"] == true;
            let doc_comparison = self.pane.data["doc_comparison"] == true;
            // ODT and binary DOC pairs open as a body comparison with a print-layout toggle.
            let body_comparison = odt_comparison || doc_comparison;
            ui.horizontal(|ui| {
                // Single ODT and binary DOC versions open as a read-only body with a print-layout toggle.
                let single_body = self.pane.data["odt_body"].is_array()
                    || self.pane.data["doc_body"].is_string()
                    || self.pane.data["doc_body_note"].is_string();
                let body_pages = self.selection.pages
                    && self.ids.len() == 1
                    && self.record(self.ids[0])
                        .is_some_and(|row| matches!(text(&row["extension"]), "doc" | "odt"));
                if self.pane.data["workbook"] == true || single_body || body_pages || body_comparison {
                    let show_pages = !self.selection.pages;
                    if ui
                        .button(if show_pages {
                            "인쇄 레이아웃"
                        } else if doc_comparison {
                            "본문 비교"
                        } else if odt_comparison {
                            "추출 텍스트 차이"
                        } else if body_pages {
                            "본문 보기"
                        } else {
                            "시트 보기"
                        })
                        .clicked()
                    {
                        self.open_view(
                            self.ids.clone(),
                            Destination {
                                pages: show_pages,
                                row_key: self.selection.row_key.clone(),
                                ..Default::default()
                            },
                        );
                    }
                }
                if self.ids.len() == 2 && !body_comparison {
                    ui.checkbox(&mut self.show_diff, "추출 텍스트 차이");
                }
            });
            if self.ids.len() == 2 && (text_only || (!body_comparison && self.show_diff)) {
                let report = text(&self.pane.data["diff"]);
                let faults = rows(&self.pane.data["diff_faults"]);
                ScrollArea::vertical()
                    .id_salt("diff")
                    .max_height(if text_only { ui.available_height() } else { 160.0 })
                    .show(ui, |ui| {
                        if !faults.is_empty() {
                            for fault in faults {
                                ui.label(text(fault));
                            }
                        } else if report.is_empty() {
                            ui.weak("추출 텍스트 차이가 없습니다.");
                        } else {
                            ui.monospace(report);
                        }
                    });
            }
            if text_only {
                return;
            }
            if self.pane.data["books"].is_array() {
                self.sheets(ui);
            } else if self.pane.data["slides"].is_array() {
                self.slides(ui);
            } else if let Some(paragraphs) = self.pane.data["odt_body"].as_array() {
                odt_body_view(ui, paragraphs);
            } else {
                self.pager(ui);
            }
        });
    }
    fn edit_dialog(&mut self, ctx: &Context) {
        self.edit_dialog_with_picker(ctx, |file| {
            let dialog = rfd::FileDialog::new();
            match file {
                Some((filename, format)) => dialog.set_file_name(filename)
                    .add_filter(format.to_uppercase(), &[format]).save_file(),
                None => dialog.pick_folder(),
            }
        });
    }

    fn edit_dialog_with_picker(
        &mut self,
        ctx: &Context,
        choose_path: impl FnOnce(Option<(&str, &str)>) -> Option<PathBuf>,
    ) {
        let Some(form) = &mut self.form else {
            return;
        };
        if form.mode == "blocks" && !form.submitting
            && presentation::find_replace::shortcut(ctx).is_some()
        {
            form.find_mode = true;
            form.focus_find = true;
        }
        let editor_width = (ctx.content_rect().width() - 90.0).min(1060.0);
        let preview = self
            .pane
            .previews
            .get(&self.pane.page)
            .and_then(Option::as_ref)
            .and_then(|preview| preview.textures.last())
            .and_then(Option::as_ref);
        let wide_editor = form.mode == "blocks" && editor_width >= 850.0 && preview.is_some();
        // Comparison rows can outnumber the pages in the version being edited.
        let page_count = if form.mode == "page"
            && self.ids.last().is_some_and(|&version| form.values["base"] == version)
        {
            rows(&self.pane.data["counts"]).last().map_or(0, count)
        } else {
            0
        };
        let mut save = false;
        let mut cancel = false;
        let mut pdf_request = None;
        let mut move_destination = None;
        let mut image_request = None;
        let modal = Modal::new(Id::new(("form", form.title))).show(ctx, |ui| {
            ui.set_width(if wide_editor { editor_width } else if matches!(form.mode.as_str(), "blocks" | "pdf_objects") { editor_width.clamp(230.0, 670.0) } else { 390.0 });
            ui.heading(form.title);
            ui.add_enabled_ui(!form.submitting, |ui| {
                if form.needs_file() {
                    if let Some(path) = &form.file {
                        ui.label(path.file_name().unwrap_or_default().to_string_lossy());
                    }
                    if ui.button("파일 선택").clicked()
                        && let Some(path) = document_file()
                    {
                        form.file = Some(path);
                    }
                }
                if matches!(form.action, Action::Branch | Action::Register | Action::CreateBlank) {
                    ui.label(if matches!(form.action, Action::Register | Action::CreateBlank) {
                        "문서 제목"
                    } else {
                        "브랜치 이름"
                    });
                    ui.text_edit_singleline(&mut form.name);
                }
                if form.action == Action::CreateBlank {
                    if let Some(path) = &form.file {
                        ui.label(format!("서식 파일 · {}", path.file_name().unwrap_or_default().to_string_lossy()));
                        ui.label("새 파일 형식 · DOCX");
                    } else {
                        blank_format(ui, &mut form.kind);
                    }
                    ui.horizontal_wrapped(|ui| {
                        if ui.button("Word 서식 선택…").clicked()
                            && let Some(path) = rfd::FileDialog::new()
                                .add_filter("Word 서식", &["dotx"])
                                .pick_file()
                        {
                            form.file = Some(path);
                            form.error = None;
                        }
                        if form.file.is_some() && ui.button("빈 문서로 전환").clicked() {
                            form.file = None;
                            form.error = None;
                        }
                    });
                }
                if form.action == Action::SplitBranch {
                    ui.label(format!("{} / {} · {}", text(&form.values["source_title"]),
                        text(&form.values["name"]), text(&form.values["source_version"])));
                    let label = ui.label("새 문서 제목");
                    ui.add(TextEdit::singleline(&mut form.name).char_limit(120)).labelled_by(label.id);
                    ui.label("분리한 이력은 새 문서의 main에 저장됩니다. 기존 버전 ID로 원본 기록을 열 수 있습니다.");
                    ui.checkbox(&mut form.confirmed, "원본 문서에서 이 브랜치를 제거합니다.");
                }
                if form.action == Action::Rewind {
                    ui.label(format!("{} 브랜치의 확정본을 {}으로 옮깁니다.",
                        text(&form.values["branch"]), text(&form.values["label"])));
                    ui.label("선택한 버전 이후의 커밋은 복구 브랜치에 보관합니다.");
                }
                if form.action == Action::Edit {
                    if form.mode == "blocks" {
                        ui.horizontal(|ui| {
                            ui.selectable_value(&mut form.find_mode, false, "본문 편집");
                            if ui.selectable_value(&mut form.find_mode, true, "찾기·바꾸기").clicked() {
                                form.focus_find = true;
                            }
                        });
                    }
                    match if form.mode == "blocks" && form.find_mode { "replace" } else { &form.mode } {
                        "blocks" => {
                            if let Some(office) = &mut form.office {
                                if let Some(texture) = preview.filter(|_| wide_editor) {
                                    ui.columns(2, |columns| {
                                        office.show(&mut columns[0]);
                                        let paper = &mut columns[1];
                                        paper.strong("현재 원본 페이지");
                                        paper.add(Image::new(texture).max_size(vec2(paper.available_width(), 350.0)));
                                    });
                                } else {
                                    office.show(ui);
                                }
                            } else if form.error.is_none() {
                                ui.label("편집할 본문을 불러오는 중…");
                            }
                        }
                        "pdf_text" => {
                            if let Some(editor) = &mut form.pdf_text {
                                editor.show(ui, preview, form.error.is_some());
                            }
                        }
                        "pdf_objects" => {
                            if let Some(editor) = &mut form.pdf_objects
                                && let Some(objects) = editor.show(ui)
                            {
                                form.error = None;
                                pdf_request = Some((editor.scope(), json!({
                                    "doc":form.values["doc"], "version":form.values["base"],
                                    "page":form.page, "objects":objects,
                                })));
                            }
                        }
                        "docx_review" => {
                            if let Some(changes) = &form.docx_changes {
                                if rows(changes).is_empty() {
                                    ui.label("검토할 수 있는 본문 삽입·삭제가 없습니다.");
                                } else {
                                    ScrollArea::vertical().max_height(280.0).show(ui, |ui| {
                                        for change in rows(changes) {
                                            let number = id(&change["id"]);
                                            let kind = if change["kind"] == "insertion" { "삽입" } else { "삭제" };
                                            let suffix = if change["text_truncated"] == true { "…" } else { "" };
                                            let description = format!("{}단락 · {} · {}\n{}{}",
                                                id(&change["paragraph"]), kind,
                                                text(&change["author"]), text(&change["text"]), suffix);
                                            ui.selectable_value(&mut form.docx_change, Some(number), description);
                                        }
                                    });
                                    ui.horizontal(|ui| {
                                        ui.selectable_value(&mut form.kind, "accept".into(), "변경 수락");
                                        ui.selectable_value(&mut form.kind, "reject".into(), "변경 거절");
                                    });
                                }
                            } else if form.error.is_none() {
                                ui.label("변경 추적을 불러오는 중…");
                            }
                        }
                        "replace" => {
                            let label = ui.label("찾을 문구");
                            let response = ui.add(TextEdit::singleline(&mut form.find).char_limit(300))
                                .labelled_by(label.id);
                            if std::mem::take(&mut form.focus_find) { response.request_focus(); }
                            let label = ui.label("바꿀 문구");
                            ui.add(TextEdit::singleline(&mut form.replacement).char_limit(2000))
                                .labelled_by(label.id);
                        }
                        _ => {
                            if form.kind == "text" {
                                form.kind = "right".into();
                            }
                            let previous = form.kind.clone();
                            ComboBox::from_id_salt("pdf-operation")
                                .height(260.0)
                                .selected_text(match form.kind.as_str() {
                                    "note" => "메모 추가",
                                    "left" => "왼쪽 회전",
                                    "insert" => "페이지 삽입",
                                    "delete" => "페이지 삭제",
                                    "move" => "페이지 순서 변경",
                                    "ocr_page" => "스캔 페이지 OCR",
                                    "ocr_pages" => "선택 페이지 OCR",
                                    "extract" => "선택 페이지 추출",
                                    "image" => "내장 이미지 추출",
                                    "annotations" => "주석 요약 내보내기",
                                    _ => "오른쪽 회전",
                                })
                                .show_ui(ui, |ui| {
                                    for (key, label) in [
                                        ("right", "오른쪽 회전"),
                                        ("left", "왼쪽 회전"),
                                        ("note", "메모 추가"),
                                        ("insert", "페이지 삽입"),
                                        ("delete", "페이지 삭제"),
                                        ("move", "페이지 순서 변경"),
                                        ("ocr_page", "스캔 페이지 OCR"),
                                        ("ocr_pages", "선택 페이지 OCR"),
                                        ("extract", "선택 페이지 추출"),
                                        ("image", "내장 이미지 추출"),
                                        ("annotations", "주석 요약 내보내기"),
                                    ] {
                                        ui.selectable_value(&mut form.kind, key.into(), label);
                                    }
                                });
                            if form.kind != previous {
                                form.error = None;
                                if form.kind == "image" && form.pdf_images.is_none() {
                                    image_request = Some(json!({"doc":form.values["doc"],
                                        "version":form.values["base"],"page":form.pdf_image_page}));
                                }
                            }
                            if !form.is_pdf_export() && form.kind != "ocr_pages" {
                                ui.horizontal(|ui| {
                                    let label = ui.label("페이지");
                                    let moving = form.kind == "move";
                                    let limit = if moving { page_count.max(1) } else { usize::MAX };
                                    ui.add_enabled(!moving || page_count > 0, DragValue::new(&mut form.page)
                                        .range(1..=limit)
                                        .clamp_existing_to_range(!moving))
                                        .labelled_by(label.id);
                                });
                            }
                            if matches!(form.kind.as_str(), "extract" | "ocr_pages") {
                                if form.kind == "extract" {
                                    ui.label("선택한 쪽을 원본 순서로 새 PDF에 저장합니다.");
                                    ui.checkbox(&mut form.separate_pdf_pages, "쪽마다 PDF 파일 하나씩 저장");
                                } else {
                                    ui.label("이미지만 있는 스캔 쪽을 선택하세요. 한 쪽이라도 OCR에 실패하면 수정안을 저장하지 않습니다.");
                                }
                                if page_count == 0 {
                                    ui.label("선택할 페이지가 없습니다. PDF를 열 수 있는지, 암호가 걸려 있는지 확인하세요.");
                                }
                                ScrollArea::vertical().id_salt("extract-pages").max_height(172.0)
                                    .show_rows(ui, ui.spacing().interact_size.y, page_count, |ui, range| {
                                        for index in range {
                                            let page = index + 1;
                                            let mut selected = form.selected_pdf_pages.contains(&page);
                                            if ui.checkbox(&mut selected, format!("{page}쪽")).changed() {
                                                if selected {
                                                    form.selected_pdf_pages.insert(page);
                                                } else {
                                                    form.selected_pdf_pages.remove(&page);
                                                }
                                            }
                                        }
                                    });
                            } else if form.kind == "image" {
                                ui.label(format!("{}쪽에서 저장할 내장 이미지를 선택하세요.", form.pdf_image_page));
                                if let Some(images) = &form.pdf_images {
                                    let images = rows(images);
                                    if images.is_empty() {
                                        ui.label("이 쪽에 내장 이미지가 없습니다.");
                                    }
                                    ScrollArea::vertical().id_salt("extract-images").max_height(172.0)
                                        .show_rows(ui, ui.spacing().interact_size.y, images.len(), |ui, range| {
                                            for index in range {
                                                ui.selectable_value(&mut form.pdf_image, Some(index),
                                                    format!("{} · {}", index + 1, text(&images[index])));
                                            }
                                        });
                                } else if form.error.is_none() {
                                    ui.label("내장 이미지 목록을 불러오는 중…");
                                }
                            } else if form.kind == "annotations" {
                                ui.label("문서 전체의 메모와 마크업을 쪽별로 요약합니다.");
                                ui.horizontal(|ui| {
                                    for (format, label) in [("txt", "TXT"), ("html", "HTML"), ("md", "Markdown")] {
                                        ui.radio_value(&mut form.annotation_format, format, label);
                                    }
                                });
                            } else if form.kind == "note" {
                                ui.text_edit_multiline(&mut form.replacement);
                            } else if form.kind == "move" {
                                ui.horizontal(|ui| {
                                    let label = ui.label("이동할 위치");
                                    ui.add_enabled(page_count > 0, TextEdit::singleline(&mut form.page_destination)
                                        .desired_width(70.0))
                                        .labelled_by(label.id);
                                });
                                if page_count > 0 {
                                    ui.label(format!("이동 후 페이지 번호 (1–{page_count})"));
                                } else {
                                    ui.label("페이지 수를 확인할 수 없습니다.");
                                }
                                let positions = 1..=page_count;
                                move_destination = form.page_destination.trim().parse::<usize>().ok()
                                    .filter(|dest| positions.contains(dest)
                                        && positions.contains(&form.page) && *dest != form.page);
                            } else if form.kind == "delete" {
                                ui.label("지정한 쪽을 새 수정안에서 제거합니다.");
                            } else if form.kind == "ocr_page" {
                                ui.label("지정한 스캔 쪽의 원본 이미지 위에 숨은 검색용 텍스트를 추가합니다.");
                            } else if form.kind == "insert" {
                                ui.label("지정한 쪽 앞에 삽입합니다. 맨 뒤에 넣으려면 마지막 쪽 번호에 1을 더하세요.");
                                if let Some(file) = &form.file {
                                    ui.label(file.file_name().unwrap_or_default().to_string_lossy());
                                } else {
                                    ui.label("PDF를 선택하지 않으면 빈 페이지 한 장을 삽입합니다.");
                                }
                                ui.horizontal(|ui| {
                                    if ui.button("삽입할 PDF 선택").clicked()
                                        && let Some(path) = rfd::FileDialog::new().add_filter("PDF", &["pdf"]).pick_file()
                                    {
                                        form.file = Some(path);
                                    }
                                    if form.file.is_some() && ui.button("파일 선택 해제").clicked() {
                                        form.file = None;
                                    }
                                });
                            }
                        }
                    }
                }
                let required_reason = matches!(
                    form.action,
                    Action::Submit | Action::Merge | Action::Restore
                );
                let required_name = matches!(form.action, Action::Register | Action::CreateBlank | Action::Branch | Action::SplitBranch);
                let exporting = form.is_pdf_export();
                let mut submit_from_reason = false;
                if !exporting && (required_reason || matches!(form.action, Action::Edit | Action::Approve | Action::Reject)) {
                    let label = ui.label(if required_reason {
                        "변경 사유"
                    } else if form.action == Action::Edit {
                        "변경 사유 (선택)"
                    } else {
                        "검토 의견"
                    });
                    if form.action == Action::Edit {
                        let response = ui.add(TextEdit::singleline(&mut form.reason).char_limit(500))
                            .labelled_by(label.id);
                        submit_from_reason = response.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter));
                    } else {
                        ui.text_edit_multiline(&mut form.reason).labelled_by(label.id);
                    }
                }
                let valid = (!form.needs_file() || form.file.is_some())
                    && (!required_reason || !form.reason.trim().is_empty())
                    && (!required_name || !form.name.trim().is_empty())
                    && (form.mode != "pdf_text" || form.pdf_text.as_ref().and_then(|editor| editor.fields(form.page)).is_some())
                    && (form.mode != "pdf_objects" || form.pdf_objects.as_ref().and_then(|editor| editor.fields(form.page)).is_some())
                    && (form.mode != "docx_review" || form.docx_change.is_some())
                    && (form.mode != "page" || form.kind != "move" || move_destination.is_some())
                    && (!exporting || match form.kind.as_str() {
                        "extract" => !form.selected_pdf_pages.is_empty() && page_count > 0,
                        "image" => form.pdf_image.is_some(),
                        _ => true,
                    })
                    && (form.mode != "page" || form.kind != "ocr_pages"
                        || (!form.selected_pdf_pages.is_empty() && page_count > 0))
                    && (form.action != Action::SplitBranch || form.confirmed)
                    && (form.mode != "blocks" || if form.find_mode {
                        form.office.is_some() && !form.find.is_empty() && form.find != form.replacement
                    } else { form.office.as_ref().is_some_and(Editor::has_changes) });
                ui.horizontal(|ui| {
                    let response = ui.add_enabled(valid, Button::new(match form.action {
                        Action::Edit if exporting && form.kind == "extract" && form.separate_pdf_pages => "저장 폴더 선택…",
                        Action::Edit if exporting && form.kind == "extract" => "별도 PDF로 저장…",
                        Action::Edit if exporting && form.kind == "image" => "PNG로 저장…",
                        Action::Edit if exporting => "주석 요약 저장…",
                        Action::Edit => "수정안 저장",
                        Action::CreateBlank => "만들기",
                        Action::SplitBranch => "분리하기",
                        _ => "확인",
                    }));
                    // egui drops a click when the button is held too long. Save whenever
                    // the press and the release both land on this button.
                    let over = valid && response.contains_pointer();
                    let (pressed, released) = ui.input(|input| (
                        input.pointer.button_pressed(PointerButton::Primary),
                        input.pointer.button_released(PointerButton::Primary),
                    ));
                    if pressed {
                        form.save_pressed = over;
                    }
                    let held = released && std::mem::take(&mut form.save_pressed) && over;
                    save = response.clicked() || held || valid && submit_from_reason;
                    cancel = ui.button("취소").clicked();
                });
            });
            if form.submitting {
                ui.horizontal(|ui| {
                    ui.spinner();
                    ui.label(if form.action == Action::SplitBranch { "브랜치를 분리하는 중…" }
                             else if form.is_pdf_export() { "파일을 저장하는 중…" }
                             else { "수정안을 저장하는 중…" });
                });
            }
            if let Some(error) = &form.error {
                ui.colored_label(ui.visuals().error_fg_color, error);
            }
        });
        let escape = !form.submitting
            && modal.is_top_modal
            && !modal.any_popup_open
            && ctx.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape));
        if save && form.is_pdf_export() {
            let filename = text(&self.pane.data["filename"]);
            let stem = Path::new(filename).file_stem().and_then(|value| value.to_str()).unwrap_or("document");
            let mut args = json!({"doc":form.values["doc"], "version":form.values["base"]});
            let (operation, file) = if form.kind == "extract" {
                args["pages"] = json!(form.selected_pdf_pages);
                if form.separate_pdf_pages {
                    ("save_separate_pdf_pages", None)
                } else {
                    ("save_pdf_pages", Some((format!("{stem}-pages.pdf"), "pdf")))
                }
            } else if form.kind == "image" {
                let index = form.pdf_image.expect("selected image");
                args["page"] = json!(form.pdf_image_page);
                args["index"] = json!(index);
                ("save_pdf_image", Some((format!("{stem}-p{}-image{}.png", form.pdf_image_page, index + 1), "png")))
            } else {
                let format = form.annotation_format;
                ("save_pdf_annotations", Some((format!("{stem}-annotations.{format}"), format)))
            };
            if let Some(path) = choose_path(file.as_ref().map(|(name, format)| (name.as_str(), *format))) {
                args["path"] = json!(path);
                let sent = self.request(operation, 0, args);
                if let Some(form) = &mut self.form {
                    form.submitting = sent;
                    form.error = (!sent).then(|| self.notice.clone());
                }
            }
            return;
        }
        if save {
            let mut args = form.values.clone();
            let operation = match form.action {
                Action::Register => {
                    args["title"] = json!(form.name);
                    "register"
                }
                Action::CreateBlank if form.file.is_some() => {
                    args["title"] = json!(form.name);
                    "create_from_template"
                }
                Action::CreateBlank => {
                    args["title"] = json!(form.name);
                    args["extension"] = json!(form.kind);
                    "create_blank"
                }
                Action::Branch => {
                    args["name"] = json!(form.name);
                    "branch"
                }
                Action::SplitBranch => {
                    let values = args.as_object_mut().expect("split arguments");
                    values.remove("source_title");
                    values.remove("source_version");
                    args["title"] = json!(form.name);
                    args["confirmed"] = json!(form.confirmed);
                    "split_branch"
                }
                Action::Submit => "submit",
                Action::Edit => {
                    args["fields"] = match form.mode.as_str() {
                        "blocks" if !form.find_mode => form.office.as_ref().map(Editor::fields).unwrap_or_default(),
                        "blocks" => form.office.as_ref()
                            .map(|editor| editor.replacement_fields(&form.find, &form.replacement))
                            .unwrap_or_default(),
                        "pdf_text" => form
                            .pdf_text
                            .as_ref()
                            .and_then(|editor| editor.fields(form.page))
                            .unwrap_or_default(),
                        "pdf_objects" => form
                            .pdf_objects
                            .as_ref()
                            .and_then(|editor| editor.fields(form.page))
                            .unwrap_or_default(),
                        "docx_review" => json!({"operation":"resolve_docx_tracked_change",
                            "change_id":form.docx_change,"action":form.kind}),
                        "page" if form.kind == "ocr_page" => {
                            json!({"operation":"ocr_page","page":form.page})
                        }
                        "page" if form.kind == "move" => {
                            json!({"operation":"move","page":form.page,"destination":move_destination})
                        }
                        "page" if form.kind == "ocr_pages" => {
                            json!({"operation":"ocr_pages","pages":form.selected_pdf_pages})
                        }
                        _ => {
                            json!({"page":form.page,"operation":form.kind,"note":form.replacement})
                        }
                    };
                    "edit"
                }
                Action::Approve | Action::Reject => {
                    args["note"] = json!(form.reason);
                    "review"
                }
                Action::Restore => "restore",
                Action::Rewind => {
                    if let Some(values) = args.as_object_mut() {
                        values.remove("label");
                    }
                    "rewind"
                }
                Action::Merge => {
                    args.as_object_mut()
                        .expect("merge arguments")
                        .remove("conflict");
                    "merge"
                }
            };
            if let Some(file) = &form.file
                && (form.action != Action::Edit || form.kind == "insert")
            {
                args["file"] = json!(file);
            }
            if matches!(
                form.action,
                Action::Edit | Action::Submit | Action::Merge | Action::Restore
            ) {
                args["reason"] = json!(form.reason);
            }
            if matches!(
                form.action,
                Action::Edit | Action::Rewind | Action::CreateBlank | Action::SplitBranch
            ) {
                let sent = self.request(operation, 0, args);
                if let Some(form) = &mut self.form {
                    form.submitting = sent;
                    form.error = (!sent).then(|| self.notice.clone());
                }
            } else {
                self.form = None;
                self.request(operation, 0, args);
            }
        } else if cancel || escape {
            if form.mode == "docx_review" && let Some(deck) = &self.deck {
                deck.focus_text(ctx);
            }
            self.form = None;
        } else if let Some(params) = image_request {
            if !self.request("pdf_image_targets", self.epoch, params)
                && let Some(form) = &mut self.form
            {
                form.error = Some(self.notice.clone());
            }
        } else if let Some((scope, params)) = pdf_request
            && !self.request("pdf_objects", scope, params)
            && let Some(editor) = self.form.as_mut().and_then(|form| form.pdf_objects.as_mut())
        {
            editor.request_failed(self.notice.clone());
        }
    }
}

impl eframe::App for GitDoc {
    fn update(&mut self, ctx: &Context, frame: &mut eframe::Frame) {
        self.cancel_canvas_open_on_escape(ctx);
        while let Ok(reply) = self.bridge.read.try_recv() {
            self.receive(ctx, Some(frame), reply);
        }
        #[cfg(all(target_os = "macos", feature = "hangul-display-qa"))]
        crate::hangul_display_qa::begin_pass(ctx, self.doc);
        self.updates.tick(
            ctx,
            self.form.is_none() && self.deck.is_none() && self.opening_canvas.is_none()
                && self.worksheet.is_none() && self.busy == 0,
        );
        if self.updates.dialog(ctx) {
            status_bar(ctx, &self.notice, self.error);
            crate::ime_reset::finish_frame(ctx);
            return;
        }
        if self.form.is_none()
            && self.deck.is_none()
            && self.worksheet.is_none()
            && let Some(path) = ctx.input(|i| {
                i.raw
                    .dropped_files
                    .iter()
                    .find_map(|file| file.path.clone())
            })
        {
            self.register_form(Some(path));
        }
        self.title(ctx);
        status_bar(ctx, &self.notice, self.error);
        self.sidebar(ctx);
        self.central(ctx);
        self.edit_dialog(ctx);
        if let Some((op, params)) = self.agent_setup.show(ctx)
            && self
                .bridge
                .send
                .send(Message {
                    op,
                    scope: 0,
                    params,
                })
                .is_err()
        {
            self.agent_setup
                .receive(op, Err("에이전트 설치 처리기에 연결할 수 없습니다.".into()));
        }
        if let Some(request) = self.bug_report.show(ctx) {
            self.request_bug_report(request);
        }
        crate::ime_reset::finish_frame(ctx);
    }

    /// eframe calls this only after the close was confirmed (an update approval can still
    /// cancel it), so this window's engine work is cancelled and its processes are reaped here.
    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        self.bridge.shutdown();
    }
}

fn document_file() -> Option<PathBuf> {
    rfd::FileDialog::new()
        .add_filter(
            "문서",
            &[
                "hwp", "hwpx", "doc", "docx", "docm", "pdf", "csv", "tsv", "ppt", "pptx", "pptm",
                "xls", "xlsx", "xlsm", "odt", "ods", "odp",
            ],
        )
        .pick_file()
}

fn cell_position(address: &str) -> Option<(usize, usize)> {
    let p = address.find(|c: char| c.is_ascii_digit())?;
    if p == 0 || p > 3 {
        return None;
    }
    let column = address[..p].bytes().try_fold(0usize, |n, c| {
        c.is_ascii_uppercase()
            .then(|| n * 26 + usize::from(c - b'A' + 1))
    })?;
    let row = address[p..].parse::<usize>().ok()?;
    if !(1..=1_048_576).contains(&row) || !(1..=16_384).contains(&column) {
        return None;
    }
    Some((row - 1, column - 1))
}

fn column_name(col: usize) -> String {
    let mut number = col + 1;
    let mut letters = Vec::new();
    while number > 0 {
        number -= 1;
        letters.push((b'A' + (number % 26) as u8) as char);
        number /= 26;
    }
    letters.into_iter().rev().collect()
}

fn sheet_changes(books: &[Value], names: &[String]) -> Vec<(String, String)> {
    if books.len() != 2 {
        return vec![];
    }
    let mut output = Vec::new();
    for name in names {
        let sheet = |i: usize| {
            rows(&books[i])
                .iter()
                .find(|sheet| text(&sheet["name"]) == name)
        };
        if let (Some(left), Some(right)) = (sheet(0), sheet(1)) {
            let keys = |s: &Value, field: &str| {
                s[field]
                    .as_object()
                    .into_iter()
                    .flat_map(|a| a.keys().cloned())
                    .collect::<std::collections::BTreeSet<_>>()
            };
            let addresses = keys(left, "cells")
                .union(&keys(right, "cells"))
                .cloned()
                .collect::<Vec<_>>();
            let mut changed = addresses
                .into_iter()
                .filter(|addr| left["cells"][addr] != right["cells"][addr])
                .collect::<Vec<_>>();
            for span in rows(&left["merges"]).iter().chain(rows(&right["merges"])) {
                if rows(&left["merges"]).contains(span) != rows(&right["merges"]).contains(span)
                    && let Some((origin, _)) = text(span).split_once(':')
                {
                    changed.push(origin.into());
                }
            }
            changed.sort_by_key(|s| cell_position(s));
            changed.dedup();
            output.extend(changed.into_iter().map(|addr| (name.clone(), addr)));
        } else {
            output.push((name.clone(), String::new()));
        }
    }
    output
}

#[cfg(test)]
#[path = "doc_body_qa.rs"]
mod doc_body_qa;

#[cfg(all(test, target_os = "macos"))]
#[path = "worksheet_roundtrip_qa.rs"]
mod worksheet_roundtrip_qa;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn odt_body_save_ignores_text_after_the_save_press() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        app.detail = json!({"branch":{"head_id":82}, "versions":[{"id":82, "extension":"odt"}]});
        app.open_editor_form();
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "edit_contents");
        app.receive(&ctx, None, Reply {
            op: "edit_contents",
            scope: request.scope,
            result: Ok(json!([{
                "id":2, "section":"본문", "text":"수량 12개", "format":"odt", "top_level":true,
            }])),
            images: vec![],
            page: None,
            preview_font: None,
        });

        let clock = std::cell::Cell::new(0.0);
        let frame = |app: &mut GitDoc, events| {
            clock.set(clock.get() + 1.0 / 60.0);
            ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(900.0, 750.0))),
                time: Some(clock.get()),
                events,
                ..Default::default()
            }, |ctx| app.edit_dialog(ctx))
        };
        let visible_text = |output: FullOutput, value: &str| {
            output.shapes.into_iter().find_map(|entry| match entry.shape {
                Shape::Text(text) if text.galley.job.text == value => Some(text),
                _ => None,
            }).unwrap_or_else(|| panic!("Missing text {value}"))
        };
        let pointer = |pos, pressed| vec![
            Event::PointerMoved(pos),
            Event::PointerButton { pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE },
        ];
        frame(&mut app, vec![]);
        let body = visible_text(frame(&mut app, vec![]), "수량 12개");
        let after_number =
            body.pos + body.galley.pos_from_cursor(text::CCursor::new(5)).center().to_vec2();
        frame(&mut app, pointer(after_number, true));
        frame(&mut app, pointer(after_number, false));
        frame(&mut app, vec![Event::Key {
            key: Key::ArrowLeft, physical_key: None, pressed: true, repeat: false, modifiers: Modifiers::SHIFT,
        }]);
        frame(&mut app, vec![Event::Text("8".into())]);
        visible_text(frame(&mut app, vec![]), "수량 18개");

        let save = visible_text(frame(&mut app, vec![]), "수정안 저장");
        let pos = save.pos + save.galley.size() * 0.5;
        // Releasing away from the button cancels the save.
        frame(&mut app, pointer(pos, true));
        frame(&mut app, pointer(pos2(5.0, 5.0), false));
        assert!(requests.try_recv().is_err(), "a release outside the button must not save");
        assert!(app.form.is_some());

        frame(&mut app, pointer(pos, true));
        frame(&mut app, vec![Event::Text("8".into())]);
        // Hold the button for longer than egui's click limit.
        clock.set(clock.get() + 2.0);
        frame(&mut app, vec![]);
        assert!(requests.try_recv().is_err(), "save is dispatched on release");
        frame(&mut app, pointer(pos, false));
        frame(&mut app, vec![]);
        let request = requests.try_recv().unwrap();
        assert!(requests.try_recv().is_err(), "one press saves once");
        assert_eq!(request.op, "edit");
        assert_eq!(request.params["fields"], json!({
            "operation":"edit_odt_native_text", "changes":[{"id":2, "text":"수량 18개"}],
        }));
    }

    #[test]
    #[ignore = "requires the Python desktop engine and a new DOCVERS_DB"]
    fn doc_and_odt_body_readers_open_and_reopen_in_the_app() {
        let database = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(database.is_absolute() && !database.exists());
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let ctx = Context::default();
        crate::configure(&ctx);
        let bridge = Bridge::start(root.clone(), python.clone(), shared, ctx.clone());
        let updates = Updates::new(&root, &python, &ctx);
        let icon = ctx.load_texture("QA icon", ColorImage::filled([1, 1], Color32::WHITE),
                                    TextureOptions::LINEAR);
        let mut app = GitDoc::new(bridge, Ok(Destination::default()), updates, icon);
        for (extension, label, body) in [
            ("doc", "DOC 본문 · 읽기 전용", "첫 문단\n둘째 문단\n마지막 문단"),
            // The ODT single-version reader shows each stored paragraph as its own block.
            ("odt", "ODT 본문 · 읽기 전용", "첫 문단\n\n둘째  문단\n\n\n\n마지막 문단"),
        ] {
            let fixture = database.with_extension(extension);
            assert!(!fixture.exists());
            let created = std::process::Command::new(&python)
                .current_dir(&root)
                .args(["-B", "-c", concat!(
                    "import runpy, sys; from pathlib import Path; ",
                    "fixture = runpy.run_path('tests/test_doc_body_reader.py'); ",
                    "target = Path(sys.argv[1]); ",
                    "data = fixture['synthetic_doc'](fixture['DOC_BODY'].splitlines()) ",
                    "if target.suffix == '.doc' else fixture['synthetic_odt'](); ",
                    "target.write_bytes(data)",
                )])
                .arg(&fixture)
                .status()
                .unwrap();
            assert!(created.success());
            let original = std::fs::read(&fixture).unwrap();
            app.request("register", 0, json!({"file": fixture, "title": format!("Synthetic {extension}")}));
            for reopened in [false, true] {
                if reopened {
                    app.open_doc(app.doc, Destination::default());
                }
                while app.busy > 0 {
                    let reply = app.bridge.read.recv_timeout(std::time::Duration::from_secs(20)).unwrap();
                    assert!(reply.result.is_ok(), "{}: {:?}", reply.op, reply.result);
                    app.receive(&ctx, None, reply);
                }
                let output = ctx.run(RawInput::default(), |ctx| app.central(ctx));
                for expected in [label, body, "인쇄 레이아웃"] {
                    assert!(output.shapes.iter().any(|entry| {
                        matches!(&entry.shape, Shape::Text(label) if label.galley.text() == expected)
                    }), "{extension} reader did not show {expected:?} (reopened: {reopened})");
                }
                assert_eq!(std::fs::read(&fixture).unwrap(), original);
            }
            std::fs::remove_file(fixture).unwrap();
        }
        app.bridge.shutdown();
    }

    #[test]
    fn odt_comparison_shows_text_or_version_failure_in_the_reader() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        app.detail = json!({"title":"Synthetic ODT","branch":{"head_id":82},"versions":[
            {"id":81,"extension":"odt"}, {"id":82,"base_id":81,"extension":"odt"}
        ]});
        app.display(82, Some(81));
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "view");
        assert_eq!(request.params["ids"], json!([81, 82]));
        assert_eq!(request.params["mode"], "auto");

        let diff = " First\n-Before\n+After\n Last";
        let failure = "v1.0.1 · 본문 비교 불가";
        for (report, faults, expected) in [(diff, json!([]), diff), ("", json!([failure]), failure)] {
            app.receive(&ctx, None, Reply {
                op: "view",
                scope: request.scope,
                result: Ok(json!({"odt_comparison":true,"text_only":true,"pages":0,
                    "diff":report,"diff_faults":faults})),
                images: vec![],
                page: None,
                preview_font: None,
            });
            let output = ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
                ..Default::default()
            }, |ctx| app.central(ctx));
            assert!(output.shapes.iter().any(|entry| {
                matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == expected)
            }), "missing {expected:?}");
            assert_eq!(output.shapes.iter().filter(|entry| {
                matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == "인쇄 레이아웃")
            }).count(), 1);
        }

        // Leaving the comparison opens the read-only body of the remaining version.
        while requests.try_recv().is_ok() {}
        app.display(82, None);
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "view");
        assert_eq!(request.params["ids"], json!([82]));
        assert_eq!(request.params["mode"], "auto");
        app.receive(&ctx, None, Reply {
            op: "view",
            scope: request.scope,
            result: Ok(json!({"pages":0,"odt_body":["First","After","Last"]})),
            images: vec![],
            page: None,
            preview_font: None,
        });
        let output = ctx.run(RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
            ..Default::default()
        }, |ctx| app.central(ctx));
        for (expected, shown) in [
            ("ODT 본문 · 읽기 전용", 1), ("First\n\nAfter\n\nLast", 1), ("인쇄 레이아웃", 1),
            ("추출 텍스트 차이", 0),
        ] {
            assert_eq!(output.shapes.iter().filter(|entry| {
                matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == expected)
            }).count(), shown, "{expected:?}");
        }
    }

    #[test]
    fn single_doc_body_is_read_only_and_keeps_the_canvas_outside_the_qa_gate() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        app.doc = 6;
        app.detail = json!({"title":"Synthetic DOC","branch":{"head_id":91},"versions":[
            {"id":91,"extension":"doc"}
        ]});
        let body = "첫 문단\n둘째 문단\n마지막 문단";
        for (result, expected, canvas) in [
            (json!({"pages":0,"body_format":"DOC","doc_body":body}), body, 1),
            (json!({"pages":0,"body_format":"DOC","doc_body":"",
                    "doc_body_note":"이 바이너리 DOC의 본문을 읽을 수 없습니다."}),
             "이 바이너리 DOC의 본문을 읽을 수 없습니다.", 1),
            (json!({"pages":0,"body_format":"DOC","doc_body":"","doc_body_editable":false,
                    "doc_body_note":"이 바이너리 DOC의 본문을 읽을 수 없습니다."}),
             "이 바이너리 DOC의 본문을 읽을 수 없습니다.", 0),
            (json!({"pages":0,"body_format":"DOC","doc_body":body,"doc_body_editable":false}), body, 0),
        ] {
            while requests.try_recv().is_ok() {}
            app.display(91, None);
            let request = requests.try_recv().unwrap();
            assert_eq!(request.op, "view");
            assert_eq!(request.params["ids"], json!([91]));
            assert_eq!(request.params["mode"], "auto");
            app.receive(&ctx, None, Reply {
                op: "view",
                scope: request.scope,
                result: Ok(result.clone()),
                images: vec![],
                page: None,
                preview_font: None,
            });
            let output = ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
                ..Default::default()
            }, |ctx| app.central(ctx));
            for (shown, count) in [
                ("DOC 본문 · 읽기 전용", 1), (expected, 1), ("인쇄 레이아웃", 1),
                ("DOC 본문 바꾸기 (QA)", 0), ("본문 편집", canvas),
            ] {
                assert_eq!(output.shapes.iter().filter(|entry| {
                    matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == shown)
                }).count(), count, "{shown:?} in {result}");
            }
        }
    }

    #[test]
    fn clicking_a_reopened_odt_bookmark_link_at_200_percent_reveals_the_title() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let pixel = ColorImage::filled([1, 1], Color32::WHITE);
        let icon = ctx.load_texture("test icon", pixel.clone(), TextureOptions::LINEAR);
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read),
            Ok(Destination::default()),
            updates,
            icon,
        );
        app.doc = 5;
        app.detail = json!({"title":"Synthetic ODT","branch":{"head_id":82},"versions":[
            {"id":82,"extension":"odt"}
        ]});
        app.display(82, None);
        app.zoom = 200.0;
        let scope = app.epoch;
        let reply = |op, result, images, page| Reply {
            op,
            scope,
            result: Ok(result),
            images,
            page,
            preview_font: None,
        };
        // Use the narrow link rectangle and title position from the ODT QA fixture.
        let link = [0.1523, 0.1271, 0.2527, 0.1390];
        let title = [0.0952, 0.0673, 0.2810, 0.0910];
        app.receive(&ctx, None, reply("view", json!({
            "odt_comparison":false,"pages":1,"counts":[1],"faults":[""],"paths":["reader.pdf"],
            "ratios":[[1.4143]],"pairs":[[1]],"versions":["v1.0.1"],
            "links":[[[1,link,1,[title[0],title[1]]]]]
        }), vec![], None));
        let frame = |app: &mut GitDoc, events| {
            ctx.run(
                RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
                    events,
                    ..Default::default()
                },
                |ctx| app.central(ctx),
            )
        };
        frame(&mut app, vec![]);
        assert!(requests.try_iter().any(|request| request.op == "page"));
        app.receive(
            &ctx,
            None,
            reply(
                "page",
                json!({}),
                vec![Some(std::sync::Arc::new(pixel))],
                Some(1),
            ),
        );
        app.receive(
            &ctx,
            None,
            reply(
                "page_text",
                json!([[[["제목", title]], [["제목으로 이동", link]]]]),
                vec![],
                Some(1),
            ),
        );
        let texture = app.pane.previews[&1].as_ref().unwrap().textures[0]
            .as_ref()
            .unwrap()
            .id();
        let page_bounds = |output: FullOutput| {
            output
                .shapes
                .iter()
                .find_map(|entry| {
                    let Shape::Mesh(mesh) = &entry.shape else {
                        return None;
                    };
                    if mesh.texture_id != texture {
                        return None;
                    }
                    let visible = mesh.calc_bounds();
                    assert_eq!(mesh.indices.len(), 6);
                    assert!(entry.clip_rect.contains_rect(visible));
                    let mut uv = Rect::NOTHING;
                    for vertex in &mesh.vertices {
                        uv.extend_with(vertex.uv);
                    }
                    // The mesh only covers visible pixels. Recover the full paper for link coordinates.
                    let paper_size = visible.size() / uv.size();
                    let paper_origin = visible.min - uv.min.to_vec2() * paper_size;
                    Some((Rect::from_min_size(paper_origin, paper_size), entry.clip_rect, visible))
                })
                .expect("the saved version's page painted directly as a texture mesh")
        };
        let (paper, clip, visible) = page_bounds(frame(&mut app, vec![]));
        let title_area = paper_text::page_box(paper, title);
        let link_center = paper_text::page_box(paper, link).center();
        assert!(clip.contains(title_area.center()));
        assert!(visible.contains(title_area.center()));
        let scroll = (title_area.bottom() + link_center.y) / 2.0 - clip.top();
        frame(
            &mut app,
            vec![
                Event::PointerMoved(link_center),
                Event::MouseWheel {
                    unit: MouseWheelUnit::Point,
                    delta: vec2(0.0, -scroll),
                    modifiers: Modifiers::NONE,
                },
            ],
        );
        // Allow egui to settle the wheel motion before clicking the link.
        for _ in 0..24 {
            frame(&mut app, vec![]);
        }
        let (paper, clip, visible) = page_bounds(frame(&mut app, vec![]));
        assert!(paper_text::page_box(paper, title).bottom() < clip.top());
        let pos = paper_text::page_box(paper, link).center();
        assert!(clip.contains(pos));
        assert!(visible.contains(pos));
        frame(&mut app, vec![Event::PointerMoved(pos)]);
        for pressed in [true, false] {
            frame(
                &mut app,
                vec![Event::PointerButton {
                    pos,
                    pressed,
                    button: PointerButton::Primary,
                    modifiers: Modifiers::NONE,
                }],
            );
        }
        let (paper, clip, visible) = page_bounds(frame(&mut app, vec![]));
        assert!(clip.contains(paper_text::page_box(paper, title).center()));
        assert!(visible.contains(paper_text::page_box(paper, title).center()));
        let (settled_paper, settled_clip, settled_visible) = page_bounds(frame(&mut app, vec![]));
        assert!(settled_clip.contains(paper_text::page_box(settled_paper, title).center()));
        assert!(settled_visible.contains(paper_text::page_box(settled_paper, title).center()));
        let expected = paper::HEADER + title[1] * paper.height() - 8.0;
        let offset = app.pane.paper_offset.unwrap();
        assert!(
            (offset - expected).abs() < 1.5,
            "expected {expected}, got {offset}"
        );
        assert_eq!(app.pane.page, 1);
        assert_eq!(app.ids, [82]);
        assert_eq!(app.zoom, 200.0);
    }

    #[test]
    fn converter_free_slides_show_text_in_single_and_comparison_views() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        let before = json!([{"number":1,"id":256,"hidden":false,"text":"Body line A"},
                            {"number":2,"id":257,"hidden":true,"text":"Notes"}]);
        let after = json!([{"number":1,"id":257,"hidden":true,"text":"Notes"},
                           {"number":2,"id":256,"hidden":false,"text":"Body line A, longer"},
                           {"number":3,"id":258,"hidden":false,"text":""}]);
        let odp = |body: &str| json!([{"number":1,"name":"page1","hidden":false,"text":body}]);
        let cases = [
            ("ppt", None, json!({"versions":["v1.0.1"],"pages":0,"faults":[],"slides":[after],"slide_pairs":[
                {"left":null,"right":1,"changed":false}, {"left":null,"right":2,"changed":false},
                {"left":null,"right":3,"changed":false}]}),
             vec!["v1.0.1 · 슬라이드 1 · 숨김", "Notes", "v1.0.1 · 슬라이드 2", "Body line A, longer",
                  "v1.0.1 · 슬라이드 3", "텍스트가 없습니다."]),
            ("ppt", Some(81), json!({"versions":["v1.0.0","v1.0.1"],"pages":0,"faults":[],"slides":[before,after],
                "slide_pairs":[{"left":2,"right":1,"changed":true}, {"left":1,"right":2,"changed":true},
                               {"left":null,"right":3,"changed":true}]}),
             vec!["v1.0.0 · 슬라이드 2 · 숨김 · 변경", "v1.0.1 · 슬라이드 1 · 숨김 · 변경",
                  "Body line A", "Body line A, longer", "이 버전에 대응하는 슬라이드가 없습니다."]),
            ("odp", None, json!({"versions":["v1.0.1"],"pages":0,"slides":[odp("ODP body")]}),
             vec!["v1.0.1 · 슬라이드 1", "ODP body"]),
            ("odp", Some(81), json!({"versions":["v1.0.0","v1.0.1"],"pages":0,"slides":[odp("Old"),odp("New")]}),
             vec!["v1.0.0 · 슬라이드 1 · 변경", "Old", "v1.0.1 · 슬라이드 1 · 변경", "New"]),
        ];
        for (extension, base, result, expected) in cases {
            app.detail = json!({"title":"Synthetic slides","branch":{"head_id":82},"versions":[
                {"id":81,"extension":extension}, {"id":82,"base_id":81,"extension":extension}
            ]});
            app.display(82, base);
            let request = std::iter::from_fn(|| requests.try_recv().ok())
                .find(|request| request.op == "view").unwrap();
            assert_eq!(request.params["ids"], json!(base.into_iter().chain([82]).collect::<Vec<_>>()));
            assert_eq!(request.params["mode"], "auto");
            app.receive(&ctx, None, Reply {
                op: "view", scope: request.scope, result: Ok(result), images: vec![],
                page: None, preview_font: None,
            });
            let output = ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
                ..Default::default()
            }, |ctx| app.central(ctx));
            for label in expected {
                assert!(output.shapes.iter().any(|entry| {
                    matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == label)
                }), "missing {label:?}");
            }
        }
    }

    #[test]
    fn doc_comparison_shows_body_diff_or_failed_version_with_print_layout_toggle() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        app.doc = 6;
        app.detail = json!({"title":"Synthetic DOC","branch":{"head_id":92},"versions":[
            {"id":91,"extension":"doc"}, {"id":92,"base_id":91,"extension":"doc"}
        ]});
        app.display(92, Some(91));
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "view");
        assert_eq!(request.params["ids"], json!([91, 92]));
        assert_eq!(request.params["mode"], "auto");

        let diff = "@@ -1,3 +1,3 @@\n 시작\n-검토 중\n+검토 완료\n 끝";
        let failure = "비교본 · v1.0.1 · 이 바이너리 DOC의 본문을 읽을 수 없습니다.";
        for (report, faults, expected) in [(diff, json!([]), diff), ("", json!([failure]), failure)] {
            app.receive(&ctx, None, Reply {
                op: "view",
                scope: request.scope,
                result: Ok(json!({"doc_comparison":true,"text_only":true,"pages":0,
                    "diff":report,"diff_faults":faults})),
                images: vec![],
                page: None,
                preview_font: None,
            });
            let output = ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(960.0, 680.0))),
                ..Default::default()
            }, |ctx| app.central(ctx));
            let shown = |wanted: &str| output.shapes.iter().any(|entry| {
                matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == wanted)
            });
            assert!(shown(expected), "missing {expected:?}");
            assert!(shown("인쇄 레이아웃"), "missing print layout toggle");
            assert!(!shown("추출 텍스트 차이"), "DOC body comparison has no converter text checkbox");
        }
    }

    #[test]
    #[ignore = "requires local document converters and a new DOCVERS_DB"]
    fn create_blank_in_the_app_then_click_type_save_and_reopen() {
        let database = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(database.is_absolute() && !database.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
        let root = root.canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let ctx = Context::default();
        crate::configure(&ctx);
        ctx.enable_accesskit();
        let artifacts = std::env::var_os("GITDOC_REOPEN_QA_SCREENSHOTS").map(PathBuf::from);
        #[cfg(target_os = "macos")]
        let raster = std::cell::RefCell::new(artifacts.as_ref()
            .map(|_| (presentation::pixel_qa::Offscreen::new([1480, 1150]), TexturesDelta::default())));
        let bridge = Bridge::start(root.clone(), python.clone(), shared, ctx.clone());
        let updates = Updates::new(&root, &python, &ctx);
        let icon = ctx.load_texture("QA icon", ColorImage::filled([8, 8], Color32::WHITE), TextureOptions::LINEAR);
        let mut app = GitDoc::new(bridge, Ok(Destination::default()), updates, icon);
        let timeout = std::time::Duration::from_secs(90);
        let pump = |app: &mut GitDoc| {
            let mut opened = None;
            while app.busy > 0 || app.opening_canvas.is_some()
                || app.deck.as_ref().is_some_and(presentation::Editor::awaiting_initial_frame)
            {
                let reply = app.bridge.read.recv_timeout(timeout).unwrap();
                if reply.op == "deck_open" {
                    opened = Some(reply.result.as_ref().unwrap().clone());
                }
                app.receive(&ctx, None, reply);
            }
            opened
        };
        let draw = |app: &mut GitDoc, events, screenshot: Option<&str>| {
            let output = ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1480.0, 1150.0))),
                events,
                ..Default::default()
            }, |ctx| {
                app.title(ctx);
                status_bar(ctx, &app.notice, app.error);
                app.sidebar(ctx);
                app.central(ctx);
                app.edit_dialog(ctx);
            });
            #[cfg(target_os = "macos")]
            if let Some(((raster, textures), path)) = raster.borrow_mut().as_mut().zip(artifacts.as_ref()) {
                textures.append(output.textures_delta.clone());
                if let Some(name) = screenshot {
                    let mut capture = output.clone();
                    capture.textures_delta = std::mem::take(textures);
                    raster.render(&ctx, capture).save(path.join(name)).unwrap();
                }
            }
            output
        };
        let frame = |app: &mut GitDoc, events| draw(app, events, None);
        let click = |app: &mut GitDoc, pos: Pos2| {
            for pressed in [true, false] {
                frame(app, vec![Event::PointerMoved(pos), Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
        };
        let button_pos = |app: &mut GitDoc, label: &str| {
            frame(app, vec![]);
            frame(app, vec![]).shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == label => Some(text.pos + text.galley.size() * 0.5),
                _ => None,
            }).unwrap_or_else(|| panic!("Missing button {label}"))
        };
        let await_reply = |app: &mut GitDoc, operation: &str| {
            loop {
                let reply = app.bridge.read.recv_timeout(timeout).unwrap();
                if reply.op == operation {
                    break reply;
                }
                app.receive(&ctx, None, reply);
            }
        };
        let escape = || Event::Key {
            key: Key::Escape, physical_key: None, pressed: true, repeat: false, modifiers: Modifiers::NONE,
        };
        let has_button = |output: &FullOutput, label: &str| {
            output.platform_output.accesskit_update.as_ref().unwrap().nodes.iter().any(|(_, node)| {
                node.role() == accesskit::Role::Button && node.label() == Some(label)
                    && node.supports_action(accesskit::Action::Click) && !node.is_disabled()
            })
        };
        pump(&mut app);
        let formats: &[&str] = match std::env::var("GITDOC_REOPEN_QA_FORMAT").as_deref() {
            Ok("docx") => &["docx"],
            Ok("hwpx") => &["hwpx"],
            Ok(other) => panic!("Unsupported QA format: {other}"),
            Err(_) if artifacts.is_some() => &["docx", "hwpx"],
            Err(_) => &["hwp", "hwpx", "docx", "pptx"],
        };
        for &extension in formats {
            let create = button_pos(&mut app, "＋ 새 문서");
            click(&mut app, create);
            let form = app.form.as_mut().unwrap();
            form.name = format!("Blank caret {extension}");
            form.kind = extension.into();
            let submit = button_pos(&mut app, "만들기");
            click(&mut app, submit);
            let opened = pump(&mut app).unwrap();
            assert_eq!(opened["objects"][0]["blank_caret"], true, "{extension}");
            assert!(app.deck.is_some(), "{extension} opened in the reader");
            frame(&mut app, vec![]);
            let paper = frame(&mut app, vec![]).shapes.iter().filter_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) => Some(mesh.calc_bounds()),
                _ => None,
            }).max_by(|a, b| a.area().total_cmp(&b.area())).unwrap();
            click(&mut app, paper.min + paper.size() * vec2(0.80, 0.60));
            frame(&mut app, vec![]);
            frame(&mut app, vec![Event::Text("첫 입력".into())]);
            let save = button_pos(&mut app, "수정안 저장");
            click(&mut app, save);
            let confirm = button_pos(&mut app, "저장");
            click(&mut app, confirm);
            let saved = await_reply(&mut app, "deck_save");
            assert!(saved.result.is_ok(), "{extension}: {:?}", saved.result);
            app.receive(&ctx, None, saved);
            let detail = await_reply(&mut app, "detail");
            app.receive(&ctx, None, detail);
            assert!(app.deck.is_none(), "{extension}: {}", app.notice);
            if matches!(extension, "docx" | "hwpx") {
                let texture = app.committed_canvas.as_ref().unwrap().texture.id();
                let edit = button_pos(&mut app, "본문 편집");
                let started = std::time::Instant::now();
                click(&mut app, edit);
                let pending = frame(&mut app, vec![]);
                let loading_ui = started.elapsed();
                assert!(app.opening_canvas.is_some() && app.deck.is_none());
                let has_page = |output: &FullOutput| output.shapes.iter().any(|entry| {
                    matches!(&entry.shape, Shape::Rect(rect) if rect.fill_texture_id() == texture
                        && rect.rect.intersects(entry.clip_rect))
                });
                draw(&mut app, vec![], Some(&format!("{extension}-opening.png")));
                assert!(has_page(&pending), "{extension} lost the committed page");
                assert!(has_button(&pending, "편집 종료") && has_button(&pending, "취소"));
                assert!(!has_button(&pending, "수정안 저장"));

                let cancel_started = std::time::Instant::now();
                let canceled = frame(&mut app, vec![escape()]);
                let canceled_in = cancel_started.elapsed();
                assert!(app.opening_canvas.is_none() && app.deck.is_none());
                assert!(has_page(&canceled));
                eprintln!("{extension} open -> loading UI {loading_ui:?}; Esc -> reader {canceled_in:?}");
                draw(&mut app, vec![], Some(&format!("{extension}-canceled.png")));

                let stale = await_reply(&mut app, "deck_open");
                eprintln!("{extension} first click -> returned editor frame {:?}", started.elapsed());
                assert!(stale.result.is_ok());

                let edit = button_pos(&mut app, "본문 편집");
                click(&mut app, edit);
                let close = button_pos(&mut app, "편집 종료");
                let close_started = std::time::Instant::now();
                click(&mut app, close);
                assert!(app.opening_canvas.is_none() && app.deck.is_none());
                eprintln!("{extension} end editing -> reader {:?}", close_started.elapsed());
                let closed = await_reply(&mut app, "deck_open");
                app.receive(&ctx, None, closed);
                assert!(app.deck.is_none());

                let edit = button_pos(&mut app, "본문 편집");
                click(&mut app, edit);
                let mut failure = await_reply(&mut app, "deck_open");
                failure.result = Err("Synthetic editor open failure".into());
                app.receive(&ctx, None, failure);
                assert!(app.opening_canvas.is_none() && app.deck.is_none());
                assert_eq!(app.notice, "Synthetic editor open failure");
                draw(&mut app, vec![], Some(&format!("{extension}-failed.png")));

                let edit = button_pos(&mut app, "본문 편집");
                click(&mut app, edit);
                let cancel = button_pos(&mut app, "취소");
                click(&mut app, cancel);
                assert!(app.opening_canvas.is_none() && app.deck.is_none());
                let canceled = await_reply(&mut app, "deck_open");
                app.receive(&ctx, None, canceled);
                assert!(app.deck.is_none());

                let edit = button_pos(&mut app, "본문 편집");
                let retry_started = std::time::Instant::now();
                click(&mut app, edit);
                let reopened = await_reply(&mut app, "deck_open");
                let first_line = rows(&reopened.result.as_ref().unwrap()["objects"]).iter()
                    .find(|item| item["text"] == "첫 입력").unwrap();
                let [left, top, right, bottom]: [f32; 4] =
                    serde_json::from_value(first_line.get("ink").filter(|bounds| bounds.is_array())
                        .unwrap_or(&first_line["box"]).clone()).unwrap();
                app.receive(&ctx, None, reopened);
                let output = frame(&mut app, vec![]);
                let paper = output.shapes.iter().filter_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) => Some(mesh.calc_bounds()), _ => None,
                }).max_by(|a, b| a.area().total_cmp(&b.area())).unwrap();
                click(&mut app, paper.min + paper.size() * vec2((left + right) / 2.0, (top + bottom) / 2.0));
                frame(&mut app, vec![]);
                frame(&mut app, vec![Event::Text(" REOPEN".into())]);
                eprintln!("{extension} retry click -> first input dispatched {:?}", retry_started.elapsed());
                app.receive(&ctx, None, stale);
                let save = button_pos(&mut app, "수정안 저장");
                click(&mut app, save);
                let confirm = button_pos(&mut app, "저장");
                click(&mut app, confirm);
                pump(&mut app);
                assert!(app.deck.is_none(), "{extension} second save: {}", app.notice);
                assert_eq!(app.record(app.head()).unwrap()["extension"], extension);
                let edit = button_pos(&mut app, "본문 편집");
                click(&mut app, edit);
                let reopened = pump(&mut app).unwrap();
                assert!(rows(&reopened["objects"]).iter().any(|item| text(&item["text"]).contains("REOPEN")));
                draw(&mut app, vec![], Some(&format!("{extension}-reopened.png")));
            } else {
                app.open_editor();
                let reopened = pump(&mut app).unwrap();
                assert!(rows(&reopened["objects"]).iter().any(|item| item["text"] == "첫 입력"), "{extension}");
            }
            app.deck.take().unwrap().release_fonts(&ctx);
            app.request("deck_close", app.canvas_generation, json!({}));
            let closed = await_reply(&mut app, "deck_close");
            assert!(closed.result.is_ok());
            pump(&mut app);
        }
    }

    #[test]
    fn changing_versions_retires_pending_canvas_and_keeps_reader_requests_scoped() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE),
                                    TextureOptions::LINEAR);
        let mut app = GitDoc::new(Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon);
        while requests.try_recv().is_ok() {}
        app.detail = json!({"branch":{"head_id":82},"versions":[{"id":82,"extension":"hwpx"}]});
        app.doc = 5;
        app.ids = vec![82];
        let view_epoch = app.epoch;

        app.open_editor();
        let first = requests.try_recv().unwrap();
        assert_eq!(first.op, "deck_open");
        assert_eq!(first.params["base"], 82);
        assert_eq!(app.epoch, view_epoch);
        assert!(app.opening_canvas.is_some());

        app.display(81, None);
        assert_eq!(requests.try_recv().unwrap().op, "deck_close");
        assert_eq!(requests.try_recv().unwrap().op, "view");
        assert_eq!(app.ids, vec![81]);
        assert!(app.opening_canvas.is_none());

        app.detail["branch"]["head_id"] = json!(83);
        app.detail["versions"] = json!([{"id":83,"extension":"hwpx"}]);
        app.display(83, None);
        assert_eq!(requests.try_recv().unwrap().op, "view");
        app.open_editor();
        let second = requests.try_recv().unwrap();
        assert_eq!(second.params["base"], 83);
        assert_ne!(first.scope, second.scope);
        let opened = |scope| Reply {
            op: "deck_open",
            scope,
            result: Ok(json!({"page":1,"count":1,"objects":[]})),
            images: vec![Some(ColorImage::filled([4, 4], Color32::WHITE).into())],
            page: Some(1),
            preview_font: None,
        };
        app.receive(&ctx, None, opened(first.scope));
        assert!(app.opening_canvas.is_some() && app.deck.is_none());
        app.receive(&ctx, None, opened(second.scope));
        assert!(app.opening_canvas.is_none() && app.deck.is_some());
        // A delayed frame can arrive after the new session is already visible.
        let mut stale = opened(first.scope);
        stale.op = "deck_page";
        stale.result.as_mut().unwrap()["page"] = json!(2);
        stale.result.as_mut().unwrap()["count"] = json!(2);
        app.receive(&ctx, None, stale);
        assert_eq!(app.deck.as_ref().unwrap().page, 1);
        assert_eq!(app.ids, vec![83]);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn refused_native_hangul_edit_keeps_the_reader() {
        let ctx = Context::default();
        for (extension, edit_new) in [("hwp", false), ("hwpx", false), ("hwp", true), ("hwpx", true)] {
            let (send, requests) = std::sync::mpsc::channel();
            let (_, read) = std::sync::mpsc::channel();
            let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
            let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE),
                                        TextureOptions::LINEAR);
            let mut app = GitDoc::new(Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon);
            let detail = json!({"title":"Synthetic","branch":{"name":"main","head_id":82},"branches":[],
                                "versions":[{"id":82,"extension":extension}]});
            app.open_doc(5, Destination { edit_new, ..Default::default() });
            while requests.try_recv().is_ok() {}
            app.receive(&ctx, None, Reply {
                op: "detail", scope: app.epoch, result: Ok(detail), images: vec![], page: None, preview_font: None,
            });
            if !edit_new {
                app.open_editor();
            }
            // Reopening the editor while the worker starts shares the pending request.
            app.open_editor();
            let sent: Vec<_> = requests.try_iter().map(|request| request.op).collect();
            assert_eq!(sent, ["view", "deck_open"], "{extension}");
            assert!(app.opening_canvas.is_some() && app.deck.is_none(), "{extension}");

            app.receive(&ctx, None, Reply {
                op: "deck_open", scope: app.canvas_generation, result: Err("Synthetic worker failure".into()),
                images: vec![], page: Some(1), preview_font: None,
            });
            assert!(app.opening_canvas.is_none() && app.deck.is_none(), "{extension}");
            assert_eq!((app.notice.as_str(), app.error), ("Synthetic worker failure", true));
            assert_eq!(app.ids, vec![82]);
        }
    }

    #[test]
    fn refused_ppt_edit_does_not_keep_an_earlier_save_notice() {
        let (send, _requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE),
                                    TextureOptions::LINEAR);
        let mut app = GitDoc::new(Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon);
        let detail = json!({"branch":{"head_id":82},"versions":[{"id":82,"extension":"ppt"}]});
        let reply = |op, scope, result| Reply {
            op, scope, result, images: vec![], page: None, preview_font: None,
        };
        let saved = saved_message(&json!({"id":83}));
        // The refusal can follow a save in another document or in the same one.
        for switch in [true, false] {
            for refused in ["edit_contents", "edit"] {
                app.doc = 5;
                app.detail = detail.clone();
                app.receive(&ctx, None, reply("edit", 0, Ok(json!({"id":83}))));
                assert_eq!(app.notice, saved);
                if switch {
                    app.open_doc(6, Destination::default());
                    assert_eq!(app.notice, "", "notice followed the user to another document");
                }

                app.detail = detail.clone();
                app.open_editor();
                if refused == "edit" {
                    app.receive(&ctx, None, reply("edit_contents", app.epoch, Ok(json!([]))));
                    app.notify(saved, false);
                    assert!(app.request("edit", 0, json!({})));
                }
                app.receive(&ctx, None, reply(refused, app.epoch, Err("Synthetic refusal".into())));
                assert_eq!(app.form.as_ref().unwrap().error.as_deref(), Some("Synthetic refusal"));
                assert_eq!((app.notice.as_str(), app.error), ("", false), "{refused}");
                app.form = None;
            }
        }
    }

    #[test]
    fn status_bar_keeps_version_visible_beside_a_long_notice() {
        let ctx = Context::default();
        let screen = Rect::from_min_size(Pos2::ZERO, vec2(220.0, 340.0));
        let version = format!("GitDoc v{}", env!("CARGO_PKG_VERSION"));
        let notice = "A long status message ".repeat(20);
        for (message, error) in [
            ("", false),
            ("Saved", false),
            (notice.as_str(), false),
            (notice.as_str(), true),
        ] {
            let output = ctx.run(
                RawInput {
                    screen_rect: Some(screen),
                    ..Default::default()
                },
                |ctx| status_bar(ctx, message, error),
            );
            let find_label = |label: &str| {
                output.shapes.iter().find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == label => Some((entry, text)),
                    _ => None,
                })
            };
            let (entry, version_text) = find_label(&version).expect("version label");
            assert!(!version_text.galley.elided);
            let bounds = version_text.galley.rect.translate(version_text.pos.to_vec2());
            assert!(entry.clip_rect.intersect(screen).contains_rect(bounds));
            assert!(bounds.right() > screen.right() - 16.0);
            assert!(bounds.bottom() > screen.bottom() - 16.0);

            if !message.is_empty() {
                let (_, notice_text) = find_label(message).expect("notice label");
                let notice_bounds = notice_text.galley.rect.translate(notice_text.pos.to_vec2());
                assert!(notice_bounds.right() <= bounds.left() - 6.0);
                assert!(notice_bounds.left() < screen.left() + 16.0);
                assert_eq!(notice_text.galley.elided, message == notice);
            }
        }
    }

    #[test]
    fn library_create_button_responds_at_narrow_width() {
        let ctx = Context::default();
        let mut clicked = false;
        let mut position = Pos2::ZERO;
        let mut frame = |events| {
            let output = ctx.run(
                RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(220.0, 340.0))),
                    events,
                    ..Default::default()
                },
                |ctx| {
                    CentralPanel::default().show(ctx, |ui| {
                        let (_, response) = library_heading(ui);
                        clicked = response.clicked();
                        position = response.rect.center();
                    });
                },
            );
            (clicked, position, output)
        };
        let (_, point, output) = frame(vec![]);
        assert!(point.x < 220.0);
        assert!(output.shapes.iter().any(|shape| {
            matches!(&shape.shape, epaint::Shape::Text(text) if text.galley.job.text == "＋ 새 문서")
        }));
        let mouse = |pressed| Event::PointerButton {
            pos: point,
            button: PointerButton::Primary,
            pressed,
            modifiers: Modifiers::NONE,
        };
        assert!(!frame(vec![Event::PointerMoved(point), mouse(true)]).0);
        assert!(frame(vec![mouse(false)]).0);
    }

    #[test]
    fn new_document_form_submits_word_template_and_can_switch_back_to_blank() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR);
        let mut app = GitDoc::new(Bridge::from_channels(send, read),Ok(Destination::default()), updates, icon);
        while requests.try_recv().is_ok() {}
        app.open_form(Action::CreateBlank, "새 문서", json!({}));
        let template = PathBuf::from("Example.dotx");
        let form = app.form.as_mut().unwrap();
        form.file = Some(template.clone());
        form.name = "New title".into();
        form.kind = "xlsx".into();

        let frame = |app: &mut GitDoc, events| {
            ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(800.0, 680.0))),
                events,
                ..Default::default()
            }, |ctx| app.edit_dialog(ctx))
        };
        let click = |app: &mut GitDoc, label| {
            frame(app, vec![]);
            let pos = frame(app, vec![]).shapes.iter().find_map(|shape| match &shape.shape {
                Shape::Text(text) if text.galley.job.text == label => Some(text.pos + text.galley.size() * 0.5),
                _ => None,
            }).unwrap_or_else(|| panic!("Missing {label}"));
            for pressed in [true, false] {
                frame(app, vec![Event::PointerMoved(pos), Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
        };

        click(&mut app, "만들기");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "create_from_template");
        assert_eq!(request.params, json!({"title": "New title", "file": template}));
        app.receive(&ctx, None, Reply {
            op: request.op,
            scope: request.scope,
            result: Err("Invalid example".into()),
            images: vec![],
            page: None,
            preview_font: None,
        });
        assert_eq!(app.form.as_ref().unwrap().error.as_deref(), Some("Invalid example"));
        click(&mut app, "빈 문서로 전환");
        assert!(app.form.as_ref().unwrap().file.is_none());
        assert!(app.form.as_ref().unwrap().error.is_none());
        click(&mut app, "만들기");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "create_blank");
        assert_eq!(request.params, json!({"title": "New title", "extension": "xlsx"}));
    }

    #[test]
    fn new_document_format_menu_selects_hangul_office_and_table_formats() {
        let ctx = Context::default();
        ctx.enable_accesskit();
        let screen = Rect::from_min_size(Pos2::ZERO, vec2(1024.0, 681.0));
        let frame = |format: &mut String, events| {
            ctx.run(RawInput { screen_rect: Some(screen), events, ..RawInput::default() }, |ctx| {
                CentralPanel::default().show(ctx, |ui| blank_format(ui, format));
            })
        };
        let text_center = |output: &FullOutput, title: &str| {
            output.shapes.iter().find_map(|shape| match &shape.shape {
                epaint::Shape::Text(text) if text.galley.job.text == title =>
                    Some(text.pos + text.galley.size() / 2.0),
                _ => None,
            }).unwrap_or_else(|| panic!("Missing format control {title}"))
        };
        let click = |format: &mut String, point| {
            for pressed in [true, false] {
                frame(format, vec![Event::PointerMoved(point), Event::PointerButton {
                    pos: point, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
        };
        let mut format = "docx".to_owned();
        for (active, label, expected) in [
            ("DOCX", "HWP · 한글", "hwp"),
            ("HWP", "HWPX · 한글", "hwpx"),
            ("HWPX", "ODT · 문서", "odt"),
            ("ODT", "PPTM · 프레젠테이션", "pptm"),
            ("PPTM", "TSV · 탭으로 구분된 표", "tsv"),
            ("TSV", "DOCX · 문서", "docx"),
        ] {
            let popup = text_center(&frame(&mut format, vec![]), active);
            click(&mut format, popup);
            let open = frame(&mut format, vec![]);
            let option = text_center(&open, label);
            assert!(screen.contains(option));
            assert!(open.platform_output.accesskit_update.unwrap().nodes.iter().any(|(_, node)| {
                node.role() == accesskit::Role::Button && node.label() == Some(label)
                    && node.supports_action(accesskit::Action::Click)
            }), "Missing accessible format option {label}");
            click(&mut format, option);
            assert_eq!(format, expected);
        }
    }

    #[test]
    fn saved_delimited_print_layout_displays_the_requested_page() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(std::path::Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        while requests.try_recv().is_ok() {}
        let frame = |app: &mut GitDoc, scale| {
            let mut input = RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1024.0, 768.0))),
                ..Default::default()
            };
            input.viewports.get_mut(&ViewportId::ROOT).unwrap().native_pixels_per_point = Some(scale);
            ctx.run(input, |ctx| app.central(ctx))
        };
        for (extension, total, page, scale) in [
            ("csv", 1, 1, 1.0), ("tsv", 1, 1, 2.0), ("csv", 4, 1, 2.0),
            ("csv", 4, 2, 2.0), ("csv", 4, 3, 2.0), ("csv", 4, 4, 2.0),
        ] {
            while requests.try_recv().is_ok() {}
            app.doc = 5;
            app.detail = json!({"title":"Synthetic sheet", "branch":{"head_id":82}, "versions":[
                {"id":82,"extension":extension,"filename":format!("sheet.{extension}")}
            ]});
            app.open_view(vec![82], Destination { pages: true, page, ..Default::default() });
            let view = requests.try_recv().unwrap();
            assert_eq!(view.params["mode"], "pages");
            assert_eq!(view.params["ids"], json!([82]));
            app.receive(&ctx, None, Reply {
                op: "view", scope: view.scope, images: vec![], page: None, preview_font: None,
                result: Ok(json!({
                    "pages":total, "counts":[total], "workbook":true,
                    "pairs":(1..=total).map(|number| [number]).collect::<Vec<_>>(),
                    "delimited_pages":true, "paths":["sheet.pdf"], "versions":["v1.0.1"],
                    "ratios":[vec![1.4; total]], "sources":vec![Value::Null; total],
                    "footers":vec![Value::Null; total], "reused":vec![false; total]
                })),
            });
            app.zoom = if page == 4 { 175.0 } else { 100.0 };
            let loading = frame(&mut app, scale);
            #[cfg(not(target_os = "macos"))]
            drop(loading);
            let request = requests.try_recv().unwrap();
            assert_eq!(request.op, "page");
            assert_eq!(request.params["pages"], json!([page]));
            assert_eq!(request.params["delimited_pages"], true);
            let mut raster = ColorImage::filled([50, 70], Color32::WHITE);
            raster[(5, 5)] = Color32::BLACK;
            app.receive(&ctx, None, Reply {
                op: "page", scope: request.scope, page: Some(page), preview_font: None,
                result: Ok(json!({"regions":[]})), images: vec![Some(std::sync::Arc::new(raster))],
            });
            let texture = app.pane.previews[&page].as_ref().unwrap().textures[0].as_ref().unwrap().id();
            let display = frame(&mut app, scale);
            assert_eq!(display.pixels_per_point, scale);
            assert!(display.textures_delta.set.iter().any(|(id, delta)| {
                let ImageData::Color(pixels) = &delta.image;
                *id == texture && pixels[(5, 5)] == Color32::BLACK
            }), "page texture must contain the supplied body pixel");
            let primitives = ctx.tessellate(display.shapes.clone(), display.pixels_per_point);
            let (mesh, clip) = primitives.iter().find_map(|entry| match &entry.primitive {
                epaint::Primitive::Mesh(mesh) if mesh.texture_id == texture => Some((mesh, entry.clip_rect)),
                _ => None,
            }).unwrap_or_else(|| panic!("missing {extension} page {page}/{total} texture"));
            let painted = mesh.calc_bounds();
            assert_eq!(mesh.indices.len(), 6);
            assert!(clip.contains_rect(painted));
            let mut uv = Rect::NOTHING;
            for vertex in &mesh.vertices {
                uv.extend_with(vertex.uv);
            }
            let page_width = 790.0 * app.zoom / 100.0;
            assert!((painted.width() - uv.width() * page_width).abs() <= 1.0);
            assert!((painted.height() - uv.height() * page_width * 1.4).abs() <= 1.0);
            assert!(uv.max.y < 1.0);
            if page == 4 {
                assert!(uv.max.x < 1.0);
            }
            let marker = pos2(5.5 / 50.0, 5.5 / 70.0);
            assert!(uv.contains(marker));

            #[cfg(target_os = "macos")]
            if scale == 1.0 {
                let mut raster = presentation::pixel_qa::Offscreen::new([1024, 768]);
                let mut capture = display;
                let mut textures = loading.textures_delta;
                textures.append(capture.textures_delta);
                capture.textures_delta = textures;
                let pixels = raster.render(&ctx, capture);
                let ink = painted.lerp_inside((marker - uv.min) / uv.size());
                let [red, green, blue, _] = pixels.get_pixel(ink.x as u32, ink.y as u32).0;
                assert!(red.max(green).max(blue) < 64, "the desktop painter must display the page marker");
            }
        }
    }

    #[test]
    fn pager_uses_the_same_side_specific_marks_for_painting_and_navigation() {
        let (send, requests) = std::sync::mpsc::channel();
        let (_, read) = std::sync::mpsc::channel();
        let ctx = Context::default();
        let updates = Updates::new(std::path::Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "reflow fixture", ColorImage::filled([1, 1], Color32::WHITE), TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(
            Bridge::from_channels(send, read), Ok(Destination::default()), updates, icon,
        );
        app.ids = vec![81, 82];
        app.pane.data = json!({"pages":2, "counts":[1,2], "text_comparison":true,
                              "sources":[null,"inferred"], "versions":["v1.0.0","v1.1.0"]});
        app.pane.page_pairs = vec![vec![Some(1), Some(1)], vec![None, Some(2)]];
        app.pane.ratios = vec![vec![1.4], vec![1.4, 1.4]];
        let scope = app.epoch;
        let page_result = json!({
            "regions": [[0.1,0.1,0.3,0.13], [0.1,0.2,0.3,0.23]],
            "marks": [[null,{"box":[0.1,0.1,0.3,0.13]}], [null,{"box":[0.1,0.2,0.3,0.23]}]],
        });
        let image = || Some(std::sync::Arc::new(ColorImage::filled([40,56], Color32::WHITE)));
        for (page, result, images) in [
            (1, page_result, vec![image(), image()]),
            (2, json!({"regions":[], "marks":[]}), vec![None, image()]),
        ] {
            app.receive(&ctx, None, Reply {
                op: "changes", scope, result: Ok(json!({"count":rows(&result["regions"]).len()})),
                images: vec![], page: Some(page), preview_font: None,
            });
            app.pane.previews.insert(page, None);
            app.receive(&ctx, None, Reply {
                op: "page", scope, result: Ok(result), images, page: Some(page), preview_font: None,
            });
        }
        while requests.try_recv().is_ok() {}
        app.go_to_page(1, None);
        let render = |app: &mut GitDoc, events| ctx.run(RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(950.0, 780.0))),
            events, ..Default::default()
        }, |ctx| {
            CentralPanel::default().show(ctx, |ui| app.pager(ui));
        });
        let frame = render(&mut app, vec![]);
        let count_shade = |shade| frame.shapes.iter().filter(
            |entry| matches!(&entry.shape, Shape::Rect(rect) if rect.fill == shade)
        ).count();
        assert_eq!(count_shade(Color32::from_rgba_unmultiplied(207, 49, 65, 59)), 0);
        assert_eq!(count_shade(Color32::from_rgba_unmultiplied(30, 169, 112, 59)), 2);
        assert_eq!(app.pane.index, vec![(1, 0), (1, 1)]);
        for (label, expected) in [("다음 변경", 0), ("다음 변경", 1), ("이전 변경", 0)] {
            let pos = render(&mut app, vec![]).shapes.iter().find_map(|entry| {
                match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == label => {
                        Some(text.pos + text.galley.size() * 0.5)
                    }
                    _ => None,
                }
            }).unwrap_or_else(|| panic!("Missing {label}"));
            for pressed in [true, false] {
                render(&mut app, vec![Event::PointerMoved(pos), Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
            assert_eq!(app.pane.selected_region, Some((1, expected)));
        }
    }

    #[test]
    fn spreadsheet_addresses_are_bounded() {
        assert_eq!(cell_position("AB92"), Some((91, 27)));
        assert_eq!(column_name(27), "AB");
        assert_eq!(cell_position("XFE1"), None);
        assert_eq!(cell_position("A0"), None);
    }
    #[test]
    fn branch_split_sidebar_requires_confirmation_and_sends_checked_head() {
        use std::sync::mpsc::channel;

        let (send, requests) = channel();
        let (_, read) = channel();
        let ctx = Context::default();
        let updates = Updates::new(std::path::Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture(
            "test icon",
            ColorImage::filled([1, 1], Color32::WHITE),
            TextureOptions::LINEAR,
        );
        let mut app = GitDoc::new(Bridge::from_channels(send, read),Ok(Destination::default()), updates, icon);
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        app.branch = "draft".into();
        app.detail = json!({
            "title": "Original", "branch": {"id": 17, "head_id": 82, "version_label": "v1.2.0"},
            "branches": [{"id": 13, "name": "main", "pending": 0}, {"id": 17, "name": "draft", "pending": 0}]
        });
        fn frame(ctx: &Context, app: &mut GitDoc, events: Vec<Event>) -> FullOutput {
            ctx.run(
                RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(620.0, 690.0))),
                    events,
                    ..Default::default()
                },
                |ui| {
                    app.sidebar(ui);
                    app.edit_dialog(ui);
                },
            )
        }
        fn click(ctx: &Context, app: &mut GitDoc, label: &str) {
            let output = frame(ctx, app, vec![]);
            let pos = output
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == label => {
                        Some(text.pos + text.galley.size() * 0.5)
                    }
                    _ => None,
                })
                .unwrap_or_else(|| panic!("Missing {label}"));
            for pressed in [true, false] {
                frame(
                    ctx,
                    app,
                    vec![
                        Event::PointerMoved(pos),
                        Event::PointerButton {
                            pos,
                            button: PointerButton::Primary,
                            pressed,
                            modifiers: Modifiers::NONE,
                        },
                    ],
                );
            }
        }
        frame(&ctx, &mut app, vec![]);
        click(&ctx, &mut app, "새 문서로 분리…");
        assert!(app.form.is_some());
        click(&ctx, &mut app, "취소");
        assert!(app.form.is_none());
        assert!(requests.try_recv().is_err());

        click(&ctx, &mut app, "새 문서로 분리…");
        app.form.as_mut().unwrap().name = "Independent".into();
        click(&ctx, &mut app, "분리하기");
        assert!(requests.try_recv().is_err());
        click(&ctx, &mut app, "원본 문서에서 이 브랜치를 제거합니다.");
        click(&ctx, &mut app, "분리하기");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "split_branch");
        assert_eq!(
            request.params,
            json!({
                "document_id": 5, "name": "draft", "branch_id": 17, "expected_head": 82,
                "title": "Independent", "confirmed": true
            })
        );
    }
    #[test]
    fn aligns_sheets_by_name() {
        let books = json!([[{"name":"예산","cells":{"A1":["4"]}},{"name":"근거","cells":{}}],
                         [{"name":"근거","cells":{}},{"name":"예산","cells":{"A1":["5"]}}]]);
        assert_eq!(
            sheet_changes(rows(&books), &["예산".into(), "근거".into()]),
            vec![("예산".into(), "A1".into())]
        );
    }

    #[test]
    fn editor_dialogs_send_scoped_docx_review_and_pdf_page_requests() {
        use std::sync::mpsc::channel;

        let (send, requests) = channel();
        let (_, read) = channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE),
                                    TextureOptions::LINEAR);
        let mut app = GitDoc::new(Bridge::from_channels(send, read),Ok(Destination::default()), updates, icon);
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        app.branch = "draft".into();
        app.detail = json!({"branch":{"head_id":82},"versions":[{"id":82,"extension":"docm"}]});
        assert!(app.open_canvas_editor(1, false));
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "deck_open");
        assert_eq!(request.params, json!({"doc":5,"branch":"draft","base":82,"number":1}));
        app.deck = None;
        app.open_docx_review();
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "docx_revision_targets");
        assert_eq!(request.params, json!({"doc":5,"version":82}));
        app.form.as_mut().unwrap().docx_changes = Some(json!([
            {"id":1,"paragraph":1,"kind":"insertion","author":"QA","text":"New phrase"},
            {"id":2,"paragraph":2,"kind":"deletion","author":"QA","text":"Old phrase"},
        ]));

        let frame = |app: &mut GitDoc, events| {
            ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(680.0, 640.0))),
                events,
                ..Default::default()
            }, |ctx| app.edit_dialog(ctx))
        };
        let click = |app: &mut GitDoc, label: &str| {
            frame(app, vec![]);
            let output = frame(app, vec![]);
            let pos = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text.contains(label) => {
                    Some(text.pos + text.galley.size() * 0.5)
                }
                _ => None,
            }).unwrap_or_else(|| panic!("Missing {label}"));
            for pressed in [true, false] {
                frame(app, vec![Event::PointerMoved(pos), Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
        };
        click(&mut app, "수정안 저장");
        assert!(requests.try_recv().is_err());
        click(&mut app, "Old phrase");
        click(&mut app, "변경 거절");
        click(&mut app, "수정안 저장");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "edit");
        assert_eq!(request.params, json!({"doc":5,"branch":"draft","base":82,"reason":"",
            "fields":{"operation":"resolve_docx_tracked_change","change_id":2,"action":"reject"}}));

        app.form = None;
        app.busy = 0;
        app.detail["versions"] = json!([{"id":82,"extension":"pdf"}]);
        app.pane.page = 2;
        app.pane.page_pairs = vec![vec![Some(1)], vec![Some(2)]];
        app.open_editor_form();
        click(&mut app, "오른쪽 회전");
        click(&mut app, "스캔 페이지 OCR");
        click(&mut app, "수정안 저장");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "edit");
        assert_eq!(request.params, json!({"doc":5,"branch":"draft","base":82,"reason":"",
            "fields":{"operation":"ocr_page","page":2}}));

        app.form = None;
        app.busy = 0;
        app.ids = vec![81, 82];
        app.pane.data = json!({"pages":5,"counts":[5,3]});
        app.pane.page = 3;
        app.pane.page_pairs = vec![
            vec![Some(1), Some(1)],
            vec![Some(2), None],
            vec![Some(3), Some(2)],
            vec![Some(4), Some(3)],
            vec![Some(5), None],
        ];
        app.open_editor_form();
        assert_eq!(app.form.as_ref().unwrap().page, 2);
        click(&mut app, "오른쪽 회전");
        click(&mut app, "페이지 순서 변경");
        for (page, destination) in [(2, ""), (2, "2"), (2, "0"), (2, "4"), (2, "1.5"), (4, "3")] {
            let form = app.form.as_mut().unwrap();
            form.page = page;
            form.page_destination = destination.into();
            click(&mut app, "수정안 저장");
            assert!(requests.try_recv().is_err(), "sent invalid move {page} → {destination:?}");
        }
        let form = app.form.as_mut().unwrap();
        form.page = 2;
        form.page_destination = "3".into();
        click(&mut app, "수정안 저장");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "edit");
        assert_eq!(request.params, json!({"doc":5,"branch":"draft","base":82,"reason":"",
            "fields":{"operation":"move","page":2,"destination":3}}));
    }

    #[test]
    fn pdf_page_controls_send_read_only_exports_only_after_a_path_is_chosen() {
        use std::{cell::{Cell, RefCell}, sync::mpsc::channel};

        let (send, requests) = channel();
        let (_, read) = channel();
        let ctx = Context::default();
        let updates = Updates::new(Path::new("."), &"python3".into(), &ctx);
        let icon = ctx.load_texture("test icon", ColorImage::filled([1, 1], Color32::WHITE),
                                    TextureOptions::LINEAR);
        let mut app = GitDoc::new(Bridge::from_channels(send, read),Ok(Destination::default()), updates, icon);
        while requests.try_recv().is_ok() {}
        app.doc = 5;
        app.ids = vec![81, 82];
        app.branch = "draft".into();
        app.detail = json!({"branch":{"head_id":82},"versions":[{"id":82,"extension":"pdf"}]});
        app.pane.data = json!({"filename":"source.pdf","pages":5,"counts":[5,4]});
        app.pane.page = 4;
        app.pane.page_pairs = vec![
            vec![Some(1), Some(1)],
            vec![Some(2), None],
            vec![Some(3), Some(2)],
            vec![Some(4), Some(3)],
            vec![Some(5), Some(4)],
        ];

        let choose = Cell::new(false);
        let picks = RefCell::new(Vec::new());
        let frame = |app: &mut GitDoc, events| {
            ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(820.0, 640.0))),
                events,
                ..Default::default()
            }, |ctx| {
                CentralPanel::default().show(ctx, |ui| app.right_header(ui));
                app.edit_dialog_with_picker(ctx, |file| {
                    picks.borrow_mut().push(file.map(|(name, format)| (name.to_owned(), format.to_owned())));
                    choose.get().then(|| PathBuf::from(file.map_or("output-folder", |(name, _)| name)))
                });
            })
        };
        let click = |app: &mut GitDoc, label: &str| {
            frame(app, vec![]);
            let output = frame(app, vec![]);
            let pos = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == label => {
                    Some(text.pos + text.galley.size() * 0.5)
                }
                _ => None,
            }).unwrap_or_else(|| panic!("Missing {label}"));
            for pressed in [true, false] {
                frame(app, vec![Event::PointerMoved(pos), Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                }]);
            }
        };
        click(&mut app, "페이지 도구");
        click(&mut app, "오른쪽 회전");
        click(&mut app, "선택 페이지 추출");
        assert!(!frame(&mut app, vec![]).shapes.iter().any(|entry| {
            matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == "5쪽")
        }));
        click(&mut app, "3쪽");
        click(&mut app, "별도 PDF로 저장…");
        assert!(picks.borrow().is_empty());
        click(&mut app, "4쪽");
        click(&mut app, "1쪽");
        click(&mut app, "별도 PDF로 저장…");
        assert_eq!(*picks.borrow(), [Some(("source-pages.pdf".to_owned(), "pdf".to_owned()))]);
        assert!(requests.try_recv().is_err());
        choose.set(true);
        click(&mut app, "별도 PDF로 저장…");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "save_pdf_pages");
        assert_eq!(request.params, json!({"doc":5,"version":82,"pages":[1,4],"path":"source-pages.pdf"}));

        let reply = |app: &mut GitDoc, op, scope, result| {
            app.receive(&ctx, None, Reply {op, scope, result: Ok(result),
                images: vec![], page: None, preview_font: None});
        };
        reply(&mut app, request.op, request.scope, json!(2));
        assert!(app.form.is_none());

        click(&mut app, "페이지 도구");
        click(&mut app, "오른쪽 회전");
        click(&mut app, "내장 이미지 추출");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "pdf_image_targets");
        assert_eq!(request.params, json!({"doc":5,"version":82,"page":3}));
        reply(&mut app, request.op, request.scope, json!(["/Decoy", "/Target"]));
        click(&mut app, "2 · /Target");
        click(&mut app, "PNG로 저장…");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "save_pdf_image");
        assert_eq!(request.params, json!({"doc":5,"version":82,"page":3,"index":1,"path":"source-p3-image2.png"}));
        reply(&mut app, request.op, request.scope, json!("png"));

        click(&mut app, "페이지 도구");
        click(&mut app, "오른쪽 회전");
        click(&mut app, "주석 요약 내보내기");
        for (label, extension) in [("HTML", "html"), ("Markdown", "md"), ("TXT", "txt")] {
            click(&mut app, label);
            click(&mut app, "주석 요약 저장…");
            let request = requests.try_recv().unwrap();
            assert_eq!(request.op, "save_pdf_annotations");
            assert_eq!(request.params, json!({"doc":5,"version":82,"path":format!("source-annotations.{extension}")}));
            if extension != "txt" {
                reply(&mut app, request.op, request.scope, json!(extension));
                click(&mut app, "페이지 도구");
                click(&mut app, "오른쪽 회전");
                click(&mut app, "주석 요약 내보내기");
            } else {
                reply(&mut app, request.op, request.scope, json!(extension));
            }
        }

        click(&mut app, "페이지 도구");
        click(&mut app, "오른쪽 회전");
        click(&mut app, "선택 페이지 추출");
        click(&mut app, "쪽마다 PDF 파일 하나씩 저장");
        click(&mut app, "1쪽");
        choose.set(false);
        click(&mut app, "저장 폴더 선택…");
        assert_eq!(picks.borrow().last(), Some(&None));
        assert!(requests.try_recv().is_err());
        choose.set(true);
        click(&mut app, "저장 폴더 선택…");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "save_separate_pdf_pages");
        assert_eq!(request.params, json!({"doc":5,"version":82,"pages":[1,3],"path":"output-folder"}));
        reply(&mut app, request.op, request.scope, json!(2));

        click(&mut app, "페이지 도구");
        click(&mut app, "오른쪽 회전");
        click(&mut app, "선택 페이지 OCR");
        click(&mut app, "3쪽");
        click(&mut app, "수정안 저장");
        assert!(requests.try_recv().is_err());
        click(&mut app, "4쪽");
        click(&mut app, "1쪽");
        click(&mut app, "수정안 저장");
        let request = requests.try_recv().unwrap();
        assert_eq!(request.op, "edit");
        assert_eq!(request.params, json!({"doc":5,"branch":"draft","base":82,"reason":"",
            "fields":{"operation":"ocr_pages","pages":[1,4]}}));
    }
}
