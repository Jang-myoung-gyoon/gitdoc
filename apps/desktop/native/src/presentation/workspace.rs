use super::{Command, Editor, Format, button};
use eframe::egui::*;
use serde_json::{Value, json};

type Action = (&'static str, Value);

impl Format {
    fn navigator(self) -> &'static str {
        match self {
            Self::Slides => "슬라이드",
            Self::Word => "페이지",
            Self::Hangul => "본문 문단",
        }
    }

    fn accent(self) -> Color32 {
        match self {
            Self::Slides => Color32::from_rgb(35, 104, 192),
            Self::Word => Color32::from_rgb(43, 78, 144),
            Self::Hangul => Color32::from_rgb(23, 113, 101),
        }
    }

    fn surface(self) -> Color32 {
        match self {
            Self::Slides => Color32::from_rgb(228, 234, 242),
            Self::Word => Color32::from_rgb(232, 236, 242),
            Self::Hangul => Color32::from_rgb(240, 237, 230),
        }
    }
}

impl Editor {
    pub(super) fn workspace(
        &mut self,
        ui: &mut Ui,
        title: &str,
        version: &str,
    ) -> (Option<Action>, Option<Command>) {
        let accent = self.format.accent();
        let line = ui.visuals().widgets.noninteractive.bg_stroke;
        Frame::new()
            .fill(Color32::from_rgb(250, 251, 253))
            .inner_margin(Margin::symmetric(12, 8))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                        if ui
                            .add_enabled(self.engine_ready(), Button::new("편집 종료"))
                            .clicked()
                        {
                            self.closing = true;
                        }
                        if ui
                            .add_enabled(
                                self.engine_ready() && self.changed(),
                                Button::new(RichText::new("수정안 저장").color(Color32::WHITE))
                                    .fill(accent),
                            )
                            .clicked()
                        {
                            self.saving = true;
                            self.focus_reason = true;
                        }
                        ui.allocate_ui_with_layout(
                            vec2(ui.available_width(), 28.0),
                            Layout::left_to_right(Align::Center),
                            |ui| {
                                let available = (ui.available_width() - 54.0).max(0.0);
                                ui.add_sized(
                                    [available.min(300.0), 26.0],
                                    Label::new(RichText::new(title).size(19.0).strong())
                                        .truncate()
                                        .halign(Align::Min),
                                )
                                .on_hover_text(title);
                                ui.label(RichText::new(&self.extension).color(accent).strong());
                                if ui.available_width() > 65.0 {
                                    ui.add(Label::new(RichText::new(version).weak()).truncate())
                                        .on_hover_text(version);
                                }
                            },
                        );
                    });
                });
            });

        let dismiss_menu = self.toolbar_popup
            && ui.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape));
        if dismiss_menu {
            Popup::close_all(ui.ctx());
        }
        let toolbar = Frame::new()
            .fill(Color32::from_rgb(247, 249, 252))
            .stroke(line)
            .inner_margin(Margin::symmetric(9, 6))
            .show(ui, |ui| {
                ui.set_width(ui.available_width());
                ui.spacing_mut().item_spacing = vec2(5.0, 5.0);
                ui.spacing_mut().button_padding = vec2(5.0, 3.0);
                let mut quick = None;
                ui.horizontal_wrapped(|ui| {
                    button(ui, self.can_type() && self.can_step_history(false),
                           "↶ 실행 취소", "Ctrl/⌘+Z", || quick = Some(("undo_tool", Value::Null)));
                    button(ui, self.can_type() && self.can_step_history(true),
                           "↷ 다시 실행", "Ctrl/⌘+Shift+Z", || quick = Some(("redo_tool", Value::Null)));
                    if ui.add_enabled(self.engine_ready(), Button::new("찾기·바꾸기"))
                        .on_hover_text("찾기 Ctrl/⌘+F · 바꾸기 Ctrl+H / ⌘⇧H").clicked()
                    {
                        self.open_find(true);
                    }
                });
                ui.separator();
                ui.push_id((self.session, "editor-toolbar"), |ui| self.tool(ui))
                    .inner.or(quick)
            });
        let mut action = toolbar.inner;
        let popup_open = Popup::is_any_open(ui.ctx());
        let popup_closed = std::mem::replace(&mut self.toolbar_popup, popup_open) && !popup_open;
        let toolbar_click = ui.input(|input| input.pointer.button_released(PointerButton::Primary)
            && input.pointer.interact_pos().is_some_and(|pos| toolbar.response.rect.contains(pos)));
        let toolbar_input = ui.ctx().output(|output| output.ime
            .is_some_and(|ime| toolbar.response.rect.contains(ime.rect.center())));
        let restore_focus = !popup_open && !toolbar_input
            && (toolbar_click || popup_closed || dismiss_menu);
        let body_mark = action.as_ref().map(|(name, _)| *name).filter(|name| {
            (self.format == Format::Hangul || self.is_docx()) && super::text_marks::OPERATIONS.contains(name)
        });
        if body_mark.is_some_and(|name| self.apply_caret_mark(ui.ctx(), name)) {
            // A caret toggle changes the input style before the canvas consumes
            // this frame's text, including when the platform batches it with the click.
            action = None;
        } else if body_mark.is_some() && toolbar_click {
            // A range toggle needs the authoritative page before typing can replace
            // the preserved selection. Keep input following the click for that page.
            ui.input_mut(|input| {
                if let Some(release) = input.events.iter().rposition(|event| matches!(event,
                    Event::PointerButton { pos, button: PointerButton::Primary, pressed: false, .. }
                        if toolbar.response.rect.contains(*pos)
                )) {
                    let mut tail = input.events.split_off(release + 1);
                    let deferred = super::docx_selection::defer_widget_input(&mut tail);
                    input.events.append(&mut tail);
                    self.docx_selection.deferred_input.splice(..0, deferred);
                }
            });
        }
        let match_count = self.word_find.visible.map(|(_, count)| count)
            .or(self.word_find.missed.then_some(0));
        let (find_action, closed, query_changed) = self.find_replace.show(
            ui, self.session, !self.engine_ready() && !self.word_find.navigating,
            self.extension == "DOC", match_count,
        );
        if closed || query_changed {
            self.word_find.clear();
            ui.ctx().request_repaint();
        }
        if closed {
            self.error = None;
            self.focus_text(ui.ctx());
        }
        if find_action.is_some() {
            action = find_action;
        }

        if let Some(error) = &self.error {
            ui.colored_label(ui.visuals().error_fg_color, error);
        }
        if let Some(reason) = &self.docx_layout_fallback {
            ui.label("LibreOffice 미리보기").on_hover_text(reason);
        }
        if self.failed_paragraph.is_some() {
            ui.horizontal_wrapped(|ui| {
                if ui.button("미반영 문단 다시 편집").clicked() {
                    action = Some(("reopen_paragraph", Value::Null));
                }
                if ui.add_enabled(self.can_retry_paragraph(), Button::new("문단 반영 다시 시도"))
                    .on_disabled_hover_text("줄바꿈 또는 문단 전체 삭제를 되돌린 뒤 다시 시도하세요.")
                    .clicked()
                {
                    action = Some(("retry_paragraph", Value::Null));
                }
            });
        }
        if let Some((operation, _)) = self.pending_insertion {
            ui.horizontal_wrapped(|ui| {
                ui.label(if operation == "table" {
                    "본문에서 표를 삽입할 위치를 클릭하세요."
                } else {
                    "본문에서 도형을 삽입할 위치를 클릭하세요."
                });
                if ui.button("삽입 취소").clicked() {
                    self.pending_insertion = None;
                    self.error = None;
                }
            });
        }
        ui.add_space(4.0);
        let spacing = ui.spacing().item_spacing.y;
        let body_height = (ui.available_height() - 46.0 - spacing).max(80.0);
        let body_width = ui.available_width();
        let mut command = None;
        ui.allocate_ui_with_layout(
            vec2(body_width, body_height),
            Layout::left_to_right(Align::Min),
            |ui| {
                ui.spacing_mut().item_spacing.x = 0.0;
                let rail = self.show_navigator && body_width >= 430.0;
                if rail {
                    let rail_width: f32 = match self.format {
                        Format::Slides => 128.0,
                        Format::Word => 104.0,
                        Format::Hangul => 168.0,
                    };
                    let rail_width = rail_width.min(body_width * 0.28);
                    let side = ui.allocate_ui_with_layout(
                        vec2(rail_width, body_height),
                        Layout::top_down(Align::Min),
                        |ui| {
                            ui.set_width(rail_width);
                            ui.set_height(body_height);
                            self.navigator(ui, rail_width, body_height)
                        },
                    );
                    if side.inner.is_some() {
                        action = side.inner;
                    }
                }

                ui.allocate_ui_with_layout(
                    vec2(ui.available_width(), body_height),
                    Layout::top_down(Align::Min),
                    |ui| {
                        let background = ui.max_rect();
                        ui.set_clip_rect(ui.clip_rect().intersect(background));
                        ui.painter()
                            .rect_filled(background, 0.0, self.format.surface());
                        ui.painter()
                            .rect_stroke(background, 0.0, line, StrokeKind::Inside);
                        let hangul = self.format == Format::Hangul;
                        let paper = if hangul {
                            ScrollArea::both().id_salt((self.session, "hangul-document"))
                        } else {
                            ScrollArea::both().id_salt(("editor-paper", self.page))
                        };
                        let paper = paper
                            .scroll_source(
                                scroll_area::ScrollSource::MOUSE_WHEEL
                                    | scroll_area::ScrollSource::SCROLL_BAR,
                            )
                            .auto_shrink([false; 2]);
                        if hangul {
                            command = self.hangul_strip(ui, paper, body_mark.is_some());
                        } else {
                            paper.show(ui, |ui| {
                                ui.add_space(12.0);
                                command = self.canvas(ui);
                                ui.add_space(12.0);
                            });
                        }
                    },
                );
            },
        );

        let footer = Frame::new()
            .fill(Color32::from_rgb(250, 251, 253))
            .stroke(line)
            .inner_margin(Margin::symmetric(9, 6))
            .show(ui, |ui| self.footer(ui));
        if footer.inner.is_some() {
            action = footer.inner;
        }
        if (restore_focus || closed) && !self.find_replace.field_focused(ui.ctx(), self.session) {
            self.focus_text(ui.ctx());
            ui.ctx().request_repaint();
        }
        (action, command)
    }

    fn footer(&mut self, ui: &mut Ui) -> Option<Action> {
        let mut action = None;
        ui.set_width(ui.available_width());
        ui.horizontal_wrapped(|ui| {
            let page = self.viewport_page();
            let ready = self.engine_ready() && self.count > 0;
            button(ui, ready && page > 1, "‹ 이전", "Page Up", || {
                action = Some(("page", json!(page - 1)));
            });
            let mut position = page;
            if ui
                .add_enabled(
                    ready,
                    DragValue::new(&mut position).range(1..=self.count.max(1)),
                )
                .on_hover_text("페이지 번호")
                .changed()
                && position != page
            {
                action = Some(("page", json!(position)));
            }
            ui.label(format!("/ {}", self.count.max(1)));
            button(
                ui,
                ready && page < self.count,
                "다음 ›",
                "Page Down",
                || {
                    action = Some(("page", json!(page + 1)));
                },
            );
            ui.separator();
            if ui.button("−").on_hover_text("축소").clicked() {
                self.zoom = (self.zoom - 10.0).max(50.0);
            }
            ui.scope(|ui| {
                ui.spacing_mut().slider_width = 78.0;
                ui.add(
                    Slider::new(&mut self.zoom, 50.0..=200.0)
                        .show_value(false)
                        .text("확대"),
                );
            });
            if ui.button("+").on_hover_text("확대").clicked() {
                self.zoom = (self.zoom + 10.0).min(200.0);
            }
            if ui
                .button(format!("{:.0}%", self.zoom))
                .on_hover_text("100%로 되돌리기")
                .clicked()
            {
                self.zoom = 100.0;
            }
            if ui.available_width() > 70.0 {
                ui.separator();
            }
            ui.toggle_value(&mut self.show_navigator, self.format.navigator())
                .on_hover_text("탐색 영역 표시");
            if self.waiting {
                ui.spinner();
            }
        });
        action
    }

    fn navigator(&mut self, ui: &mut Ui, width: f32, height: f32) -> Option<Action> {
        let mut action = None;
        let accent = self.format.accent();
        ui.visuals_mut().selection.bg_fill = accent.gamma_multiply(0.15);
        ui.visuals_mut().selection.stroke = Stroke::new(1.0_f32, accent);
        let rect = ui.max_rect();
        ui.painter()
            .rect_filled(rect, 0.0, Color32::from_rgb(247, 249, 251));
        ui.painter().line_segment(
            [rect.right_top(), rect.right_bottom()],
            Stroke::new(1.0_f32, Color32::from_gray(214)),
        );
        ui.add_space(8.0);
        ui.horizontal(|ui| {
            ui.add_space(8.0);
            let label = if self.format == Format::Hangul && self.count > 1 {
                format!("{}쪽 본문 문단", self.page)
            } else {
                self.format.navigator().to_owned()
            };
            ui.label(RichText::new(label).strong().color(accent));
            if self.format == Format::Slides
                && ui
                    .add_enabled(self.engine_ready() && self.count > 0, Button::new("+"))
                    .on_hover_text("새 슬라이드")
                    .clicked()
            {
                action = Some(("new_slide", Value::Null));
            }
            if self.format != Format::Hangul {
                ui.add_enabled_ui(self.engine_ready() && !self.objects.is_empty(), |ui| {
                    ui.menu_button("⋯", |ui| {
                        ScrollArea::vertical().max_height(220.0).show(ui, |ui| {
                            for item in self
                                .objects
                                .iter()
                                .filter(|item| item.target.cell.is_none())
                            {
                                if ui
                                    .selectable_label(
                                        self.selected == Some(item.target),
                                        &item.name,
                                    )
                                    .clicked()
                                {
                                    action = Some(("select", item.target.json()));
                                    ui.close();
                                }
                            }
                        });
                    })
                    .response
                    .on_hover_text(if self.format == Format::Slides {
                        "개체 선택"
                    } else {
                        "문단 선택"
                    });
                });
            }
        });
        if self.format == Format::Slides {
            ui.horizontal_wrapped(|ui| {
                ui.add_space(8.0);
                if ui.add_enabled(self.engine_ready() && self.page > 1, Button::new("↑ 앞으로"))
                    .on_hover_text("선택한 슬라이드를 한 장 앞으로 이동").clicked()
                {
                    action = Some(("slide_earlier", Value::Null));
                }
                if ui.add_enabled(self.engine_ready() && self.page < self.count, Button::new("↓ 뒤로"))
                    .on_hover_text("선택한 슬라이드를 한 장 뒤로 이동").clicked()
                {
                    action = Some(("slide_later", Value::Null));
                }
            });
        }
        if self.show_word_headings {
            ui.horizontal(|ui| {
                ui.selectable_value(&mut self.show_word_headings, false, "페이지");
                ui.selectable_value(&mut self.show_word_headings, true, "제목");
            });
        }
        ui.separator();
        let inner_width = (width - 15.0).max(20.0);
        ScrollArea::vertical()
            .id_salt(("editor-navigator", &self.extension))
            .max_height((height - (ui.cursor().top() - rect.top())).max(40.0))
            .auto_shrink([false; 2])
            .show(ui, |ui| {
                if self.show_word_headings {
                    if self.word_headings.is_empty() {
                        ui.label("이 문서에서 탐색할 제목이 없습니다.");
                    }
                    let can_navigate = self.engine_ready() && self.text_edit().is_none();
                    for heading in &self.word_headings {
                        ui.horizontal(|ui| {
                            let indent = f32::from(heading.level.saturating_sub(1)) * 8.0;
                            ui.add_space(indent);
                            let current = self.selected.is_some_and(|target| target.id == heading.id);
                            let row = Button::selectable(current, &heading.text).truncate();
                            if ui.add_enabled_ui(can_navigate, |ui| {
                                ui.add_sized([(inner_width - indent).max(20.0), 27.0], row)
                            }).inner.on_hover_text(&heading.text)
                                .on_disabled_hover_text("본문 변경을 반영한 뒤 제목을 선택하세요.").clicked()
                            {
                                action = Some(("word_heading", json!(heading.id)));
                            }
                        });
                    }
                } else if self.format == Format::Hangul {
                    let mut blocks = self
                        .objects
                        .iter()
                        .filter(|item| item.text.is_some())
                        .peekable();
                    if blocks.peek().is_none() && self.engine_ready() {
                        ui.label(RichText::new("편집할 수 있는 문단이 없습니다.").weak());
                    }
                    for (i, item) in blocks.enumerate() {
                        let label = format!("{}. {}", i + 1, item.name.trim());
                        let row = Button::selectable(self.selected == Some(item.target), &label)
                            .truncate();
                        if ui
                            .add_enabled_ui(self.engine_ready(), |ui| {
                                ui.add_sized([inner_width, 27.0], row)
                            })
                            .inner
                            .on_hover_text(&label)
                            .clicked()
                        {
                            action = Some(("select", item.target.json()));
                        }
                    }
                } else {
                    // Keep the current rendered sheet as the thumbnail. Other pages
                    // stay immediately reachable without requesting extra renders.
                    for page in 1..=self.count {
                        let current = page == self.page;
                        let row = Button::selectable(current, page.to_string());
                        if ui
                            .add_enabled_ui(self.engine_ready(), |ui| {
                                ui.add_sized([inner_width, 23.0], row)
                            })
                            .inner
                            .clicked()
                            && !current
                        {
                            action = Some(("page", json!(page)));
                        }
                        if current && let Some(image) = &self.image {
                            ui.vertical_centered(|ui| {
                                let size = vec2(inner_width - 8.0, 92.0);
                                ui.add(
                                    Image::new(image).max_size(size).maintain_aspect_ratio(true),
                                );
                            });
                        }
                    }
                }
            });
        action
    }

    pub(super) fn ruler(&self, ui: &Ui, paper: Rect) {
        if self.format != Format::Word {
            return;
        }
        let per_cm = paper.width() * 72.0 / (2.54 * self.width);
        let rect = Rect::from_min_max(
            paper.left_top() - vec2(0.0, 21.0),
            paper.right_top() - vec2(0.0, 4.0),
        );
        let painter = ui.painter().with_clip_rect(rect);
        painter.rect_filled(rect, 0.0, Color32::from_rgb(248, 249, 251));
        let gray = Color32::from_gray(129);
        for unit in 0..=((paper.width() / per_cm * 4.0).floor() as usize).min(500) {
            let x = rect.left() + unit as f32 * per_cm / 4.0;
            let long = unit % 4 == 0;
            painter.line_segment(
                [
                    pos2(x, rect.bottom()),
                    pos2(x, rect.bottom() - if long { 7.0 } else { 4.0 }),
                ],
                Stroke::new(1.0_f32, gray),
            );
            if long && unit > 0 {
                painter.text(
                    pos2(x, rect.top() + 1.0),
                    Align2::CENTER_TOP,
                    (unit / 4).to_string(),
                    FontId::proportional(8.0),
                    gray,
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::presentation::{Object, PageImage, PageTable, Target};

    #[test]
    fn paged_background_only_uploads_changed_pixels() {
        let ctx = Context::default();
        let mut editor = fixture(Format::Word, &ctx);
        let reply = json!({"page":1, "immutable_image":true});
        let before = ColorImage::filled([12, 10], Color32::WHITE);
        let mut after = before.clone();
        after[(4, 5)] = Color32::BLACK;
        after[(6, 7)] = Color32::RED;
        let update = |editor: &mut Editor, result: &Value, pixels: PageImage| {
            let output = ctx.run(RawInput::default(), |ctx| {
                editor
                    .update_background(ctx, result, Some(pixels.clone()))
                    .unwrap();
            });
            let texture = editor.image.as_ref().unwrap().id();
            output
                .textures_delta
                .set
                .into_iter()
                .filter_map(|(id, delta)| (id == texture).then_some(delta))
                .collect::<Vec<_>>()
        };
        let initial = update(&mut editor, &reply, before.clone().into());
        assert_eq!(initial.len(), 1);
        assert_eq!(initial[0].pos, None);
        let patched = update(&mut editor, &reply, after.clone().into());
        assert_eq!(patched.len(), 1);
        assert_eq!(patched[0].pos, Some([4, 5]));
        let ImageData::Color(patch) = &patched[0].image;
        assert_eq!(patch.size, [3, 3]);
        let mut reconstructed = before;
        for y in 0..3 {
            for x in 0..3 {
                reconstructed[(4 + x, 5 + y)] = patch[(x, y)];
            }
        }
        assert_eq!(reconstructed.pixels, after.pixels);
        assert!(update(&mut editor, &reply, after.clone().into()).is_empty());
        let cold = update(&mut editor, &json!({"page": 1}), after.clone().into());
        assert_eq!(cold.len(), 1);
        assert_eq!(cold[0].pos, None);
        let next = json!({"page":2, "immutable_image":true});
        let full = update(&mut editor, &next, after.into());
        assert_eq!(full.len(), 1);
        assert_eq!(full[0].pos, None);
    }

    #[test]
    #[ignore = "requires synthetic fixtures, rendered PDFs and a new DOCVERS_DB"]
    fn paged_editor_input_to_frame() {
        let database = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
        assert!(database.is_absolute() && !database.exists());
        let fixtures = std::path::PathBuf::from(std::env::var_os("DOCVERS_QA_FIXTURES").unwrap());
        let extension = std::env::var("DOCVERS_QA_FORMAT").unwrap();
        assert!(matches!(extension.as_str(), "hwp" | "hwpx" | "docx"));
        let root = std::env::var_os("DOCVERS_ROOT")
            .map(std::path::PathBuf::from)
            .unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../.."))
            .canonicalize()
            .unwrap();
        let python = crate::python(&root, None);
        let ctx = Context::default();
        crate::configure(&ctx);
        let bridge = crate::bridge::Bridge::start(root, python, None, ctx.clone());
        let call = |op, params| {
            bridge
                .send
                .send(crate::bridge::Message {
                    op,
                    scope: 0,
                    params,
                })
                .unwrap();
            let reply = bridge
                .read
                .recv_timeout(std::time::Duration::from_secs(30))
                .unwrap();
            assert_eq!(reply.op, op);
            (
                reply.result.unwrap(),
                reply.images.into_iter().next().flatten(),
            )
        };
        let (doc, _) = call(
            "register",
            json!({
                "file":fixtures.join(format!("fixture.{extension}")), "title":"Synthetic typing QA"
            }),
        );
        let (detail, _) = call("detail", json!({"doc":doc,"branch":"main"}));
        let (opened, preview) = call(
            "deck_open",
            json!({
                "doc":doc,"branch":"main","base":detail["branch"]["head_id"],"number":1
            }),
        );
        assert!(opened["count"].as_u64().unwrap() > 0);
        let format = if extension == "docx" {
            Format::Word
        } else {
            Format::Hangul
        };
        let mut editor = Editor::new(
            1,
            Id::new("paged-input-qa"),
            format,
            extension.to_uppercase(),
        );
        editor.update_background(&ctx, &opened, preview).unwrap();
        let size = vec2(1100.0, 940.0);
        let target = editor
            .objects
            .iter()
            .find(|object| {
                object
                    .text
                    .as_ref()
                    .is_some_and(|text| text.starts_with("Fixture 000"))
            })
            .unwrap()
            .target;
        let (protected, protected_pixels) = if editor.count > 1 {
            let (page, image) = call("deck_page", json!({"number":2,"operation":"page"}));
            call("deck_page", json!({"number":1,"operation":"page"}));
            (Some(page), image)
        } else {
            (None, None)
        };
        for index in 0..8 {
            let text = editor
                .objects
                .iter()
                .find(|object| object.target == target)
                .and_then(|object| object.text.clone())
                .unwrap();
            editor.start_text(target, Some(text.chars().count()));
            frame(&ctx, &mut editor, size, vec![]);
            let input = std::time::Instant::now();
            let (draft, command) = frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
            let draft_ms = input.elapsed().as_secs_f64() * 1000.0;
            assert!(command.is_none());
            let expected = format!("{text}X");
            assert!(draft.shapes.iter().any(|shape| matches!(
                &shape.shape, Shape::Text(item) if item.galley.job.text == expected
            )));
            let (caret, command) = frame(
                &ctx,
                &mut editor,
                size,
                vec![Event::Key {
                    key: Key::ArrowLeft,
                    physical_key: None,
                    pressed: true,
                    repeat: false,
                    modifiers: Modifiers::NONE,
                }],
            );
            assert!(command.is_none());
            let texture = editor.image.as_ref().unwrap().id();
            assert!(
                caret
                    .textures_delta
                    .set
                    .iter()
                    .all(|(id, _)| *id != texture)
            );
            let start = std::time::Instant::now();
            let Some(Command::Page(params)) = editor.select(&ctx, None, false, None) else {
                panic!("expected a paragraph checkpoint");
            };
            let (result, preview) = call("deck_page", params);
            editor.update_background(&ctx, &result, preview).unwrap();
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let confirmed = std::time::Instant::now();
            let commit_ms = confirmed.duration_since(start).as_secs_f64() * 1000.0;
            let input_to_confirm_ms = confirmed.duration_since(input).as_secs_f64() * 1000.0;
            let texture = editor.image.as_ref().unwrap().id();
            let uploads: Vec<_> = display
                .textures_delta
                .set
                .into_iter()
                .filter_map(|(id, delta)| {
                    (id == texture).then(|| json!({"origin":delta.pos,"size":delta.image.size()}))
                })
                .collect();
            assert!(
                editor
                    .objects
                    .iter()
                    .any(|object| object.text.as_ref() == Some(&expected))
            );
            println!(
                "{}",
                json!({
                    "format":extension,"index":index,"draft_ms":draft_ms,"commit_ms":commit_ms,
                    "input_to_confirm_ms":input_to_confirm_ms,"uploads":uploads
                })
            );
        }
        if let (Some(protected), Some(protected_pixels)) = (protected, protected_pixels) {
            let (after, image) = call("deck_page", json!({"number":2,"operation":"page"}));
            assert_eq!(after["objects"], protected["objects"]);
            assert_eq!(image.unwrap().as_ref(), protected_pixels.as_ref());
        }
        let (last, _) = call("deck_page", json!({"number":1,"operation":"page"}));
        let (undone, _) = call("deck_page", json!({"number":1,"operation":"undo"}));
        let (redone, _) = call("deck_page", json!({"number":1,"operation":"redo"}));
        assert_ne!(undone["edit_digest"], last["edit_digest"]);
        assert_eq!(redone["edit_digest"], last["edit_digest"]);
        call("desktop_review", json!({"enabled":false}));
        let start = std::time::Instant::now();
        let (saved, _) = call(
            "deck_save",
            json!({"reason":"Synthetic typing QA","number":1}),
        );
        let save_ms = start.elapsed().as_secs_f64() * 1000.0;
        let start = std::time::Instant::now();
        let (reopened, _) = call(
            "deck_open",
            json!({
                "doc":doc,"branch":"main","base":saved["id"],"number":1
            }),
        );
        let reopen_ms = start.elapsed().as_secs_f64() * 1000.0;
        assert_eq!(reopened["edit_digest"], last["edit_digest"]);
        println!(
            "{}",
            json!({"format":extension,"save_ms":save_ms,"reopen_ms":reopen_ms})
        );
        call("deck_close", json!({}));
        drop(bridge.send);
        assert!(matches!(
            bridge.read.recv_timeout(std::time::Duration::from_secs(10)),
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected)
        ));
    }

    fn find_text(shapes: &[epaint::ClippedShape], label: &str) -> Pos2 {
        shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                Shape::Text(text) if text.galley.job.text == label => {
                    Some(text.pos + text.galley.size() / 2.0)
                }
                _ => None,
            })
            .unwrap_or_else(|| panic!("Missing editor control: {label}"))
    }

    fn fixture(format: Format, ctx: &Context) -> Editor {
        let mut editor = Editor::new(1, Id::new("test-editor"), format, "SAMPLE".into());
        editor.waiting = false;
        editor.count = 3;
        editor.width = 612.0;
        editor.height = 792.0;
        editor.image = Some(ctx.load_texture(
            "test-page",
            ColorImage::filled([16, 16], Color32::WHITE),
            TextureOptions::LINEAR,
        ));
        editor.objects.push(
            Object::read(&json!({"id": 1, "box": [0.2, 0.3, 0.8, 0.4],
                                "text": "Body", "name": "Body"}))
            .unwrap(),
        );
        editor
    }

    fn page_rect(mesh: &epaint::Mesh) -> Rect {
        // Recover the logical page from a quad that may show only part of its texture.
        let first = mesh.vertices.first().unwrap();
        let last = mesh.vertices.last().unwrap();
        let size = (last.pos - first.pos) / (last.uv - first.uv);
        Rect::from_min_size(first.pos - first.uv.to_vec2() * size, size)
    }

    fn frame(
        ctx: &Context,
        editor: &mut Editor,
        size: Vec2,
        events: Vec<Event>,
    ) -> (FullOutput, Option<Command>) {
        frame_at(ctx, editor, size, events, None)
    }

    fn frame_at(
        ctx: &Context,
        editor: &mut Editor,
        size: Vec2,
        events: Vec<Event>,
        time: Option<f64>,
    ) -> (FullOutput, Option<Command>) {
        let mut command = None;
        let output = ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, size)),
                events,
                time,
                ..Default::default()
            },
            |ctx| {
                CentralPanel::default().show(ctx, |ui| {
                    command = editor.show(ui, "Sample", "main · v1.0.0");
                });
            },
        );
        (output, command)
    }

    fn click(ctx: &Context, editor: &mut Editor, size: Vec2, pos: Pos2) -> Option<Command> {
        let event = |pressed| Event::PointerButton {
            pos,
            button: PointerButton::Primary,
            pressed,
            modifiers: Modifiers::NONE,
        };
        frame(
            ctx,
            editor,
            size,
            vec![Event::PointerMoved(pos), event(true)],
        );
        frame(ctx, editor, size, vec![event(false)]).1
    }

    fn press_control(ctx: &Context, editor: &mut Editor, size: Vec2, label: &str) -> Option<Command> {
        let (screen, _) = frame(ctx, editor, size, vec![]);
        click(ctx, editor, size, find_text(&screen.shapes, label))
    }

    fn open_insert_tab(ctx: &Context, editor: &mut Editor, size: Vec2) {
        let label = if editor.format == Format::Hangul { "입력" } else { "삽입" };
        assert!(press_control(ctx, editor, size, label).is_none());
    }

    #[test]
    fn slide_ribbon_dispatches_lifecycle_commands_for_the_selected_slide() {
        let ctx = Context::default();
        let size = vec2(1200.0, 850.0);
        let mut editor = fixture(Format::Slides, &ctx);
        editor.count = 1;
        assert!(press_control(&ctx, &mut editor, size, "슬라이드").is_none());
        assert!(press_control(&ctx, &mut editor, size, "삭제").is_none());
        editor.count = 3;
        editor.page = 2;
        for (label, operation) in [
            ("＋ 새 슬라이드", "new_slide"),
            ("복제", "duplicate_slide"),
            ("삭제", "delete_slide"),
        ] {
            assert!(matches!(
                press_control(&ctx, &mut editor, size, label),
                Some(Command::Page(params)) if params["operation"] == operation && params["number"] == 2
            ));
            editor.waiting = false;
        }
    }

    #[test]
    fn ribbon_view_and_collapse_preserve_the_active_text_range() {
        for format in [Format::Hangul, Format::Word, Format::Slides] {
            let ctx = Context::default();
            let size = vec2(560.0, 840.0);
            let mut editor = fixture(format, &ctx);
            editor.start_text(editor.objects[0].target, Some(2));
            frame(&ctx, &mut editor, size, vec![]);
            press_control(&ctx, &mut editor, size, "전체 선택");
            assert_eq!(editor.selection(&ctx), Some([0, 4]));
            press_control(&ctx, &mut editor, size, "보기");
            press_control(&ctx, &mut editor, size, "쪽 윤곽");
            press_control(&ctx, &mut editor, size, "탐색 영역");
            press_control(&ctx, &mut editor, size, "문단 부호");
            assert!(!editor.show_page_outline && !editor.show_navigator && editor.show_paragraph_marks);
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(display.shapes.iter().filter(|entry| match &entry.shape {
                Shape::Text(text) => text.galley.job.text == "¶",
                _ => false,
            }).count() >= 2);
            press_control(&ctx, &mut editor, size, "도구 접기");
            assert!(editor.toolbar_collapsed);
            press_control(&ctx, &mut editor, size, "도구 펼치기");
            assert!(!editor.toolbar_collapsed);
            assert_eq!(editor.selection(&ctx), Some([0, 4]));
            frame(&ctx, &mut editor, size, vec![Event::Text("새 글".into())]);
            assert_eq!(editor.text_edit().unwrap()["text"], "새 글");
        }
    }

    #[test]
    fn legacy_word_replace_current_keeps_the_matched_range() {
        let ctx = Context::default();
        let size = vec2(1200.0, 850.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        assert!(press_control(&ctx, &mut editor, size, "찾기·바꾸기").is_none());
        frame(&ctx, &mut editor, size, vec![Event::Text("od".into())]);
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "다음 찾기"),
            Some(Command::Page(params)) if params["operation"] == "find" && params["value"]["find"] == "od"
        ));
        let preview = ColorImage::filled([8, 8], Color32::WHITE).into();
        editor.update_background(&ctx, &json!({
            "page":1, "count":3, "objects":[{"id":1, "text":"Body", "name":"Body",
                "box":[0.2,0.3,0.8,0.4]}], "selected":{"id":1},
            "find_hit":0, "text_selection":[1,3]
        }), Some(preview)).unwrap();
        assert_eq!(editor.selection(&ctx), Some([1, 3]));
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "현재 일치 바꾸기"),
            Some(Command::Page(params)) if params["operation"] == "replace_current"
                && params["selection"] == json!([1, 3]) && params["target"]["id"] == 1
        ));
    }

    #[test]
    fn legacy_word_rich_clipboard_sends_only_the_active_text_range() {
        let ctx = Context::default();
        let size = vec2(1280.0, 850.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        editor.start_text(editor.objects[0].target, Some(1));
        assert!(press_control(&ctx, &mut editor, size, "전체 선택").is_none());
        assert!(press_control(&ctx, &mut editor, size, "서식 포함 클립보드").is_none());
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "선택한 글자 복사"),
            Some(Command::Page(params)) if params["operation"] == "word_copy_text"
                && params["target"]["id"] == 1 && params["selection"] == json!([0, 4])
        ));
    }

    #[test]
    fn legacy_word_case_menu_sends_the_selection_and_resumes_the_returned_range() {
        let ctx = Context::default();
        let size = vec2(1280.0, 850.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        editor.start_text(editor.objects[0].target, Some(1));
        assert!(press_control(&ctx, &mut editor, size, "전체 선택").is_none());
        assert!(press_control(&ctx, &mut editor, size, "대소문자 변환").is_none());
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "대문자로"),
            Some(Command::Page(params)) if params["operation"] == "word_case"
                && params["value"] == "upper" && params["selection"] == json!([0, 4])
        ));
        let preview = ColorImage::filled([8, 8], Color32::WHITE).into();
        editor.update_background(&ctx, &json!({
            "page":1, "count":3, "objects":[{"id":1, "text":"BODYS", "name":"Body",
                "box":[0.2,0.3,0.8,0.4]}], "selected":{"id":1}, "dirty":true,
            "text_selection":[0,5], "text_selection_focus":true
        }), Some(preview)).unwrap();
        assert_eq!(editor.selection(&ctx), Some([0, 5]));
        assert!(editor.text.as_ref().is_some_and(|edit| edit.focus));
    }

    #[test]
    fn legacy_word_heading_view_sends_the_heading_without_editing_document_bytes() {
        let ctx = Context::default();
        let size = vec2(1060.0, 820.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        editor.word_headings = serde_json::from_value(json!([
            {"id":7, "level":2, "text":"Second page heading"}
        ])).unwrap();
        assert!(press_control(&ctx, &mut editor, size, "보기").is_none());
        assert!(press_control(&ctx, &mut editor, size, "제목 탐색").is_none());
        assert!(!editor.dirty);
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "Second page heading"),
            Some(Command::Page(params)) if params["operation"] == "word_heading"
                && params["value"] == 7 && params.get("text_edit").is_none()
        ));
    }

    fn choose_size(ctx: &Context, editor: &mut Editor, area: Vec2, size: u16) {
        let menu = if editor.format == Format::Hangul {
            "글자 크기".to_owned()
        } else {
            editor.current_text_size(ctx).to_string()
        };
        let item = if editor.format == Format::Hangul { format!("{size} pt") } else { size.to_string() };
        assert!(press_control(ctx, editor, area, &menu).is_none());
        assert!(press_control(ctx, editor, area, &item).is_none());
    }

    #[test]
    fn point_size_changes_only_selected_text_or_later_typing() {
        let area = vec2(980.0, 840.0);
        for format in [Format::Hangul, Format::Word, Format::Slides] {
            let ctx = Context::default();
            let mut editor = fixture(format, &ctx);
            editor.objects[0].hangul_format = true;
            editor.objects[0].glyph_boxes = vec![
                (0, [0.20, 0.30, 0.22, 0.32]),
                (1, [0.22, 0.30, 0.24, 0.32]),
                (2, [0.24, 0.30, 0.26, 0.32]),
                (3, [0.26, 0.30, 0.28, 0.32]),
            ];
            editor.start_text(editor.objects[0].target, Some(2));
            frame(&ctx, &mut editor, area, vec![]);
            let (initial, _) = frame(&ctx, &mut editor, area, vec![]);
            let texture = editor.image.as_ref().unwrap().id();
            let canvas = initial.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            }).unwrap();
            let start = canvas.min + canvas.size() * vec2(0.242, 0.31);
            let end = canvas.min + canvas.size() * vec2(0.258, 0.31);
            let pointer = |pos, pressed| Event::PointerButton {
                pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
            };
            frame(&ctx, &mut editor, area, vec![Event::PointerMoved(start), pointer(start, true)]);
            frame(&ctx, &mut editor, area, vec![Event::PointerMoved(end)]);
            frame(&ctx, &mut editor, area, vec![pointer(end, false)]);
            assert_eq!(editor.selection(&ctx), Some([2, 3]));
            choose_size(&ctx, &mut editor, area, 28);
            assert_eq!(editor.selection(&ctx), Some([2, 3]));
            assert_eq!(editor.text_edit().unwrap()["sizes"], json!([[2, 3, 28]]));
            press_control(&ctx, &mut editor, area, "↶ 실행 취소");
            assert!(editor.text_edit().is_none());
            press_control(&ctx, &mut editor, area, "↷ 다시 실행");
            assert_eq!(editor.text_edit().unwrap()["sizes"], json!([[2, 3, 28]]));
            let right = Event::Key {
                key: Key::ArrowRight, physical_key: None, modifiers: Modifiers::NONE,
                pressed: true, repeat: false,
            };
            frame(&ctx, &mut editor, area, vec![right]);
            assert_eq!(editor.selection(&ctx), Some([3, 3]));
            choose_size(&ctx, &mut editor, area, 32);
            assert_eq!(editor.text_edit().unwrap()["sizes"], json!([[2, 3, 28]]));
            frame(&ctx, &mut editor, area, vec![Event::Text("한".into())]);
            // Shift+Enter is the in-paragraph line break. Hangul Enter splits the paragraph.
            let enter = Event::Key {
                key: Key::Enter, physical_key: None, modifiers: Modifiers::SHIFT,
                pressed: true, repeat: false,
            };
            frame(&ctx, &mut editor, area, vec![enter]);
            let (display, _) = frame(&ctx, &mut editor, area, vec![Event::Text("글".into())]);
            let draft = editor.text_edit().unwrap();
            assert_eq!(draft["text"], "Bod한\n글y");
            assert_eq!(draft["sizes"], json!([[2, 3, 28], [3, 6, 32]]));
            let job = display.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == "Bod한\n글y" => Some(&text.galley.job),
                _ => None,
            }).unwrap();
            let size_at = |byte| job.sections.iter().find(|item| item.byte_range.contains(&byte))
                .unwrap().format.font_id.size;
            assert!(size_at(0) < size_at(2) && size_at(2) < size_at(3));
            assert_eq!(size_at(3), size_at("Bod한\n".len()));
            assert_eq!(size_at(0), size_at("Bod한\n글".len()));
        }
    }

    #[test]
    fn larger_inline_glyphs_fit_before_pressing_enter() {
        let area = vec2(1050.0, 920.0);
        for format in [Format::Hangul, Format::Word, Format::Slides] {
            let ctx = Context::default();
            let mut editor = fixture(format, &ctx);
            editor.objects[0] = Object::read(&json!({
                "id":1, "box":[0.2,0.25,0.8,0.268], "ink":[0.2,0.25,0.25,0.268],
                "text":"Body", "size":10, "hangul_format":true,
                "baselines":[[0,0.2,0.263]],
            })).unwrap();
            let target = editor.objects[0].target;
            editor.start_text(target, Some(1));
            frame(&ctx, &mut editor, area, vec![]);
            let shift_right = Event::Key {
                key: Key::ArrowRight, physical_key: None, modifiers: Modifiers::SHIFT,
                pressed:true, repeat:false,
            };
            frame(&ctx, &mut editor, area, vec![shift_right]);
            assert_eq!(editor.selection(&ctx), Some([1, 2]));
            choose_size(&ctx, &mut editor, area, 72);
            let assert_visible = |display: &FullOutput, value| {
                let (ink, clip) = display.shapes.iter().find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == value => {
                        Some((text.galley.mesh_bounds.translate(text.pos.to_vec2()), entry.clip_rect))
                    }
                    _ => None,
                }).unwrap();
                assert!(clip.expand(0.5).contains_rect(ink), "ink {ink:?}, clip {clip:?}");
            };
            let (selected, _) = frame(&ctx, &mut editor, area, vec![]);
            assert_visible(&selected, "Body");
            let right = Event::Key {
                key:Key::ArrowRight, physical_key:None, modifiers:Modifiers::NONE,
                pressed:true, repeat:false,
            };
            frame(&ctx, &mut editor, area, vec![right]);
            choose_size(&ctx, &mut editor, area, 72);
            let (typed, _) = frame(&ctx, &mut editor, area, vec![Event::Text("Wg".into())]);
            assert_visible(&typed, "BoWgdy");
        }
    }

    #[test]
    fn point_size_can_be_set_before_the_first_character_of_a_blank_document() {
        let ctx = Context::default();
        let area = vec2(980.0, 840.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0].text = Some(String::new());
        editor.objects[0].blank_caret = true;
        editor.start_text(editor.objects[0].target, Some(0));
        frame(&ctx, &mut editor, area, vec![]);
        choose_size(&ctx, &mut editor, area, 32);
        assert!(editor.text_edit().is_none());
        frame(&ctx, &mut editor, area, vec![Event::Text("한글".into())]);
        assert_eq!(editor.text_edit().unwrap()["sizes"], json!([[0, 2, 32]]));
        frame(&ctx, &mut editor, area, vec![Event::Paste("\r\n새 줄".into())]);
        let draft = editor.text_edit().unwrap();
        assert_eq!(draft["text"], "한글\n새 줄");
        assert_eq!(draft["sizes"], json!([[0, 6, 32]]));
    }

    #[test]
    fn word_font_request_keeps_local_line_break_and_later_input() {
        let ctx = Context::default();
        let size = vec2(980.0, 840.0);
        let mut editor = fixture(Format::Word, &ctx);
        let target = editor.objects[0].target;
        editor.start_text(target, Some(2));
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![Event::Text("\nX".into())]);
        assert_eq!(editor.text_edit().unwrap()["text"], "Bo\nXdy");
        let Command::Page(params) = editor.request(&ctx, "font", json!("Arial")) else {
            unreachable!();
        };
        assert!(params.get("text_edit").is_none());
        frame(&ctx, &mut editor, size, vec![Event::Text("Y".into())]);
        assert_eq!(editor.text_edit().unwrap()["text"], "Bo\nXYdy");
        let pixels = ColorImage::filled([2, 2], Color32::WHITE);
        editor.update_background(
            &ctx,
            &json!({"page":1, "dirty":true,
                "objects":[{"id":target.id, "box":[0.2,0.3,0.8,0.4], "text":"Body"}]}),
            Some(pixels.into()),
        ).unwrap();
        assert_eq!(editor.text_edit().unwrap()["text"], "Bo\nXYdy");
        assert_eq!(editor.text.as_ref().unwrap().original, "Body");
    }

    #[test]
    fn slide_and_page_navigation_have_a_fixed_footer_and_send_page_commands() {
        for (format, size) in [
            (Format::Slides, vec2(1080.0, 820.0)),
            (Format::Word, vec2(560.0, 530.0)),
        ] {
            let ctx = Context::default();
            let mut editor = fixture(format, &ctx);
            frame(&ctx, &mut editor, size, vec![]);
            let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let rail = find_text(&ui.shapes, format.navigator());
            let next = find_text(&ui.shapes, "다음 ›");
            assert!(next.y > size.y - 60.0 && rail.y < next.y);
            let page_two = find_text(&ui.shapes, "2");
            let command = click(&ctx, &mut editor, size, page_two);
            assert!(matches!(command, Some(Command::Page(params)) if params["number"] == 2));
        }
    }

    #[test]
    fn slide_navigation_moves_the_selected_slide_and_checks_edges() {
        let ctx = Context::default();
        let size = vec2(1080.0, 820.0);
        let mut editor = fixture(Format::Slides, &ctx);
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        let earlier = find_text(&ui.shapes, "↑ 앞으로");
        let later = find_text(&ui.shapes, "↓ 뒤로");
        assert!(click(&ctx, &mut editor, size, earlier).is_none());
        assert!(matches!(click(&ctx, &mut editor, size, later),
                         Some(Command::Page(params)) if params["number"] == 1
                             && params["operation"] == "slide_later"));
        editor.waiting = false;
        editor.page = 3;
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        let earlier = find_text(&ui.shapes, "↑ 앞으로");
        let later = find_text(&ui.shapes, "↓ 뒤로");
        assert!(click(&ctx, &mut editor, size, later).is_none());
        assert!(matches!(click(&ctx, &mut editor, size, earlier),
                         Some(Command::Page(params)) if params["number"] == 3
                             && params["operation"] == "slide_earlier"));
    }

    #[test]
    fn word_review_toggle_and_table_autofit_use_canvas_commands() {
        let ctx = Context::default();
        let size = vec2(1080.0, 820.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOCX".into();
        frame(&ctx, &mut editor, size, vec![]);
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&ui.shapes, "검토")).is_none());
        let (review, _) = frame(&ctx, &mut editor, size, vec![]);
        let tracking = find_text(&review.shapes, "변경 추적");
        assert!(matches!(click(&ctx, &mut editor, size, tracking),
            Some(Command::Page(params)) if params["operation"] == "track_changes" && params["value"] == true));
        editor.waiting = false;
        open_insert_tab(&ctx, &mut editor, size);
        let (insert, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&insert.shapes, "▦ 표")).is_none());
        let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&menu.shapes, "내용에 맞춤")).is_none());
        let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(matches!(click(&ctx, &mut editor, size, find_text(&menu.shapes, "표 삽입")),
            Some(Command::Page(params)) if params["operation"] == "table"
                && params["value"]["dimensions"] == json!([2, 2])
                && params["value"]["fit"] == "contents"));
    }

    #[test]
    fn all_canvas_formats_send_table_and_shape_from_the_toolbar() {
        for (format, extension) in [
            (Format::Slides, "PPTX"),
            (Format::Word, "DOC"),
            (Format::Word, "DOCX"),
            (Format::Word, "DOCM"),
            (Format::Hangul, "HWP"),
            (Format::Hangul, "HWPX"),
        ] {
            let ctx = Context::default();
            let size = vec2(1080.0, 820.0);
            let mut editor = fixture(format, &ctx);
            editor.extension = extension.into();
            editor.table = [3, 4];
            frame(&ctx, &mut editor, size, vec![]);
            let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let ui = if format == Format::Hangul {
                editor.objects[0].glyph_boxes = vec![
                    (0, [0.20, 0.30, 0.22, 0.32]),
                    (1, [0.22, 0.30, 0.24, 0.32]),
                    (2, [0.24, 0.30, 0.26, 0.32]),
                    (3, [0.26, 0.30, 0.28, 0.32]),
                ];
                let texture = editor.image.as_ref().unwrap().id();
                let canvas = ui
                    .shapes
                    .iter()
                    .find_map(|shape| match &shape.shape {
                        Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                        _ => None,
                    })
                    .unwrap();
                let caret = canvas.min + canvas.size() * vec2(0.239, 0.31);
                assert!(click(&ctx, &mut editor, size, caret).is_none());
                assert_eq!(editor.selection(&ctx), Some([2, 2]));
                frame(&ctx, &mut editor, size, vec![]).0
            } else {
                ui
            };
            find_text(&ui.shapes, extension);
            open_insert_tab(&ctx, &mut editor, size);
            let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let table = find_text(
                &ui.shapes,
                if format == Format::Slides {
                    "표"
                } else {
                    "▦ 표"
                },
            );
            assert!(click(&ctx, &mut editor, size, table).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            if format == Format::Hangul {
                assert_eq!(editor.selection(&ctx), Some([2, 2]));
            }
            let insert = find_text(&menu.shapes, "표 삽입");
            assert!(matches!(click(&ctx, &mut editor, size, insert),
                             Some(Command::Page(params)) if params["operation"] == "table"
                                 && params["value"] == json!([3, 4])
                                 && (format != Format::Hangul || params["selection"] == json!([2, 2]))));
            editor.waiting = false;
            let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let shape = find_text(
                &ui.shapes,
                if format == Format::Slides {
                    "도형"
                } else {
                    "◇ 도형"
                },
            );
            assert!(click(&ctx, &mut editor, size, shape).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let arrow = find_text(&menu.shapes, "화살표");
            assert!(matches!(click(&ctx, &mut editor, size, arrow),
                             Some(Command::Page(params)) if params["operation"] == "shape"
                                 && params["value"] == "arrow"
                                 && (format != Format::Hangul || params["selection"] == json!([2, 2]))));
        }
    }

    #[test]
    fn ribbon_review_reuses_the_docx_review_dialog() {
        let ctx = Context::default();
        let size = vec2(560.0, 720.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        frame(&ctx, &mut editor, size, vec![]);
        assert!(press_control(&ctx, &mut editor, size, "검토").is_none());
        assert!(matches!(press_control(&ctx, &mut editor, size, "변경 추적"),
            Some(Command::Page(params)) if params["operation"] == "track_changes" && params["value"] == true));
        editor.waiting = false;
        editor.dirty = true;
        assert!(press_control(&ctx, &mut editor, size, "변경 추적 검토").is_none());
        editor.dirty = false;
        assert!(matches!(press_control(&ctx, &mut editor, size, "변경 추적 검토"),
            Some(Command::ReviewDocx)));
        editor.extension = "DOCM".into();
        let (docm, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(!docm.shapes.iter().any(|entry| matches!(&entry.shape, Shape::Text(text)
            if text.galley.job.text == "변경 추적")));
        assert!(matches!(press_control(&ctx, &mut editor, size, "변경 추적 검토"),
            Some(Command::ReviewDocx)));
    }

    #[test]
    fn editor_find_shortcuts_and_toolbar_route_to_the_canvas_session() {
        let ctx = Context::default();
        let size = vec2(760.0, 840.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        let key = |key, modifiers| Event::Key {
            key, modifiers, physical_key: None, pressed: true, repeat: false,
        };
        let (initial, _) = frame(&ctx, &mut editor, size, vec![]);
        find_text(&initial.shapes, "찾기·바꾸기");
        let (find, _) = frame(&ctx, &mut editor, size, vec![key(Key::F, Modifiers::COMMAND)]);
        find_text(&find.shapes, "찾을 문구");
        assert!(ctx.memory(|memory| memory.has_focus(editor.session.with("find-text"))));
        frame(&ctx, &mut editor, size, vec![Event::Text("Body".into())]);
        assert!(matches!(frame(&ctx, &mut editor, size, vec![key(Key::Enter, Modifiers::NONE)]).1,
                         Some(Command::Page(params)) if params["operation"] == "find"
                             && params["value"]["find"] == "Body"));
        editor.waiting = false;
        let (replace, _) = frame(&ctx, &mut editor, size,
                                 vec![key(Key::H, Modifiers::COMMAND | Modifiers::SHIFT)]);
        find_text(&replace.shapes, "바꿀 문구");
        let all = find_text(&replace.shapes, "모두 바꾸기");
        assert!(matches!(click(&ctx, &mut editor, size, all),
                         Some(Command::Page(params)) if params["operation"] == "replace_all"
                             && params["value"] == json!({"find":"Body", "replacement":""})));
        editor.waiting = false;
        let (closed, _) = frame(&ctx, &mut editor, size, vec![key(Key::Escape, Modifiers::NONE)]);
        let toolbar = find_text(&closed.shapes, "찾기·바꾸기");
        assert!(click(&ctx, &mut editor, size, toolbar).is_none());
        let (panel, _) = frame(&ctx, &mut editor, size, vec![]);
        find_text(&panel.shapes, "모두 바꾸기");
    }

    fn doc_key(key: Key, modifiers: Modifiers) -> Vec<Event> {
        [true, false]
            .into_iter()
            .map(|pressed| Event::Key {
                key,
                modifiers,
                physical_key: Some(key),
                pressed,
                repeat: false,
            })
            .collect()
    }

    #[test]
    #[ignore = "requires desktop Python, LibreOffice and a new synthetic DOCVERS_DB"]
    fn docx_find_delayed_replies_keep_edit_controls_live() {
        let db =
            std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../..")
            .canonicalize()
            .unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let ctx = Context::default();
        crate::configure(&ctx);
        let (bridge, worker) =
            crate::bridge::Bridge::start_worker(root, python, shared, ctx.clone());
        let call = |op, params| {
            bridge
                .send
                .send(crate::bridge::Message {
                    op,
                    scope: 0,
                    params,
                })
                .unwrap();
            let reply = bridge
                .read
                .recv_timeout(std::time::Duration::from_secs(30))
                .unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        call("desktop_review", json!({"enabled": false}));
        let created = call(
            "create_blank",
            json!({"title":"DOCX Find QA", "extension":"docx"}),
        );
        let doc = &created["document_id"];
        let base = &created["version_id"];
        let open = |base: &Value| {
            call(
                "deck_open",
                json!({"doc":doc, "branch":"main", "base":base, "number":1}),
            )
        };
        let export_original = |name| {
            let path = db.with_file_name(name);
            call(
                "save",
                json!({
                    "doc":doc, "version":base, "path":path, "format":"docx", "overwrite":false,
                }),
            );
            std::fs::read(path).unwrap()
        };
        let original = export_original("original-before.docx");
        let mut editor = Editor::new(1, Id::new("docx-find-qa"), Format::Word, "DOCX".into());
        editor.update(&ctx, &open(base)).unwrap();
        let size = vec2(1200.0, 1000.0);
        let paper_rect = |editor: &mut Editor| {
            let texture = editor.image.as_ref().unwrap().id();
            frame(&ctx, editor, size, vec![])
                .0
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) if mesh.texture_id == texture
                        && mesh.vertices.iter().all(|vertex| vertex.color == Color32::WHITE) =>
                        Some(page_rect(mesh)),
                    _ => None,
                })
                .unwrap()
        };
        let paper = paper_rect(&mut editor);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                paper.min + paper.size() * vec2(0.6, 0.4)
            )
            .is_none()
        );
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![Event::Text("Alpha".into())]);
        frame(
            &ctx,
            &mut editor,
            size,
            doc_key(Key::Enter, Modifiers::NONE),
        );
        frame(&ctx, &mut editor, size, vec![Event::Text("Beta".into())]);
        assert_eq!(editor.text_edit().unwrap()["text"], "Alpha\nBeta");
        let search = |editor: &mut Editor, os, primary, query: &str| {
            ctx.set_os(os);
            let (panel, command) = frame(&ctx, editor, size, doc_key(Key::F, primary));
            assert!(command.is_none());
            find_text(&panel.shapes, "찾을 문구");
            frame(&ctx, editor, size, doc_key(Key::A, Modifiers::COMMAND));
            frame(&ctx, editor, size, vec![Event::Text(query.into())]);
            assert!(
                frame(&ctx, editor, size, doc_key(Key::Enter, Modifiers::NONE))
                    .1
                    .is_none()
            );
            editor.word_find.take_reply()
        };
        let mac = os::OperatingSystem::Mac;
        let mac_cmd = Modifiers::MAC_CMD | Modifiers::COMMAND;
        let beta = search(&mut editor, mac, mac_cmd, "Beta");
        let (hit, count) = beta.1.expect("Beta match");
        assert_eq!((hit.page, hit.start, hit.end, count), (1, 6, 10, 1));
        let paint = |editor: &mut Editor| frame(&ctx, editor, size, vec![]).0;
        let highlights = |output: &FullOutput| {
            output
                .shapes
                .iter()
                .filter_map(|entry| match &entry.shape {
                    Shape::Rect(rect)
                        if rect.fill == super::super::find_replace::FIND_HIGHLIGHT =>
                    {
                        Some(rect.rect)
                    }
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        assert!(highlights(&paint(&mut editor)).is_empty());
        editor.word_find.deliver_reply(beta);
        paint(&mut editor);
        let screen = paint(&mut editor);
        find_text(&screen.shapes, "일치 1개");
        let beta_rect = highlights(&screen);
        assert_eq!(beta_rect.len(), 1);
        let old = search(&mut editor, mac, mac_cmd, "Beta");
        let new = search(&mut editor, mac, mac_cmd, "Alpha");
        editor.word_find.deliver_reply(new);
        paint(&mut editor);
        let screen = paint(&mut editor);
        let alpha_rect = highlights(&screen);
        assert_eq!(alpha_rect.len(), 1);
        assert!(alpha_rect[0].bottom() <= beta_rect[0].top());
        editor.word_find.deliver_reply(old);
        paint(&mut editor);
        assert_eq!(highlights(&paint(&mut editor)), alpha_rect);
        eprintln!("Mac Command+F: 1 match, Beta on the second line; older reply preserved Alpha");

        for escape in [false, true] {
            let delayed = search(&mut editor, mac, mac_cmd, "Beta");
            if escape {
                frame(
                    &ctx,
                    &mut editor,
                    size,
                    doc_key(Key::Escape, Modifiers::NONE),
                );
            } else {
                assert!(press_control(&ctx, &mut editor, size, "닫기").is_none());
            }
            frame(&ctx, &mut editor, size, vec![Event::Text("!".into())]);
            editor.word_find.deliver_reply(delayed);
            paint(&mut editor);
            let screen = paint(&mut editor);
            assert!(highlights(&screen).is_empty());
            assert!(
                !screen
                    .shapes
                    .iter()
                    .any(|entry| matches!(&entry.shape, Shape::Text(text)
                if text.galley.job.text == "찾을 문구"))
            );
        }
        assert_eq!(editor.text_edit().unwrap()["text"], "Alpha\nBeta!!");
        eprintln!("Close button and Escape: late Beta replies discarded; later typing retained");

        let delayed = search(&mut editor, mac, mac_cmd, "Beta");
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                beta_rect[0].right_center() + vec2(70.0, 0.0)
            )
            .is_none()
        );
        frame(&ctx, &mut editor, size, doc_key(Key::End, Modifiers::NONE));
        frame(&ctx, &mut editor, size, vec![Event::Text("?".into())]);
        assert_eq!(editor.text_edit().unwrap()["text"], "Alpha\nBeta!!?");
        editor.word_find.deliver_reply(delayed);
        paint(&mut editor);
        let screen = paint(&mut editor);
        find_text(&screen.shapes, "찾을 문구");
        assert!(highlights(&screen).is_empty());
        eprintln!("Body input with the search panel open invalidated the pending reply");

        let delayed = search(
            &mut editor,
            os::OperatingSystem::Windows,
            Modifiers::CTRL | Modifiers::COMMAND,
            "Beta",
        );
        assert!(press_control(&ctx, &mut editor, size, "수정안 저장").is_none());
        let Some(Command::Save(args)) = press_control(&ctx, &mut editor, size, "저장") else {
            panic!("Save stayed locked during search");
        };
        editor.word_find.deliver_reply(delayed);
        paint(&mut editor);
        assert!(editor.word_find.visible.is_none());
        let saved = call("deck_save", args);
        let reopened = open(&saved["id"]);
        let mut saved_rows = reopened["objects"].as_array().unwrap().iter().collect::<Vec<_>>();
        saved_rows.sort_by_key(|row| row["word_order"].as_u64());
        let saved_lines = saved_rows.iter().filter_map(|row| row["text"].as_str())
            .collect::<Vec<_>>().join("\n");
        assert_eq!(saved_lines, "Alpha\nBeta!!?");
        assert_eq!(export_original("original-after.docx"), original);
        eprintln!(
            "Synthetic Windows Ctrl+F: save dispatched during delayed search; normal reopen and original bytes verified"
        );

        let mut editor = Editor::new(
            1,
            Id::new("docx-find-reopened"),
            Format::Word,
            "DOCX".into(),
        );
        editor.update(&ctx, &reopened).unwrap();
        let paper = paper_rect(&mut editor);
        let beta = editor.objects.iter()
            .find(|item| item.text.as_deref() == Some("Beta!!?")).expect("saved Beta line");
        let (_, bounds) = *beta.glyph_boxes.last().expect("last saved glyph");
        let point = super::super::project(paper, bounds).right_center();
        assert!(click(&ctx, &mut editor, size, point).is_none());
        frame(&ctx, &mut editor, size, vec![Event::Text("discard".into())]);
        assert!(editor.changed());
        let delayed = search(&mut editor, mac, mac_cmd, "Beta");
        assert!(press_control(&ctx, &mut editor, size, "편집 종료").is_none());
        assert!(matches!(
            press_control(&ctx, &mut editor, size, "변경 폐기"),
            Some(Command::Close)
        ));
        call("deck_close", json!({}));
        editor.word_find.deliver_reply(delayed);
        paint(&mut editor);
        assert!(editor.word_find.visible.is_none());
        drop(bridge);
        worker.join().unwrap();
        eprintln!(
            "Exit dispatched during delayed search; editor session closed and bridge child reaped"
        );
    }

    #[test]
    fn binary_doc_keys_reuse_edit_actions_on_mac_and_windows() {
        for os in [os::OperatingSystem::Mac, os::OperatingSystem::Windows] {
            let ctx = Context::default();
            ctx.set_os(os);
            let mac = os == os::OperatingSystem::Mac;
            let primary = super::super::doc_keys::primary(&ctx) | Modifiers::COMMAND;
            let size = vec2(1100.0, 900.0);
            let mut editor = fixture(Format::Word, &ctx);
            editor.extension = "DOC".into();
            editor.objects[0].word_paragraph = Some(0);
            for (id, text, paragraph, cell) in [
                (2, "Next paragraph", Some(1), None),
                (3, "First cell", None, Some([2, 0])),
                (4, "Second cell", None, Some([2, 1])),
            ] {
                editor.objects.push(
                    Object::read(&json!({
                        "id": id, "text": text, "box": [0.2, 0.4, 0.8, 0.5],
                        "word_paragraph": paragraph, "word_cell": cell,
                    }))
                    .unwrap(),
                );
            }
            let start = editor.objects[0].target;
            editor.start_text(start, Some(4));
            frame(&ctx, &mut editor, size, vec![]);
            let other = if mac {
                Modifiers::CTRL
            } else {
                Modifiers::MAC_CMD
            };
            assert!(
                frame(&ctx, &mut editor, size, doc_key(Key::B, other))
                    .1
                    .is_none()
            );

            editor.select(&ctx, Some(start), false, Some(4));
            frame(&ctx, &mut editor, size, vec![]);
            let word_modifier = if mac { Modifiers::ALT } else { primary };
            frame(
                &ctx,
                &mut editor,
                size,
                doc_key(Key::ArrowLeft, word_modifier | Modifiers::SHIFT),
            );
            assert_eq!(
                editor.selection(&ctx),
                Some([0, 4]),
                "{os:?} word selection"
            );
            frame(&ctx, &mut editor, size, doc_key(Key::CloseBracket, primary));
            assert!(
                editor
                    .text
                    .as_ref()
                    .unwrap()
                    .sizes
                    .iter()
                    .all(Option::is_some)
            );
            frame(&ctx, &mut editor, size, doc_key(Key::Z, primary));
            assert!(editor.text.as_ref().unwrap().sizes.is_empty());
            let redo_key = if mac {
                doc_key(Key::Z, primary | Modifiers::SHIFT)
            } else {
                doc_key(Key::Y, primary)
            };
            frame(&ctx, &mut editor, size, redo_key);
            assert!(!editor.text.as_ref().unwrap().sizes.is_empty());
            frame(&ctx, &mut editor, size, doc_key(Key::Z, primary));

            frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, primary));
            frame(&ctx, &mut editor, size, vec![]);
            if mac {
                frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, primary));
                frame(&ctx, &mut editor, size, vec![]);
            }
            assert_eq!(editor.selected.map(|t| t.id), Some(2), "{os:?} paragraph");
            editor.start_text(editor.objects[2].target, Some(0));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::NONE));
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selected.map(|t| t.id), Some(4));
            assert_eq!(editor.selection(&ctx), Some([0, 11]));
            frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::SHIFT));
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selected.map(|t| t.id), Some(3));
            assert_eq!(editor.selection(&ctx), Some([0, 10]));

            editor.dirty = true;
            frame(&ctx, &mut editor, size, doc_key(Key::S, primary));
            assert!(editor.saving);
            frame(&ctx, &mut editor, size, vec![]);
            assert!(
                frame(&ctx, &mut editor, size, doc_key(Key::B, primary))
                    .1
                    .is_none()
            );
            frame(
                &ctx,
                &mut editor,
                size,
                doc_key(Key::Escape, Modifiers::NONE),
            );
            assert!(!editor.saving);

            let (replace, _) = frame(&ctx, &mut editor, size, doc_key(Key::H, Modifiers::CTRL));
            find_text(&replace.shapes, "바꿀 문구");
            frame(&ctx, &mut editor, size, doc_key(Key::F, primary));
            frame(&ctx, &mut editor, size, vec![Event::Text("Body".into())]);
            assert!(
                frame(&ctx, &mut editor, size, doc_key(Key::E, primary))
                    .1
                    .is_none()
            );
            let next = if mac {
                doc_key(Key::G, primary)
            } else {
                doc_key(Key::F, primary | Modifiers::SHIFT)
            };
            assert!(matches!(frame(&ctx, &mut editor, size, next).1,
                Some(Command::Page(args)) if args["operation"] == "find" && args["value"]["previous"] == false));
            editor.waiting = false;
            let previous = if mac {
                doc_key(Key::G, primary | Modifiers::SHIFT)
            } else {
                doc_key(Key::Enter, Modifiers::SHIFT)
            };
            assert!(matches!(frame(&ctx, &mut editor, size, previous).1,
                Some(Command::Page(args)) if args["operation"] == "find" && args["value"]["previous"] == true));
            editor.waiting = false;
            frame(
                &ctx,
                &mut editor,
                size,
                doc_key(Key::Escape, Modifiers::NONE),
            );
            assert!(
                frame(
                    &ctx,
                    &mut editor,
                    size,
                    doc_key(Key::E, primary | Modifiers::ALT)
                )
                .1
                .is_none()
            );
            assert!(
                matches!(frame(&ctx, &mut editor, size, doc_key(Key::E, primary)).1,
                Some(Command::Page(args)) if args["operation"] == "align" && args["value"] == "center")
            );
        }
    }

    #[test]
    fn binary_doc_keeps_native_clipboard_events_and_ignores_held_paste() {
        let ctx = Context::default();
        let primary = super::super::doc_keys::primary(&ctx) | Modifiers::COMMAND;
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOC".into();
        editor.start_text(editor.objects[0].target, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        let mut input = |events| {
            let _ = ctx.run(
                RawInput {
                    modifiers: primary,
                    events,
                    ..Default::default()
                },
                |ctx| {
                    CentralPanel::default().show(ctx, |ui| editor.show(ui, "Sample", "v1"));
                },
            );
            editor.text.as_ref().unwrap().value.clone()
        };
        assert_eq!(input(vec![Event::Paste(" 한".into())]), "Body 한");
        assert_eq!(input(vec![Event::Paste(" 한".into())]), "Body 한");
        let release = doc_key(Key::V, primary).pop().unwrap();
        assert_eq!(
            input(vec![release, Event::Paste(" 글".into())]),
            "Body 한 글"
        );
    }

    #[test]
    #[ignore = "requires desktop Python, LibreOffice and a new synthetic DOCVERS_DB"]
    fn binary_doc_keyboard_save_and_reopen() {
        let db =
            std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../..")
            .canonicalize()
            .unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let source = db.with_file_name("shortcut-fixture.doc");
        let make_fixture = r#"
from pathlib import Path
import sys
from blank_documents import blank_bytes
from desktop.document_objects import WORD_TAG, word, word_table
from desktop.exporting import convert_format
from editing import open_package, parse_part, rewrite_package
part = 'word/document.xml'
with open_package(blank_bytes('docx')) as archive:
    document = parse_part(archive, part)
    body = document.find(WORD_TAG + 'body')
    first = body.find(WORD_TAG + 'p')
    word(word(first, 'r'), 't').text = 'Alpha beta alpha.'
    second = word(body, 'p')
    first.addnext(second)
    word(word(second, 'r'), 't').text = 'Second paragraph.'
    table = word_table(1, 2)
    second.addnext(table)
    table.addnext(word(body, 'p'))
    for cell, text in zip(table.findall(f'{WORD_TAG}tr/{WORD_TAG}tc'), ['Cell one', 'Cell two']):
        word(word(cell.find(WORD_TAG + 'p'), 'r'), 't').text = text
    data = rewrite_package(archive, {part: document})
Path(sys.argv[1]).write_bytes(convert_format('docx', 'doc', data))
"#;
        assert!(
            std::process::Command::new(&python)
                .current_dir(&root)
                .args(["-c", make_fixture])
                .arg(&source)
                .status()
                .unwrap()
                .success()
        );
        let original = std::fs::read(&source).unwrap();
        let ctx = Context::default();
        let bridge =
            crate::bridge::Bridge::start(root.clone(), python.clone(), shared, ctx.clone());
        let call = |op, params| {
            bridge
                .send
                .send(crate::bridge::Message {
                    op,
                    scope: 0,
                    params,
                })
                .unwrap();
            let reply = bridge
                .read
                .recv_timeout(std::time::Duration::from_secs(65))
                .unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        for os in [os::OperatingSystem::Mac, os::OperatingSystem::Windows] {
            let ctx = Context::default();
            ctx.set_os(os);
            crate::configure(&ctx);
            let size = vec2(1150.0, 900.0);
            let primary = super::super::doc_keys::primary(&ctx) | Modifiers::COMMAND;
            let doc = call(
                "register",
                json!({"file":source, "title":format!("Shortcut QA {os:?}")}),
            );
            let detail = || call("detail", json!({"doc":doc, "branch":"main"}));
            let open = |base| {
                call(
                    "deck_open",
                    json!({"doc":doc, "branch":"main", "base":base, "number":1}),
                )
            };
            let base = detail()["branch"]["head_id"].clone();
            let mut editor = Editor::new(
                1,
                Id::new("binary-doc-shortcuts"),
                Format::Word,
                "DOC".into(),
            );
            editor.update(&ctx, &open(base.clone())).unwrap();
            let target = editor
                .objects
                .iter()
                .find(|o| o.text.as_deref() == Some("Alpha beta alpha."))
                .unwrap()
                .target;
            editor.start_text(target, Some(0));
            frame(&ctx, &mut editor, size, vec![]);
            let second = editor
                .objects
                .iter()
                .find(|o| o.text.as_deref() == Some("Second paragraph."))
                .unwrap()
                .target;
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, primary));
            frame(&ctx, &mut editor, size, vec![]);
            if os == os::OperatingSystem::Mac {
                frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, primary));
                frame(&ctx, &mut editor, size, vec![]);
            }
            assert!(editor.selected == Some(second));
            if os == os::OperatingSystem::Mac {
                frame(&ctx, &mut editor, size, doc_key(Key::ArrowUp, primary));
                frame(&ctx, &mut editor, size, vec![]);
            }
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowUp, primary));
            frame(&ctx, &mut editor, size, vec![]);
            assert!(editor.selected == Some(target));

            let first_cell = editor
                .objects
                .iter()
                .find(|o| o.text.as_deref() == Some("Cell one"))
                .unwrap()
                .target;
            editor.start_text(first_cell, Some(0));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::NONE));
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.text.as_ref().unwrap().value, "Cell two");
            assert_eq!(editor.selection(&ctx), Some([0, 8]));
            frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::SHIFT));
            frame(&ctx, &mut editor, size, vec![]);
            assert!(editor.selected == Some(first_cell));

            editor.start_text(target, Some(0));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, doc_key(Key::A, primary));
            assert_eq!(editor.selection(&ctx), Some([0, 17]));
            let (copy, _) = frame(&ctx, &mut editor, size, vec![Event::Copy]);
            assert!(copy.platform_output.commands.iter().any(|cmd| matches!(cmd,
                OutputCommand::CopyText(value) if value == "Alpha beta alpha.")));
            frame(&ctx, &mut editor, size, vec![Event::Cut]);
            assert_eq!(editor.text.as_ref().unwrap().value, "");
            frame(&ctx, &mut editor, size, doc_key(Key::Z, primary));
            assert_eq!(editor.text.as_ref().unwrap().value, "Alpha beta alpha.");
            frame(&ctx, &mut editor, size, doc_key(Key::A, primary));
            frame(
                &ctx,
                &mut editor,
                size,
                vec![Event::Paste("Shortcut alpha alpha.".into())],
            );
            let Some(Command::Page(args)) =
                frame(&ctx, &mut editor, size, doc_key(Key::E, primary)).1
            else {
                panic!("missing alignment command")
            };
            assert_eq!(args["operation"], "align");
            editor.update(&ctx, &call("deck_page", args)).unwrap();
            frame(&ctx, &mut editor, size, vec![]);

            frame(&ctx, &mut editor, size, doc_key(Key::F, primary));
            frame(&ctx, &mut editor, size, vec![Event::Text("alpha".into())]);
            for (modifiers, expected) in [(Modifiers::NONE, [9, 14]), (Modifiers::SHIFT, [15, 20])]
            {
                let Some(Command::Page(args)) =
                    frame(&ctx, &mut editor, size, doc_key(Key::Enter, modifiers)).1
                else {
                    panic!("missing search command for {os:?}")
                };
                editor.update(&ctx, &call("deck_page", args)).unwrap();
                frame(&ctx, &mut editor, size, vec![]);
                assert_eq!(editor.selection(&ctx), Some(expected));
                assert!(ctx.memory(|m| m.has_focus(editor.session.with("find-text"))));
            }
            frame(
                &ctx,
                &mut editor,
                size,
                doc_key(Key::Escape, Modifiers::NONE),
            );
            frame(&ctx, &mut editor, size, doc_key(Key::CloseBracket, primary));
            frame(&ctx, &mut editor, size, doc_key(Key::S, primary));
            assert!(editor.saving);
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, vec![]);
            let Some(Command::Save(args)) = frame(
                &ctx,
                &mut editor,
                size,
                doc_key(Key::Enter, Modifiers::NONE),
            )
            .1
            else {
                panic!("missing save confirmation")
            };
            let saved = call("deck_save", args);
            assert_eq!(detail()["branch"]["head_id"], saved["id"]);
            assert!(
                detail()["versions"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|v| v["id"] == saved["id"] && v["extension"] == "doc")
            );
            let reopened = open(saved["id"].clone());
            let text: Vec<_> = reopened["objects"]
                .as_array()
                .unwrap()
                .iter()
                .filter_map(|o| o["text"].as_str())
                .collect();
            assert_eq!(text.len(), 4);
            for expected in [
                "Shortcut alpha alpha.",
                "Second paragraph.",
                "Cell one",
                "Cell two",
            ] {
                assert!(
                    text.contains(&expected),
                    "missing {expected:?} after reopening"
                );
            }
            call("deck_close", json!({}));
            let saved_file = db.with_file_name(format!("shortcut-saved-{os:?}.doc"));
            call(
                "save",
                json!({"doc":doc, "version":saved["id"], "path":saved_file, "format":"doc"}),
            );
            let check_format = r#"
from pathlib import Path
import sys
from lxml import etree
from desktop.exporting import convert_format
from editing import WORD, open_package
data = Path(sys.argv[1]).read_bytes()
assert data[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1', 'expected OLE binary DOC'
with open_package(convert_format('doc', 'docx', data)) as archive:
    doc = etree.fromstring(archive.read('word/document.xml'))
ns = {'w': WORD}
paragraphs = doc.xpath('w:body/w:p[w:r/w:t]', namespaces=ns)
changed, untouched = paragraphs
assert changed.xpath('w:pPr/w:jc/@w:val', namespaces=ns) == ['center']
assert untouched.xpath('w:pPr/w:jc/@w:val', namespaces=ns) != ['center']
runs = changed.xpath('w:r[w:t]', namespaces=ns)
from collections import defaultdict
sizes = defaultdict(str)
for run in runs:
    size = run.xpath('w:rPr/w:sz/@w:val', namespaces=ns)
    sizes[tuple(size)] += ''.join(run.xpath('w:t/text()', namespaces=ns))
assert len(sizes) == 2 and 'alpha' in sizes.values(), dict(sizes)
"#;
            assert!(
                std::process::Command::new(&python)
                    .current_dir(&root)
                    .args(["-c", check_format])
                    .arg(&saved_file)
                    .status()
                    .unwrap()
                    .success()
            );
            assert_eq!(std::fs::read(&source).unwrap(), original);
            let base_file = db.with_file_name(format!("shortcut-base-{os:?}.doc"));
            call(
                "save",
                json!({"doc":doc, "version":base, "path":base_file, "format":"doc"}),
            );
            assert_eq!(std::fs::read(base_file).unwrap(), original);
            eprintln!(
                "{os:?}: paragraph and cell navigation, selection, clipboard, undo, alignment, reverse search, scoped font size and binary DOC reopen passed"
            );
        }
        let crate::bridge::Bridge { send, read, .. } = bridge;
        drop(send);
        assert!(matches!(
            read.recv_timeout(std::time::Duration::from_secs(5)),
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected)
        ));
    }

    #[test]
    fn canvas_undo_steps_through_words_paste_and_line_breaks() {
        let ctx = Context::default();
        let size = vec2(1080.0, 870.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.start_text(editor.objects[0].target, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        let key = |key, modifiers| Event::Key {
            key,
            modifiers,
            physical_key: None,
            pressed: true,
            repeat: false,
        };
        for value in [" ", "첫", "째", " ", "둘", "째"] {
            frame(&ctx, &mut editor, size, vec![Event::Text(value.into())]);
        }
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 둘째");
        let ctrl = Modifiers { ctrl: true, ..Modifiers::NONE };
        assert!(frame(&ctx, &mut editor, size, vec![key(Key::Z, ctrl)]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 ");
        assert_eq!(editor.selection(&ctx), Some([8, 8]));
        assert!(frame(&ctx, &mut editor, size, vec![key(Key::Z, Modifiers::COMMAND)]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째");
        assert!(frame(&ctx, &mut editor, size, vec![key(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 ");

        frame(&ctx, &mut editor, size, vec![key(Key::Enter, Modifiers::SHIFT)]);
        frame(&ctx, &mut editor, size, vec![Event::Paste("여러 단어".into())]);
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 \n여러 단어");
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let undo = find_text(&display.shapes, "↶ 실행 취소");
        assert!(click(&ctx, &mut editor, size, undo).is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 \n");
        assert!(frame(&ctx, &mut editor, size, vec![key(Key::Z, ctrl)]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 첫째 ");
        assert_eq!(editor.text_edit().unwrap()["undo"], json!(["Body ", "Body 첫째"]));
    }

    #[test]
    fn line_end_enter_moves_the_caret_to_an_empty_row_and_round_trips_local_history() {
        let original = "한글 English 07";
        let entered = format!("{original}\n");
        let typed = format!("{entered}다음 B12");
        let end = original.chars().count();
        let size = vec2(1200.0, 960.0);
        // The local line break. Hangul Enter requests a source paragraph split instead.
        let enter = Event::Key {
            key: Key::Enter,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: Modifiers::SHIFT,
        };
        for format in [Format::Hangul, Format::Word, Format::Slides] {
            let ctx = Context::default();
            crate::configure(&ctx);
            let mut editor = fixture(format, &ctx);
            editor.objects[0].text = Some(original.into());
            editor.start_text(editor.objects[0].target, Some(end));
            frame(&ctx, &mut editor, size, vec![]);

            let (output, _) = frame(&ctx, &mut editor, size, vec![enter.clone()]);
            let text = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(shape) if shape.galley.job.text == entered => Some(shape),
                _ => None,
            }).expect("new line appears in the same editor frame");
            assert_eq!(text.galley.rows.len(), 2);
            assert!(text.galley.rows[1].pos.y > text.galley.rows[0].pos.y);
            assert_eq!(editor.selection(&ctx), Some([end + 1, end + 1]));

            for (redo, expected, caret) in [(false, original, end), (true, entered.as_str(), end + 1)] {
                assert!(editor.can_step_history(redo));
                assert!(editor.step_history(&ctx, redo).is_none());
                frame(&ctx, &mut editor, size, vec![]);
                assert_eq!(editor.text.as_ref().unwrap().value, expected);
                assert_eq!(editor.selection(&ctx), Some([caret, caret]));
            }

            frame(&ctx, &mut editor, size, vec![Event::Text("다음 B12".into())]);
            assert_eq!(editor.text_edit().unwrap()["text"], typed);
        }
    }

    #[test]
    fn automatic_wrap_does_not_insert_a_source_line_break() {
        let ctx = Context::default();
        let area = vec2(1100.0, 940.0);
        let mut editor = fixture(Format::Slides, &ctx);
        let prefix = "A12 345";
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.20, 0.30, 0.37, 0.48], "text": prefix, "size": 20,
        })).unwrap();
        editor.start_text(editor.objects[0].target, Some(prefix.len()));
        let (before, _) = frame(&ctx, &mut editor, area, vec![]);
        let rows = |output: &FullOutput, value: &str| {
            output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == value => {
                    Some(text.galley.rows.iter().map(|row| {
                        row.glyphs.iter().map(|glyph| glyph.chr).collect::<String>()
                    }).collect::<Vec<_>>())
                }
                _ => None,
            }).expect("editable text shape")
        };
        assert_eq!(rows(&before, prefix), [prefix]);
        let value = "A12 345 MMMM";
        let (edited, _) = frame(&ctx, &mut editor, area, vec![Event::Text(" MMMM".into())]);
        assert_eq!(rows(&edited, value), ["A12 345 ", "MMMM"]);
        assert_eq!(editor.text_edit().unwrap()["text"], value);
        assert_eq!(editor.selection(&ctx), Some([value.len(), value.len()]));
        assert!(editor.step_history(&ctx, false).is_none());
        let (undone, _) = frame(&ctx, &mut editor, area, vec![]);
        assert_eq!(rows(&undone, prefix), [prefix]);
        assert!(editor.step_history(&ctx, true).is_none());
        let (redone, _) = frame(&ctx, &mut editor, area, vec![]);
        assert_eq!(rows(&redone, value), rows(&edited, value));
        assert_eq!(editor.text_edit().unwrap()["text"], value);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "needs synthetic mixed.hwp/mixed.hwpx, the native draft worker and macOS CGL"]
    fn native_hangul_input_draft_uses_one_canvas() {
        check_native_hangul_input_draft(HangulDraftSite::FirstLine);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "needs synthetic mixed.hwp/mixed.hwpx with an existing line break, the worker and macOS CGL"]
    fn native_hangul_input_draft_before_existing_break() {
        check_native_hangul_input_draft(HangulDraftSite::BeforeLineBreak);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "needs synthetic mixed.hwp/mixed.hwpx with an existing line break, the worker and macOS CGL"]
    fn native_hangul_input_draft_after_existing_break() {
        check_native_hangul_input_draft(HangulDraftSite::AfterLineBreak);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "needs synthetic mixed.hwp/mixed.hwpx, the worker and macOS CGL"]
    fn native_hangul_input_draft_before_paragraph_break() {
        check_native_hangul_input_draft(HangulDraftSite::BeforeParagraphBreak);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "needs synthetic mixed.hwp/mixed.hwpx, the worker and macOS CGL"]
    fn native_hangul_input_draft_after_paragraph_break() {
        check_native_hangul_input_draft(HangulDraftSite::AfterParagraphBreak);
    }

    #[cfg(target_os = "macos")]
    #[derive(Clone, Copy, PartialEq)]
    enum HangulDraftSite {
        FirstLine,
        BeforeLineBreak,
        AfterLineBreak,
        BeforeParagraphBreak,
        AfterParagraphBreak,
    }

    #[cfg(target_os = "macos")]
    fn check_native_hangul_input_draft(site: HangulDraftSite) {
        use HangulDraftSite::*;
        use std::time::Duration;
        let artifacts = std::path::PathBuf::from(std::env::var_os("DOCVERS_QA_ARTIFACTS").unwrap());
        let db = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let format = std::env::var("DOCVERS_QA_FORMAT").unwrap();
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        let (bridge, worker) = crate::bridge::Bridge::start_worker(
            root.clone(), crate::python(&root, None), None, ctx.clone(),
        );
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, params, scope: 0 }).unwrap();
            let reply = bridge.read.recv_timeout(Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            (reply.result.unwrap_or_else(|error| panic!("{op}: {error}")),
             reply.images.into_iter().next().flatten())
        };
        call("desktop_review", json!({"enabled": false}));
        let (doc, _) = call("register", json!({"file": artifacts.join(format!("mixed.{format}")),
            "title": "Mixed lower-line format"}));
        let (detail, _) = call("detail", json!({"doc":doc,"branch":"main"}));
        let (opened, pixels) = call("deck_open", json!({"doc":doc,"branch":"main",
            "base":detail["branch"]["head_id"], "number":1}));
        assert_eq!(opened["count"], 4);
        let mut editor = Editor::new(1, Id::new("mixed-format"), Format::Hangul, format.clone());
        editor.update_background(&ctx, &opened, pixels).unwrap();
        let following = editor.objects.iter().find(|o| o.font_reference == "후속 S90").unwrap();
        let object = if site == AfterParagraphBreak {
            following
        } else {
            editor.objects.iter().find(|o| o.font_reference.starts_with("가B1")).unwrap()
        };
        assert!(object.native_body, "{opened}");
        let target = object.target;
        let bounds = object.bounds;
        let offset = match site {
            FirstLine => 4,
            BeforeLineBreak | AfterLineBreak => {
                object.font_reference.chars().position(|ch| ch == '\n').unwrap()
                    + usize::from(site == AfterLineBreak)
            }
            BeforeParagraphBreak => object.font_reference.chars().count(),
            AfterParagraphBreak => 0,
        };
        let protected_paragraph = matches!(site, AfterLineBreak | BeforeParagraphBreak)
            .then_some(following.bounds);
        editor.start_text(target, Some(offset));
        let size = vec2(1200.0, 960.0);
        let (before, _) = frame(&ctx, &mut editor, size, vec![]);
        let texture = editor.image.as_ref().unwrap().id();
        let (canvas, clip) = before.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some((mesh.calc_bounds(), entry.clip_rect)),
            _ => None,
        }).unwrap();
        let target_region = super::super::project(canvas, bounds);
        let following = protected_paragraph.map(|bounds| super::super::project(canvas, bounds));
        let mut region = following.map_or(target_region, |following| target_region.union(following));
        if site == AfterParagraphBreak {
            region.max.y += 20.0;
        }
        let [left, top, right, bottom] = pixel_region(region.intersect(clip));
        let lower_top = if let Some(following) = following {
            pixel_region(following.intersect(clip))[1]
        } else if site == AfterParagraphBreak {
            pixel_region(target_region.intersect(clip))[3]
        } else {
            top + (bottom - top) * 64 / 100
        };
        assert!(top < lower_top && lower_top < bottom);
        let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
        let initial = raster.render(&ctx, before);
        let compare = |before: &image::RgbaImage, after: &image::RgbaImage, y0, y1| {
            let crop = |src: &image::RgbaImage| image::imageops::crop_imm(src, left, y0, right-left, y1-y0).to_image();
            let (a, b) = (crop(before), crop(after));
            a.pixels().zip(b.pixels()).filter(|(a,b)| a.0[..3] != b.0[..3]).count()
        };
        let (waiting, command) = frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
        assert!(command.is_none());
        let waiting = raster.render(&ctx, waiting);
        assert_eq!(compare(&initial, &waiting, top, bottom), 0);
        let request = editor.hangul_draft_request(&ctx).unwrap();
        assert_eq!(request["replacement"], json!([offset, offset]));
        let sent = std::time::Instant::now();
        let (draft, pixels) = call("deck_hangul_draft", request.clone());
        assert_eq!(draft["edit_digest"], opened["edit_digest"]);
        assert_eq!(draft["native_frame"]["draft_generation"], request["draft_generation"]);
        assert!(draft["native_frame"]["timings"]["draftMs"].is_number());
        let mut stale = draft.clone();
        stale["target"] = json!({"id": target.id + 1});
        editor.apply_hangul_draft(&ctx, &stale, pixels.clone());
        assert!(editor.native_hangul_geometry(target).is_none());
        stale = draft.clone();
        stale["native_frame"]["worker_revision"] = json!(u64::MAX);
        editor.apply_hangul_draft(&ctx, &stale, pixels.clone());
        assert!(editor.native_hangul_geometry(target).is_none());
        stale = draft.clone();
        stale["request_page"] = json!(2);
        editor.apply_hangul_draft(&ctx, &stale, pixels.clone());
        assert!(editor.native_hangul_geometry(target).is_none());
        editor.apply_hangul_draft(&ctx, &draft, pixels);
        assert!(editor.native_hangul_geometry(target).unwrap().0.contains('X'));
        let (typed, _) = frame(&ctx, &mut editor, size, vec![]);
        let draft_texture = editor.canvas_texture().unwrap();
        assert_ne!(draft_texture, texture);
        assert!(typed.shapes.iter().any(|entry| matches!(
            &entry.shape, Shape::Mesh(mesh) if mesh.texture_id == draft_texture
        )));
        let paragraph = super::super::project(canvas, bounds);
        let painted_text = typed.shapes.iter().filter_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.job.text.contains("가B1")
                && text.visual_bounding_rect().intersect(entry.clip_rect).intersects(paragraph) =>
                Some((text.galley.job.text.as_str(), text.pos)),
            _ => None,
        }).collect::<Vec<_>>();
        assert!(painted_text.is_empty(), "independent glyphs on native canvas: {painted_text:?}");
        let edited = raster.render(&ctx, typed);
        let protected = compare(&initial, &edited, lower_top, bottom);
        let changed = compare(&initial, &edited, top, lower_top);
        initial.save(artifacts.join("canvas-before.png")).unwrap();
        edited.save(artifacts.join("canvas-native-typing.png")).unwrap();
        eprintln!("{format} native generation {} at {offset} presented after {:?}; protected RGB diff={protected}, input RGB diff={changed}",
                  draft["draft_generation"], sent.elapsed());
        assert_eq!(protected, 0);
        assert!(changed > 0);

        let plain = editor.text.as_ref().unwrap().value.clone();
        for event in [ImeEvent::Enabled, ImeEvent::Preedit("ㅎ".into())] {
            let (frame_output, _) = frame(&ctx, &mut editor, size, vec![Event::Ime(event)]);
            raster.render(&ctx, frame_output);
        }
        let preedit = editor.hangul_draft_request(&ctx).unwrap();
        assert!(preedit["composition"].is_array());
        let (candidate, candidate_pixels) = call("deck_hangul_draft", preedit);
        assert!(candidate["native_frame"]["composition"]["rects"].is_array());
        editor.apply_hangul_draft(&ctx, &candidate, candidate_pixels.clone());
        let composed = editor.native_hangul_geometry(target).unwrap().0.to_owned();
        assert!(composed.contains('ㅎ'));
        let (shown, _) = frame(&ctx, &mut editor, size, vec![]);
        let shown = raster.render(&ctx, shown);
        assert_eq!(compare(&edited, &shown, lower_top, bottom), 0);
        assert!(compare(&edited, &shown, top, lower_top) > 0);
        shown.save(artifacts.join("canvas-native-ime-preedit.png")).unwrap();
        let (_, _) = frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Commit("한".into()))]);
        let commit = editor.hangul_draft_request(&ctx).unwrap();
        assert!(commit["composition"].is_null());
        editor.apply_hangul_draft(&ctx, &candidate, candidate_pixels);
        assert_eq!(editor.native_hangul_geometry(target).unwrap().0, composed);
        let (confirmed, pixels) = call("deck_hangul_draft", commit);
        editor.apply_hangul_draft(&ctx, &confirmed, pixels);
        let committed = editor.native_hangul_geometry(target).unwrap().0.to_owned();
        assert_eq!(committed, format!("{}한{}", &plain[..plain.find('X').unwrap()+1],
            &plain[plain.find('X').unwrap()+1..]));
        let (confirmed, _) = frame(&ctx, &mut editor, size, vec![]);
        let confirmed = raster.render(&ctx, confirmed);
        assert_eq!(compare(&edited, &confirmed, lower_top, bottom), 0);
        confirmed.save(artifacts.join("canvas-native-ime-commit.png")).unwrap();

        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Enabled),
            Event::Ime(ImeEvent::Preedit("취소".into()))]);
        assert!(editor.text.as_ref().unwrap().history.composing());
        let cancelled = editor.hangul_draft_request(&ctx).unwrap();
        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Preedit("".into())),
            Event::Ime(ImeEvent::Disabled)]);
        assert_eq!(editor.text.as_ref().unwrap().value, committed);
        let restored = editor.hangul_draft_request(&ctx).unwrap();
        assert!(restored["draft_generation"].as_u64() > cancelled["draft_generation"].as_u64());
        assert!(restored["composition"].is_null());
        let (restored_frame, restored_pixels) = call("deck_hangul_draft", restored);
        editor.apply_hangul_draft(&ctx, &restored_frame, restored_pixels);

        frame(&ctx, &mut editor, size, vec![Event::Paste("붙임".into())]);
        let superseded = editor.hangul_draft_request(&ctx).unwrap();
        let (superseded_frame, superseded_pixels) = call("deck_hangul_draft", superseded);
        frame(&ctx, &mut editor, size, vec![Event::Text("끝".into())]);
        let newest = editor.hangul_draft_request(&ctx).unwrap();
        let (newest_frame, newest_pixels) = call("deck_hangul_draft", newest);
        editor.apply_hangul_draft(&ctx, &newest_frame, newest_pixels);
        let latest_texture = editor.canvas_texture().unwrap();
        assert!(editor.native_hangul_geometry(target).unwrap().0.contains("붙임끝"));
        editor.apply_hangul_draft(&ctx, &superseded_frame, superseded_pixels);
        assert_eq!(editor.canvas_texture(), Some(latest_texture));
        for _ in 0..2 {
            assert!(editor.can_step_history(false));
            assert!(editor.step_history(&ctx, false).is_none());
        }
        assert_eq!(editor.text.as_ref().unwrap().value, committed);
        assert!(editor.can_step_history(true));
        assert!(editor.step_history(&ctx, true).is_none());
        assert!(editor.text.as_ref().unwrap().value.contains("붙임"));
        assert!(editor.step_history(&ctx, false).is_none());
        frame(&ctx, &mut editor, size, vec![]);
        let restored = editor.hangul_draft_request(&ctx).unwrap();
        let (restored_frame, restored_pixels) = call("deck_hangul_draft", restored);
        editor.apply_hangul_draft(&ctx, &restored_frame, restored_pixels);

        if site == FirstLine {
            let (_, rows) = editor.native_hangul_geometry(target).unwrap();
            let point = canvas.min + vec2(rows[0].2[4], rows[0].1) * canvas.size();
            let drag_start = canvas.min + vec2(rows[0].2[1], rows[0].1) * canvas.size();
            assert_eq!(editor.hangul_hit(editor.objects.iter().find(|object| object.target == target).unwrap(),
                canvas, point, true).unwrap().1.index, 4);
            let button = |pos, pressed| Event::PointerButton {
                pos, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
            };
            frame(&ctx, &mut editor, size, vec![Event::PointerMoved(drag_start), button(drag_start, true)]);
            frame(&ctx, &mut editor, size, vec![Event::PointerMoved(point)]);
            frame(&ctx, &mut editor, size, vec![button(point, false)]);
            assert_eq!(editor.selection(&ctx), Some([1, 4]));
            assert!(click(&ctx, &mut editor, size, point).is_none());
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selection(&ctx), Some([4, 4]));
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, Modifiers::NONE));
            frame(&ctx, &mut editor, size, vec![]);
            assert!(editor.selection(&ctx).unwrap()[0] > 4);
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowUp, Modifiers::NONE));
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selection(&ctx), Some([4, 4]));
        }

        let edit = editor.text_edit().unwrap();
        assert_eq!(edit["text"], json!(committed));
        if site == FirstLine {
            let (_, Some(Command::Page(switch))) = frame(
                &ctx, &mut editor, size, doc_key(Key::Enter, Modifiers::NONE)
            ) else { panic!("expected authoritative Hangul Enter") };
            assert_eq!(switch["operation"], "hangul_text_break");
            assert_eq!(switch["text_edit"], edit);
        }
        let saved = call("deck_save", json!({"number": 1, "reason": "Native canvas QA",
            "text_edit": edit})).0;
        let (reopened, pixels) = call("deck_open", json!({"doc":doc, "branch":"main",
            "base":saved["id"], "number":1}));
        assert_ne!(reopened["edit_digest"], opened["edit_digest"]);
        assert!(reopened["objects"].as_array().unwrap().iter().any(|obj| obj["text"] == committed));
        editor.update_background(&ctx, &reopened, pixels).unwrap();
        let reopened = raster.render(&ctx, frame(&ctx, &mut editor, size, vec![]).0);
        assert_eq!(compare(&confirmed, &reopened, top, bottom), 0);
        reopened.save(artifacts.join("canvas-native-reopened.png")).unwrap();
        call("deck_close", json!({}));
        bridge.shutdown();
        drop(bridge);
        worker.join().unwrap();
    }

    #[test]
    fn native_hangul_repeated_glyph_edits_keep_the_original_insertion_offset() {
        let ctx = Context::default();
        let size = vec2(1080.0, 870.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.3, 0.8, 0.34], "text": "가가가가",
            "native_body": true, "size": 10,
        })).unwrap();
        editor.start_text(editor.objects[0].target, Some(1));
        frame(&ctx, &mut editor, size, vec![]);
        for _ in 0..2 {
            frame(&ctx, &mut editor, size, vec![Event::Text("가".into())]);
            assert_eq!(editor.text_edit().unwrap()["hangul_replacement"], json!([1, 1]));
        }
        assert!(editor.step_history(&ctx, false).is_none());
        assert!(editor.text_edit().is_none());
        assert!(editor.step_history(&ctx, true).is_none());
        assert_eq!(editor.text_edit().unwrap()["hangul_replacement"], json!([1, 1]));
    }

    #[test]
    fn hangul_first_click_keeps_the_input_method_on_for_the_first_syllable() {
        for extension in ["HWP", "HWPX"] {
            check_hangul_first_click(extension, false);
        }
    }

    #[test]
    fn hangul_first_click_and_ime_commit_can_share_the_same_frame() {
        for extension in ["HWP", "HWPX"] {
            check_hangul_first_click(extension, true);
        }
    }

    fn check_hangul_first_click(extension: &str, batched: bool) {
        // eframe repaints only on events. If the click frames dropped the IME request,
        // the first key could reach macOS with the input method off and 2-Set Korean
        // would deliver r and k as ㄱ and a new ㅏ syllable instead of 가.
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = extension.into();
        editor.zoom = 125.0;
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.25, 0.8, 0.29], "ink": [0.20, 0.25, 0.24, 0.29],
            "text": "가A", "name": "가A", "native_body": true, "size": 10,
            "text_marks": [[0, 1], [1, 0]],
            "glyph_boxes": [[0, [0.20, 0.26, 0.22, 0.28]], [1, [0.22, 0.26, 0.24, 0.28]]],
        })).unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        frame(&ctx, &mut editor, size, vec![]);
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
            _ => None,
        }).expect("rendered page texture");
        let point = canvas.min + canvas.size() * vec2(if batched { 0.222 } else { 0.237 }, 0.27);
        let button = |pressed| Event::PointerButton {
            pos: point, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
        };
        let mut click_frame = |events| {
            ctx.run(RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, size)),
                events,
                ..Default::default()
            }, |ctx| {
                CentralPanel::default().show(ctx, |ui| {
                    assert!(editor.show(ui, "Sample", "main · v1.0.0").is_none());
                });
                #[cfg(target_os = "macos")]
                assert!(
                    crate::ime_reset::hangul_body_accepts_input(ctx),
                    "{extension} must opt into the AppKit retry before the first key"
                );
            })
        };
        if batched {
            assert!(display.platform_output.ime.is_none(), "cold body caret");
            let output = click_frame(vec![
                Event::PointerMoved(point), button(true), button(false),
                Event::Ime(ImeEvent::Enabled),
                Event::Ime(ImeEvent::Preedit("ㅎ".into())),
                Event::Ime(ImeEvent::Preedit("하".into())),
                Event::Ime(ImeEvent::Preedit("한".into())),
                Event::Ime(ImeEvent::Preedit(String::new())),
                Event::Ime(ImeEvent::Commit("한".into())),
            ]);
            assert!(output.platform_output.ime.is_some());
            assert_eq!(editor.selection(&ctx), Some([1, 1]));
            for _ in 0..2 {
                let (output, command) = frame(&ctx, &mut editor, size, vec![]);
                assert!(output.platform_output.ime.is_some());
                assert!(command.is_none());
            }
            assert_eq!(editor.text_edit().unwrap()["text"], "가한A");
            assert_eq!(editor.selection(&ctx), Some([2, 2]));
            assert!(!editor.text.as_ref().unwrap().history.composing());
            return;
        }
        let pressed = click_frame(vec![Event::PointerMoved(point), button(true)]);
        let released = click_frame(vec![button(false)]);
        assert_eq!(editor.selection(&ctx), Some([2, 2]));
        for (name, output) in [("press", &pressed), ("release", &released)] {
            assert!(output.platform_output.ime.is_some(), "the input method stays on during the {name} frame");
        }

        let (typed, command) = frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㄱ".into())),
        ]);
        assert!(command.is_none());
        assert!(typed.platform_output.ime.is_some());
        // The text widget can defer its first IME batch until focus settles.
        frame(&ctx, &mut editor, size, vec![]);
        assert!(editor.text.as_ref().unwrap().history.composing());
        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Preedit("가".into()))]);
        frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Preedit(String::new())), Event::Ime(ImeEvent::Commit("가".into())),
        ]);
        let edit = editor.text.as_ref().unwrap();
        assert_eq!(edit.value, "가A가");
        assert!(!edit.value.contains(['ㄱ', 'ㅏ']));
    }

    #[test]
    fn hwpx_first_syllable_survives_a_winit_ime_reset_without_discarding_the_composition() {
        // On the first syllable winit records the input source when the input method
        // first marks text. If the next key sees a different source, winit sends a bare
        // `Disabled` before the input method replies to k, while 2-Set Korean still
        // composes ㄱ. The editor keeps the IME on, so it must not ask macOS to discard
        // the composition: that would commit ㄱ alone and start ㅏ as a new syllable.
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = "HWPX".into();
        editor.zoom = 125.0;
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.25, 0.8, 0.29], "ink": [0.20, 0.25, 0.24, 0.29],
            "text": "가A", "name": "가A", "native_body": true, "size": 10,
            "glyph_boxes": [[0, [0.20, 0.26, 0.22, 0.28]], [1, [0.22, 0.26, 0.24, 0.28]]],
        })).unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        frame(&ctx, &mut editor, size, vec![]);
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
            _ => None,
        }).expect("rendered page texture");
        let point = canvas.min + canvas.size() * vec2(0.237, 0.27);
        let button = |pressed| Event::PointerButton {
            pos: point, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
        };
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(point), button(true)]);
        frame(&ctx, &mut editor, size, vec![button(false)]);
        assert_eq!(editor.selection(&ctx), Some([2, 2]));

        let steps = [
            vec![Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㄱ".into()))],
            vec![Event::Ime(ImeEvent::Disabled)],
            vec![Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("가".into()))],
            vec![Event::Ime(ImeEvent::Preedit(String::new())), Event::Ime(ImeEvent::Commit("가".into()))],
        ];
        for (step, events) in steps.into_iter().enumerate() {
            let (output, _) = frame(&ctx, &mut editor, size, events);
            assert!(output.platform_output.ime.is_some(), "the editor keeps the IME on at step {step}");
            assert!(!crate::ime_reset::requested(&ctx), "no OS composition discard at step {step}");
        }
        let edit = editor.text.as_ref().unwrap();
        assert_eq!(edit.value, "가A가");
        assert!(!edit.value.contains(['ㄱ', 'ㅏ']));
        assert!(!edit.history.composing());
    }

    #[test]
    fn hwpx_first_preedit_arriving_with_widget_focus_stays_marked() {
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = "HWPX".into();
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.25, 0.8, 0.29], "ink": [0.20, 0.25, 0.24, 0.29],
            "text": "가A", "native_body": true, "size": 10,
            "glyph_boxes": [[0, [0.20, 0.26, 0.22, 0.28]], [1, [0.22, 0.26, 0.24, 0.28]]],
        })).unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        frame(&ctx, &mut editor, size, vec![]);
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
            _ => None,
        }).expect("rendered page texture");
        let point = canvas.min + canvas.size() * vec2(0.237, 0.27);
        let button = |pressed| Event::PointerButton {
            pos: point, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
        };
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(point), button(true)]);
        let (released, _) = frame(&ctx, &mut editor, size, vec![button(false)]);
        assert!(released.platform_output.ime.is_some());
        assert_eq!(editor.selection(&ctx), Some([2, 2]));

        let (focus, command) = frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㄱ".into())),
        ]);
        assert!(command.is_none());
        assert!(focus.platform_output.ime.is_some());
        let (first, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(first.platform_output.ime.is_some());
        let draft = editor.hangul_draft_request(&ctx).unwrap();
        assert_eq!(draft["text"], "가Aㄱ");
        assert_eq!(draft["composition"], json!([2, 3]));
        assert!(!editor.text.as_ref().unwrap().history.can_step(false));

        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Preedit("가".into()))]);
        let draft = editor.hangul_draft_request(&ctx).unwrap();
        assert_eq!(draft["text"], "가A가");
        assert_eq!(draft["composition"], json!([2, 3]));
        frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Preedit(String::new())), Event::Ime(ImeEvent::Commit("가".into())),
        ]);
        assert_eq!(editor.text_edit().unwrap()["text"], "가A가");
        assert!(editor.step_history(&ctx, false).is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "가A");
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn rust_docx_body_opts_into_the_korean_first_key_retry() {
        // Without the AppKit retry Apple 2-Set drops the first r, composes k as ㅏ
        // alone and commits a compatibility jamo outside the Rust DOCX layout range.
        for rust in [true, false] {
            let ctx = Context::default();
            let size = vec2(1100.0, 900.0);
            let mut editor = fixture(Format::Word, &ctx);
            editor.extension = "DOCX".into();
            editor.rust_docx = rust;
            editor.start_text(editor.objects[0].target, Some(4));
            frame(&ctx, &mut editor, size, vec![]);
            let mut accepted = Vec::new();
            let mut command = None;
            for events in [
                vec![],
                vec![Event::Ime(ImeEvent::Enabled)],
                vec![Event::Ime(ImeEvent::Preedit("ㄱ".into()))],
                vec![Event::Ime(ImeEvent::Preedit("가".into()))],
                vec![Event::Ime(ImeEvent::Preedit(String::new())), Event::Ime(ImeEvent::Commit("가".into()))],
            ] {
                let _ = ctx.run(RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, size)),
                    events,
                    ..Default::default()
                }, |ctx| {
                    CentralPanel::default().show(ctx, |ui| {
                        command = editor.show(ui, "Sample", "main · v1.0.0").or(command.take());
                    });
                    accepted.push(crate::ime_reset::hangul_body_accepts_input(ctx));
                });
            }
            assert_eq!(accepted, [rust; 5], "rust_docx={rust}");
            if rust {
                let Some(Command::Page(params)) = command else { panic!("the commit did not request Rust layout") };
                assert_eq!(params["text_edit"]["text"], "Body가");
            }
        }
    }

    #[test]
    fn canvas_undo_keeps_hangul_ime_candidates_out_of_history() {
        let ctx = Context::default();
        let size = vec2(1080.0, 870.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.start_text(editor.objects[0].target, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![Event::Text(" ".into())]);
        for syllable in ["한", "글"] {
            for event in [
                ImeEvent::Enabled,
                ImeEvent::Preedit("ㅎ".into()),
                ImeEvent::Preedit(syllable.into()),
                ImeEvent::Commit(syllable.into()),
            ] {
                frame(&ctx, &mut editor, size, vec![Event::Ime(event)]);
            }
        }
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 한글");
        assert!(editor.step_history(&ctx, false).is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body ");
        assert!(editor.step_history(&ctx, true).is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body 한글");
    }

    #[test]
    fn blank_page_accepts_typing_after_a_click_far_from_the_first_line() {
        for (format, extension, position) in [
            (Format::Hangul, "HWP", vec2(0.93, 0.82)),
            (Format::Hangul, "HWPX", vec2(0.05, 0.56)),
            (Format::Word, "DOCX", vec2(0.80, 0.60)),
            (Format::Slides, "PPTX", vec2(0.80, 0.65)),
        ] {
            let ctx = Context::default();
            let size = vec2(1150.0, 1050.0);
            let mut editor = fixture(format, &ctx);
            editor.extension = extension.into();
            editor.objects[0] = Object::read(&json!({
                "id": 1, "text": "", "blank_caret": true, "box": [0.15, 0.12, 0.85, 0.14],
                "ink": [0.15, 0.12, 0.19, 0.14]
            })).unwrap();
            let texture = editor.image.as_ref().unwrap().id();
            frame(&ctx, &mut editor, size, vec![]);
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let (canvas, clip) = display.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some((page_rect(mesh), entry.clip_rect)),
                _ => None,
            }).unwrap();
            let mut point = canvas.min + canvas.size() * position;
            point.y = point.y.min(clip.bottom() - 6.0);
            assert!(click(&ctx, &mut editor, size, point).is_none());
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selection(&ctx), Some([0, 0]));
            frame(&ctx, &mut editor, size, vec![Event::Text("첫 입력".into())]);
            assert_eq!(editor.text_edit().unwrap()["text"], "첫 입력");
        }
    }

    #[test]
    fn hangul_insertion_without_a_caret_waits_for_a_canvas_click() {
        for (operation, control, menu_item, prompt, body, offset) in [
            ("table", "▦ 표", "표 삽입", "본문에서 표를 삽입할 위치를 클릭하세요.", "A\nB", 2),
            ("shape", "◇ 도형", "화살표", "본문에서 도형을 삽입할 위치를 클릭하세요.", "", 0),
        ] {
            let ctx = Context::default();
            let size = vec2(1080.0, 870.0);
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": [0.2, 0.25, 0.8, 0.35], "text": body, "blank_caret": body.is_empty(),
                "glyph_boxes": if body.is_empty() { json!([]) } else {
                    json!([[0, [0.20, 0.26, 0.22, 0.28]], [2, [0.20, 0.32, 0.22, 0.34]]])
                },
            })).unwrap();
            let texture = editor.image.as_ref().unwrap().id();
            frame(&ctx, &mut editor, size, vec![]);
            open_insert_tab(&ctx, &mut editor, size);
            let (initial, _) = frame(&ctx, &mut editor, size, vec![]);
            let tool = find_text(&initial.shapes, control);
            assert!(click(&ctx, &mut editor, size, tool).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let item = find_text(&menu.shapes, menu_item);
            assert!(click(&ctx, &mut editor, size, item).is_none());
            let (picking, _) = frame(&ctx, &mut editor, size, vec![]);
            find_text(&picking.shapes, prompt);
            assert!(editor.text.is_none());
            frame(&ctx, &mut editor, size, vec![Event::Key {
                key: Key::Escape,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::NONE,
            }]);
            assert!(editor.pending_insertion.is_none());
            let (initial, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(click(&ctx, &mut editor, size, find_text(&initial.shapes, control)).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(click(&ctx, &mut editor, size, find_text(&menu.shapes, menu_item)).is_none());
            let (picking, _) = frame(&ctx, &mut editor, size, vec![]);
            let canvas = picking.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                _ => None,
            }).unwrap();
            let position = if body.is_empty() {
                vec2(0.75, 0.60)
            } else {
                assert!(click(&ctx, &mut editor, size, canvas.min + canvas.size() * vec2(0.3, 0.1)).is_none());
                assert!(editor.pending_insertion.is_some());
                vec2(0.201, 0.33)
            };
            let point = canvas.min + canvas.size() * position;
            assert!(matches!(click(&ctx, &mut editor, size, point),
                             Some(Command::Page(params)) if params["operation"] == operation
                                 && params["target"] == json!({"id": 1})
                                 && params["selection"] == json!([offset, offset])));
            assert!(editor.pending_insertion.is_none());
        }
    }

    #[test]
    fn hwp_and_hwpx_saves_request_the_committed_frame() {
        let ctx = Context::default();
        let mut editor = fixture(Format::Hangul, &ctx);
        for (extension, keeps) in [("HWP", true), ("HWPX", true), ("DOCX", true), ("PPTX", false), ("DOC", false)] {
            editor.extension = extension.into();
            assert_eq!(editor.keeps_committed_preview(), keeps, "{extension}");
        }
    }

    #[test]
    fn page_object_move_commits_only_on_release_and_uses_the_rendered_address() {
        for kind in ["shape", "table"] {
            let ctx = Context::default();
            let size = vec2(1000.0, 1000.0);
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.zoom = 125.0;
            editor.edit_digest = "original".into();
            let layout = json!({
                "move_layout": "test-layout",
                "object_moves": [
                    {"kind": kind, "address": [0, 4], "box": [0.3, 0.15, 0.5, 0.21], "targets": []},
                    {"kind": kind, "address": [0, 5], "box": [0.3, 0.22, 0.5, 0.28],
                     "targets": [{"address": [0, 2], "edge": "before", "line": [0.15, 0.13, 0.8]}]}
                ]
            });
            editor.page_moves.replace_layout(&layout);
            if kind == "table" {
                editor.page_tables = serde_json::from_value(json!([{
                    "address": [0, 5], "box": [0.3, 0.22, 0.5, 0.28],
                    "rows": 1, "columns": 1, "cells": [
                        {"coordinate": [0, 0], "text": "Cell", "box": [0.3, 0.22, 0.5, 0.28]}
                    ]
                }])).unwrap();
            }
            let texture = editor.image.as_ref().unwrap().id();
            let canvas_bounds = |output: FullOutput| output.shapes.iter().find_map(|shape| match &shape.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                _ => None,
            }).expect("page canvas");
            let mut canvas = canvas_bounds(frame(&ctx, &mut editor, size, vec![]).0);
            if kind == "table" {
                let cell = pos2(canvas.left() + canvas.width() * 0.4, canvas.top() + canvas.height() * 0.25);
                assert!(click(&ctx, &mut editor, size, cell).is_none());
                assert_eq!(editor.selected_cell, Some(0));
                canvas = canvas_bounds(frame(&ctx, &mut editor, size, vec![]).0);
            }
            let start = if kind == "shape" {
                pos2(canvas.left() + canvas.width() * 0.4, canvas.top() + canvas.height() * 0.25)
            } else {
                pos2(canvas.left() + canvas.width() * 0.3 - 2.0, canvas.top() + canvas.height() * 0.25)
            };
            let end = pos2(start.x, canvas.top() + canvas.height() * 0.13);
            let button = |pos, pressed| Event::PointerButton {
                pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
            };
            let press = || vec![Event::PointerMoved(start), button(start, true)];
            assert!(frame(&ctx, &mut editor, size, press()).1.is_none());
            assert!(frame(&ctx, &mut editor, size, vec![Event::PointerGone]).1.is_none());
            assert!(frame(&ctx, &mut editor, size, vec![button(end, false)]).1.is_none());
            assert!(frame(&ctx, &mut editor, size, press()).1.is_none());
            let escape = Event::Key {
                key: Key::Escape, physical_key: None, pressed: true, repeat: false,
                modifiers: Modifiers::NONE,
            };
            assert!(frame(&ctx, &mut editor, size, vec![escape]).1.is_none());
            assert!(frame(&ctx, &mut editor, size, vec![button(end, false)]).1.is_none());
            assert!(frame(&ctx, &mut editor, size, press()).1.is_none());
            editor.page_moves.replace_layout(&layout);
            assert!(frame(&ctx, &mut editor, size, vec![button(end, false)]).1.is_none());
            assert!(frame(&ctx, &mut editor, size, press()).1.is_none());
            assert!(frame(&ctx, &mut editor, size, vec![Event::PointerMoved(end)]).1.is_none());
            assert!(matches!(
                frame(&ctx, &mut editor, size, vec![button(end, false)]).1,
                Some(Command::Page(value)) if value["operation"] == "move_page_object"
                    && value["value"]["layout"] == "test-layout" && value["value"]["address"] == json!([0, 5])
                    && value["value"]["destination"] == json!([0, 2])
            ));
        }
    }

    #[test]
    fn selected_hangul_table_owns_one_clipboard_command_per_keystroke() {
        let ctx = Context::default();
        let size = vec2(1000.0, 1000.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.zoom = 125.0;
        editor.edit_digest = "original".into();
        editor.page_moves.replace_layout(&json!({
            "move_layout": "clip-layout",
            "object_moves": [{
                "kind": "table", "address": [0, 5, 0], "box": [0.3, 0.15, 0.5, 0.21],
                "targets": [{"address": [0, 2], "edge": "after", "line": [0.15, 0.45, 0.8]}]
            }]
        }));
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 5, 0], "box": [0.3, 0.15, 0.5, 0.21], "rows": 1, "columns": 1,
            "cells": [{
                "coordinate": [0, 0], "box": [0.3, 0.15, 0.5, 0.21],
                "inline": {"text": "ABC", "rows": [[0, 0.18, [0.32, 0.335, 0.35, 0.365]]],
                           "size": 11.0}
            }]
        }])).unwrap();
        let marker = "A\tB\n[GitDoc 표 조각 0123456789abcdef]";
        let table_command = |command: Option<Command>| match command {
            Some(Command::Page(params)) if params["operation"] == "table_clipboard" => Some(params["value"].clone()),
            _ => None,
        };
        // Without an object selection the shortcuts are not table commands.
        assert!(table_command(frame(&ctx, &mut editor, size, vec![Event::Copy, Event::Cut]).1).is_none());
        let texture = editor.image.as_ref().unwrap().id();
        let canvas_bounds = |output: FullOutput| output.shapes.iter().find_map(|shape| match &shape.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
            _ => None,
        }).expect("page canvas");
        let canvas = canvas_bounds(frame(&ctx, &mut editor, size, vec![]).0);
        let cell = canvas.min + canvas.size() * vec2(0.335, 0.18);
        assert!(click(&ctx, &mut editor, size, cell).is_none());
        assert!(editor.inline_cell.is_some());
        assert!(table_command(frame(&ctx, &mut editor, size, vec![Event::Copy]).1).is_none());
        let canvas = canvas_bounds(frame(&ctx, &mut editor, size, vec![]).0);
        let border = pos2(canvas.left() + canvas.width() * 0.3 - 2.0, canvas.top() + canvas.height() * 0.18);
        assert!(click(&ctx, &mut editor, size, border).is_none());
        assert!(editor.inline_cell.is_none());
        assert!(editor.selected_cell.is_none());

        // Duplicate platform events for one keystroke produce a single copy request.
        let copy = table_command(frame(&ctx, &mut editor, size, vec![Event::Copy, Event::Copy]).1)
            .expect("table copy");
        assert_eq!(copy["action"], "copy");
        assert_eq!(copy["address"], json!([0, 5, 0]));
        assert_eq!((copy["layout"].as_str(), copy["digest"].as_str()), (Some("clip-layout"), Some("original")));
        // A repeated cut while the copy is pending is held, not sent or given to the text.
        assert!(frame(&ctx, &mut editor, size, vec![Event::Cut]).1.is_none());
        editor.waiting = false;
        let cut = table_command(frame(&ctx, &mut editor, size, vec![Event::Cut]).1).expect("table cut");
        assert_eq!(cut["action"], "cut");
        editor.waiting = false;
        // External clipboard text is never a table paste.
        assert!(table_command(frame(&ctx, &mut editor, size, vec![Event::Paste("external".into())]).1).is_none());
        let paste = table_command(frame(&ctx, &mut editor, size, vec![Event::Paste(marker.into())]).1)
            .expect("paste after the selected table");
        assert_eq!(paste["destination"], json!({"table": [0, 5, 0]}));
        assert_eq!(paste["clipboard"], marker);
        editor.waiting = false;

        // The engine's fragment text reaches the system clipboard unchanged.
        let output = ctx.run(RawInput::default(), |ctx| {
            editor.copy_table_fragment(ctx, &json!({"table_clipboard": {"text": marker}}));
        });
        assert!(output.platform_output.commands.iter().any(|command| matches!(command,
            OutputCommand::CopyText(value) if value == marker)));

        // A body caret receives the table; ordinary text keeps the text paste.
        editor.page_moves.clear_selection();
        let body = Target { id: 1, cell: None };
        editor.start_text(body, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        let paste = table_command(frame(&ctx, &mut editor, size, vec![Event::Paste(marker.into())]).1)
            .expect("paste at the caret");
        assert_eq!(paste["destination"], json!({"id": 1, "offset": 4}));
        // A failed insertion returns the caret to the original paragraph.
        editor.set_error("invalid insertion".into());
        assert!(frame(&ctx, &mut editor, size, vec![Event::Paste(" plain".into())]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Body plain");
        // Copy and cut of body text never become table commands without an object selection.
        assert!(table_command(frame(&ctx, &mut editor, size, vec![Event::Copy]).1).is_none());
    }

    #[test]
    fn shape_toolbar_selects_the_second_duplicate_and_respects_the_contextual_order() {
        for (format, size, title, second_shape) in [
            (
                Format::Word,
                vec2(1080.0, 820.0),
                "도형 서식",
                "사각형 · 본문 문단 4 · 32×18 mm",
            ),
            (
                Format::Hangul,
                vec2(560.0, 720.0),
                "도형 도구",
                "사각형 · 구역 1 · 문단 4 · 32×18 mm",
            ),
        ] {
            let ctx = Context::default();
            let mut editor = fixture(format, &ctx);
            editor.edit_digest = "snapshot".into();
            editor.dirty = true;
            editor.undo = true;
            editor.page_shapes = serde_json::from_value(json!([
                {"address": [0, 2], "kind": "rectangle", "size": [32, 18],
                 "move_up": false, "move_down": true, "resize": true},
                {"address": [0, 3], "kind": "rectangle", "size": [32, 18],
                 "move_up": true, "move_down": false, "resize": true}
            ]))
            .unwrap();
            frame(&ctx, &mut editor, size, vec![]);
            open_insert_tab(&ctx, &mut editor, size);
            let (initial, _) = frame(&ctx, &mut editor, size, vec![]);
            find_text(&initial.shapes, title);
            let select = find_text(&initial.shapes, "도형 선택");
            assert!(click(&ctx, &mut editor, size, select).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let second = find_text(&menu.shapes, second_shape);
            assert!(click(&ctx, &mut editor, size, second).is_none());

            let (selected, _) = frame(&ctx, &mut editor, size, vec![]);
            let arrange = find_text(&selected.shapes, "배치");
            let dimensions = find_text(&selected.shapes, "크기");
            let reading_order =
                |a: Pos2, b: Pos2| a.y + 10.0 < b.y || ((a.y - b.y).abs() <= 10.0 && a.x < b.x);
            if format == Format::Word {
                assert!(reading_order(arrange, dimensions));
            } else {
                assert!(reading_order(dimensions, arrange));
            }
            let down = find_text(&selected.shapes, "↓ 문단 아래로");
            assert!(click(&ctx, &mut editor, size, down).is_none());
            let up = find_text(&selected.shapes, "↑ 문단 위로");
            assert!(matches!(click(&ctx, &mut editor, size, up),
                             Some(Command::Page(params)) if params["operation"] == "shape_up"
                                 && params["value"] == json!({"address": [0, 3], "digest": "snapshot"})));
            editor.waiting = false;
            editor.shape_size = [46, 22];
            let (selected, _) = frame(&ctx, &mut editor, size, vec![]);
            let apply = find_text(&selected.shapes, "크기 적용");
            assert!(matches!(click(&ctx, &mut editor, size, apply),
                             Some(Command::Page(params)) if params["operation"] == "shape_size"
                                 && params["value"]["size"] == json!([46, 22])
                                 && params["value"]["address"] == json!([0, 3])));
            editor.waiting = false;
            let (selected, _) = frame(&ctx, &mut editor, size, vec![]);
            let delete = find_text(&selected.shapes, "도형 삭제");
            assert!(matches!(click(&ctx, &mut editor, size, delete),
                             Some(Command::Page(params)) if params["operation"] == "delete_shape"
                                 && params["value"]["address"] == json!([0, 3])));
            editor.waiting = false;
            let undo = Event::Key {
                key: Key::Z,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::COMMAND,
            };
            assert!(matches!(frame(&ctx, &mut editor, size, vec![undo]).1,
                             Some(Command::Page(params)) if params["operation"] == "undo"));
        }
    }

    #[test]
    fn hangul_ribbon_reselects_and_moves_the_exact_inline_shape() {
        let ctx = Context::default();
        let size = vec2(560.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "before-move".into();
        let first = json!({"address":[0,0,0], "character":3, "kind":"rectangle",
                           "size":[12,8], "move_up":true, "move_down":true, "resize":true});
        let mut second = json!({"address":[0,0,1], "character":4, "kind":"rectangle",
                                "size":[12,8], "move_up":true, "move_down":true, "resize":true});
        editor.page_shapes = serde_json::from_value(json!([first, second])).unwrap();
        frame(&ctx, &mut editor, size, vec![]);
        open_insert_tab(&ctx, &mut editor, size);
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let menu = find_text(&display.shapes, "도형 선택");
        assert!(click(&ctx, &mut editor, size, menu).is_none());
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let row = find_text(
            &display.shapes,
            "사각형 · 구역 1 · 문단 1 · 도형 2 · 4번째 글자 뒤 · 12×8 mm",
        );
        assert!(click(&ctx, &mut editor, size, row).is_none());
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let backward = find_text(&display.shapes, "← 한 글자 앞");
        assert!(
            matches!(click(&ctx, &mut editor, size, backward), Some(Command::Page(params))
            if params["operation"] == "shape_up" && params["value"]["address"] == json!([0,0,1]))
        );

        let image =
            std::env::temp_dir().join(format!("gitdoc-inline-shape-{}.png", std::process::id()));
        image::RgbaImage::from_pixel(8, 8, image::Rgba([255; 4]))
            .save(&image)
            .unwrap();
        second["character"] = json!(3);
        second["move_up"] = json!(false);
        let result = editor.update(
            &ctx,
            &json!({
                "page":1, "count":1, "image":image, "edit_digest":"after-move",
                "shapes":[first, second], "shape_selection":[0,0,1], "dirty":true, "undo":true
            }),
        );
        std::fs::remove_file(image).unwrap();
        result.unwrap();
        assert_eq!(editor.selected_shape, Some(1));
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let backward = find_text(&display.shapes, "← 한 글자 앞");
        assert!(click(&ctx, &mut editor, size, backward).is_none());
        editor.shape_size = [22, 10];
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let resize = find_text(&display.shapes, "크기 적용");
        assert!(
            matches!(click(&ctx, &mut editor, size, resize), Some(Command::Page(params))
            if params["operation"] == "shape_size"
                && params["value"] == json!({"address":[0,0,1], "digest":"after-move", "size":[22,10]}))
        );
    }

    #[test]
    fn docx_layout_and_inline_menus_send_native_canvas_requests() {
        let ctx = Context::default();
        let size = vec2(1080.0, 820.0);
        let mut editor = fixture(Format::Word, &ctx);
        editor.extension = "DOCX".into();
        editor.edit_digest = "docx-page".into();
        editor.objects[0].glyph_boxes = vec![(2, [0.20, 0.26, 0.22, 0.28])];
        let target = editor.objects[0].target;
        editor.start_text(target, Some(2));
        editor.text.as_mut().unwrap().rendered_range =
            Some(text::CCursorRange::one(text::CCursor::new(2)));

        assert!(press_control(&ctx, &mut editor, size, "페이지 설정").is_none());
        assert!(press_control(&ctx, &mut editor, size, "방향").is_none());
        assert!(matches!(press_control(&ctx, &mut editor, size, "가로"), Some(Command::Page(params))
            if params["operation"] == "docx_command"
                && params["target"]["id"] == target.id
                && params["value"] == json!({"command":"landscape","digest":"docx-page"})));

        editor.waiting = false;
        assert!(press_control(&ctx, &mut editor, size, "삽입").is_none());
        assert!(press_control(&ctx, &mut editor, size, "나누기").is_none());
        assert!(matches!(press_control(&ctx, &mut editor, size, "페이지 나누기"), Some(Command::Page(params))
            if params["operation"] == "docx_command"
                && params["target"]["id"] == target.id
                && params["selection"] == json!([2, 2])
                && params["value"] == json!({"command":"page_break","digest":"docx-page"})));
        assert!(editor.pending_target.is_none());
    }

    #[test]
    fn hangul_language_font_menu_keeps_the_selected_range() {
        let ctx = Context::default();
        let size = vec2(1000.0, 750.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0].hangul_format = true;
        editor.hangul_language_fonts.insert("latin".into(), vec!["Arial".into()]);
        let target = editor.objects[0].target;
        editor.start_text(target, None);
        let id = crate::presentation::text_id(editor.session, editor.history_page, target);
        let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
        state.cursor.set_char_range(Some(text::CCursorRange::two(
            text::CCursor::new(1),
            text::CCursor::new(3),
        )));
        state.store(&ctx, id);

        assert!(press_control(&ctx, &mut editor, size, "서식").is_none());
        assert_eq!(editor.selection(&ctx), Some([1, 3]));
        assert!(press_control(&ctx, &mut editor, size, "문자별 글꼴").is_none());
        assert!(press_control(&ctx, &mut editor, size, "영문").is_none());
        assert!(matches!(press_control(&ctx, &mut editor, size, "Arial"), Some(Command::Page(params))
            if params["operation"] == "font_language"
                && params["target"]["id"] == editor.objects[0].target.id
                && params["selection"] == json!([1, 3])
                && params["value"] == json!({"language":"latin","face":"Arial"})));
    }

    #[test]
    fn toggle_ribbon_presentation_exposes_off_on_and_mixed_states() {
        use accesskit::Toggled;

        let labels = ["진하게", "기울임", "밑줄", "취소선"];
        let buttons = ["B 진하게", "I 기울임", "U 밑줄", "취소선"];
        let size = vec2(560.0, 700.0);
        for (format, extension) in [
            (Format::Hangul, "HWP"), (Format::Hangul, "HWPX"),
            (Format::Word, "DOCX"), (Format::Word, "DOCM"),
        ] {
            let controls = if format == Format::Hangul { buttons } else { ["B", "I", "U", "S"] };
            for bit in 0..4 {
                for (first, last, state) in [
                    (1, 3, Toggled::True), (3, 5, Toggled::False),
                    (2, 4, Toggled::Mixed), (4, 2, Toggled::Mixed),
                ] {
                    let ctx = Context::default();
                    ctx.enable_accesskit();
                    let mut editor = fixture(format, &ctx);
                    editor.extension = extension.into();
                    editor.objects[0] = Object::read(&json!({
                        "id": 1, "box": [0.1, 0.1, 0.8, 0.2], "text": "가A나B다",
                        "hangul_format": true, "text_marks": [[0, 0], [1, 1 << bit], [3, 0]]
                    })).unwrap();
                    let target = editor.objects[0].target;
                    editor.start_text(target, None);
                    let range = text::CCursorRange::two(text::CCursor::new(first), text::CCursor::new(last));
                    editor.text.as_mut().unwrap().rendered_range = Some(range);
                    let id = crate::presentation::text_id(editor.session, editor.history_page, target);
                    let mut widget = TextEdit::load_state(&ctx, id).unwrap_or_default();
                    widget.cursor.set_char_range(Some(range));
                    widget.store(&ctx, id);

                    frame(&ctx, &mut editor, size, vec![]);
                    let (output, _) = frame(&ctx, &mut editor, size, vec![]);
                    let nodes = output.platform_output.accesskit_update.unwrap().nodes;
                    let node = nodes.iter().find_map(|(_, node)| (node.label() == Some(labels[bit])).then_some(node))
                        .unwrap_or_else(|| panic!("{extension} is missing {}", labels[bit]));
                    assert_eq!(node.toggled(), Some(state));
                    let action = match state {
                        Toggled::True => "해제",
                        Toggled::False => "적용",
                        Toggled::Mixed => "일부 적용 · 선택 전체에 적용",
                    };
                    assert!(node.description().unwrap().contains(action));
                    assert!(!node.is_disabled());
                    let location = find_text(&output.shapes, controls[bit]);
                    assert!(Rect::from_min_size(Pos2::ZERO, size).contains(location));
                    let Some(Command::Page(params)) = click(&ctx, &mut editor, size, location) else {
                        panic!("{extension} did not route {}", controls[bit]);
                    };
                    let enabled = state != Toggled::True;
                    let (start, end) = (first.min(last), first.max(last));
                    if extension == "DOCX" {
                        let mask = 1 << bit;
                        assert_eq!(params["text_edit"]["target"], target.json());
                        assert_eq!(params["text_edit"]["text"], "가A나B다");
                        assert_eq!(params["text_edit"]["marks"],
                            json!([[start, end, mask, if enabled { mask } else { 0 }]]));
                        assert!(editor.waiting);
                        let (pending, command) = frame(&ctx, &mut editor, size, vec![]);
                        assert!(command.is_none());
                        let tree = pending.platform_output.accesskit_update.unwrap();
                        let toggled = tree.nodes.iter()
                            .find(|(_, node)| node.label() == Some(labels[bit]))
                            .and_then(|(_, node)| node.toggled());
                        assert_eq!(toggled, Some(if enabled { Toggled::True } else { Toggled::False }));
                    } else {
                        assert_eq!(params["operation"], super::super::text_marks::OPERATIONS[bit]);
                        assert_eq!(params["value"], enabled);
                        assert_eq!(params["selection"], json!([start, end]));
                    }
                    assert_eq!(editor.text_range(&ctx), Some(range));
                }
            }
        }
    }

    #[test]
    fn hangul_reverse_drag_keeps_accessible_body_focus_and_mixed_marks() {
        let size = vec2(1080.0, 820.0);
        for extension in ["HWP", "HWPX"] {
            let ctx = Context::default();
            ctx.enable_accesskit();
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.extension = extension.into();
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": [0.2, 0.25, 0.8, 0.35], "text": "가A나B다C",
                "hangul_format": true, "native_body": true,
                "hangul_rows": [[0, 0.30, [0.20, 0.22, 0.24, 0.27, 0.29, 0.32, 0.34], 0.03]],
                "text_marks": [[0, 0], [1, 15], [3, 0]],
            })).unwrap();
            let id = crate::presentation::text_id(editor.session, editor.history_page, editor.objects[0].target);
            let body_id = accesskit::NodeId(id.value());
            let texture = editor.image.as_ref().unwrap().id();
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            }).expect("rendered page texture");
            let point = |x| canvas.min + canvas.size() * vec2(x, 0.30);
            let from = point(0.29); // After B
            let to = point(0.24); // After A
            let button = |pos, pressed| Event::PointerButton {
                pos, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
            };

            // Focus the body with a click before dragging, as in the VM.
            for (events, body_selection) in [
                (vec![Event::PointerMoved(from), button(from, true)], None),
                (vec![button(from, false)], Some((4, 4))),
                (vec![], Some((4, 4))),
                (vec![button(from, true)], None),
                (vec![Event::PointerMoved(to)], None),
                (vec![button(to, false)], Some((4, 2))),
            ] {
                let (display, command) = frame(&ctx, &mut editor, size, events);
                assert!(command.is_none());
                let tree = display.platform_output.accesskit_update.unwrap();
                let (_, focused) = tree.nodes.iter().find(|(node_id, _)| *node_id == tree.focus)
                    .unwrap_or_else(|| panic!("{extension}: focus points outside the accessibility tree"));
                if let Some(expected) = body_selection {
                    assert_eq!(tree.focus, body_id, "{extension}: body lost focus");
                    assert_eq!(focused.role(), accesskit::Role::MultilineTextInput);
                    let selection = focused.text_selection().unwrap();
                    assert_eq!((selection.anchor.character_index, selection.focus.character_index), expected);
                }
            }

            let range = editor.text_range(&ctx).unwrap();
            assert_eq!((range.secondary.index, range.primary.index), (4, 2));
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let tree = display.platform_output.accesskit_update.unwrap();
            assert_eq!(tree.focus, body_id);
            for label in ["진하게", "기울임", "밑줄", "취소선"] {
                let node = tree.nodes.iter().find_map(|(_, node)| (node.label() == Some(label)).then_some(node))
                    .unwrap_or_else(|| panic!("{extension}: missing {label}"));
                assert_eq!(node.toggled(), Some(accesskit::Toggled::Mixed));
            }
        }
    }

    #[test]
    fn hangul_strike_click_formats_the_first_inserted_character() {
        let size = vec2(1080.0, 820.0);
        for extension in ["HWP", "HWPX"] {
            for text_before_release in [false, true] {
                let ctx = Context::default();
                let mut editor = fixture(Format::Hangul, &ctx);
                editor.extension = extension.into();
                editor.objects[0] = Object::read(&json!({
                    "id": 1, "box": [0.2, 0.25, 0.8, 0.35], "text": "가A나B다C",
                    "hangul_format": true, "native_body": true,
                    "hangul_rows": [[0, 0.30, [0.20, 0.22, 0.24, 0.27, 0.29, 0.32, 0.34], 0.03]],
                    "text_marks": [[0, 0], [1, 15], [3, 0]],
                })).unwrap();
                let target = editor.objects[0].target;
                editor.start_text(target, Some(2));
                frame(&ctx, &mut editor, size, vec![]);
                let (before, _) = frame(&ctx, &mut editor, size, vec![]);
                assert_eq!(editor.selection(&ctx), Some([2, 2]));
                let strike = find_text(&before.shapes, "취소선");
                let button = |pressed| Event::PointerButton {
                    pos: strike, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
                };
                frame(&ctx, &mut editor, size, vec![Event::PointerMoved(strike), button(true)]);
                let mut events = vec![button(false), Event::Text("9".into())];
                if text_before_release {
                    events.swap(0, 1);
                }

                let (_, command) = frame(&ctx, &mut editor, size, events);
                let Some(Command::Page(request)) = command else { panic!("styled input was not submitted") };
                assert_eq!(request["text_edit"]["text"], "가A9나B다C");
                assert_eq!(request["text_edit"]["marks"], json!([[2, 3, 8, 0]]));
                assert_eq!(request["text_edit"]["hangul_replacement"], json!([2, 2]));
                assert_eq!(request["text_edit"]["hangul_caret"], 3);
                assert!(editor.docx_selection.deferred_input.is_empty());
            }
        }
    }

    #[test]
    fn docx_pdf_draft_keeps_untoggled_decorations_through_input_and_history() {
        let size = vec2(1080.0, 820.0);
        for (source, caret, marks, button, typed, value, override_bit, expected) in [
            ("", 0, json!([[0, 15]]), "B", "q", "q", 1, vec![(true, true, true)]),
            ("A9나", 1, json!([[0, 15], [1, 0], [2, 12]]), "S", "9", "A99나", 8,
                vec![(true, true, true), (true, true, false), (false, false, false), (false, true, true)]),
            ("A9나", 1, json!([[0, 15], [1, 0], [2, 12]]), "I", "9", "A99나", 2,
                vec![(true, true, true), (false, true, true), (false, false, false), (false, true, true)]),
        ] {
            let ctx = Context::default();
            let mut editor = fixture(Format::Word, &ctx);
            editor.extension = "DOCX".into();
            let backdrop = Color32::from_rgb(246, 243, 239);
            editor.pixels = Some(std::sync::Arc::new(ColorImage::filled([16, 16], backdrop)));
            let texture = editor.image.as_ref().unwrap().id();
            // The PDF maps the blank caret to a short row. Its minimum editor
            // height extends into the following paragraph at this font size.
            let (bounds, next_ink) = if source.is_empty() {
                ([0.2, 0.112, 0.8, 0.126], [0.2, 0.130, 0.4, 0.154])
            } else {
                ([0.2, 0.25, 0.8, 0.35], [0.2, 0.347, 0.4, 0.38])
            };
            let blank_rows = source.is_empty().then(|| json!([[0, 0.119, [0.2]]]));
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": bounds, "text": source, "text_marks": marks, "size": 18,
                "blank_caret": source.is_empty(), "word_rows": blank_rows,
            })).unwrap();
            editor.objects.push(Object::read(&json!({
                "id": 2, "text": "가A나B다C", "box": next_ink, "ink": next_ink,
            })).unwrap());
            editor.start_text(editor.objects[0].target, Some(caret));
            frame(&ctx, &mut editor, size, vec![]);
            assert!(press_control(&ctx, &mut editor, size, button).is_none());
            assert!(editor.text_edit().is_none());

            let assert_preview = |output: &FullOutput, phase: &str| {
                let (draft, clip) = output.shapes.iter().find_map(|entry| match &entry.shape {
                    Shape::Text(shape) if shape.galley.job.text == value => Some((shape, entry.clip_rect)),
                    _ => None,
                }).unwrap_or_else(|| panic!("{phase}: expected visible DOCX draft {value:?}"));
                let galley = &draft.galley;
                let rendered: Vec<_> = galley.job.sections.iter().flat_map(|section| {
                    let format = &section.format;
                    assert_ne!(format.color, Color32::TRANSPARENT);
                    let effects = (format.italics, format.underline != Stroke::NONE, format.strikethrough != Stroke::NONE);
                    galley.job.text[section.byte_range.clone()].chars().map(move |_| effects)
                }).collect();
                assert_eq!(rendered, expected);
                assert!(galley.rows.iter().any(|row| {
                    row.visuals.mesh.vertices.len() > row.visuals.glyph_vertex_range.end
                }));
                if source.is_empty() {
                    let row = &galley.rows[0];
                    let first = row.glyphs[0].first_vertex as usize;
                    let vertices = &row.visuals.mesh.vertices[first..first + 4];
                    assert!(vertices[0].pos.x > vertices[2].pos.x, "q must be visibly slanted");

                    let canvas = output.shapes.iter().find_map(|entry| match &entry.shape {
                        Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                        _ => None,
                    }).expect("DOCX page raster");
                    let neighbor = super::super::project(canvas, next_ink);
                    let ink = draft.visual_bounding_rect();
                    assert!(ink.bottom() < neighbor.top(), "{phase}: draft reaches the next paragraph");
                    assert!(clip.top() <= ink.top() && ink.bottom() <= clip.bottom(),
                        "{phase}: the glyph or its decorations are clipped");
                    assert!(!output.shapes.iter().any(|entry| match &entry.shape {
                        Shape::Rect(rect) if rect.fill == backdrop => {
                            rect.rect.intersect(entry.clip_rect).intersects(neighbor)
                        }
                        _ => false,
                    }), "{phase}: draft erase overlaps the next paragraph");
                }
            };
            let (output, command) = frame(&ctx, &mut editor, size, vec![Event::Text(typed.into())]);
            assert!(command.is_none());
            let request = editor.text_edit().unwrap();
            assert_eq!(request["text"], value);
            assert_eq!(request["marks"], json!([[caret, caret + 1, override_bit, 0]]));
            assert_eq!(request["word_replacement"], json!([caret, caret]));
            assert_preview(&output, "input");
            assert_preview(&frame(&ctx, &mut editor, size, vec![]).0, "idle");

            let history = |modifiers| Event::Key {
                key: Key::Z, physical_key: None, pressed: true, repeat: false, modifiers,
            };
            let (undo, command) = frame(&ctx, &mut editor, size, vec![history(Modifiers::COMMAND)]);
            assert!(command.is_none());
            assert!(editor.text_edit().is_none());
            assert_eq!(editor.selection(&ctx), Some([caret, caret]));
            assert!(!undo.shapes.iter().any(|entry| matches!(
                &entry.shape, Shape::Text(shape) if shape.galley.job.text == value
            )), "the undo frame still paints the draft");
            let (redo, command) = frame(&ctx, &mut editor, size, vec![history(Modifiers::COMMAND | Modifiers::SHIFT)]);
            assert!(command.is_none());
            let restored = editor.text_edit().unwrap();
            assert_eq!(restored["text"], value);
            assert_eq!(restored["marks"], request["marks"]);
            assert_eq!(restored["word_replacement"], request["word_replacement"]);
            assert_eq!(editor.selection(&ctx), Some([caret + 1, caret + 1]));
            assert_preview(&redo, "redo");
        }
    }

    #[test]
    fn expanded_word_ribbon_keeps_the_page_quad_and_selected_text_visible() {
        let size = vec2(720.0, 570.0);
        for extension in ["DOCX", "DOCM"] {
            let ctx = Context::default();
            let mut editor = fixture(Format::Word, &ctx);
            editor.extension = extension.into();
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": [0.2, 0.12, 0.8, 0.16], "text": "가A나B다C",
                "glyph_boxes": [[0, [0.20, 0.12, 0.22, 0.16]], [1, [0.22, 0.12, 0.24, 0.16]],
                    [2, [0.24, 0.12, 0.26, 0.16]]],
                "text_marks": [[0, 0], [1, 15], [3, 0]],
            })).unwrap();
            let target = editor.objects[0].target;
            let range = text::CCursorRange::two(text::CCursor::new(2), text::CCursor::new(1));
            editor.start_text(target, None);
            editor.text.as_mut().unwrap().rendered_range = Some(range);
            editor.toolbar_collapsed = true;
            frame(&ctx, &mut editor, size, vec![]);
            assert!(press_control(&ctx, &mut editor, size, "도구 펼치기").is_none());
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.text_range(&ctx), Some(range));

            let texture = editor.image.as_ref().unwrap().id();
            let (page, clip) = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture
                    && mesh.vertices.iter().all(|v| v.color == Color32::WHITE)
                    && mesh.calc_bounds().width() > 200.0 => Some((mesh, entry.clip_rect)),
                _ => None,
            }).expect("page raster behind the selection");
            let page_area = page.calc_bounds();
            let full_page = page_rect(page);
            assert!(clip.contains_rect(page_area));
            assert!(full_page.bottom() > clip.bottom());
            let marker = super::super::project(full_page, [0.20, 0.12, 0.22, 0.16]);
            assert!(page_area.contains_rect(marker), "adjacent text outside the visible raster");
            let selected = output.shapes.iter().find(|entry| super::super::is_selection_highlight(&entry.shape))
                .expect("highlight above the page raster");
            assert!(page_area.contains_rect(selected.clip_rect));
        }
    }

    #[test]
    fn hangul_formatting_tab_routes_a_narrow_toolbar_click_to_the_selected_paragraph() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0].hangul_format = true;
        editor.objects[0].text_marks = vec![(0, 0)];
        let target = editor.objects[0].target;
        editor.start_text(target, None);
        editor.text.as_mut().unwrap().value = "Body revised".into();
        let id = crate::presentation::text_id(editor.session, editor.history_page, target);
        let mut state = TextEdit::load_state(&ctx, id).unwrap_or_default();
        state.cursor.set_char_range(Some(text::CCursorRange::two(
            text::CCursor::new(1),
            text::CCursor::new(3),
        )));
        state.store(&ctx, id);
        frame(&ctx, &mut editor, size, vec![]);
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        let tabs = find_text(&ui.shapes, "서식");
        assert!(click(&ctx, &mut editor, size, tabs).is_none());
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        let bold = find_text(&ui.shapes, "B 진하게");
        assert!(matches!(click(&ctx, &mut editor, size, bold),
            Some(Command::Page(params)) if params["operation"] == "bold"
                && params["target"]["id"] == 1 && params["selection"] == json!([1, 3])
                && params["text_edit"]["text"] == "Body revised"));

        let file =
            std::env::temp_dir().join(format!("gitdoc-format-test-{}.png", std::process::id()));
        image::RgbaImage::new(2, 2).save(&file).unwrap();
        let updated = editor.update(
            &ctx,
            &json!({
                "image": file, "width": 612, "height": 792, "page": 1, "count": 3,
                "objects": [{"id": 1, "box": [0.2, 0.3, 0.8, 0.4], "text": "Body revised",
                             "name": "Body", "hangul_format": true}],
                "hangul_selection": [1, 3]
            }),
        );
        std::fs::remove_file(file).unwrap();
        updated.unwrap();
        assert_eq!(editor.selection(&ctx), Some([1, 3]));
    }

    #[test]
    fn mixed_size_selection_spans_the_tallest_selected_glyph_on_each_line() {
        // 작은 글자, 큰 글자, 작은 글자 / 줄바꿈 / 큰 글자, 작은 글자 (saved mixed sizes).
        let object = Object::read(&json!({
            "id": 1, "box": [0.1, 0.1, 0.9, 0.5], "text": "가나다\n라마", "hangul_format": true,
            "baselines": [[0, 0.1, 0.2], [4, 0.1, 0.4]],
            "glyph_boxes": [[0, [0.10, 0.18, 0.12, 0.20]], [1, [0.12, 0.12, 0.20, 0.21]],
                            [2, [0.20, 0.18, 0.22, 0.20]], [4, [0.10, 0.32, 0.18, 0.41]],
                            [5, [0.18, 0.38, 0.20, 0.40]]]
        })).unwrap();
        for (zoom, scroll) in [(1.0, Vec2::ZERO), (2.5, vec2(-130.0, -480.0))] {
            let canvas = Rect::from_min_size(pos2(40.0, 60.0) + scroll, vec2(600.0, 800.0) * zoom);
            let project = |bounds| super::super::project(canvas, bounds);
            // The whole sentence: every line is as tall as its largest selected glyph.
            assert_eq!(object.rendered_selection_rects(canvas, 0, 6), vec![
                project([0.10, 0.12, 0.22, 0.21]), project([0.10, 0.32, 0.20, 0.41]),
            ]);
            // Only small glyphs are selected: unselected large glyphs do not stretch the line.
            assert_eq!(object.rendered_selection_rects(canvas, 2, 3), vec![project([0.20, 0.18, 0.22, 0.20])]);
            assert_eq!(object.rendered_selection_rects(canvas, 5, 6), vec![project([0.18, 0.38, 0.20, 0.40])]);
            // A partial line keeps the neighbouring glyph outside the horizontal range.
            assert_eq!(object.rendered_selection_rects(canvas, 1, 5), vec![
                project([0.12, 0.12, 0.22, 0.21]), project([0.10, 0.32, 0.18, 0.41]),
            ]);
            // Hit-testing uses the same rendered lines in both drag directions.
            let small = project([0.10, 0.18, 0.12, 0.20]).left_center() - vec2(1.0, 0.0);
            let end = project([0.18, 0.38, 0.20, 0.40]).right_center() + vec2(1.0, 0.0);
            assert_eq!(object.rendered_hit(canvas, small, false).unwrap().1.index, 0);
            assert_eq!(object.rendered_hit(canvas, end, false).unwrap().1.index, 6);
        }
    }

    #[test]
    fn reverse_drag_uses_the_rendered_lines_and_keeps_selection_through_the_color_menu() {
        let ctx = Context::default();
        let size = vec2(850.0, 950.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.zoom = 125.0;
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.25, 0.8, 0.39], "ink": [0.20, 0.25, 0.30, 0.39],
            "text": "한A 글\nB끝", "name": "한A 글", "hangul_format": true,
            "glyph_boxes": [[0,[0.20,0.26,0.22,0.28]],[1,[0.22,0.26,0.24,0.28]],
                [3,[0.26,0.26,0.28,0.28]], [5,[0.20,0.32,0.22,0.34]],
                [6,[0.22,0.32,0.24,0.34]]]
        }))
        .unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let format = find_text(&display.shapes, "서식");
        assert!(click(&ctx, &mut editor, size, format).is_none());
        let canvas_bounds = |display: &FullOutput| {
            display
                .shapes
                .iter()
                .find_map(|shape| match &shape.shape {
                    epaint::Shape::Mesh(mesh) if mesh.texture_id == texture => {
                        Some(mesh.calc_bounds())
                    }
                    _ => None,
                })
                .expect("rendered page texture")
        };
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = canvas_bounds(&display);
        let point = |x, y| canvas.min + canvas.size() * vec2(x, y);
        let start = point(0.237, 0.33);
        let end = point(0.223, 0.27);
        let mouse = |pos, pressed| Event::PointerButton {
            pos,
            pressed,
            button: PointerButton::Primary,
            modifiers: Modifiers::NONE,
        };
        assert!(
            frame(
                &ctx,
                &mut editor,
                size,
                vec![Event::PointerMoved(start), mouse(start, true)]
            )
            .1
            .is_none()
        );
        assert_eq!(editor.selection(&ctx), Some([7, 7]));
        let (dragged, action) = frame(&ctx, &mut editor, size, vec![Event::PointerMoved(end)]);
        assert!(action.is_none());
        assert_eq!(canvas_bounds(&dragged), canvas);
        let (released, action) = frame(&ctx, &mut editor, size, vec![mouse(end, false)]);
        assert!(action.is_none());
        for output in [dragged, released] {
            assert!(output.textures_delta.set.iter().all(|(id, _)| *id != texture));
        }
        assert_eq!(editor.selection(&ctx), Some([1, 7]));
        assert_eq!(editor.image.as_ref().unwrap().id(), texture);
        assert!(!editor.changed());

        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let overlay = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.job.text == "한A 글\nB끝" => Some(&text.galley),
            _ => None,
        }).expect("text overlay after releasing the selection");
        assert!(overlay.rows.iter().all(|row| {
            row.visuals.mesh.vertices[row.visuals.glyph_vertex_range.clone()]
                .iter()
                .all(|vertex| vertex.color.a() == 0)
        }), "selecting existing text must not draw a second set of glyphs");
        // One multiplied page-raster pass per selected line, clipped to the selected glyphs.
        let lines: Vec<_> = display.shapes.iter().filter_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture
                && super::super::is_selection_highlight(&entry.shape) => Some(entry.clip_rect),
            _ => None,
        }).collect();
        let project = |bounds| super::super::project(canvas, bounds);
        let expected = [
            project([0.22, 0.26, 0.28, 0.28]),
            project([0.20, 0.32, 0.24, 0.34]),
        ];
        assert_eq!(lines.len(), 2, "{lines:?}");
        for (clip, rect) in lines.iter().zip(expected) {
            assert!((clip.min - rect.min).length() < 0.01 && (clip.max - rect.max).length() < 0.01,
                    "selection {clip:?} must match the selected glyph bounds {rect:?}");
        }
        let tab = find_text(&display.shapes, "서식");
        assert!(click(&ctx, &mut editor, size, tab).is_none());
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let colors = find_text(&display.shapes, "글자 색");
        assert!(click(&ctx, &mut editor, size, colors).is_none());
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let blue = find_text(&display.shapes, "파랑");
        assert!(
            matches!(click(&ctx, &mut editor, size, blue), Some(Command::Page(params))
            if params["operation"] == "color" && params["value"] == "1852A3"
                && params["selection"] == json!([1,7]) && params["text_edit"].is_null())
        );
    }

    #[test]
    fn docx_font_and_size_menus_send_both_selection_endpoints() {
        for operation in ["font", "size"] {
            let ctx = Context::default();
            let size = vec2(1200.0, 1000.0);
            let mut editor = fixture(Format::Word, &ctx);
            editor.extension = "DOCX".into();
            editor.objects[0].word_order = Some(0);
            editor.objects.push(Object::read(&json!({
                "id": 2, "box": [0.2, 0.4, 0.8, 0.5],
                "text": "Next", "name": "Next", "word_order": 1,
            })).unwrap());
            let first = editor.objects[0].target;
            let second = editor.objects[1].target;
            editor.start_text(first, Some(2));
            editor.docx_selection.span = Some([
                editor.docx_point(second, text::CCursor::new(3)).unwrap(),
                editor.docx_point(first, text::CCursor::new(2)).unwrap(),
            ]);
            let expected = json!([[second.id, 3], [first.id, 2]]);
            let (menu, choice, value) = if operation == "font" {
                editor.font_families = vec!["Arial".into()];
                ("글꼴".to_owned(), "Arial", json!("Arial"))
            } else {
                (editor.current_text_size(&ctx).to_string(), "44", json!(44))
            };
            assert!(press_control(&ctx, &mut editor, size, &menu).is_none());
            let Some(Command::Page(params)) = press_control(&ctx, &mut editor, size, choice) else {
                panic!("expected a DOCX {operation} request");
            };
            assert_eq!(params["operation"], operation);
            assert_eq!(params["value"], value);
            assert_eq!(params["text_span"], expected);
            assert!(params["text_edit"].is_null());
            assert_eq!(editor.docx_selection.payload(), Some(expected));
        }
    }

    #[test]
    #[ignore = "requires a Word renderer and a fresh synthetic DOCVERS_DB"]
    fn native_docx_visible_rows_and_color_menu_use_source_ranges() {
        let db = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let fixture = db.with_extension("docx");
        let status = std::process::Command::new(&python).current_dir(&root).args([
            "-c",
            "import sys; from pathlib import Path; sys.path.insert(0, 'tests'); from test_docx_editor_selection import fixture; Path(sys.argv[1]).write_bytes(fixture())",
        ]).arg(&fixture).status().unwrap();
        assert!(status.success());
        let ctx = Context::default();
        crate::configure(&ctx);
        let bridge = crate::bridge::Bridge::start(root, python, shared, ctx.clone());
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
            let reply = bridge.read.recv_timeout(std::time::Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        call("desktop_review", json!({"enabled": false}));
        let doc = call("register", json!({"file": fixture, "title": "DOCX selection keyboard fixture"}));
        let base = call("detail", json!({"doc": doc, "branch": "main"}))["branch"]["head_id"].clone();
        let opened = call("deck_open", json!({"doc": doc, "branch": "main", "base": base, "number": 1}));
        let mut editor = Editor::new(1, Id::new("real-docx-selection"), Format::Word, "DOCX".into());
        editor.update(&ctx, &opened).unwrap();
        let size = vec2(1200.0, 1000.0);
        let target = |value: &str| opened["objects"].as_array().unwrap().iter()
            .find(|item| item["text"].as_str().is_some_and(|text| text.starts_with(value)))
            .map(|item| Target::read(item).unwrap()).unwrap();
        let arrow = |editor: &mut Editor, key, modifiers| {
            frame(&ctx, editor, size, doc_key(key, modifiers)).1
        };
        let set = |editor: &mut Editor, target: Target, index| {
            editor.select(&ctx, Some(target), false, Some(index));
            editor.docx_selection.x = None;
            frame(&ctx, editor, size, vec![]);
        };

        let wrapped = target("token00");
        set(&mut editor, wrapped, 24);
        assert!(arrow(&mut editor, Key::ArrowDown, Modifiers::SHIFT).is_none());
        let wrapped_range = editor.text_range(&ctx).unwrap();
        assert_eq!(wrapped_range.secondary.index, 24);
        assert!(wrapped_range.primary.index > 48);
        arrow(&mut editor, Key::ArrowUp, Modifiers::SHIFT);
        assert_eq!(editor.selection(&ctx), Some([24, 24]));
        set(&mut editor, wrapped, 236);
        arrow(&mut editor, Key::ArrowDown, Modifiers::NONE);
        assert!(editor.selected == Some(target("tiny")));
        assert_eq!(editor.selection(&ctx), Some([4, 4]));
        arrow(&mut editor, Key::ArrowDown, Modifiers::NONE);
        assert_eq!(editor.text.as_ref().unwrap().value, "");
        arrow(&mut editor, Key::ArrowUp, Modifiers::NONE);
        arrow(&mut editor, Key::ArrowUp, Modifiers::NONE);
        assert!(editor.selected == Some(wrapped));
        assert_eq!(editor.selection(&ctx), Some([236, 236]));

        let left = target("Left 한글");
        set(&mut editor, left, 5);
        arrow(&mut editor, Key::ArrowDown, Modifiers::SHIFT);
        assert!(editor.selected == Some(left));
        assert_eq!(editor.selection(&ctx).unwrap()[0], 5);
        assert!(editor.selection(&ctx).unwrap()[1] > "Left 한글 Alpha".chars().count());
        assert!(editor.docx_selection.span.is_none());
        arrow(&mut editor, Key::ArrowUp, Modifiers::SHIFT);
        assert_eq!(editor.selection(&ctx), Some([5, 5]));
        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㅎ".into()))]);
        arrow(&mut editor, Key::ArrowDown, Modifiers::NONE);
        assert!(editor.selected == Some(left));
        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Disabled)]);

        editor.update(&ctx, &opened).unwrap();
        let right_cell = target("right cell 0");
        set(&mut editor, right_cell, 5);
        arrow(&mut editor, Key::ArrowDown, Modifiers::NONE);
        assert!(editor.selected == Some(target("right cell 1")));
        let Some(Command::Page(params)) = arrow(&mut editor, Key::ArrowDown, Modifiers::SHIFT) else {
            panic!("expected next-page caret request");
        };
        assert_eq!(params["number"], 2);
        editor.update(&ctx, &call("deck_page", params)).unwrap();
        frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.text.as_ref().unwrap().value, "Second page text");
        let Some(Command::Page(params)) = arrow(&mut editor, Key::ArrowUp, Modifiers::NONE) else {
            panic!("expected previous-page caret request");
        };
        assert_eq!(params["number"], 1);
        editor.update(&ctx, &call("deck_page", params)).unwrap();
        let following = target("following paragraph");

        set(&mut editor, left, 5);
        assert!(press_control(&ctx, &mut editor, size, "글자색").is_none());
        assert!(press_control(&ctx, &mut editor, size, "빨강").is_none());
        assert!(editor.error.as_deref().unwrap().contains("먼저 선택"));
        let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
        let texture = editor.image.as_ref().unwrap().id();
        let canvas = screen.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
            _ => None,
        }).unwrap();
        let position = |target, offset| {
            let object = editor.objects.iter().find(|item| item.target == target).unwrap();
            let (_, bounds) = object.glyph_boxes.iter().find(|(index, _)| *index == offset).unwrap();
            let rect = super::super::project(canvas, *bounds);
            pos2(rect.left() + rect.width() * 0.25, rect.center().y)
        };
        let start = position(following, 4);
        let end = position(left, 5);
        let button = |pos, pressed| Event::PointerButton {
            pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
        };
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(start), button(start, true)]);
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(end)]);
        frame(&ctx, &mut editor, size, vec![button(end, false)]);
        let expected = json!([[following.id, 4], [left.id, 5]]);
        assert_eq!(editor.docx_selection.payload(), Some(expected.clone()));
        assert!(press_control(&ctx, &mut editor, size, "글자색").is_none());
        assert_eq!(editor.docx_selection.payload(), Some(expected.clone()));
        let Some(Command::Page(params)) = press_control(&ctx, &mut editor, size, "빨강") else {
            panic!("color choice must reach DOCX backend");
        };
        assert_eq!(params["text_span"], expected);
        let changed = call("deck_page", params);
        assert_eq!(changed["dirty"], true);
        editor.update(&ctx, &changed).unwrap();
        let red_on_left = |result: &Value| {
            result["objects"].as_array().unwrap().iter().find(|object| object["id"] == left.id)
                .unwrap()["fonts"].as_array().unwrap().iter().any(|span| span[3] == json!([206, 43, 56]))
        };
        assert!(red_on_left(&changed));
        frame(&ctx, &mut editor, size, vec![]);
        let primary = super::super::doc_keys::primary(&ctx) | Modifiers::COMMAND;
        for (modifiers, color) in [(primary, false), (primary | Modifiers::SHIFT, true)] {
            let (_, Some(Command::Page(params))) = frame(&ctx, &mut editor, size, doc_key(Key::Z, modifiers)) else {
                panic!("expected keyboard history action");
            };
            let updated = call("deck_page", params);
            assert_eq!(red_on_left(&updated), color);
            editor.update(&ctx, &updated).unwrap();
            frame(&ctx, &mut editor, size, vec![]);
            editor.focus_text(&ctx);
        }
        let saved = call("deck_save", json!({"reason": "Synthetic selection QA", "number": 1}));
        let exported = db.with_extension("reopened.docx");
        call("save", json!({"doc": doc, "version": saved["id"], "path": exported,
                            "format": "docx", "overwrite": false}));
        let reopened = call("register", json!({"file": exported, "title": "Reopened DOCX fixture"}));
        let head = call("detail", json!({"doc": reopened, "branch": "main"}))["branch"]["head_id"].clone();
        let reopened = call("deck_open", json!({"doc": reopened, "branch": "main", "base": head, "number": 1}));
        assert!(red_on_left(&reopened));
        call("deck_close", json!({}));
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires offscreen CGL, the Rust DOCX helper, and a fresh synthetic DOCVERS_DB"]
    fn native_rust_docx_input_drag_and_reopen_without_office() {
        use std::{io::Write, path::PathBuf, time::{Duration, Instant}};

        let db = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let output = db.parent().unwrap();
        let trace_path = PathBuf::from(std::env::var_os("GITDOC_RENDER_TRACE").expect("isolated trace"));
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let python = crate::python(&root, None);
        let fixture = output.join("input.docx");
        assert!(std::process::Command::new(&python).current_dir(&root)
            .arg("tests/test_docx_rust_layout.py").arg(&fixture)
            .env("PYTHONPATH", &root).status().unwrap().success());

        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        let (bridge, worker) = crate::bridge::Bridge::start_worker(
            root.clone(), python.clone(), None, ctx.clone(),
        );
        let reply = |op, params| {
            bridge.send.send(crate::bridge::Message { op, scope: 1, params }).unwrap();
            let mut reply = bridge.read.recv_timeout(Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            let value = reply.result.unwrap_or_else(|error| panic!("{op}: {error}"));
            (value, reply.images.pop().flatten())
        };
        reply("desktop_review", json!({"enabled": false}));
        let (doc, _) = reply("register", json!({"file": fixture, "title": "Synthetic Rust DOCX"}));
        let base = reply("detail", json!({"doc":doc,"branch":"main"})).0["branch"]["head_id"].clone();
        let open = |id| reply("deck_open", json!({"doc":doc,"branch":"main","base":id,"number":1}));
        let activate = |editor: &mut Editor, (page, pixels): (Value, Option<crate::pages::PageImage>)| {
            assert_eq!(page["docx_layout_backend"], "rust", "{}", page["docx_layout_fallback"]);
            editor.update_background(&ctx, &page, pixels).unwrap();
            page
        };
        let size = vec2(1200.0, 960.0);
        let mut editor = Editor::new(1, Id::new("rust-docx"), Format::Word, "DOCX".into());
        let started = Instant::now();
        let initial = activate(&mut editor, open(base));
        let opened_ms = started.elapsed().as_secs_f64() * 1e3;
        let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
        let item = |page: &Value, order| {
            page["objects"].as_array().unwrap().iter()
                .find(|item| item["word_order"] == order).unwrap().clone()
        };
        let paper = |editor: &Editor, screen: &FullOutput| {
            let texture = editor.image.as_ref().unwrap().id();
            screen.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            }).unwrap()
        };
        let (warm, _) = frame(&ctx, &mut editor, size, vec![]);
        raster.submit(&ctx, warm);
        let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = paper(&editor, &screen);
        let before = raster.render(&ctx, screen);
        before.save(output.join("screen-before.png")).unwrap();
        let point = |index: usize| {
            let row = &item(&initial, 1)["word_rows"][0];
            canvas.min + canvas.size() * vec2(row[2][index].as_f64().unwrap() as f32,
                                              row[1].as_f64().unwrap() as f32)
        };
        let button = |pos, pressed| Event::PointerButton {
            pos, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
        };
        for events in [
            vec![Event::PointerMoved(point(3)), button(point(3), true)],
            vec![Event::PointerMoved(point(9))],
            vec![button(point(9), false)],
            vec![],
        ] {
            let (output, _) = frame(&ctx, &mut editor, size, events);
            raster.submit(&ctx, output);
        }
        assert_eq!(editor.selection(&ctx), Some([3, 9]));

        let start = Instant::now();
        let (pending, request) = frame(&ctx, &mut editor, size, vec![Event::Text("Edited".into())]);
        let Some(Command::Page(params)) = request else { panic!("input did not request Rust layout") };
        assert_eq!(params["text_edit"]["text"], "작업 Edited 123");
        bridge.send.send(crate::bridge::Message { op: "deck_page", scope: 1, params }).unwrap();
        let pending_canvas = paper(&editor, &pending);
        let immediate = raster.render(&ctx, pending);
        let mut confirmation = bridge.read.recv_timeout(Duration::from_secs(45)).unwrap();
        assert_eq!(confirmation.op, "deck_page");
        let confirmed = activate(&mut editor, (confirmation.result.unwrap(), confirmation.images.pop().flatten()));
        let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
        let confirmed_canvas = paper(&editor, &screen);
        let after = raster.render(&ctx, screen);
        let confirmed_ms = start.elapsed().as_secs_f64() * 1e3;
        immediate.save(output.join("screen-input.png")).unwrap();
        after.save(output.join("screen-confirmed.png")).unwrap();
        assert_eq!(item(&confirmed, 1)["text"], "작업 Edited 123");
        assert_eq!(editor.selection(&ctx), Some([9, 9]));
        let zone = |order| {
            let bounds = serde_json::from_value(item(&initial, order)["box"].clone()).unwrap();
            pixel_region(super::super::project(canvas, bounds))
        };
        let changed = |a: &image::RgbaImage, b: &image::RgbaImage, region| {
            let [l, t, r, btm] = region;
            (t..btm).flat_map(|y| (l..r).map(move |x| (x, y)))
                .filter(|&(x, y)| a.get_pixel(x, y).0[..3] != b.get_pixel(x, y).0[..3]).count()
        };
        assert_eq!(pending_canvas, canvas);
        assert_eq!(confirmed_canvas, canvas);
        for order in [0, 2] {
            assert_eq!(item(&initial, order)["word_rows"], item(&confirmed, order)["word_rows"]);
            assert_eq!(changed(&before, &immediate, zone(order)), 0);
            assert_eq!(changed(&before, &after, zone(order)), 0);
        }
        let target_pixels = changed(&before, &after, zone(1));
        assert!(target_pixels > 0);

        let (undone, _) = reply("deck_page", json!({"number":1,"operation":"undo"}));
        assert_eq!(undone["edit_digest"], initial["edit_digest"]);
        let redone = activate(&mut editor, reply("deck_page", json!({"number":1,"operation":"redo"})));
        assert_eq!(redone["edit_digest"], confirmed["edit_digest"]);
        let (saved, _) = reply("deck_save", json!({"number":1,"reason":"Synthetic Rust DOCX"}));
        reply("deck_close", json!({}));
        let reopened = activate(&mut editor, open(saved["id"].clone()));
        assert_eq!(reopened["objects"], confirmed["objects"]);
        let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
        let reread = raster.render(&ctx, screen);
        reread.save(output.join("screen-reopened.png")).unwrap();
        assert_eq!(changed(&after, &reread, zone(1)), 0);
        for order in [0, 2] {
            assert_eq!(changed(&before, &reread, zone(order)), 0);
        }
        // Compare only the page pixels, independently of toolbar state.
        let difference = image::RgbaImage::from_fn(after.width(), after.height(), |x, y| {
            let a = before.get_pixel(x, y);
            let b = after.get_pixel(x, y);
            image::Rgba([a[0].abs_diff(b[0]), a[1].abs_diff(b[1]), a[2].abs_diff(b[2]), 255])
        });
        difference.save(output.join("screen-difference.png")).unwrap();
        let target = Target::read(&item(&reopened, 1)).unwrap();
        editor.start_text(target, Some(9));
        for events in [vec![], vec![Event::Ime(ImeEvent::Enabled)], vec![Event::Ime(ImeEvent::Preedit("ㅎ".into()))]] {
            let (output, command) = frame(&ctx, &mut editor, size, events);
            assert!(command.is_none());
            raster.submit(&ctx, output);
        }
        let (ime, command) = frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Commit("한".into()))]);
        raster.submit(&ctx, ime);
        let Some(Command::Page(params)) = command else { panic!("IME commit did not request Rust layout") };
        let ime = activate(&mut editor, reply("deck_page", params));
        assert_eq!(item(&ime, 1)["text"], "작업 Edited한 123");
        reply("deck_close", json!({}));

        let kept_file = output.join("keep-next.docx");
        assert!(std::process::Command::new(&python).current_dir(&root)
            .args(["tests/test_docx_rust_layout.py", "--keep-next"]).arg(&kept_file)
            .env("PYTHONPATH", &root).status().unwrap().success());
        let (kept_doc, _) = reply("register", json!({"file":kept_file,"title":"Synthetic kept pair"}));
        let kept_base = reply("detail", json!({"doc":kept_doc,"branch":"main"})).0["branch"]["head_id"].clone();
        let open_kept = |base, number| reply("deck_open", json!({
            "doc":kept_doc, "branch":"main", "base":base, "number":number,
        }));
        let mut kept_editor = Editor::new(2, Id::new("rust-docx-kept"), Format::Word, "DOCX".into());
        let kept = activate(&mut kept_editor, open_kept(kept_base, 2));
        assert_eq!(kept["count"], 3);
        let kept_target = item(&kept, 4);
        let (screen, _) = frame(&ctx, &mut kept_editor, size, vec![]);
        let bounds = paper(&kept_editor, &screen);
        let row = &kept_target["word_rows"][0];
        let caret = bounds.min + bounds.size() * vec2(
            row[2][7].as_f64().unwrap() as f32, row[1].as_f64().unwrap() as f32,
        );
        assert!(click(&ctx, &mut kept_editor, size, caret).is_none());
        assert_eq!(kept_editor.selection(&ctx), Some([7, 7]));
        let key = |editor: &mut Editor, key, mods| {
            let Some(Command::Page(params)) = frame(&ctx, editor, size, doc_key(key, mods)).1
            else { panic!("{key:?} {mods:?} did not request a DOCX frame") };
            let page = activate(editor, reply("deck_page", params));
            // The focus for a moved paragraph is requested by its first frame.
            frame(&ctx, editor, size, vec![]);
            page
        };
        let reflowed = key(&mut kept_editor, Key::Enter, Modifiers::SHIFT);
        assert_eq!(reflowed["page"], 3);
        assert_eq!(reflowed["count"], 4);
        assert_eq!(item(&reflowed, 4)["text"], "작업 Targ\net 123");
        assert_eq!(kept_editor.selection(&ctx), Some([8, 8]));
        let (screen, _) = frame(&ctx, &mut kept_editor, size, vec![]);
        let reflow_pixels = raster.render(&ctx, screen);
        reflow_pixels.save(output.join("keep-next-reflowed.png")).unwrap();
        assert_eq!(key(&mut kept_editor, Key::Z, Modifiers::COMMAND)["page"], 2);
        assert_eq!(kept_editor.selection(&ctx), Some([7, 7]));
        assert_eq!(key(&mut kept_editor, Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)["page"], 3);
        assert_eq!(kept_editor.selection(&ctx), Some([8, 8]));
        let (kept_saved, _) = reply("deck_save", json!({"number":3,"reason":"Synthetic kept pair"}));
        reply("deck_close", json!({}));
        let kept_reopened = activate(&mut kept_editor, open_kept(kept_saved["id"].clone(), 3));
        assert_eq!(kept_reopened["objects"], reflowed["objects"]);
        assert_eq!(kept_reopened["image"], reflowed["image"]);
        let (screen, _) = frame(&ctx, &mut kept_editor, size, vec![]);
        raster.render(&ctx, screen).save(output.join("keep-next-reopened.png")).unwrap();
        reply("deck_close", json!({}));
        bridge.shutdown();
        drop(bridge);
        worker.join().unwrap();
        assert!(!output.join("soffice.log").exists());
        assert!(!output.join("previews-v2").exists());
        let trace = std::fs::read_to_string(trace_path).unwrap();
        let events: Vec<Value> = trace.lines().map(|line| serde_json::from_str(line).unwrap()).collect();
        assert!(events.iter().any(|event| event["name"] == "docx_rust_layout"));
        assert!(!events.iter().any(|event| event["converter"] == "soffice"));
        let mut log = std::fs::File::create(output.join("offscreen.json")).unwrap();
        writeln!(log, "{}", json!({
            "scope": "native egui/Glow CGL offscreen", "renderer": raster.renderer(),
            "opening_ms": opened_ms, "input_to_confirmed_readback_ms": confirmed_ms,
            "immediate_target_pixels": changed(&before, &immediate, zone(1)),
            "confirmed_target_pixels": target_pixels, "protected_pixels": 0,
            "soffice": 0, "pdf_cache_files": 0,
        })).unwrap();
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires offscreen CGL, LibreOffice and a fresh synthetic DOCVERS_DB"]
    fn native_docx_enter_and_shift_enter_save_and_reopen() {
        use std::{path::PathBuf, process::Command as Process};

        let db = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        println!("Offscreen GitDoc PID: {} · DB: {}", std::process::id(), db.display());
        let artifacts = db.parent().unwrap();
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let fixture = artifacts.join("break-input.docx");
        assert!(Process::new(&python).current_dir(&root).args([
            "-c", "import sys; from pathlib import Path; sys.path.insert(0, 'tests'); from test_docx_commands import break_fixture; Path(sys.argv[1]).write_bytes(break_fixture())",
        ]).arg(&fixture).status().unwrap().success());
        let ctx = Context::default();
        crate::configure(&ctx);
        let bridge = crate::bridge::Bridge::start(root.clone(), python.clone(), shared, ctx.clone());
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
            // Headless LibreOffice can take longer than 45 s to re-render a split.
            let reply = bridge.read.recv_timeout(std::time::Duration::from_secs(120)).unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        call("desktop_review", json!({"enabled": false}));
        let doc = call("register", json!({"file": fixture, "title": "Synthetic DOCX break QA"}));
        let detail = || call("detail", json!({"doc": doc, "branch": "main"}));
        let base = detail()["branch"]["head_id"].clone();
        let open = |version| call("deck_open", json!({"doc":doc, "branch":"main", "base":version, "number":1}));
        let mut page = open(base.clone());
        let mut editor = Editor::new(1, Id::new("docx-breaks"), Format::Word, "DOCX".into());
        editor.update(&ctx, &page).unwrap();
        let size = vec2(1500.0, 1160.0);
        let mut raster = super::super::pixel_qa::Offscreen::new([1500, 1160]);
        let capture = |raster: &mut super::super::pixel_qa::Offscreen, editor: &mut Editor, stage: &str| {
            let (output, _) = frame(&ctx, editor, size, vec![]);
            raster.render(&ctx, output).save(artifacts.join(format!("{stage}.png"))).unwrap();
        };
        let click_text = |editor: &mut Editor, page: &Value, value, offset: usize| {
            // Distinct caret placements must not become a double-click in synthetic time.
            let after_double_click = ctx.input(|input| input.time) + 0.6;
            let (screen, _) = frame_at(&ctx, editor, size, vec![], Some(after_double_click));
            let texture = editor.image.as_ref().unwrap().id();
            let canvas = screen.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            }).unwrap();
            let item = page["objects"].as_array().unwrap().iter().find(|item| item["text"] == value).unwrap();
            let row = &item["word_rows"][0];
            let point = canvas.min + canvas.size() * vec2(
                row[2][offset].as_f64().unwrap() as f32, row[1].as_f64().unwrap() as f32,
            );
            if let Some(Command::Page(params)) = click(&ctx, editor, size, point) {
                editor.update(&ctx, &call("deck_page", params)).unwrap();
            }
            frame(&ctx, editor, size, vec![]);
            assert_eq!(editor.selection(&ctx), Some([offset, offset]), "click on {value}");
        };
        let request = |editor: &mut Editor, command: Option<Command>| {
            let Some(Command::Page(params)) = command else { panic!("expected page command") };
            println!("UI request: {}", params["operation"]);
            let page = call("deck_page", params);
            editor.update(&ctx, &page).unwrap();
            frame(&ctx, editor, size, vec![]);
            page
        };
        let key = |editor: &mut Editor, key, modifiers| {
            let command = frame(&ctx, editor, size, doc_key(key, modifiers)).1;
            request(editor, command)
        };
        let control = |editor: &mut Editor, label| {
            let command = press_control(&ctx, editor, size, label);
            request(editor, command)
        };
        let text = |editor: &Editor| editor.text.as_ref().unwrap().value.clone();
        let primary = Modifiers::COMMAND;

        click_text(&mut editor, &page, "AlphaBravo", 5);
        capture(&mut raster, &mut editor, "body-before");
        page = key(&mut editor, Key::Enter, Modifiers::NONE);
        assert_eq!(text(&editor), "Bravo");
        assert_eq!(editor.selection(&ctx), Some([0, 0]));
        let split_digest = page["edit_digest"].clone();
        key(&mut editor, Key::Z, primary);
        assert_eq!(text(&editor), "AlphaBravo");
        assert_eq!(editor.selection(&ctx), Some([5, 5]));
        assert_eq!(key(&mut editor, Key::Z, primary | Modifiers::SHIFT)["edit_digest"], split_digest);
        assert_eq!(editor.selection(&ctx), Some([0, 0]));
        press_control(&ctx, &mut editor, size, "편집");
        control(&mut editor, "오른쪽");
        assert!(press_control(&ctx, &mut editor, size, "줄 간격").is_none());
        page = control(&mut editor, "2줄");
        capture(&mut raster, &mut editor, "body-split-formatted");

        click_text(&mut editor, &page, "Break here", 5);
        page = key(&mut editor, Key::Enter, Modifiers::SHIFT);
        assert_eq!(text(&editor), "Break\n here");
        assert_eq!(editor.selection(&ctx), Some([6, 6]));

        click_text(&mut editor, &page, "", 0);
        let split_blank = frame(&ctx, &mut editor, size, doc_key(Key::Enter, Modifiers::NONE)).1;
        frame(&ctx, &mut editor, size, vec![Event::Text("New paragraph".into())]);
        page = request(&mut editor, split_blank);
        assert_eq!(text(&editor), "New paragraph");
        click_text(&mut editor, &page, "CellAlphaBravo", 4);
        assert!(editor.inline_cell.is_some());
        page = key(&mut editor, Key::Enter, Modifiers::NONE);
        assert_eq!(text(&editor), "AlphaBravo");
        assert_eq!(editor.selection(&ctx), Some([0, 0]));
        click_text(&mut editor, &page, "AlphaBravo", 5);
        page = key(&mut editor, Key::Enter, Modifiers::SHIFT);
        assert_eq!(text(&editor), "Alpha\nBravo");
        assert_eq!(editor.selection(&ctx), Some([6, 6]));
        let soft_digest = page["edit_digest"].clone();
        key(&mut editor, Key::Z, primary);
        assert_eq!(text(&editor), "AlphaBravo");
        assert_eq!(editor.selection(&ctx), Some([5, 5]));
        assert_eq!(key(&mut editor, Key::Z, primary | Modifiers::SHIFT)["edit_digest"], soft_digest);
        capture(&mut raster, &mut editor, "cell-split-soft");

        // Return delivered as newline text must still split the paragraph.
        click_text(&mut editor, &page, "Note anchor", 4);
        let newline = frame(&ctx, &mut editor, size, vec![Event::Text("\r".into())]).1;
        request(&mut editor, newline);
        assert_eq!(text(&editor), " anchor");
        assert_eq!(editor.selection(&ctx), Some([0, 0]));

        // An IME commit followed by Enter in the same frame keeps the
        // committed text once and splits the paragraph once.
        frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Enabled),
            Event::Ime(ImeEvent::Preedit("ㅎ".into())),
        ]);
        let mut events = vec![Event::Ime(ImeEvent::Commit("한".into()))];
        events.extend(doc_key(Key::Enter, Modifiers::NONE));
        assert!(frame(&ctx, &mut editor, size, events).1.is_none());
        assert_eq!(text(&editor), "한 anchor");
        let ime_break = frame(&ctx, &mut editor, size, vec![]).1;
        request(&mut editor, ime_break);
        assert_eq!(text(&editor), " anchor");
        assert_eq!(editor.selection(&ctx), Some([0, 0]));

        assert!(press_control(&ctx, &mut editor, size, "수정안 저장").is_none());
        let Some(Command::Save(args)) = press_control(&ctx, &mut editor, size, "저장") else {
            panic!("expected save confirmation");
        };
        let saved = call("deck_save", args);
        assert_ne!(saved["id"], base);
        let details = detail();
        assert_eq!(details["branch"]["head_id"], saved["id"]);
        assert!(details["versions"].as_array().unwrap().iter()
            .any(|version| version["id"] == saved["id"] && version["extension"] == "docx"));
        let path = artifacts.join("break-saved.docx");
        call("save", json!({"doc":doc, "version":saved["id"], "path":path, "format":"docx", "overwrite":false}));
        call("deck_close", json!({}));
        page = open(saved["id"].clone());
        assert!(page["objects"].as_array().unwrap().iter().any(|object| object["text"] == "Alpha\nBravo"));
        editor.update(&ctx, &page).unwrap();
        capture(&mut raster, &mut editor, "reopened");
        editor.release_fonts(&ctx);
        call("deck_close", json!({}));
        assert!(Process::new(&python).current_dir(&root).args([
            "-c", "import sys; sys.path.insert(0, 'tests'); from test_docx_commands import verify_saved_breaks; verify_saved_breaks(sys.argv[1])",
        ]).arg(&path).status().unwrap().success());
        let crate::bridge::Bridge { send, read, .. } = bridge;
        drop(send);
        assert!(matches!(
            read.recv_timeout(std::time::Duration::from_secs(5)),
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected)
        ));
    }

    #[test]
    fn table_toolbar_selects_and_deletes_one_table() {
        for (format, menu_name, address) in [
            (Format::Hangul, "기존 표", vec![0, 3, 2]),
            (Format::Word, "문서 표", vec![1]),
        ] {
            let ctx = Context::default();
            let size = vec2(1080.0, 820.0);
            let mut editor = fixture(format, &ctx);
            editor.edit_digest = "snapshot".into();
            editor.page_tables = vec![
                PageTable {
                    address: vec![0],
                    bounds: None,
                    label: String::new(),
                    rows: 2,
                    columns: 3,
                    cells: vec![],
                    editable_grid: false,
                    layout_grid: false,
                    subdivision: false,
                    repeat_header: None,
                    fragment: false,
                },
                PageTable {
                    address: address.clone(),
                    bounds: Some([0.1, 0.4, 0.8, 0.5]),
                    label: String::new(),
                    rows: 4,
                    columns: 2,
                    cells: vec![],
                    editable_grid: false,
                    layout_grid: false,
                    subdivision: false,
                    repeat_header: None,
                    fragment: false,
                },
            ];
            frame(&ctx, &mut editor, size, vec![]);
            let (mut ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let layout = find_text(&ui.shapes, "표 레이아웃");
            assert!(click(&ctx, &mut editor, size, layout).is_none());
            (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let tables = find_text(&ui.shapes, menu_name);
            assert!(click(&ctx, &mut editor, size, tables).is_none());
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let selected = find_text(&menu.shapes, "표 2 · 4행 × 2열");
            assert!(click(&ctx, &mut editor, size, selected).is_none());
            let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
            let delete = find_text(&ui.shapes, "표 전체 삭제");
            assert!(matches!(click(&ctx, &mut editor, size, delete),
                             Some(Command::Page(params)) if params["operation"] == "delete_table"
                                 && params["value"] == json!({"address": address, "digest": "snapshot"})));
        }
    }

    #[test]
    fn hangul_table_fragment_can_toggle_repeating_header() {
        let ctx = Context::default();
        let size = vec2(560.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 1, 2], "rows": 90, "columns": 2,
            "fragment": true, "repeat_header": true
        }])).unwrap();
        editor.selected_table = Some(0);
        frame(&ctx, &mut editor, size, vec![]);
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&ui.shapes, "표 레이아웃")).is_none());
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&ui.shapes, "표 전체 삭제")).is_none());
        assert!(matches!(click(&ctx, &mut editor, size, find_text(&ui.shapes, "제목 줄 반복 끄기")),
            Some(Command::Page(params)) if params["operation"] == "repeat_table_header"
                && params["value"] == json!({"address": [0, 1, 2], "digest": "snapshot", "enabled": false})));
    }

    #[test]
    fn hangul_cell_edit_uses_exact_row_and_column_from_the_narrow_ribbon() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 2, 1], "box": [0.1, 0.44, 0.8, 0.54],
            "rows": 1, "columns": 2, "cells": [
                {"coordinate": [0, 0], "text": "Same", "box": [0.1, 0.44, 0.45, 0.54]},
                {"coordinate": [0, 1], "text": "Same", "box": [0.45, 0.44, 0.8, 0.54]}
            ]
        }]))
        .unwrap();

        frame(&ctx, &mut editor, size, vec![]);
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        let layout = find_text(&output.shapes, "표 레이아웃");
        assert!(click(&ctx, &mut editor, size, layout).is_none());
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "기존 표")
            )
            .is_none()
        );
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "표 1 · 1행 × 2열")
            )
            .is_none()
        );
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "셀 선택")
            )
            .is_none()
        );
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "1행 2열")
            )
            .is_none()
        );
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "셀 내용 편집")
            )
            .is_none()
        );
        assert!(editor.cell_draft.is_some());
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(click(&ctx, &mut editor, size, find_text(&output.shapes, "취소")).is_none());
        assert!(editor.cell_draft.is_none());

        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            click(
                &ctx,
                &mut editor,
                size,
                find_text(&output.shapes, "셀 내용 편집")
            )
            .is_none()
        );
        frame(&ctx, &mut editor, size, vec![]);
        let select_all = Event::Key {
            key: Key::A,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: Modifiers::COMMAND,
        };
        let (output, _) = frame(
            &ctx,
            &mut editor,
            size,
            vec![select_all, Event::Text("새 값".into())],
        );
        assert!(
            matches!(click(&ctx, &mut editor, size, find_text(&output.shapes, "셀에 적용")),
            Some(Command::Page(params)) if params["operation"] == "edit_table_cell"
                && params["value"] == json!({
                    "address": [0, 2, 1], "coordinate": [0, 1], "text": "새 값", "digest": "snapshot"
                }))
        );

        editor.select_table_at(
            Rect::from_min_size(Pos2::ZERO, vec2(100.0, 100.0)),
            Some(pos2(25.0, 50.0)),
            false,
        );
        assert_eq!(editor.selected_cell, Some(0));
        assert!(editor.toolbar_tab == crate::presentation::toolbar::Tab::Table);
    }

    #[test]
    fn paged_cell_click_owns_text_ime_history_and_tab() {
        for (extension, format) in [("DOCX", Format::Word), ("HWP", Format::Hangul), ("HWPX", Format::Hangul)] {
            let ctx = Context::default();
            let size = vec2(1100.0, 850.0);
            let mut editor = fixture(format, &ctx);
            editor.extension = extension.into();
            editor.edit_digest = "snapshot".into();
            let address = if extension == "DOCX" { json!([1]) } else { json!([0, 2, 1]) };
            let first = json!({"address": address, "box": [0.1, 0.43, 0.8, 0.49], "rows": 1, "columns": 2,
                "cells": [
                    {"coordinate":[0,0], "box":[0.1,0.43,0.45,0.49],
                     "inline":{"text":"ABC","rows":[[0,0.46,[0.12,0.135,0.15,0.165]]],
                               "size":11.0,"ink":[0.12,0.45,0.165,0.47]}},
                    {"coordinate":[0,1], "box":[0.45,0.43,0.8,0.49],
                     "inline":{"text":"","rows":[[0,0.46,[0.47]]],"size":11.0}}
                ]});
            editor.page_tables = serde_json::from_value(json!([first])).unwrap();
            frame(&ctx, &mut editor, size, vec![]);
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            let texture = editor.image.as_ref().unwrap().id();
            let canvas = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            }).unwrap();
            let hit = canvas.min + canvas.size() * vec2(0.135, 0.46);
            assert!(click(&ctx, &mut editor, size, hit).is_none());
            frame(&ctx, &mut editor, size, vec![]);
            assert!(editor.inline_cell.is_some());
            assert!(editor.cell_draft.is_none());
            frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Enabled)]);
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowRight, Modifiers::NONE));
            frame(&ctx, &mut editor, size, doc_key(Key::ArrowLeft, Modifiers::NONE));
            assert!(frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::SHIFT)).1.is_none());
            assert!(editor.error.is_some());
            frame(&ctx, &mut editor, size, vec![
                Event::Ime(ImeEvent::Preedit("ㅎ".into())),
            ]);
            frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Commit("한".into())),
                Event::Ime(ImeEvent::Disabled)]);
            let current = |editor: &Editor| editor.inline_cell.as_ref().unwrap().request("snapshot");
            assert_eq!(current(&editor)["text"], "A한BC", "{extension}");
            frame(&ctx, &mut editor, size, doc_key(Key::Z, Modifiers::COMMAND));
            assert_eq!(current(&editor)["text"], "ABC");
            frame(&ctx, &mut editor, size, doc_key(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT));
            assert_eq!(current(&editor)["text"], "A한BC");
            let (_, state) = frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::NONE));
            assert!(matches!(state, Some(Command::Page(params)) if params["operation"] == "edit_inline_cell"
                && params["value"] == json!({"address":address,"coordinate":[0,0],
                    "text":"A한BC","changes":[[1,1,"한"]],"digest":"snapshot"})), "{extension}");
            assert!(editor.next_cell.is_some());
            let next = editor.next_cell.take().unwrap();
            editor.waiting = false;
            editor.focus_inline(next);
            frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(current(&editor)["coordinate"], json!([0,1]));
            frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
            assert_eq!(current(&editor)["text"], "X");
            frame(&ctx, &mut editor, size, doc_key(Key::Backspace, Modifiers::NONE));
            assert_eq!(current(&editor)["text"], "");
            assert!(frame(&ctx, &mut editor, size, doc_key(Key::Tab, Modifiers::SHIFT)).1.is_none());
            assert_eq!(current(&editor)["coordinate"], json!([0,0]));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Enabled),
                Event::Ime(ImeEvent::Preedit("ㅁ".into())), Event::Ime(ImeEvent::Disabled)]);
            assert_eq!(current(&editor)["text"], "ABC");
            frame(&ctx, &mut editor, size, doc_key(Key::Escape, Modifiers::NONE));
            assert!(editor.inline_cell.is_none());
        }
    }

    #[test]
    fn hangul_cell_arrows_right_after_click_keep_the_cell_focused() {
        // Arrows arrive in the frame after the pointer release, before any idle frame.
        for extension in ["HWP", "HWPX"] {
            let ctx = Context::default();
            let size = vec2(1100.0, 850.0);
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.extension = extension.into();
            editor.edit_digest = "snapshot".into();
            editor.page_tables = serde_json::from_value(json!([{
                "address": [0, 2, 1], "box": [0.1, 0.43, 0.8, 0.49], "rows": 1, "columns": 2,
                "cells": [
                    {"coordinate":[0,0], "box":[0.1,0.43,0.45,0.49],
                     "inline":{"text":"셀20","rows":[[0,0.46,[0.12,0.135,0.15,0.165]]],
                               "size":11.0,"ink":[0.12,0.45,0.165,0.47]}},
                    {"coordinate":[0,1], "box":[0.45,0.43,0.8,0.49],
                     "inline":{"text":"","rows":[[0,0.46,[0.47]]],"size":11.0}}
                ]}])).unwrap();
            frame(&ctx, &mut editor, size, vec![]);
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            let texture = editor.image.as_ref().unwrap().id();
            let canvas = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                _ => None,
            }).unwrap();
            let hit = canvas.min + canvas.size() * vec2(0.135, 0.46);
            assert!(click(&ctx, &mut editor, size, hit).is_none());
            let cursor = |editor: &Editor| editor.inline_cell.as_ref().unwrap().selected_range();
            assert_eq!(cursor(&editor), [1, 1], "{extension} click");
            for (key, expected) in [(Key::ArrowRight, 2), (Key::ArrowLeft, 1), (Key::ArrowLeft, 0),
                                    (Key::ArrowRight, 1)] {
                frame(&ctx, &mut editor, size, doc_key(key, Modifiers::NONE));
                assert_eq!(cursor(&editor), [expected, expected], "{extension} {key:?}");
            }
            frame(&ctx, &mut editor, size, vec![Event::Text("가".into())]);
            assert_eq!(editor.inline_cell.as_ref().unwrap().request("snapshot")["text"], "셀가20");
        }
    }

    #[test]
    fn hangul_grid_ribbon_adds_relative_to_cell_and_confirms_removal() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "grid-snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 3, 1], "box": [0.1, 0.44, 0.8, 0.54],
            "rows": 2, "columns": 2, "editable_grid": true, "cells": [
                {"coordinate": [1, 0], "text": "Same", "box": [0.1, 0.49, 0.45, 0.54]},
                {"coordinate": [1, 1], "text": "Same", "box": [0.45, 0.49, 0.8, 0.54]}
            ]
        }]))
        .unwrap();

        let press = |editor: &mut Editor, label| {
            let (output, _) = frame(&ctx, editor, size, vec![]);
            click(&ctx, editor, size, find_text(&output.shapes, label))
        };
        frame(&ctx, &mut editor, size, vec![]);
        for label in [
            "표 레이아웃",
            "기존 표",
            "표 1 · 2행 × 2열",
            "셀 선택",
            "2행 2열",
            "줄/칸 편집",
        ] {
            assert!(press(&mut editor, label).is_none());
        }
        assert!(
            matches!(press(&mut editor, "오른쪽에 칸 추가"), Some(Command::Page(params))
            if params["operation"] == "edit_table_grid" && params["value"] == json!({
                "address": [0, 3, 1], "coordinate": [1, 1], "digest": "grid-snapshot", "change": "col_right"
            }))
        );
        editor.waiting = false;

        for label in ["줄/칸 편집", "줄 지우기", "취소"] {
            assert!(press(&mut editor, label).is_none());
        }
        assert!(editor.grid_removal.is_none());
        assert!(press(&mut editor, "줄/칸 편집").is_none());
        assert!(press(&mut editor, "줄 지우기").is_none());
        assert!(
            matches!(press(&mut editor, "지우기"), Some(Command::Page(params))
            if params["value"] == json!({
                "address": [0, 3, 1], "coordinate": [1, 1], "digest": "grid-snapshot", "change": "row_delete",
                "confirmed": true
            }))
        );
    }

    #[test]
    fn hangul_subdivision_ribbon_sends_counts_for_one_cell() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "subdivision-snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address":[0,2,1], "box":[0.1,0.44,0.8,0.54], "rows":1, "columns":2,
            "subdivision":true, "editable_grid":true,
            "cells":[{"coordinate":[0,0], "text":"A", "box":[0.1,0.44,0.45,0.54]},
                     {"coordinate":[0,1], "text":"B", "box":[0.45,0.44,0.8,0.54]}]
        }]))
        .unwrap();
        let press = |editor: &mut Editor, label| {
            let (output, _) = frame(&ctx, editor, size, vec![]);
            click(&ctx, editor, size, find_text(&output.shapes, label))
        };
        let canvas = Rect::from_min_size(Pos2::ZERO, vec2(100.0, 100.0));
        editor.select_table_at(canvas, Some(pos2(67.0, 50.0)), false);
        frame(&ctx, &mut editor, size, vec![]);
        editor.subdivision_counts = [1, 1];
        assert!(press(&mut editor, "행·열로 나누기").is_none());
        assert!(press(&mut editor, "나누기 적용").is_none());
        editor.subdivision_counts = [3, 2];
        assert!(press(&mut editor, "행·열로 나누기").is_none());
        assert!(
            matches!(press(&mut editor, "나누기 적용"), Some(Command::Page(params))
            if params["operation"] == "edit_table_subdivision" && params["value"] ==
                json!({"address":[0,2,1], "coordinate":[0,1], "digest":"subdivision-snapshot",
                       "rows":3, "columns":2}))
        );
    }

    #[test]
    fn hangul_cell_layout_ribbon_sends_range_alignment_and_dimensions() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "layout-snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address":[0,2,1], "box":[0.1,0.44,0.8,0.54], "rows":1, "columns":2,
            "layout_grid":true, "editable_grid":true,
            "cells":[{"coordinate":[0,0], "text":"A", "layout":true, "box":[0.1,0.44,0.45,0.54]},
                     {"coordinate":[0,1], "text":"B", "layout":true, "box":[0.45,0.44,0.8,0.54]}]
        }]))
        .unwrap();
        let press = |editor: &mut Editor, label| {
            let (output, _) = frame(&ctx, editor, size, vec![]);
            click(&ctx, editor, size, find_text(&output.shapes, label))
        };
        let canvas = Rect::from_min_size(Pos2::ZERO, vec2(100.0, 100.0));
        editor.select_table_at(canvas, Some(pos2(25.0, 50.0)), false);
        editor.select_table_at(canvas, Some(pos2(70.0, 50.0)), true);
        frame(&ctx, &mut editor, size, vec![]);
        for (menu, button, change, value) in [
            ("가로 맞춤", "오른쪽", "horizontal", json!("right")),
            ("세로 맞춤", "아래", "vertical", json!("BOTTOM")),
            ("셀 크기", "너비 적용", "width", json!(25)),
            ("셀 크기", "높이 적용", "height", json!(10)),
            (
                "셀 테두리",
                "테두리 적용",
                "border",
                json!({"side":"all", "style":"solid", "width":"0.3", "color":"#000000"}),
            ),
            ("셀 배경", "배경색 적용", "background", json!("#FCE8AF")),
            ("셀 배경", "배경 없음", "background", json!(null)),
        ] {
            assert!(press(&mut editor, menu).is_none());
            assert!(
                matches!(press(&mut editor, button), Some(Command::Page(params))
                if params["operation"] == "edit_table_layout" && params["value"] ==
                    json!({"address":[0,2,1], "coordinate":[0,0], "end":[0,1],
                           "digest":"layout-snapshot", "change":change, "value":value}))
            );
            editor.waiting = false;
        }
        editor.page_tables[0].layout_grid = false;
        assert!(press(&mut editor, "셀 크기").is_none());
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(!display.shapes.iter().any(|s| matches!(&s.shape,
            Shape::Text(text) if text.galley.job.text == "높이 적용")));
    }

    #[test]
    fn hangul_cell_range_controls_route_merge_and_split_in_a_narrow_ribbon() {
        let ctx = Context::default();
        let size = vec2(560.0, 650.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "span-snapshot".into();
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 2, 1], "box": [0.1, 0.44, 0.8, 0.54],
            "rows": 1, "columns": 2, "editable_grid": true,
            "cells": [ {"coordinate": [0, 0], "text": "same", "box": [0.1, 0.44, 0.45, 0.54]},
                       {"coordinate": [0, 1], "text": "same", "box": [0.45, 0.44, 0.8, 0.54]} ]
        }]))
        .unwrap();
        let press = |editor: &mut Editor, label| {
            let (output, _) = frame(&ctx, editor, size, vec![]);
            click(&ctx, editor, size, find_text(&output.shapes, label))
        };
        frame(&ctx, &mut editor, size, vec![]);
        for label in [
            "표 레이아웃",
            "기존 표",
            "표 1 · 1행 × 2열",
            "셀 선택",
            "1행 1열",
            "범위 끝 선택",
            "1행 2열",
        ] {
            assert!(press(&mut editor, label).is_none());
        }
        assert!(press(&mut editor, "범위 해제").is_none());
        assert!(editor.cell_range_end.is_none());
        let canvas = Rect::from_min_size(Pos2::ZERO, vec2(100.0, 100.0));
        editor.select_table_at(canvas, Some(pos2(25.0, 50.0)), false);
        editor.select_table_at(canvas, Some(pos2(70.0, 50.0)), true);
        let bounds = editor.selected_cell_bounds(canvas).unwrap();
        assert!(bounds.contains(pos2(25.0, 50.0)) && bounds.contains(pos2(70.0, 50.0)));
        assert!(
            matches!(press(&mut editor, "셀 합치기"), Some(Command::Page(params))
            if params["operation"] == "edit_table_span" && params["value"] == json!({
                "address": [0, 2, 1], "coordinate": [0, 0], "end": [0, 1],
                "digest": "span-snapshot", "change": "merge"
            }))
        );

        editor.waiting = false;
        editor.page_tables = serde_json::from_value(json!([{
            "address": [0, 2, 1], "box": [0.1, 0.44, 0.8, 0.54],
            "rows": 1, "columns": 2, "editable_grid": false,
            "cells": [{"coordinate": [0, 0], "text": "", "span": [1, 2], "split": true, "box": [0.1, 0.44, 0.8, 0.54]}]
        }])).unwrap();
        editor.select_table_at(canvas, Some(pos2(70.0, 50.0)), false);
        assert!(
            matches!(press(&mut editor, "병합 셀 나누기"), Some(Command::Page(params))
            if params["operation"] == "edit_table_span" && params["value"] == json!({
                "address": [0, 2, 1], "coordinate": [0, 0], "digest": "span-snapshot", "change": "split"
            }))
        );
    }

    #[cfg(target_os = "macos")]
    fn exercise_actual_toolbar(ctx: &Context, editor: &mut Editor, target: Target) -> (Value, text::CCursorRange) {
        let wide = vec2(1200.0, 920.0);
        let narrow = vec2(560.0, 920.0);
        let hangul = editor.format == Format::Hangul;
        let format_tab = if hangul { "서식" } else { "편집" };
        let insert_tab = if hangul { "입력" } else { "삽입" };
        let table = if editor.format == Format::Slides { "표" } else { "▦ 표" };
        let press = |editor: &mut Editor, size, label| press_control(ctx, editor, size, label);
        let escape = || Event::Key {
            key: Key::Escape, physical_key: None, modifiers: Modifiers::NONE, pressed: true, repeat: false,
        };
        let focused = |editor: &Editor| {
            let id = super::super::text_id(editor.session, editor.history_page, target);
            ctx.memory(|memory| memory.has_focus(id))
        };

        editor.start_text(target, Some(2));
        frame(ctx, editor, wide, vec![]);
        let (display, _) = frame(ctx, editor, wide, vec![]);
        let texture = editor.image.as_ref().unwrap().id();
        let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
            _ => None,
        }).unwrap();
        let object = editor.objects.iter().find(|object| object.target == target).unwrap();
        let point = |index, fraction| {
            let (_, [left, top, right, bottom]) = object.glyph_boxes[index];
            canvas.min + canvas.size() * vec2(left + (right - left) * fraction, (top + bottom) / 2.0)
        };
        let from = point(3, 0.80);
        let to = point(1, 0.20);
        let mouse = |pos, pressed| Event::PointerButton {
            pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
        };
        frame(ctx, editor, wide, vec![Event::PointerMoved(from), mouse(from, true)]);
        frame(ctx, editor, wide, vec![Event::PointerMoved(to)]);
        frame(ctx, editor, wide, vec![mouse(to, false)]);
        let selection = editor.text_range(ctx).unwrap();
        assert_eq!(editor.selection(ctx), Some([1, 4]), "{} reverse drag", editor.extension);
        assert_eq!(selection.primary.index, 1);
        let assert_selection = |editor: &Editor, step| {
            assert_eq!(editor.text_range(ctx), Some(selection), "{} selection", editor.extension);
            assert!(focused(editor), "{} body focus after {step}", editor.extension);
        };

        assert!(press(editor, wide, format_tab).is_none());
        assert_selection(editor, "wide format tab");
        let (screen, _) = frame(ctx, editor, wide, vec![]);
        assert!(!screen.shapes.iter().any(|entry| matches!(&entry.shape, Shape::Text(text)
            if text.galley.job.text == "더보기")));
        assert!(press(editor, narrow, insert_tab).is_none());
        assert_selection(editor, "narrow insertion tab");
        assert!(press(editor, narrow, table).is_none());
        assert_eq!(editor.text_range(ctx), Some(selection));
        assert!(frame(ctx, editor, narrow, vec![escape()]).1.is_none());
        assert_selection(editor, "closing table menu");

        assert!(press(editor, narrow, format_tab).is_none());
        let additional = if hangul { "문단 위 간격" } else { "문단" };
        let has_additional = |output: &FullOutput| output.shapes.iter().any(|entry| {
            matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == additional)
        });
        assert!(!has_additional(&frame(ctx, editor, narrow, vec![]).0));
        assert!(press(editor, narrow, "더보기").is_none());
        assert!(has_additional(&frame(ctx, editor, narrow, vec![]).0));
        assert_selection(editor, "opening overflow");
        assert!(press(editor, narrow, "더보기").is_none());
        assert_selection(editor, "closing overflow");

        assert!(press(editor, narrow, "글꼴").is_none());
        let original = editor.text.as_ref().unwrap().value.clone();
        frame(ctx, editor, narrow, vec![Event::Text("font search only".into())]);
        assert_eq!(editor.font_query, "font search only");
        assert_eq!(editor.text.as_ref().unwrap().value, original);
        frame(ctx, editor, narrow, vec![Event::Key {
            key: Key::Escape, physical_key: None, modifiers: Modifiers::NONE, pressed: false, repeat: false,
        }]);
        assert!(frame(ctx, editor, narrow, vec![escape()]).1.is_none());
        assert_selection(editor, "closing font search");

        assert!(press(editor, narrow, "찾기·바꾸기").is_none());
        assert!(editor.find_replace.field_focused(ctx, editor.session));
        frame(ctx, editor, narrow, vec![Event::Text("search query only".into())]);
        assert_eq!(editor.text.as_ref().unwrap().value, original);
        assert!(press(editor, narrow, "닫기").is_none());
        assert_selection(editor, "closing find and replace");

        let button = if hangul { "B 진하게" } else { "B" };
        let Some(Command::Page(params)) = press(editor, narrow, button) else {
            panic!("{} bold toolbar did not send an edit", editor.extension);
        };
        assert_eq!(params["selection"], json!([1, 4]));
        (params, selection)
    }

    #[cfg(target_os = "macos")]
    fn verify_caret_after_toolbar_action(ctx: &Context, editor: &mut Editor, selection: text::CCursorRange) {
        let narrow = vec2(560.0, 920.0);
        frame(ctx, editor, narrow, vec![]);
        assert_eq!(editor.text_range(ctx), Some(selection));
        let original = editor.text.as_ref().unwrap().value.clone();
        let arrow = Event::Key {
            key: Key::ArrowLeft, physical_key: None, modifiers: Modifiers::NONE, pressed: true, repeat: false,
        };
        frame(ctx, editor, narrow, vec![arrow]);
        let [first, last] = editor.selection(ctx).unwrap();
        assert_eq!(first, last);
        open_insert_tab(ctx, editor, narrow);
        assert!(press_control(ctx, editor, narrow, "편집").is_none());
        assert_eq!(editor.selection(ctx), Some([first, first]));
        frame(ctx, editor, narrow, vec![Event::Text("Q".into())]);
        let mut wanted = original.chars().take(first).collect::<String>();
        wanted.push('Q');
        wanted.extend(original.chars().skip(first));
        assert_eq!(editor.text_edit().unwrap()["text"], wanted);
        eprintln!("{}: wide/narrow toolbar, overflow, menu input, reverse selection, formatting round trip, caret typing passed", editor.extension);
    }

    #[cfg(target_os = "macos")]
    fn type_during_engine_refresh(
        ctx: &Context,
        editor: &mut Editor,
        bridge: &crate::bridge::Bridge,
    ) -> String {
        let size = vec2(560.0, 920.0);
        let face = if editor.format == Format::Hangul { "Apple SD Gothic Neo" } else { "Courier New" };
        let submitted = editor.text.as_ref().unwrap().value.clone();
        let [offset, end] = editor.selection(ctx).unwrap();
        assert_eq!(offset, end);
        assert!(press_control(ctx, editor, size, "글꼴").is_none());
        frame(ctx, editor, size, vec![Event::Text(face[..5].into())]);
        let Some(Command::Page(params)) = press_control(ctx, editor, size, face) else {
            panic!("expected a background font request");
        };
        bridge
            .send
            .send(crate::bridge::Message {
                op: "deck_font_preview",
                scope: 0,
                params: json!({"family":face}),
            })
            .unwrap();
        let start = std::time::Instant::now();
        bridge
            .send
            .send(crate::bridge::Message {
                op: "deck_page",
                scope: 0,
                params,
            })
            .unwrap();
        let preview = bridge.read.recv_timeout(std::time::Duration::from_secs(45)).unwrap();
        assert_eq!(preview.op, "deck_font_preview");
        let fast = start.elapsed();
        editor.show_font_preview(ctx, preview.preview_font.expect("installed font preview"));
        let (display, _) = frame(ctx, editor, size, vec![]);
        assert!(editor.waiting);
        let spans = editor.pending_input.as_ref().unwrap().font.as_ref().unwrap().spans.as_ref().unwrap();
        assert!(spans.iter().any(|span| span.1 == crate::editor_fonts::PREVIEW_ALIAS));
        assert!(display.shapes.iter().any(|entry| match &entry.shape {
            Shape::Text(text) => text.galley.job.text == submitted,
            _ => false,
        }));
        // Hold the bridge reply until input, undo and redo have all run through the native canvas.
        frame(ctx, editor, size, vec![Event::Text("Z".into())]);
        let mut expected = submitted.chars().take(offset).collect::<String>();
        expected.push('Z');
        expected.extend(submitted.chars().skip(offset));
        assert_eq!(editor.text.as_ref().unwrap().value, expected);
        assert!(press_control(ctx, editor, size, "↶ 실행 취소").is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, submitted);
        assert!(press_control(ctx, editor, size, "↷ 다시 실행").is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, expected);
        let reply = bridge
            .read
            .recv_timeout(std::time::Duration::from_secs(45))
            .unwrap();
        assert_eq!(reply.op, "deck_page");
        eprintln!("{} font preview {:?}, page {:?}", editor.extension, fast, start.elapsed());
        editor
            .update_background(
                ctx,
                &reply.result.unwrap(),
                reply.images.into_iter().next().flatten(),
            )
            .unwrap();
        assert_eq!(editor.selection(ctx), Some([offset + 1, offset + 1]));
        assert_eq!(editor.text.as_ref().unwrap().original, submitted);
        assert_eq!(editor.text_edit().unwrap()["text"], expected);
        eprintln!(
            "{}: typing, caret and local undo/redo survived an in-flight render",
            editor.extension
        );
        expected
    }

    #[test]
    fn ime_composition_survives_a_background_style_reply() {
        let ctx = Context::default();
        let size = vec2(980.0, 840.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        let target = editor.objects[0].target;
        editor.start_text(target, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        let _ = editor.request(&ctx, "bold", Value::Null);
        frame(&ctx, &mut editor, size, vec![Event::Ime(ImeEvent::Enabled)]);
        frame(
            &ctx,
            &mut editor,
            size,
            vec![Event::Ime(ImeEvent::Preedit("ㅎ".into()))],
        );
        assert!(editor.text.as_ref().unwrap().history.composing());
        let pixels = ColorImage::filled([2, 2], Color32::WHITE);
        editor
            .update_background(
                &ctx,
                &json!({
                    "page":1, "dirty":true,
                    "objects":[{"id":target.id, "box":[0.2,0.3,0.8,0.4], "text":"Body"}],
                }),
                Some(pixels.into()),
            )
            .unwrap();
        frame(
            &ctx,
            &mut editor,
            size,
            vec![Event::Ime(ImeEvent::Commit("한".into()))],
        );
        assert_eq!(editor.text_edit().unwrap()["text"], "Body한");
        assert!(editor.step_history(&ctx, false).is_none());
        assert!(editor.text_edit().is_none());
    }

    #[test]
    fn failed_paragraph_switch_preserves_both_local_drafts() {
        let ctx = Context::default();
        let size = vec2(980.0, 840.0);
        let mut editor = fixture(Format::Word, &ctx);
        let first = editor.objects[0].target;
        let second = Object::read(&json!({"id":2, "text":"Other", "box":[0.2,0.4,0.8,0.45]})).unwrap();
        let target = second.target;
        editor.objects.push(second);
        editor.start_text(first, Some(4));
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![Event::Text("!".into())]);
        assert!(matches!(editor.select(&ctx, Some(target), false, Some(5)),
            Some(Command::Page(args)) if args["text_edit"]["target"]["id"] == first.id
                && args["text_edit"]["text"] == "Body!"));
        frame(&ctx, &mut editor, size, vec![Event::Text("?".into())]);
        editor.set_error("Test engine failure".into());
        assert_eq!(editor.text_edit().unwrap()["text"], "Other?");
        assert_eq!(editor.failed_paragraph.as_ref().unwrap().value, "Body!");
        assert!(press_control(&ctx, &mut editor, size, "미반영 문단 다시 편집").is_none());
        assert_eq!(editor.text_edit().unwrap()["text"], "Body!");
        assert_eq!(editor.failed_paragraph.as_ref().unwrap().value, "Other?");
        assert!(
            matches!(press_control(&ctx, &mut editor, size, "문단 반영 다시 시도"),
            Some(Command::Page(args)) if args["text_edit"]["target"]["id"] == target.id
                && args["text_edit"]["text"] == "Other?")
        );
    }

    #[cfg(target_os = "macos")]
    fn type_while_switching_word_paragraphs(
        ctx: &Context,
        editor: &mut Editor,
        bridge: &crate::bridge::Bridge,
        saved_first: &str,
    ) -> (String, String) {
        let size = vec2(1100.0, 930.0);
        let target = editor
            .objects
            .iter()
            .find(|item| item.text.as_deref() == Some(saved_first))
            .unwrap()
            .target;
        let second = editor
            .objects
            .iter()
            .find(|item| item.text.as_deref() == Some("ETEFGH"))
            .unwrap()
            .target;
        editor.start_text(target, Some(saved_first.chars().count()));
        frame(ctx, editor, size, vec![]);
        frame(ctx, editor, size, vec![Event::Text("1".into())]);
        let expected_first = format!("{saved_first}1");
        let expected_second = "2ETEFGH".to_owned();
        let (screen, _) = frame(ctx, editor, size, vec![]);
        let texture = editor.image.as_ref().unwrap().id();
        let canvas = screen
            .shapes
            .iter()
            .find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                _ => None,
            })
            .unwrap();
        let object = editor
            .objects
            .iter()
            .find(|item| item.target == second)
            .unwrap();
        let [left, top, right, bottom] = object.glyph_boxes[0].1;
        let point =
            canvas.min + canvas.size() * vec2(left + (right - left) * 0.12, (top + bottom) / 2.0);
        let Some(Command::Page(params)) = click(ctx, editor, size, point) else {
            panic!("switching to the next paragraph did not send a checkpoint");
        };
        assert_eq!(params["text_edit"]["text"], expected_first);
        assert!(editor.text.as_ref().unwrap().target == second);
        bridge
            .send
            .send(crate::bridge::Message {
                op: "deck_page",
                scope: 0,
                params,
            })
            .unwrap();
        frame(ctx, editor, size, vec![Event::Text("2".into())]);
        assert_eq!(editor.text_edit().unwrap()["text"], expected_second);
        let reply = bridge
            .read
            .recv_timeout(std::time::Duration::from_secs(45))
            .unwrap();
        assert_eq!(reply.op, "deck_page");
        editor
            .update_background(
                ctx,
                &reply.result.unwrap(),
                reply.images.into_iter().next().flatten(),
            )
            .unwrap();
        assert_eq!(editor.text_edit().unwrap()["text"], expected_second);
        eprintln!(
            "{}: next paragraph accepts input while the previous paragraph is rendered",
            editor.extension
        );
        (expected_first, expected_second)
    }

    #[cfg(target_os = "macos")]
    fn pixel_region(rect: Rect) -> crate::text_pixel_qa::Region {
        assert!(rect.is_finite() && rect.left() >= 0.0 && rect.top() >= 0.0);
        [
            rect.left().floor() as u32,
            rect.top().floor() as u32,
            rect.right().ceil() as u32,
            rect.bottom().ceil() as u32,
        ]
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn line_end_enter_preserves_protected_widget_rgb() {
        let artifacts = std::env::var_os("DOCVERS_QA_ARTIFACTS");
        let directory = artifacts.as_ref().map_or_else(std::env::temp_dir, std::path::PathBuf::from);
        let original = "기준 A12 English";
        let entered = format!("{original}\n");
        let typed = format!("{entered}Next B34");
        let end = original.chars().count();
        let size = vec2(1200.0, 960.0);
        let row_region = |output: &FullOutput, value: &str, index: usize| {
            let text = output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(shape) if shape.galley.job.text == value => Some(shape),
                _ => None,
            }).expect("editable text shape");
            let row = &text.galley.rows[index];
            pixel_region(row.visuals.mesh_bounds.translate(text.pos.to_vec2() + row.pos.to_vec2()))
        };
        let mut passed = true;
        for (format, label) in [
            (Format::Hangul, "hangul-widget"),
            (Format::Word, "word-widget"),
            (Format::Slides, "slides-widget"),
        ] {
            let ctx = Context::default();
            crate::configure(&ctx);
            super::super::pixel_qa::Offscreen::hide_caret(&ctx);
            let mut editor = fixture(format, &ctx);
            // Seed the draft through typing. An unchanged object intentionally shows
            // the page raster, and the fixture's page texture has no rasterized text.
            editor.objects[0].text = Some(String::new());
            editor.start_text(editor.objects[0].target, Some(0));
            let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            raster.render(&ctx, output);
            let (output, _) = frame(&ctx, &mut editor, size, vec![Event::Text(original.into())]);
            assert_eq!(editor.selection(&ctx), Some([end, end]));
            let protected = row_region(&output, original, 0);
            let before = raster.render(&ctx, output);
            // Shift+Enter keeps the line inside the same paragraph in every format.
            let (output, _) = frame(&ctx, &mut editor, size, vec![Event::Key {
                key: Key::Enter, physical_key: None, pressed: true, repeat: false,
                modifiers: Modifiers::SHIFT,
            }]);
            assert_eq!(editor.text_edit().unwrap()["text"], entered);
            assert_eq!(editor.selection(&ctx), Some([end + 1, end + 1]));
            let after_enter = raster.render(&ctx, output);

            let (output, _) = frame(&ctx, &mut editor, size, vec![Event::Text("Next B34".into())]);
            assert_eq!(editor.text_edit().unwrap()["text"], typed);
            let target = row_region(&output, &typed, 1);
            assert!(target[1] >= protected[3], "{label}: the new line overlaps the protected line");
            let after_typing = raster.render(&ctx, output);
            let check = crate::text_pixel_qa::Checkpoint {
                directory: &directory,
                format: label,
                operation: "line-end-enter",
                stage: "immediate-empty",
                protected,
                target,
            };
            passed &= check.check(&before, &after_enter, false);
            passed &= crate::text_pixel_qa::Checkpoint { stage: "immediate-typed", ..check }
                .check(&before, &after_typing, true);
            for (redo, expected, expected_frame, stage) in [
                (false, entered.as_str(), &after_enter, "undo-typing"),
                (false, original, &before, "undo-enter"),
                (true, entered.as_str(), &after_enter, "redo-enter"),
                (true, typed.as_str(), &after_typing, "redo-typing"),
            ] {
                assert!(editor.can_step_history(redo), "{label}: {stage}");
                assert!(editor.step_history(&ctx, redo).is_none(), "{label}: {stage}");
                let (output, _) = frame(&ctx, &mut editor, size, vec![]);
                assert_eq!(editor.text_edit().unwrap()["text"], expected, "{label}: {stage}");
                passed &= crate::text_pixel_qa::Checkpoint { stage, ..check }
                    .check(expected_frame, &raster.render(&ctx, output), false);
            }
        }
        assert!(passed, "widget RGB regression. Evidence in {}", directory.display());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn other_line_size_preserves_protected_widget_rgb() {
        check_partial_widget_size(false);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn hangul_later_line_size_keeps_the_original_page_raster() {
        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        ctx.style_mut(|style| {
            style.visuals.selection.bg_fill = Color32::TRANSPARENT;
            style.visuals.selection.stroke.color = Color32::BLACK;
        });
        let view = vec2(1200.0, 960.0);
        let artifacts = std::env::var_os("DOCVERS_QA_ARTIFACTS").map(std::path::PathBuf::from);
        let directory = artifacts.clone().unwrap_or_else(std::env::temp_dir);
        let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
        let mut passed = true;
        for (separator, label) in [(" ", "wrapped"), ("\n", "explicit")] {
            for points in [8_u16, 28] {
                let mut editor = fixture(Format::Hangul, &ctx);
                editor.extension = "HWP".into();
                editor.count = 1;
                let value = format!("윗줄 A12{separator}대상 B34 / C56");
                let mut page = ColorImage::filled([1000, 1000], Color32::WHITE);
                for (top, bottom) in [(312, 325), (351, 368)] {
                    for y in top..bottom {
                        for x in 202..295 {
                            page.pixels[y * 1000 + x] = Color32::BLACK;
                        }
                    }
                }
                editor.image = Some(ctx.load_texture("source-page", page, TextureOptions::LINEAR));
                editor.objects[0] = Object::read(&json!({
                    "id": 1, "box": [0.2, 0.3, 0.8, 0.39],
                    "ink": [0.2, 0.31, 0.33, 0.37], "text": value,
                    "hangul_format": true, "size": 12, "fonts": [[0, "", 12, null]],
                    "baselines": [[0, 0.2, 0.324], [7, 0.2, 0.366]],
                    "glyph_boxes": [[0, [0.2, 0.31, 0.3, 0.327]],
                                    [7, [0.2, 0.35, 0.22, 0.37]],
                                    [12, [0.28, 0.35, 0.30, 0.37]]]
                })).unwrap();
                let (frame_before, _) = frame(&ctx, &mut editor, view, vec![]);
                let texture = editor.image.as_ref().unwrap().id();
                let canvas = frame_before.shapes.iter().find_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                    _ => None,
                }).unwrap();
                let projected = |bounds| pixel_region(super::super::project(canvas, bounds));
                let before = raster.render(&ctx, frame_before);
                let destination = |x| canvas.min + canvas.size() * vec2(x, 0.36);
                let button = |pos, pressed| Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                };
                let start = destination(0.202);
                let end = destination(0.298);
                for events in [
                    vec![Event::PointerMoved(start), button(start, true)],
                    vec![Event::PointerMoved(end)],
                    vec![button(end, false)],
                ] {
                    let (output, _) = frame(&ctx, &mut editor, view, events);
                    raster.render(&ctx, output);
                }
                assert_eq!(editor.selection(&ctx), Some([7, 13]));
                let (toolbar, _) = frame(&ctx, &mut editor, view, vec![]);
                raster.render(&ctx, toolbar.clone());
                assert!(click(&ctx, &mut editor, view, find_text(&toolbar.shapes, "글자 크기")).is_none());
                let (menu, _) = frame(&ctx, &mut editor, view, vec![]);
                let choice = find_text(&menu.shapes, &format!("{points} pt"));
                assert!(click(&ctx, &mut editor, view, choice).is_none());
                let (output, _) = frame(&ctx, &mut editor, view, vec![]);
                assert_eq!(editor.text_edit().unwrap()["sizes"], json!([[7, 13, points]]));
                let draft = output.shapes.iter().find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == value => Some(text),
                    _ => None,
                }).unwrap();
                let selected = value.char_indices().nth(7).unwrap().0;
                let selected_size = draft.galley.job.sections.iter()
                    .find(|section| section.byte_range.contains(&selected)).unwrap().format.font_id.size;
                assert!((selected_size - f32::from(points) * canvas.width() / editor.width).abs() < 0.01);
                let check = crate::text_pixel_qa::Checkpoint {
                    directory: &directory,
                    format: "hwp-native",
                    operation: &format!("{label}-{points}pt"),
                    stage: "immediate",
                    protected: projected([0.2, 0.31, 0.30, 0.327]),
                    target: projected([0.2, 0.35, 0.30, 0.37]),
                };
                let after = raster.render(&ctx, output);
                if let Some(artifacts) = &artifacts {
                    before.save(artifacts.join(format!("hwp-native-{label}-{points}pt-source.png"))).unwrap();
                    after.save(artifacts.join(format!("hwp-native-{label}-{points}pt-preview.png"))).unwrap();
                }
                passed &= check.check(&before, &after, true);
                for (redo, stage, expected, changed) in [
                    (false, "undo", &before, false), (true, "redo", &after, true),
                ] {
                    assert!(editor.step_history(&ctx, redo).is_none());
                    let (mut output, _) = frame(&ctx, &mut editor, view, vec![]);
                    // The mapped raster selection uses its own highlight color.
                    output.shapes.retain(|entry| !super::super::is_selection_highlight(&entry.shape));
                    let image = raster.render(&ctx, output);
                    passed &= crate::text_pixel_qa::Checkpoint { stage, ..check }
                        .check(&before, &image, changed);
                    passed &= crate::text_pixel_qa::Checkpoint { stage: "history-equality", ..check }
                        .check(expected, &image, false);
                }
            }
        }
        assert!(passed, "raster changes recorded in {}", directory.display());
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "known regression: resizing a trailing selection moves protected glyphs on the same line"]
    fn same_line_size_preserves_protected_widget_rgb() {
        check_partial_widget_size(true);
    }

    #[cfg(target_os = "macos")]
    fn check_partial_widget_size(same_line: bool) {
        use crate::text_pixel_qa::Checkpoint;

        fn draft_shape<'a>(output: &'a FullOutput, value: &str) -> &'a epaint::TextShape {
            output
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Text(shape) if shape.galley.job.text == value => Some(shape),
                    _ => None,
                })
                .expect("editable text shape")
        }

        let directory = std::env::var_os("DOCVERS_QA_ARTIFACTS")
            .map_or_else(std::env::temp_dir, std::path::PathBuf::from);
        let size = vec2(1200.0, 960.0);
        let reference = "기준 A12";
        let (separator, operation) = if same_line {
            ("     ", "same-line-size")
        } else {
            ("\n", "other-line-size")
        };
        let mut passed = true;
        for (format, label) in [
            (Format::Hangul, "hangul-widget"),
            (Format::Word, "word-widget"),
            (Format::Slides, "slides-widget"),
        ] {
            let value = format!("{reference}{separator}대상 B34");
            let end = value.chars().count();
            let start = end - 3;
            let ctx = Context::default();
            crate::configure(&ctx);
            super::super::pixel_qa::Offscreen::hide_caret(&ctx);
            // The fixture has a white page and the draft paints black text.
            ctx.style_mut(|style| {
                style.visuals.selection.bg_fill = Color32::TRANSPARENT;
                style.visuals.selection.stroke.color = Color32::BLACK;
            });
            let mut editor = fixture(format, &ctx);
            editor.objects[0].text = Some(String::new());
            editor.start_text(editor.objects[0].target, Some(0));
            let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            raster.render(&ctx, output);
            let (output, _) = frame(&ctx, &mut editor, size, vec![Event::Text(value.clone())]);
            raster.render(&ctx, output);
            let left = Event::Key {
                key: Key::ArrowLeft,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::SHIFT,
            };
            let (output, _) = frame(&ctx, &mut editor, size, vec![left; 3]);
            assert_eq!(editor.selection(&ctx), Some([start, end]));

            let ink =
                |output: &FullOutput, row_index: usize, glyph_range: std::ops::Range<usize>| {
                    let text = draft_shape(output, &value);
                    let row = &text.galley.rows[row_index];
                    let bounds = row.visuals.mesh_bounds;
                    let first = &row.glyphs[glyph_range.start];
                    let last = &row.glyphs[glyph_range.end - 1];
                    Rect::from_min_max(
                        pos2(first.pos.x - 1.0, bounds.top()),
                        pos2(last.pos.x + last.advance_width + 1.0, bounds.bottom()),
                    )
                    .translate(text.pos.to_vec2() + row.pos.to_vec2())
                };
            let row = usize::from(!same_line);
            let row_len = if row == 0 {
                end
            } else {
                "대상 B34".chars().count()
            };
            let protected_end = if row == 0 {
                start - 1
            } else {
                reference.chars().count()
            };
            let protected = pixel_region(ink(&output, 0, 0..protected_end));
            let target = pixel_region(ink(&output, row, row_len - 3..row_len));
            let displayed_sizes = |output: &FullOutput| {
                let sections = &draft_shape(output, &value).galley.job.sections;
                value
                    .char_indices()
                    .enumerate()
                    .filter(|(_, (_, ch))| *ch != '\n')
                    .map(|(index, (byte, _))| {
                        let section = sections
                            .iter()
                            .find(|part| part.byte_range.contains(&byte))
                            .unwrap();
                        (index, section.format.font_id.size)
                    })
                    .collect::<Vec<_>>()
            };
            let original_sizes = displayed_sizes(&output);
            let before = raster.render(&ctx, output);
            editor.apply_text_size(&ctx, 28);
            let (output, _) = frame(&ctx, &mut editor, size, vec![]);
            assert_eq!(editor.selection(&ctx), Some([start, end]));
            let draft = editor.text_edit().unwrap();
            assert_eq!(draft["text"], value);
            assert_eq!(draft["sizes"], json!([[start, end, 28]]));
            for ((index, original), (_, edited)) in
                original_sizes.into_iter().zip(displayed_sizes(&output))
            {
                if (start..end).contains(&index) {
                    assert!(
                        edited > original,
                        "{label}: selected glyph {index} did not grow"
                    );
                } else {
                    assert_eq!(edited, original, "{label}: glyph {index} changed size");
                }
            }
            let after = raster.render(&ctx, output);
            let check = Checkpoint {
                directory: &directory,
                format: label,
                operation,
                stage: "immediate",
                protected,
                target,
            };
            passed &= check.check(&before, &after, true);

            for (redo, stage, expected) in [(false, "undo", &before), (true, "redo", &after)] {
                assert!(editor.can_step_history(redo));
                assert!(editor.step_history(&ctx, redo).is_none());
                let (output, _) = frame(&ctx, &mut editor, size, vec![]);
                let size_runs = editor.text_edit().unwrap()["sizes"].clone();
                if redo {
                    assert_eq!(size_runs, json!([[start, end, 28]]));
                } else {
                    assert_eq!(size_runs, json!([]));
                }
                let image = raster.render(&ctx, output);
                passed &= Checkpoint { stage, ..check }.check(expected, &image, false);
                if redo {
                    passed &= Checkpoint {
                        stage: "redo-vs-before",
                        ..check
                    }
                    .check(&before, &image, true);
                }
            }
        }
        assert!(
            passed,
            "partial size widget RGB regression. Evidence in {}",
            directory.display()
        );
    }

    #[cfg(target_os = "macos")]
    fn check_enter_history(
        ctx: &Context,
        editor: &mut Editor,
        size: Vec2,
        raster: &mut super::super::pixel_qa::Offscreen,
        check: crate::text_pixel_qa::Checkpoint<'_>,
        before: &image::RgbaImage,
        entered: &image::RgbaImage,
        engine: Option<&dyn Fn(Value) -> Value>,
    ) -> bool {
        let mut passed = true;
        for (redo, stage, expected) in [(false, "undo", before), (true, "redo", entered)] {
            assert!(editor.can_step_history(redo));
            match (editor.step_history(ctx, redo), engine) {
                (None, None) => {}
                // DOCX breaks are document-engine edits, so their history
                // also round-trips through the engine.
                (Some(Command::Page(params)), Some(engine)) => {
                    editor.update(ctx, &engine(params)).unwrap();
                }
                _ => panic!("{stage}: unexpected Enter history route"),
            }
            let (output, _) = frame(ctx, editor, size, vec![]);
            passed &= crate::text_pixel_qa::Checkpoint { stage, ..check }
                .check(expected, &raster.render(ctx, output), false);
        }
        passed
    }

    #[cfg(target_os = "macos")]
    fn check_rendered_enter(
        ctx: &Context,
        editor: &mut Editor,
        size: Vec2,
        raster: &mut super::super::pixel_qa::Offscreen,
        check: crate::text_pixel_qa::Checkpoint<'_>,
        before: &image::RgbaImage,
        result: &Value,
    ) -> bool {
        editor.update(ctx, result).unwrap();
        let (output, _) = frame(ctx, editor, size, vec![]);
        check.check(before, &raster.render(ctx, output), true)
    }

    fn qa_formats<'a>(supported: &'a [&'a str]) -> impl Iterator<Item = &'a str> {
        let requested = std::env::var("DOCVERS_QA_FORMAT").ok();
        if let Some(format) = &requested {
            assert!(supported.contains(&format.as_str()), "unsupported QA format {format}");
        }
        supported.iter().copied().filter(move |format| {
            requested.as_deref().is_none_or(|requested| *format == requested)
        })
    }

    #[cfg(target_os = "macos")]
    fn reopen_saved_canvas_file(
        call: impl Fn(&'static str, Value) -> Value,
        directory: &std::path::Path,
        extension: &str,
        doc: &Value,
        version: &Value,
    ) -> Value {
        let path = directory.join(format!("reopened-enter.{extension}"));
        call("save", json!({
            "doc": doc, "version": version, "path": path,
            "format": extension, "overwrite": false,
        }));
        assert!(path.is_file(), "missing saved {extension} fixture");
        let imported = call("register", json!({
            "file": path, "title": format!("Reopened Enter QA {extension}"),
        }));
        assert_ne!(&imported, doc);
        let detail = call("detail", json!({"doc": imported, "branch": "main"}));
        call("deck_open", json!({
            "doc": imported, "branch": "main",
            "base": detail["branch"]["head_id"], "number": 1,
        }))
    }

    #[test]
    fn updates_only_changed_page_texels() {
        let before = ColorImage::filled([4, 3], Color32::WHITE);
        assert!(super::super::changed_page_pixels(&before, &before).is_none());
        let mut after = before.clone();
        after.pixels[1] = Color32::RED;
        after.pixels[10] = Color32::BLUE;
        let (origin, patch) = super::super::changed_page_pixels(&before, &after).unwrap();
        assert_eq!(origin, [1, 0]);
        assert_eq!(patch.size, [2, 3]);
        let [red, white, _, _, _, blue] = patch.pixels[..] else {
            panic!("unexpected region size");
        };
        assert_eq!([red, white, blue], [Color32::RED, Color32::WHITE, Color32::BLUE]);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires synthetic styled HWP/HWPX fixtures and a native Hangul worker"]
    fn native_hangul_resident_edits_to_submitted_canvas() {
        use std::{path::PathBuf, time::Duration};

        let output = PathBuf::from(std::env::var_os("DOCVERS_NATIVE_HANGUL_QA_OUTPUT").unwrap());
        let fixtures = PathBuf::from(std::env::var_os("DOCVERS_NATIVE_HANGUL_QA_FIXTURES").unwrap());
        let database = PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
        assert!(database.is_absolute() && !database.exists());
        assert!(std::env::var_os("DOCVERS_NATIVE_HANGUL_WORKER").is_some());
        std::fs::create_dir_all(&output).unwrap();
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let size = vec2(1200.0, 960.0);
        for extension in qa_formats(&["hwp", "hwpx"]) {
            let ctx = Context::default();
            crate::configure(&ctx);
            super::super::pixel_qa::Offscreen::hide_caret(&ctx);
            let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
            let python = crate::python(&root, None);
            let bridge = crate::bridge::Bridge::start(root.clone(), python, None, ctx.clone());
            let call = |op, params| {
                bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
                let reply = bridge.read.recv_timeout(Duration::from_secs(30)).unwrap();
                assert_eq!(reply.op, op);
                (reply.result.unwrap_or_else(|error| panic!("{extension} {op}: {error}")),
                 reply.images.into_iter().next().flatten())
            };
            let name = format!("resident.{extension}");
            let (doc, _) = call("register", json!({"file": fixtures.join(&name), "title": name}));
            call("desktop_review", json!({"enabled":false}));
            let open = |doc: &Value| {
                let (detail, _) = call("detail", json!({"doc":doc,"branch":"main"}));
                call("deck_open", json!({"doc":doc,"branch":"main","base":detail["branch"]["head_id"],"number":1}))
            };
            let (initial, pixels) = open(&doc);
            let mut editor = Editor::new(1, Id::new(&name), Format::Hangul, extension.into());
            let capture = |raster: &mut super::super::pixel_qa::Offscreen, editor: &mut Editor, stage| {
                let (screen, _) = frame(&ctx, editor, size, vec![]);
                let image = raster.render(&ctx, screen);
                image.save(output.join(format!("{extension}-{stage}.png"))).unwrap();
            };
            editor.update_background(&ctx, &initial, pixels).unwrap();
            capture(&mut raster, &mut editor, "initial");
            let target = editor.objects[1].target;
            let neighbor = editor.objects[2].target;
            let original = editor.objects[1].text.clone().unwrap();
            let end = original.chars().count();
            editor.start_text(target, Some(end));
            frame(&ctx, &mut editor, size, vec![]);
            for event in [ImeEvent::Enabled, ImeEvent::Preedit("ㅎ".into()), ImeEvent::Commit("한".into())] {
                frame(&ctx, &mut editor, size, vec![Event::Ime(event)]);
            }
            assert_eq!(editor.text_edit().unwrap()["text"], format!("{original}한"));
            let Some(Command::Page(params)) = editor.select(&ctx, Some(neighbor), false, Some(0))
                else { panic!("{extension}: paragraph switch did not submit input") };
            assert_eq!(params["text_edit"]["text"], format!("{original}한"));
            let apply = |editor: &mut Editor, params, expected: &str, counter, span: [usize; 2]| {
                let (result, pixels) = call("deck_page", params);
                let frame = &result["native_frame"];
                assert_eq!(result[expected], "native-rhwp", "{extension}: {result:?}");
                assert_eq!(frame["calls"]["open"], 1);
                assert_eq!(frame["worker_revision"], counter);
                assert_eq!(frame["revision"], result["edit_digest"]);
                assert_eq!(frame["edit"]["exports"], 0);
                assert_eq!(frame["timings"]["catalogExports"], 0);
                assert_eq!(frame["caret"]["first"], span[0]);
                assert_eq!(frame["caret"]["last"], span[1]);
                assert!(frame["caret"]["rects"].as_array().is_some_and(|rects| !rects.is_empty()));
                editor.update_background(&ctx, &result, pixels).unwrap();
                result
            };
            let typed = apply(&mut editor, params, "text_backend", 2, [end + 1; 2]);
            capture(&mut raster, &mut editor, "typed");
            editor.start_text(target, Some(3));
            frame(&ctx, &mut editor, size, vec![]);
            let right = Event::Key {
                key: Key::ArrowRight, physical_key: None, pressed: true, repeat: false,
                modifiers: Modifiers::SHIFT,
            };
            frame(&ctx, &mut editor, size, vec![right; 3]);
            assert_eq!(editor.selection(&ctx), Some([3, 6]));
            let mut history = vec![initial, typed];
            for (label, option, stage, revision) in [
                ("글자 크기", "28 pt", "size", 3), ("글자 색", "빨강", "color", 4),
            ] {
                assert!(press_control(&ctx, &mut editor, size, label).is_none());
                let Some(Command::Page(params)) = press_control(&ctx, &mut editor, size, option)
                    else { panic!("{extension}: did not issue {stage} request") };
                let original_pixels = editor.pixels.clone();
                let result = apply(&mut editor, params, "format_backend", revision, [3, 6]);
                assert_ne!(editor.pixels, original_pixels);
                assert_eq!(editor.selection(&ctx), Some([3, 6]));
                capture(&mut raster, &mut editor, stage);
                history.push(result);
            }
            let final_pixels = editor.pixels.clone();
            for (label, expected) in history[..3].iter().rev().map(|result| ("↶ 실행 취소", result))
                .chain(history[1..].iter().map(|result| ("↷ 다시 실행", result)))
            {
                let Some(Command::Page(params)) = press_control(&ctx, &mut editor, size, label)
                    else { panic!("{extension}: missing history request for {label}") };
                let (result, pixels) = call("deck_page", params);
                assert_eq!(result["edit_digest"], expected["edit_digest"]);
                editor.update_background(&ctx, &result, pixels).unwrap();
            }
            let previous = history.last().unwrap();
            assert!(press_control(&ctx, &mut editor, size, "수정안 저장").is_none());
            let Some(Command::Save(params)) = press_control(&ctx, &mut editor, size, "저장")
                else { panic!("{extension}: missing save request") };
            let (saved, _) = call("deck_save", params);
            let path = output.join(format!("saved-{name}"));
            call("save", json!({"doc":doc,"version":saved["id"],"path":path,"format":extension,"overwrite":false}));
            let (imported, _) = call("register", json!({"file":path,"title":format!("Reopened {name}")}));
            let (reopened, pixels) = open(&imported);
            assert_eq!(reopened["objects"], previous["objects"]);
            assert_eq!(pixels, final_pixels);
            editor.update_background(&ctx, &reopened, pixels).unwrap();
            capture(&mut raster, &mut editor, "reopened");
            call("deck_close", json!({}));
            eprintln!("{extension}: resident input, size, color, caret, Undo/Redo and reopen passed");
        }
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires four synthetic HWP/HWPX fixtures and a native Hangul worker"]
    fn native_hangul_font_dropdown_to_submitted_canvas() {
        use std::{io::Write, path::PathBuf, time::{Duration, Instant}};

        let output = PathBuf::from(std::env::var_os("DOCVERS_NATIVE_HANGUL_QA_OUTPUT").unwrap());
        let fixtures = PathBuf::from(std::env::var_os("DOCVERS_NATIVE_HANGUL_QA_FIXTURES").unwrap());
        let database = PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
        assert!(database.is_absolute() && !database.exists());
        assert!(std::env::var_os("DOCVERS_NATIVE_HANGUL_WORKER").is_some());
        std::fs::create_dir_all(&output).unwrap();
        let mut log = std::fs::File::create(output.join("frames.jsonl")).unwrap();
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let size = vec2(1200.0, 960.0);
        let faces = ["Apple SD Gothic Neo", "Arial", "Times New Roman"];
        let mut overall = true;
        let mut samples: std::collections::BTreeMap<_, Vec<f64>> = Default::default();
        for (stem, number, fixture_identity, span) in [
            // Include Latin glyphs so Arial and Times New Roman each have visible ink.
            ("single", 1, 1, [3, 14]),
            ("table-shape", 2, 5, [3, 14]),
        ] {
            for extension in qa_formats(&["hwp", "hwpx"]) {
                let name = format!("{stem}.{extension}");
                let ctx = Context::default();
                ctx.enable_accesskit();
                crate::configure(&ctx);
                super::super::pixel_qa::Offscreen::hide_caret(&ctx);
                let python = crate::python(&root, None);
                let bridge = crate::bridge::Bridge::start(root.clone(), python, None, ctx.clone());
                let reply = |op, params| {
                    bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
                    let reply = bridge.read.recv_timeout(Duration::from_secs(30)).unwrap();
                    assert_eq!(reply.op, op);
                    reply
                };
                let call = |op, params| reply(op, params).result.unwrap();
                let doc = call("register", json!({"file": fixtures.join(&name), "title": name}));
                let detail = call("detail", json!({"doc":doc, "branch":"main"}));
                let mut open = reply("deck_open", json!({
                    "doc": doc, "branch": "main", "base": detail["branch"]["head_id"], "number": number
                }));
                let mut initial = open.result.unwrap();
                let objects = initial["objects"].as_array().unwrap();
                let eligible = |item: &&Value| {
                    item["hangul_format"] == true
                        && item["text"].as_str().is_some_and(|text| text.chars().count() >= span[1])
                };
                let identity = objects.iter().filter(eligible)
                    .find(|item| item["id"] == fixture_identity)
                    .or_else(|| objects.iter().find(eligible))
                    .and_then(|item| item["id"].as_u64())
                    .expect("synthetic fixture has no formattable body range on the selected page");
                let mut editor = Editor::new(number, Id::new(&name), Format::Hangul, extension.into());
                let target = Target::read(&json!({"id":identity})).unwrap();
                initial["selected"] = target.json();
                initial["hangul_selection"] = json!(span);
                editor.update_background(&ctx, &initial, open.images.pop().flatten()).unwrap();
                assert!(initial["native_frame"].is_object(), "{name} open fell back: {}", initial["native_fallback"]);
                let get_item = |value: &Value| {
                    value["objects"].as_array().unwrap().iter()
                        .find(|item| item["id"] == identity).unwrap().clone()
                };
                let face_at = |item: &Value, offset| {
                    item["font_names"].as_array().unwrap().iter().rev()
                        .find(|pair| pair[0].as_u64().unwrap() <= offset)
                        .unwrap()[1].as_str().unwrap().to_owned()
                };
                let initial_item = get_item(&initial);
                let text = initial_item["text"].as_str().unwrap();
                let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
                let renderer = raster.renderer();
                let texture_geometry = |editor: &Editor, output: &FullOutput| {
                    let id = editor.image.as_ref().unwrap().id();
                    output.shapes.iter().find_map(|entry| match &entry.shape {
                        Shape::Mesh(mesh) if mesh.texture_id == id => Some((mesh.calc_bounds(), entry.clip_rect)),
                        _ => None,
                    }).expect("drawn page texture")
                };
                let paragraph_ink = |editor: &Editor, canvas| {
                    let object = editor.objects.iter().find(|item| item.target == target).unwrap();
                    super::super::project(canvas, object.ink.unwrap_or(object.bounds))
                };
                let region = |editor: &Editor, canvas, offsets: std::ops::Range<usize>| {
                    editor.objects.iter().find(|item| item.target == target).unwrap().glyph_boxes.iter()
                        .filter(|(index, _)| offsets.contains(index))
                        .fold(Rect::NOTHING, |r, (_, bounds)| r.union(super::super::project(canvas, *bounds)))
                };
                let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
                raster.render(&ctx, screen);
                let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
                let (mut canvas, mut clip) = texture_geometry(&editor, &screen);
                let mut selection = region(&editor, canvas, span[0]..span[1]);
                let mut paragraph = paragraph_ink(&editor, canvas);
                let mut before = raster.render(&ctx, screen);
                before.save(output.join(format!("{name}-before.png"))).unwrap();
                let mut previous = initial.clone();
                let mut undo_digest = Value::Null;

                for (iteration, family) in faces.into_iter().cycle().take(15).enumerate() {
                    let activate = |screen: &FullOutput, label: &str| {
                        let nodes = &screen.platform_output.accesskit_update.as_ref().unwrap().nodes;
                        let (target, _) = nodes.iter()
                            .find(|(_, node)| node.label() == Some(label)
                                  && node.supports_action(accesskit::Action::Click))
                            .unwrap_or_else(|| panic!("missing clickable {label} for {name}"));
                        Event::AccessKitActionRequest(accesskit::ActionRequest {
                            action: accesskit::Action::Click, target: *target, data: None,
                        })
                    };
                    let (main, _) = frame(&ctx, &mut editor, size, vec![]);
                    let open_picker = activate(&main, "글꼴");
                    raster.submit(&ctx, main);
                    let (opened, command) = frame(&ctx, &mut editor, size, vec![open_picker]);
                    assert!(command.is_none());
                    raster.submit(&ctx, opened);
                    let search = match family {
                        "Apple SD Gothic Neo" => "gothic",
                        _ => family,
                    };
                    let (searched, _) = frame(&ctx, &mut editor, size, vec![Event::Text(search.into())]);
                    raster.submit(&ctx, searched);
                    let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
                    let choose_font = activate(&menu, family);
                    raster.submit(&ctx, menu);
                    let (clicked, command) = frame(&ctx, &mut editor, size, vec![choose_font]);
                    let Some(Command::Page(params)) = command
                    else { panic!("{name} font picker issued no edit for {family}: {:?}", editor.error) };
                    let started = editor.font_picker_started.take().unwrap();
                    assert_eq!(params["selection"], json!(span));
                    assert_eq!(params["font_revision"], previous["edit_digest"]);
                    assert!(params["text_edit"].is_null());
                    assert!(!editor.needs_font_preview());
                    bridge.send.send(crate::bridge::Message { op: "deck_page", scope: 0, params }).unwrap();
                    let pending_frame = raster.submit(&ctx, clicked);
                    let mut changed = bridge.read.recv_timeout(Duration::from_secs(30)).unwrap();
                    assert_eq!(changed.op, "deck_page");
                    let returned = Instant::now();
                    let result = changed.result.unwrap();
                    let previous_pixels = editor.pixels.as_ref().unwrap().clone();
                    editor.update_background(&ctx, &result, changed.images.pop().flatten()).unwrap();
                    let source_pixels_changed = previous_pixels != *editor.pixels.as_ref().unwrap();
                    let updated = Instant::now();
                    let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
                    let canvas_built = Instant::now();
                    let (next_canvas, next_clip) = texture_geometry(&editor, &screen);
                    let next_selection = region(&editor, next_canvas, span[0]..span[1]);
                    let next_paragraph = paragraph_ink(&editor, next_canvas);
                    let (after, submitted) = raster.render_with_submission(&ctx, screen);
                    let read = Instant::now();
                    let ink = selection.union(next_selection);
                    let visible = Rect::from_min_size(Pos2::ZERO, size);
                    let compare = |rect: Rect| {
                        let [left, top, right, bottom] = pixel_region(rect.intersect(visible));
                        (top..bottom).flat_map(|y| (left..right).map(move |x| (x, y)))
                            .filter(|&(x, y)| before.get_pixel(x, y) != after.get_pixel(x, y)).count()
                    };
                    let selected_pixels = compare(ink);
                    let allowed = paragraph.union(next_paragraph).union(ink).expand(4.0);
                    let [left, top, right, bottom] = pixel_region(
                        canvas.intersect(next_canvas).intersect(clip).intersect(next_clip).intersect(visible),
                    );
                    let protected_pixels = (top..bottom)
                        .flat_map(|y| (left..right).map(move |x| (x, y)))
                        .filter(|&(x, y)| !allowed.contains(pos2(x as f32 + 0.5, y as f32 + 0.5)))
                        .filter(|&(x, y)| before.get_pixel(x, y) != after.get_pixel(x, y))
                        .count();
                    let item = get_item(&result);
                    let selected_style = (span[0]..span[1]).all(|i| face_at(&item, i as u64) == family);
                    let outside_style = (0..text.chars().count()).filter(|i| !(span[0]..span[1]).contains(i))
                        .all(|i| face_at(&item, i as u64) == face_at(&initial_item, i as u64));
                    let backend_ok = result["font_backend"] == "native-rhwp"
                        && result["native_frame"].is_object() && result["native_fallback"].is_null()
                        && result["native_frame"]["tree_builds"] == 1;
                    let span_ok = editor.selection(&ctx) == Some(span);
                    let page_ok = result["page"] == number && result["count"] == initial["count"]
                        && item["text"] == initial_item["text"];
                    let revision_ok = result["edit_digest"] != previous["edit_digest"]
                        && result["edit_digest"] == editor.edit_digest;
                    let baselines_ok = item["baselines"].as_array().is_some_and(|marks| {
                        marks.len() == initial_item["baselines"].as_array().map_or(0, Vec::len)
                            && !marks.is_empty()
                    });
                    let structure_ok = result["tables"] == initial["tables"] && result["shapes"] == initial["shapes"];
                    let ms = |last: Instant| (last - started).as_secs_f64() * 1000.0;
                    let submitted_ms = ms(submitted.flushed);
                    let passed = submitted_ms <= 500.0;
                    samples.entry(extension).or_default().push(submitted_ms);
                    let exports = &result["native_frame"]["edit"]["exports"];
                    let catalog_exports = &result["native_frame"]["timings"]["catalogExports"];
                    let correct = source_pixels_changed && selected_pixels > 0 && selected_style && outside_style && backend_ok
                        && span_ok && page_ok && revision_ok && structure_ok && baselines_ok
                        && protected_pixels == 0 && *exports == 0 && *catalog_exports == 0;
                    let after_name = format!("{name}-after-{iteration}.png");
                    writeln!(log, "{}", json!({
                        "file":name, "iteration":iteration, "font":family, "page":number, "selection":span,
                        "revision":result["edit_digest"], "backend":"macOS production egui Glow / CGL offscreen",
                        "gl_renderer":renderer,
                        "hardware_accelerated":raster.accelerated(),
                        "worker_timings":result["native_frame"]["timings"],
                        "worker_edit":result["native_frame"]["edit"],
                        "fallback":result["native_fallback"], "native_frame":backend_ok,
                        "pending_frame_submitted_ms":ms(pending_frame.flushed),
                        "bridge_ms":ms(returned),
                        "texture_ms":ms(updated), "canvas_ms":ms(canvas_built),
                        "tessellated_ms":ms(submitted.tessellated), "painted_ms":ms(submitted.painted),
                        "submitted_ms":submitted_ms, "readback_ms":ms(read),
                        "selected_pixel_delta":selected_pixels, "source_pixels_changed":source_pixels_changed,
                        "protected_pixel_delta":protected_pixels, "baselines_ok":baselines_ok,
                        "selected_font_ok":selected_style,
                        "outside_font_ok":outside_style, "selection_ok":span_ok, "page_ok":page_ok,
                        "canvas_same_bounds":canvas == next_canvas,
                        "revision_ok":revision_ok, "structure_ok":structure_ok, "pass_500ms":passed,
                        "readback_pass_500ms":ms(read) <= 500.0,
                        "correct":correct, "image":after_name,
                    })).unwrap();
                    after.save(output.join(after_name)).unwrap();
                    overall &= correct;
                    undo_digest = previous["edit_digest"].clone();
                    previous = result;
                    before = after;
                    canvas = next_canvas;
                    clip = next_clip;
                    selection = next_selection;
                    paragraph = next_paragraph;
                }

                let offset = text.chars().count();
                let type_with_ime = |editor: &mut Editor| {
                    editor.start_text(target, Some(offset));
                    frame(&ctx, editor, size, vec![]);
                    for event in [
                        ImeEvent::Enabled,
                        ImeEvent::Preedit("ㅎ".into()),
                        ImeEvent::Commit("한".into()),
                    ] {
                        frame(&ctx, editor, size, vec![Event::Ime(event)]);
                    }
                };
                type_with_ime(&mut editor);
                let ime_ok = editor.text_edit().is_some_and(|edit| edit["text"] == format!("{text}한"))
                    && editor.selection(&ctx) == Some([offset + 1, offset + 1]);
                let local_undo_ok = editor.step_history(&ctx, false).is_none()
                    && editor.text_edit().is_none();

                let stale = reply("deck_page", json!({
                    "number":number, "operation":"font", "target":target.json(),
                    "value":faces[0], "selection":span, "font_revision":initial["edit_digest"],
                }));
                let stale_rejected = stale.result.is_err() && stale.images.is_empty()
                    && call("deck_page", json!({"number":number}))["edit_digest"] == previous["edit_digest"];
                let undo = call("deck_page", json!({"number":number,"operation":"undo"}));
                let redo = call("deck_page", json!({"number":number,"operation":"redo"}));
                let undo_ok = undo["edit_digest"] == undo_digest && undo["native_frame"].is_object();
                let redo_ok = redo["edit_digest"] == previous["edit_digest"] && redo["native_frame"].is_object();
                let committed = call("deck_save", json!({"number":number,"reason":"Synthetic native Hangul font QA"}));
                let saved = output.join(format!("saved-{name}"));
                call("save", json!({"doc":doc,"version":committed["id"],"path":saved,
                                    "format":extension,"overwrite":false}));
                let imported = call("register", json!({"file":saved,"title":format!("Reopened {name}")}));
                let detail = call("detail", json!({"doc":imported,"branch":"main"}));
                let mut reopened = reply("deck_open", json!({
                    "doc":imported,"branch":"main","base":detail["branch"]["head_id"],"number":number
                }));
                let reopened_result = reopened.result.unwrap();
                let reopened_item = get_item(&reopened_result);
                let previous_item = get_item(&previous);
                let reopened_pixels = reopened.images.pop().flatten();
                let reopened_pixels_ok = reopened_pixels == editor.pixels;
                let reopen_ok = reopened_item["text"] == previous_item["text"]
                    && reopened_item["font_names"] == previous_item["font_names"]
                    && reopened_item["glyph_boxes"] == previous_item["glyph_boxes"]
                    && reopened_item["baselines"] == previous_item["baselines"]
                    && reopened_pixels_ok;
                editor.update_background(&ctx, &reopened_result, reopened_pixels).unwrap();
                let (before_scroll, _) = frame(&ctx, &mut editor, size, vec![]);
                let (paper, viewport) = texture_geometry(&editor, &before_scroll);
                let wheel = |delta| Event::MouseWheel {
                    unit: MouseWheelUnit::Point,
                    delta: vec2(0.0, delta),
                    modifiers: Modifiers::NONE,
                };
                frame(&ctx, &mut editor, size, vec![
                    Event::PointerMoved(paper.intersect(viewport).center()),
                    wheel(-180.0),
                ]);
                let scroll_ok = (0..8).any(|_| {
                    let (screen, _) = frame(&ctx, &mut editor, size, vec![]);
                    texture_geometry(&editor, &screen).0.top() < paper.top() - 1.0
                        && editor.edit_digest == reopened_result["edit_digest"]
                });
                frame(&ctx, &mut editor, size, vec![wheel(180.0)]);
                type_with_ime(&mut editor);
                assert!(press_control(&ctx, &mut editor, size, "수정안 저장").is_none());
                let Some(Command::Save(params)) = press_control(&ctx, &mut editor, size, "저장") else {
                    panic!("{name} did not issue a save from the editor dialog");
                };
                let expected_text = format!("{text}한");
                assert_eq!(params["text_edit"]["text"], expected_text);
                let persisted = reply("deck_save", params).result.and_then(|version| {
                    let path = output.join(format!("saved-ime-{name}"));
                    call("save", json!({"doc":imported,"version":version["id"],"path":path,
                                        "format":extension,"overwrite":false}));
                    let doc = call("register", json!({"file":path,"title":format!("Reopened IME {name}")}));
                    let detail = call("detail", json!({"doc":doc,"branch":"main"}));
                    reply("deck_open", json!({
                        "doc":doc,"branch":"main","base":detail["branch"]["head_id"],"number":number
                    })).result.map(|result| get_item(&result)["text"] == expected_text)
                });
                let ime_persisted = persisted == Ok(true);
                call("deck_close", json!({}));
                writeln!(log, "{}", json!({
                    "file": name, "undo_ok": undo_ok, "redo_ok": redo_ok,
                    "reopened_ok": reopen_ok, "reopened_pixels_ok": reopened_pixels_ok,
                    "ime_next_input_ok": ime_ok, "ime_local_undo_ok": local_undo_ok,
                    "stale_font_request_rejected": stale_rejected,
                    "scroll_ok": scroll_ok, "ime_persisted": ime_persisted,
                    "ime_save_error": persisted.err(),
                })).unwrap();
                overall &= undo_ok && redo_ok && reopen_ok && ime_ok && local_undo_ok && stale_rejected
                    && scroll_ok && ime_persisted;
            }
        }
        for (format, times) in &mut samples {
            times.sort_by(f64::total_cmp);
            let count = times.len();
            let p50 = (times[(count - 1) / 2] + times[count / 2]) / 2.0;
            let p95 = times[(count * 95).div_ceil(100) - 1];
            writeln!(log, "{}", json!({
                "format":format, "samples":count, "p50_ms":p50, "p95_ms":p95,
                "max_ms":times[count - 1], "at_most_500_ms":times.iter().filter(|&&ms| ms <= 500.0).count(),
                "base_sha":std::env::var("DOCVERS_QA_BASE_SHA").ok(),
                "patch_sha256":std::env::var("DOCVERS_QA_PATCH_SHA256").ok(),
            })).unwrap();
            overall &= count >= 30 && p95 <= 500.0;
        }
        assert!(overall, "native font frame or correctness requirement failed; inspect frames.jsonl");
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires macOS offscreen rendering, rhwp and a new DOCVERS_DB"]
    fn actual_hangul_size_preserves_mixed_effects() {
        let database = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
        assert!(database.is_absolute() && !database.exists());
        let directory = database.parent().unwrap();
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../..").canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        assert!(std::process::Command::new(&python)
            .current_dir(&root).args(["-c", r#"
import sys
from pathlib import Path
sys.path.insert(0, "tests")
from qa.engine_contracts.hwpx_ranges import mixed_effects_sample
from blank_documents import blank_hangul
from desktop.exporting import convert_format
data, _ = mixed_effects_sample(blank_hangul("hwpx"))
folder = Path(sys.argv[1])
for extension in sys.argv[2:]:
    source = data if extension == "hwpx" else convert_format("hwpx", "hwp", data)
    (folder / f"mixed-effects.{extension}").write_bytes(source)
"#]).arg(directory).args(qa_formats(&["hwp", "hwpx"]))
            .status().unwrap().success());

        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        let bridge = crate::bridge::Bridge::start(root, python, shared, ctx.clone());
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, params, scope: 0 }).unwrap();
            let reply = bridge.read.recv_timeout(std::time::Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        let size = vec2(1200.0, 960.0);
        let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
        for extension in qa_formats(&["hwp", "hwpx"]) {
            let file = directory.join(format!("mixed-effects.{extension}"));
            let doc = call("register", json!({"file":file, "title":format!("Mixed effects {extension}")}));
            let base = call("detail", json!({"doc":doc, "branch":"main"}))["branch"]["head_id"].clone();
            let opened = call("deck_open", json!({"doc":doc, "branch":"main", "base":base, "number":1}));
            let mut editor = Editor::new(1, Id::new(extension), Format::Hangul, extension.to_uppercase());
            editor.update(&ctx, &opened).unwrap();
            let (initial, _) = frame(&ctx, &mut editor, size, vec![]);
            let texture = editor.image.as_ref().unwrap().id();
            let (canvas, viewport) = initial.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == texture => Some((mesh.calc_bounds(), entry.clip_rect)),
                _ => None,
            }).expect("drawn page texture");
            // All fixture ink is inside the upper half, away from the busy indicator.
            let ink = Rect::from_min_max(canvas.min, pos2(canvas.right(), canvas.center().y));
            let [left, top, right, bottom] = pixel_region(ink.intersect(viewport));
            raster.render(&ctx, initial);
            let object = editor.objects.iter().find(|object| {
                object.text.as_deref().is_some_and(|text| text.starts_with("가B1"))
            }).unwrap();
            let point = |index, fraction| {
                let (_, bounds) = object.glyph_boxes.iter().find(|(offset, _)| *offset == index).unwrap();
                let rect = super::super::project(canvas, *bounds);
                pos2(rect.left() + rect.width() * fraction, rect.center().y)
            };
            if object.glyph_boxes.is_empty() {
                // The PDF fallback can paint an effect as outlines without a text map.
                editor.start_text(object.target, Some(6));
                frame(&ctx, &mut editor, size, vec![]);
                let right = Event::Key {
                    key: Key::ArrowRight, physical_key: None, pressed: true, repeat: false,
                    modifiers: Modifiers::SHIFT,
                };
                frame(&ctx, &mut editor, size, vec![right; 3]);
            } else {
                let (first, last) = (point(6, 0.2), point(8, 0.8));
                let pointer = |pos, pressed| Event::PointerButton {
                    pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
                };
                for events in [
                    vec![Event::PointerMoved(first), pointer(first, true)],
                    vec![Event::PointerMoved(last)],
                    vec![pointer(last, false)],
                ] {
                    raster.render(&ctx, frame(&ctx, &mut editor, size, events).0);
                }
            }
            assert_eq!(editor.selection(&ctx), Some([6, 9]));
            let mut capture = |editor: &mut Editor, stage| {
                let (mut output, _) = frame(&ctx, editor, size, vec![]);
                output.shapes.retain(|entry| {
                    // If all the glyphs are transparent, the widget can still put a
                    // selection background in the mesh above the original raster.
                    let raster_selection = matches!(&entry.shape, Shape::Text(text)
                        if text.galley.job.sections.iter().all(|section| {
                            section.format.color == Color32::TRANSPARENT
                        }));
                    !raster_selection && !super::super::is_selection_highlight(&entry.shape)
                });
                let image = raster.render(&ctx, output);
                image.save(directory.join(format!("{extension}-effects-{stage}.png"))).unwrap();
                image::imageops::crop_imm(&image, left, top, right - left, bottom - top).to_image()
            };
            let before = capture(&mut editor, "before");
            assert!(press_control(&ctx, &mut editor, size, "글자 크기").is_none());
            let command = press_control(&ctx, &mut editor, size, "72 pt");
            let pending = capture(&mut editor, "pending");
            let Some(Command::Page(params)) = command else {
                panic!("{extension}: size redrew the styled paragraph before the document renderer");
            };
            assert_eq!(params["selection"], json!([6, 9]));
            assert_eq!(params["operation"], "size");
            assert!(pending == before, "{extension}: styled glyphs changed while the render was pending");
            let resized = call("deck_page", params);
            editor.update(&ctx, &resized).unwrap();
            assert_eq!(editor.selection(&ctx), Some([6, 9]));
            assert_eq!(editor.current_text_size(&ctx), 72);
            let after = capture(&mut editor, "resized");
            assert!(after != before, "{extension}: resized pixels did not change");
            for (label, stage, expected) in [
                ("↶ 실행 취소", "undo", &before),
                ("↷ 다시 실행", "redo", &after),
            ] {
                let Some(Command::Page(params)) = press_control(&ctx, &mut editor, size, label) else {
                    panic!("{extension}: missing {stage} request");
                };
                editor.update(&ctx, &call("deck_page", params)).unwrap();
                assert!(capture(&mut editor, stage) == *expected, "{extension}: {stage} pixels");
            }
            let saved = call("deck_save", json!({"number":1, "reason":"Synthetic size effects QA"}));
            let reopened = reopen_saved_canvas_file(&call, directory, extension, &doc, &saved["id"]);
            editor.update(&ctx, &reopened).unwrap();
            assert!(capture(&mut editor, "reopened") == after, "{extension}: reopened pixels");
            call("deck_close", json!({}));
        }
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires macOS fonts, local document converters and a new DOCVERS_DB"]
    fn actual_hangul_font_picker_preserves_the_selection_and_font_through_enter() {
        let database =
            std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(database.is_absolute() && !database.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../..")
            .canonicalize()
            .unwrap();
        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let bridge = crate::bridge::Bridge::start(root, python, shared, ctx.clone());
        let call = |op, params| {
            bridge
                .send
                .send(crate::bridge::Message {
                    op,
                    scope: 0,
                    params,
                })
                .unwrap();
            let reply = bridge
                .read
                .recv_timeout(std::time::Duration::from_secs(30))
                .unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap()
        };
        let size = vec2(1200.0, 960.0);
        let face = "Apple SD Gothic Neo";
        let text = "가나다라마바";
        for extension in qa_formats(&["hwp", "hwpx"]) {
            let created = call(
                "create_blank",
                json!({"title":format!("Font QA {extension}"), "extension":extension}),
            );
            let doc = created["document_id"].clone();
            let open = |base| {
                call(
                    "deck_open",
                    json!({"doc":doc, "branch":"main", "base":base, "number":1}),
                )
            };
            let blank = open(created["version_id"].clone());
            let target = Target::read(&blank["objects"][0]).unwrap();
            let initial = call(
                "deck_page",
                json!({"number":1, "text_edit":{"target":target.json(), "text":text}}),
            );
            let mut editor = Editor::new(
                1,
                Id::new(extension),
                Format::Hangul,
                extension.to_uppercase(),
            );
            editor.update(&ctx, &initial).unwrap();
            frame(&ctx, &mut editor, size, vec![]);
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let texture = editor.image.as_ref().unwrap().id();
            let canvas = display
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) if mesh.texture_id == texture => Some(mesh.calc_bounds()),
                    _ => None,
                })
                .unwrap();
            let point = |index, fraction| {
                let (_, [left, top, right, bottom]) = editor.objects[0]
                    .glyph_boxes
                    .iter()
                    .find(|(offset, _)| *offset == index)
                    .unwrap();
                canvas.min
                    + canvas.size() * vec2(left + (right - left) * fraction, (top + bottom) / 2.0)
            };
            let start = point(2, 0.2);
            let end = point(3, 0.8);
            let pointer = |pos, pressed| Event::PointerButton {
                pos,
                pressed,
                button: PointerButton::Primary,
                modifiers: Modifiers::NONE,
            };
            frame(
                &ctx,
                &mut editor,
                size,
                vec![Event::PointerMoved(start), pointer(start, true)],
            );
            frame(&ctx, &mut editor, size, vec![Event::PointerMoved(end)]);
            frame(&ctx, &mut editor, size, vec![pointer(end, false)]);
            assert_eq!(editor.selection(&ctx), Some([2, 4]));
            let korean_fonts = initial["hangul_font_families"].as_array().unwrap();
            let other_gothic = editor
                .font_families
                .iter()
                .find(|family| {
                    !family.starts_with('.')
                        && family.to_lowercase().contains("gothic")
                        && !korean_fonts.iter().any(|font| font == *family)
                })
                .expect("a Gothic family without Hangul support on macOS")
                .clone();
            let (main, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(click(&ctx, &mut editor, size, find_text(&main.shapes, "글꼴")).is_none());
            frame(&ctx, &mut editor, size, vec![Event::Text("gothic".into())]);
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let rank = |family: &str| editor.font_families.iter().position(|name| name == family).unwrap();
            assert!(rank(face) < rank(&other_gothic));
            let Some(Command::Page(params)) =
                click(&ctx, &mut editor, size, find_text(&menu.shapes, face))
            else {
                panic!("Font did not send a page edit for {extension}");
            };
            assert_eq!(params["selection"], json!([2, 4]));
            let changed = call("deck_page", params);
            let item = &changed["objects"][0];
            assert_eq!(item["font_names"][1], json!([2, face]));
            assert_eq!(item["font_names"][2][0], 4);
            assert!(
                item["fonts"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|span| span[1] == face)
            );
            editor.update(&ctx, &changed).unwrap();
            assert_eq!(editor.selection(&ctx), Some([2, 4]));
            let region = editor.objects[0].glyph_boxes[..4]
                .iter()
                .fold(Rect::NOTHING, |rect, (_, bounds)| {
                    rect.union(super::super::project(canvas, *bounds))
                });
            let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
            let artifacts = database.parent().unwrap();
            let capture = |raster: &mut super::super::pixel_qa::Offscreen, output, stage| {
                let image = raster.render(&ctx, output);
                image
                    .save(artifacts.join(format!("{extension}-{stage}.png")))
                    .unwrap();
                image
            };
            if extension == "hwpx" {
                let (first, _) = frame(&ctx, &mut editor, size, vec![]);
                raster.render(&ctx, first);
                let (edit, _) = frame(&ctx, &mut editor, size, vec![]);
                capture(&mut raster, edit, "ribbon-edit");
                editor.toolbar_tab = super::super::toolbar::Tab::View;
                editor.show_paragraph_marks = true;
                let (view, _) = frame(&ctx, &mut editor, size, vec![]);
                capture(&mut raster, view, "ribbon-view");
                editor.show_paragraph_marks = false;
                editor.toolbar_tab = super::super::toolbar::Tab::Edit;
                assert_eq!(editor.selection(&ctx), Some([2, 4]));
            }
            let time = ctx.input(|input| input.time) + 1.0;
            let (initial, _) = frame_at(&ctx, &mut editor, size, vec![], Some(time));
            raster.render(&ctx, initial);
            let (mut initial, _) = frame_at(&ctx, &mut editor, size, vec![], Some(time + 0.45));
            // Compare glyph ink independently of the selection highlight.
            initial.shapes.retain(|entry| !super::super::is_selection_highlight(&entry.shape));
            let before = capture(&mut raster, initial, "before-enter");
            editor.apply_text_size(&ctx, 72);
            let (resized, _) = frame_at(&ctx, &mut editor, size, vec![], Some(time + 0.46));
            let (ink, clip) = resized.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == "가나다라마바" => {
                    Some((text.galley.mesh_bounds.translate(text.pos.to_vec2()), entry.clip_rect))
                }
                _ => None,
            }).unwrap();
            assert!(clip.contains_rect(ink), "{extension}: resized inline ink {ink:?}, clip {clip:?}");
            capture(&mut raster, resized, "inline-size-before-enter");
            assert!(editor.step_history(&ctx, false).is_none());
            // The in-paragraph line break; Hangul Enter splits the source paragraph.
            let enter = Event::Key {
                key: Key::Enter,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::SHIFT,
            };
            let (break_frame, _) = frame_at(&ctx, &mut editor, size, vec![enter], Some(time + 0.5));
            let (break_text, break_clip) = break_frame
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == "가나다라\n마바" => {
                        Some((text, entry.clip_rect))
                    }
                    _ => None,
                })
                .unwrap();
            let new_row_ink = break_text.galley.rows[1]
                .visuals
                .mesh_bounds
                .translate(break_text.pos.to_vec2() + break_text.galley.rows[1].pos.to_vec2());
            assert!(
                break_clip.bottom() >= new_row_ink.bottom(),
                "{extension}: new row clipped in Enter frame"
            );
            let target_region = pixel_region(new_row_ink);
            assert_eq!(editor.selection(&ctx), Some([5, 5]), "{extension}: Enter caret");
            let after_enter = capture(&mut raster, break_frame, "enter");
            let enter = crate::text_pixel_qa::Checkpoint {
                directory: artifacts,
                format: extension,
                operation: "mid-line-enter",
                stage: "enter",
                protected: pixel_region(region),
                target: target_region,
            };
            let history_ok = check_enter_history(
                &ctx, &mut editor, size, &mut raster, enter, &before, &after_enter, None,
            );
            let (typed, _) = frame_at(
                &ctx,
                &mut editor,
                size,
                vec![Event::Text("마줄".into())],
                Some(time + 0.55),
            );
            let font_at = |text: &epaint::TextShape, char_index| {
                let byte = text
                    .galley
                    .job
                    .text
                    .char_indices()
                    .nth(char_index)
                    .unwrap()
                    .0;
                text.galley
                    .job
                    .sections
                    .iter()
                    .find(|section| section.byte_range.contains(&byte))
                    .unwrap()
                    .format
                    .font_id
                    .clone()
            };
            let draft_shape = typed
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == "가나다라\n마줄마바" => {
                        Some(text)
                    }
                    _ => None,
                })
                .unwrap();
            assert_eq!(
                font_at(draft_shape, 5),
                font_at(draft_shape, 3),
                "{extension}: typed glyph font"
            );
            assert_ne!(
                font_at(draft_shape, 5),
                font_at(draft_shape, 7),
                "{extension}: original suffix font"
            );
            let after_typing = capture(&mut raster, typed, "typed");
            let enter_ok = enter.check(&before, &after_enter, true);
            let typed_ok = crate::text_pixel_qa::Checkpoint { stage: "typed", ..enter }
                .check(&after_enter, &after_typing, true);
            assert!(enter_ok && typed_ok && history_ok, "{extension}: immediate Enter or history");
            let draft = editor.text_edit().unwrap();
            assert_eq!(draft["text"], "가나다라\n마줄마바", "{extension}");
            let completed = call("deck_page", json!({"number":1, "text_edit":draft}));
            let render_ok = check_rendered_enter(
                &ctx, &mut editor, size, &mut raster,
                crate::text_pixel_qa::Checkpoint { stage: "render-complete", ..enter },
                &before, &completed,
            );
            let saved = call("deck_save", json!({"reason":"Font and Enter QA", "number":1}));
            let reopened = reopen_saved_canvas_file(&call, artifacts, extension, &doc, &saved["id"]);
            assert_eq!(reopened["objects"][0]["text"], "가나다라\n마줄마바");
            assert_eq!(reopened["objects"][0]["font_names"][1], json!([2, face]));
            assert_eq!(reopened["objects"][0]["font_names"][2][0], 7);
            let reopened_ok = check_rendered_enter(
                &ctx, &mut editor, size, &mut raster,
                crate::text_pixel_qa::Checkpoint { stage: "reopened", ..enter },
                &before, &reopened,
            );
            assert!(render_ok && reopened_ok, "{extension}: rendered or reopened Enter");
            let after_save = open(saved["id"].clone());
            editor.update(&ctx, &after_save).unwrap();
            let target = editor.objects[0].target;
            let (params, kept) = exercise_actual_toolbar(&ctx, &mut editor, target);
            let styled = call("deck_page", params);
            editor.update(&ctx, &styled).unwrap();
            verify_caret_after_toolbar_action(&ctx, &mut editor, kept);
            let expected = type_during_engine_refresh(&ctx, &mut editor, &bridge);
            let saved = call("deck_save", json!({
                "reason":"Asynchronous input QA", "number":1, "text_edit":editor.text_edit()
            }));
            let reopened = open(saved["id"].clone());
            assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == expected));
            editor.release_fonts(&ctx);
            call("deck_close", json!({}));
        }
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires macOS fonts, LibreOffice and a new DOCVERS_DB"]
    fn actual_office_line_breaks_keep_font_pixels() {
        let extensions: Vec<_> = qa_formats(&["doc", "docx", "pptx"]).collect();
        let db = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../..")
            .canonicalize()
            .unwrap();
        let ctx = Context::default();
        crate::configure(&ctx);
        super::super::pixel_qa::Offscreen::hide_caret(&ctx);
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let fixture = db.with_file_name("font-qa.doc");
        let generator = concat!(
            "from pathlib import Path\n",
            "import sys\n",
            "from office_oxide import create_from_markdown\n",
            "from desktop.exporting import convert_format\n",
            "target = Path(sys.argv[1])\n",
            "source = target.with_suffix('.docx')\n",
            "create_from_markdown('ABCDEFGH', 'docx', str(source))\n",
            "target.write_bytes(convert_format('docx', 'doc', source.read_bytes()))\n",
        );
        if extensions.contains(&"doc") {
            let conversion = std::process::Command::new(&python)
                .current_dir(&root)
                .args(["-c", generator])
                .arg(&fixture)
                .status()
                .unwrap();
            assert!(conversion.success(), "DOC fixture conversion failed: {conversion}");
        }
        let bridge = crate::bridge::Bridge::start(root, python, shared, ctx.clone());
        let call = |op, params| {
            bridge
                .send
                .send(crate::bridge::Message {
                    op,
                    scope: 0,
                    params,
                })
                .unwrap();
            // DOCX line breaks re-render through headless LibreOffice.
            let reply = bridge
                .read
                .recv_timeout(std::time::Duration::from_secs(120))
                .unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|err| panic!("{op}: {err}"))
        };
        let size = vec2(1200.0, 1000.0);
        let mut failures = Vec::new();
        for extension in extensions {
            let format = if extension == "pptx" { Format::Slides } else { Format::Word };
            let created = if extension == "doc" {
                let doc = call("register", json!({"file":fixture, "title":"Font QA DOC"}));
                let detail = call("detail", json!({"doc":doc, "branch":"main"}));
                json!({"document_id":doc, "version_id":detail["branch"]["head_id"]})
            } else {
                call(
                    "create_blank",
                    json!({"title":format!("Font QA {extension}"), "extension":extension}),
                )
            };
            let doc = created["document_id"].clone();
            let open = |base| {
                call(
                    "deck_open",
                    json!({"doc":doc, "branch":"main", "base":base, "number":1}),
                )
            };
            let blank = open(created["version_id"].clone());
            let target = Target::read(&blank["objects"][0]).unwrap();
            let initial = if extension == "doc" {
                blank
            } else {
                call(
                    "deck_page",
                    json!({"number":1, "text_edit":{"target":target.json(), "text":"ABCDEFGH"}}),
                )
            };
            let target = Target::read(&initial["objects"][0]).unwrap();
            let changed = call(
                "deck_page",
                json!({
                    "number":1, "target":target.json(), "operation":"font", "value":"Courier New", "selection":[0,4]
                }),
            );
            let mut editor = Editor::new(1, Id::new(extension), format, extension.to_uppercase());
            editor.update(&ctx, &changed).unwrap();
            let object = editor
                .objects
                .iter()
                .find(|item| item.text.as_deref() == Some("ABCDEFGH"))
                .unwrap();
            assert_eq!(object.glyph_boxes.len(), 8, "{extension}");
            let glyphs = object.glyph_boxes.clone();
            let target = object.target;
            let texture = editor.image.as_ref().unwrap().id();
            editor.start_text(target, Some(4));
            let mut raster = super::super::pixel_qa::Offscreen::new([1200, 1000]);
            let time = ctx.input(|input| input.time) + 1.0;
            let (initial, _) = frame_at(&ctx, &mut editor, size, vec![], Some(time));
            raster.render(&ctx, initial);
            let (initial, _) = frame_at(&ctx, &mut editor, size, vec![], Some(time + 0.45));
            let canvas = initial
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
                    _ => None,
                })
                .unwrap();
            let region = glyphs[..3].iter().fold(Rect::NOTHING, |rect, (_, bounds)| {
                rect.union(super::super::project(canvas, *bounds))
            });
            let capture = |raster: &mut super::super::pixel_qa::Offscreen, output, stage| {
                let image = raster.render(&ctx, output);
                image
                    .save(
                        db.parent()
                            .unwrap()
                            .join(format!("{extension}-{stage}.png")),
                    )
                    .unwrap();
                image
            };
            let before = capture(&mut raster, initial, "before-enter");
            // DOCX and Hangul Enter split the paragraph. Shift+Enter is the
            // in-paragraph break: DOCX `w:br` from the engine, Hangul `hp:lineBreak` in the draft.
            let docx = extension == "docx";
            let event = Event::Key {
                key: Key::Enter,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::SHIFT,
            };
            let (initial, command) =
                frame_at(&ctx, &mut editor, size, vec![event], Some(time + 0.5));
            let initial = if docx {
                let Some(Command::Page(params)) = command else {
                    panic!("docx: Shift+Enter must request an engine line break");
                };
                assert_eq!(params["operation"], "docx_text_break");
                assert_eq!(params["value"]["soft"], true);
                editor.update(&ctx, &call("deck_page", params)).unwrap();
                frame_at(&ctx, &mut editor, size, vec![], Some(time + 0.5)).0
            } else {
                initial
            };
            let visible = |output: &FullOutput, value: &str| {
                let (text, clip) = output
                    .shapes
                    .iter()
                    .find_map(|entry| match &entry.shape {
                        Shape::Text(text) if text.galley.job.text == value => {
                            Some((text, entry.clip_rect))
                        }
                        _ => None,
                    })
                    .unwrap();
                let row = &text.galley.rows[1];
                let ink = row
                    .visuals
                    .mesh_bounds
                    .translate(text.pos.to_vec2() + row.pos.to_vec2());
                if format == Format::Slides {
                    let outline = output.shapes.iter().find_map(|entry| match &entry.shape {
                        Shape::Rect(rect) if rect.stroke.color == Color32::from_rgb(63, 158, 249)
                            && rect.stroke.width > 1.0 => Some(rect.rect),
                        _ => None,
                    }).expect("selected text box outline");
                    assert!(outline.bottom() > ink.bottom(), "{extension}: text box border crosses the new line");
                }
                let formats = |index| {
                    text.galley
                        .job
                        .sections
                        .iter()
                        .find(|section| section.byte_range.contains(&index))
                        .unwrap()
                        .format
                        .font_id
                        .clone()
                };
                (
                    clip.bottom() >= ink.bottom(),
                    ink,
                    (formats(3), formats(5), formats(value.len() - 1)),
                )
            };
            let (enter_visible, new_row_ink, _) = visible(&initial, "ABCD\nEFGH");
            assert_eq!(editor.selection(&ctx), Some([5, 5]), "{extension}: Enter caret");
            let after_enter = capture(&mut raster, initial, "enter");
            let enter = crate::text_pixel_qa::Checkpoint {
                directory: db.parent().unwrap(),
                format: extension,
                operation: "mid-line-enter",
                stage: "enter",
                protected: pixel_region(region),
                target: pixel_region(new_row_ink),
            };
            let engine = |params: Value| call("deck_page", params);
            let history_ok = check_enter_history(
                &ctx, &mut editor, size, &mut raster, enter, &before, &after_enter,
                docx.then_some(&engine as &dyn Fn(Value) -> Value),
            );
            let (typed, _) = frame_at(
                &ctx,
                &mut editor,
                size,
                vec![Event::Text("ET".into())],
                Some(time + 0.55),
            );
            let (typed_visible, _, (prefix, inserted, suffix)) = visible(&typed, "ABCD\nETEFGH");
            let after_typing = capture(&mut raster, typed, "typed");
            let enter_ok = enter.check(&before, &after_enter, true);
            let typed_ok = crate::text_pixel_qa::Checkpoint { stage: "typed", ..enter }
                .check(&after_enter, &after_typing, true);
            if !enter_ok
                || !typed_ok
                || !history_ok
                || !enter_visible
                || !typed_visible
                || prefix != inserted
                || inserted == suffix
            {
                failures.push(extension);
            }
            let draft = editor.text_edit().unwrap();
            let completed = call("deck_page", json!({"number":1, "text_edit":draft}));
            let render_ok = check_rendered_enter(
                &ctx, &mut editor, size, &mut raster,
                crate::text_pixel_qa::Checkpoint { stage: "render-complete", ..enter },
                &before, &completed,
            );
            let saved = call("deck_save", json!({"reason":"Font and Enter QA", "number":1}));
            let reopened =
                reopen_saved_canvas_file(&call, db.parent().unwrap(), extension, &doc, &saved["id"]);
            let items = reopened["objects"].as_array().unwrap();
            let (value, offset) = if format == Format::Slides || extension == "docx" {
                ("ABCD\nETEFGH", 7)
            } else {
                assert!(items.iter().any(|item| item["text"] == "ABCD"));
                ("ETEFGH", 2)
            };
            let line = items.iter().find(|item| item["text"] == value).unwrap();
            let spans = line["fonts"].as_array().unwrap();
            let selected = spans[0][1].as_str().unwrap();
            assert!(
                selected.contains("Courier"),
                "{extension}: saved text lost the selected font"
            );
            assert_eq!(
                spans[1][0], offset,
                "{extension}: saved suffix font boundary"
            );
            assert_ne!(spans[1][1], selected, "{extension}: saved suffix font");
            let reopened_ok = check_rendered_enter(
                &ctx, &mut editor, size, &mut raster,
                crate::text_pixel_qa::Checkpoint { stage: "reopened", ..enter },
                &before, &reopened,
            );
            if !render_ok || !reopened_ok {
                failures.push(extension);
            }
            let after_save = open(saved["id"].clone());
            editor.update(&ctx, &after_save).unwrap();
            let target = editor.objects.iter().find(|object| {
                object.text.as_deref().is_some_and(|value| value.starts_with("ABCD"))
            }).unwrap().target;
            let (params, kept) = exercise_actual_toolbar(&ctx, &mut editor, target);
            editor.update(&ctx, &call("deck_page", params)).unwrap();
            verify_caret_after_toolbar_action(&ctx, &mut editor, kept);
            let expected = type_during_engine_refresh(&ctx, &mut editor, &bridge);
            let saved = call("deck_save", json!({
                "reason":"Asynchronous input QA", "number":1, "text_edit":editor.text_edit()
            }));
            let reopened = open(saved["id"].clone());
            assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == expected));
            if format == Format::Word {
                editor.update(&ctx, &reopened).unwrap();
                let (first, second) = type_while_switching_word_paragraphs(&ctx, &mut editor, &bridge, &expected);
                let saved = call("deck_save", json!({
                    "reason":"Asynchronous paragraphs QA", "number":1, "text_edit":editor.text_edit()
                }));
                let reopened = open(saved["id"].clone());
                assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == first));
                assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == second));
            }
            editor.release_fonts(&ctx);
            call("deck_close", json!({}));
            frame(&ctx, &mut editor, size, vec![]);
        }
        assert!(failures.is_empty(), "Office pixel regression: {failures:?}");
    }

    #[test]
    fn font_picker_searches_families_and_keeps_the_pending_hangul_text() {
        for format in [Format::Hangul, Format::Word, Format::Slides] {
            let ctx = Context::default();
            let size = vec2(940.0, 720.0);
            let mut editor = fixture(format, &ctx);
            editor.font_families = vec!["Arial".into(), "Courier New".into()];
            editor.objects[0].hangul_format = true;
            let target = editor.objects[0].target;
            editor.start_text(target, Some(4));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, vec![Event::Text(" changed".into())]);
            let (main, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(click(&ctx, &mut editor, size, find_text(&main.shapes, "글꼴")).is_none());
            frame(&ctx, &mut editor, size, vec![Event::Text("cour".into())]);
            let (menu, _) = frame(&ctx, &mut editor, size, vec![]);
            let visible = find_text(&menu.shapes, "Courier New");
            assert!(!menu.shapes.iter().any(|entry| {
                matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == "Arial")
            }));
            assert!(matches!(click(&ctx, &mut editor, size, visible), Some(Command::Page(params))
                if params["operation"] == "font" && params["value"] == "Courier New"
                    && params["target"]["id"] == 1 && params["text_edit"]["text"] == "Body changed"));
        }
    }

    #[test]
    fn hangul_pointer_uses_the_painted_draft_and_ignores_stale_page_replies() {
        for extension in ["HWP", "HWPX"] {
            let ctx = Context::default();
            let size = vec2(1100.0, 900.0);
            let mut editor = Editor::new(1, Id::new(extension), Format::Hangul, extension.into());
            let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
            let model = |revision, text, rows| json!({
                "page": 1, "count": 2, "edit_digest": revision, "width": 612, "height": 792,
                "objects": [{"id": 1, "box": [0.2, 0.3, 0.8, 0.4], "text": text,
                    "ink": [0.2, 0.3, 0.4, 0.4], "hangul_rows": rows}],
            });
            editor.update_background(&ctx, &model("original", "가A B", json!([
                [0, 0.32, [0.20, 0.24, 0.29], 0.02],
                [2, 0.37, [0.20, 0.23, 0.28], 0.02]
            ])), Some(page.clone())).unwrap();
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == editor.image.as_ref().unwrap().id() =>
                    Some(mesh.calc_bounds()),
                _ => None,
            }).unwrap();
            let point = |x, y| canvas.min + canvas.size() * vec2(x, y);
            click(&ctx, &mut editor, size, point(0.29, 0.32));
            frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
            assert_eq!(editor.text.as_ref().unwrap().value, "가AX B");

            let draft = editor.hangul_draft_layout.as_ref().unwrap();
            let row = &draft.rows[0];
            let start = point(row.2[0], row.1);
            let end = point(row.2[2], row.1);
            let mouse = |pos, pressed| Event::PointerButton {
                pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
            };
            frame(&ctx, &mut editor, size, vec![Event::PointerMoved(end), mouse(end, true)]);
            frame(&ctx, &mut editor, size, vec![Event::PointerMoved(start), mouse(start, false)]);
            assert_eq!(editor.selection(&ctx), Some([0, 2]));
            frame(&ctx, &mut editor, size, vec![Event::Text("Y".into())]);
            assert_eq!(editor.text.as_ref().unwrap().value, "YX B");

            let request = editor.sequence_request(json!({"number": 1}));
            let mut fresh = model("new", "YX B", json!([[0, 0.33, [0.2, 0.22, 0.25, 0.3, 0.4], 0.04]]));
            fresh["request_sequence"] = request["sequence"].clone();
            let mut stale = fresh.clone();
            stale["request_sequence"] = json!(0);
            editor.update_background(&ctx, &stale, Some(page.clone())).unwrap();
            assert_eq!(editor.edit_digest, "original");
            let mut wrong_page = fresh.clone();
            wrong_page["page"] = json!(2);
            assert!(editor.update_background(&ctx, &wrong_page, Some(page.clone())).is_err());
            assert_eq!(editor.edit_digest, "original");
            editor.update_background(&ctx, &fresh, Some(page)).unwrap();
            assert!(editor.hangul_draft_layout.is_none());
            assert_eq!(editor.edit_digest, "new");
            frame(&ctx, &mut editor, size, vec![]);
            click(&ctx, &mut editor, size, point(0.4, 0.33));
            frame(&ctx, &mut editor, size, vec![Event::Text("Z".into())]);
            assert_eq!(editor.text.as_ref().unwrap().value, "YX BZ");
        }
    }

    #[test]
    fn hangul_whitespace_click_uses_the_rendered_row_and_keeps_the_caret() {
        check_whitespace_click(Format::Hangul, "HWPX");
    }

    #[test]
    fn word_whitespace_click_uses_the_rendered_row_and_keeps_the_caret() {
        for extension in ["DOC", "DOCX"] {
            check_whitespace_click(Format::Word, extension);
        }
    }

    #[test]
    fn pptx_whitespace_click_uses_the_rendered_row_and_keeps_the_caret() {
        check_whitespace_click(Format::Slides, "PPTX");
    }

    fn check_whitespace_click(format: Format, extension: &str) {
        let ctx = Context::default();
        let size = vec2(1080.0, 870.0);
        let mut editor = fixture(format, &ctx);
        editor.extension = extension.into();
        let (left, right) = if format == Format::Slides { (0.08, 0.78) } else { (0.2, 0.93) };
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [left, 0.25, 0.8, 0.34], "ink": [0.20, 0.25, 0.28, 0.34],
            "text": "A  B\nC",
            "baselines": [[0, 0.20, 0.28], [5, 0.20, 0.34]],
            "glyph_boxes": [
                [0, [0.20, 0.26, 0.22, 0.28]],
                [3, [0.26, 0.26, 0.28, 0.28]],
                [5, [0.20, 0.32, 0.22, 0.34]]
            ]
        })).unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        frame(&ctx, &mut editor, size, vec![]);
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let canvas = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some(page_rect(mesh)),
            _ => None,
        }).expect("rendered page texture");
        let point = |x, y| canvas.min + canvas.size() * vec2(x, y);
        if format == Format::Slides {
            assert!(click(&ctx, &mut editor, size, point(0.93, 0.27)).is_none());
            assert!(editor.text.is_none());
        }
        for (x, y, offset) in [
            (0.255, 0.27, if format == Format::Hangul { 3 } else { 1 }),
            (right, 0.31, 6), // Right margin and just above the second line.
            (0.11, 0.27, 0),  // Left margin before the first glyph.
            (right, 0.27, 4), // Right margin at the end of the first line.
        ] {
            assert!(click(&ctx, &mut editor, size, point(x, y)).is_none());
            let id = super::super::text_id(editor.session, editor.history_page, editor.objects[0].target);
            for _ in 0..4 {
                frame(&ctx, &mut editor, size, vec![]);
                assert!(ctx.memory(|memory| memory.has_focus(id)), "{extension} {x}, {y}");
                assert_eq!(editor.selection(&ctx), Some([offset, offset]), "{extension} {x}, {y}");
            }
        }
        let caret_since = editor.text.as_ref().unwrap().caret_since;
        let id = super::super::text_id(editor.session, editor.history_page, editor.objects[0].target);
        let cursor_style = &ctx.style().visuals.text_cursor;
        let edge = point(0.28, 0.27);
        for (elapsed, visible) in [
            (0.15, true),
            (f64::from(cursor_style.on_duration) + 0.05, false),
            (f64::from(cursor_style.on_duration + cursor_style.off_duration) + 0.05, true),
        ] {
            let (display, _) = frame_at(&ctx, &mut editor, size, vec![], Some(caret_since + elapsed));
            let drawn = display.shapes.iter().any(|entry| match &entry.shape {
                Shape::LineSegment { points, .. } => {
                    (points[0].x - edge.x).abs() < 1.0
                        && (points[1].x - edge.x).abs() < 1.0
                        && points[0].y < edge.y && edge.y < points[1].y
                }
                _ => false,
            });
            assert_eq!(drawn, visible, "{extension} at {elapsed}s");
            assert!(ctx.memory(|memory| memory.has_focus(id)), "{extension} at {elapsed}s");
            assert_eq!(editor.selection(&ctx), Some([4, 4]));
        }
        if format == Format::Hangul {
            ctx.memory_mut(|memory| memory.surrender_focus(id));
            let (display, _) = frame(&ctx, &mut editor, size, vec![]);
            assert!(display.shapes.iter().any(|entry| match &entry.shape {
                Shape::LineSegment { points, .. } => {
                    (points[0].x - edge.x).abs() < 1.0
                        && (points[1].x - edge.x).abs() < 1.0
                        && points[0].y < edge.y && edge.y < points[1].y
                }
                _ => false,
            }));
            assert_eq!(editor.selection(&ctx), Some([4, 4]));
            editor.focus_text(&ctx);
        }
        frame(&ctx, &mut editor, size, vec![Event::Text("!".into())]);
        assert_eq!(editor.text.as_ref().unwrap().value, "A  B!\nC");

        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let second_line_y = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.job.text == "A  B!\nC" => {
                Some(text.pos.y + text.galley.rows[1].rect().center().y)
            }
            _ => None,
        }).expect("second line of the active draft");
        assert!(click(&ctx, &mut editor, size, pos2(point(right, 0.0).x, second_line_y)).is_none());
        frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.selection(&ctx), Some([7, 7]));
        frame(&ctx, &mut editor, size, vec![Event::Text("?".into())]);
        assert_eq!(editor.text.as_ref().unwrap().value, "A  B!\nC?");

        // Advance past the multi-click window before checking a separate click.
        for _ in 0..24 {
            frame(&ctx, &mut editor, size, vec![]);
        }
        let (display, _) = frame(&ctx, &mut editor, size, vec![]);
        let gap = display.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.job.text == "A  B!\nC?" => {
                let line = &text.galley.rows[0];
                let x = line.pos.x + line.glyphs[3].pos.x - 0.5;
                Some(text.pos + vec2(x, line.rect().center().y))
            }
            _ => None,
        }).expect("whitespace just before B in the active draft");
        assert!(click(&ctx, &mut editor, size, gap).is_none());
        frame(&ctx, &mut editor, size, vec![]);
        let before_b = if format == Format::Hangul { 3 } else { 1 };
        assert_eq!(editor.selection(&ctx), Some([before_b; 2]));
    }

    #[test]
    fn hangul_enter_keeps_text_size_and_displays_the_new_line() {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.3, 0.8, 0.312], "text": "First",
            "size": 10, "fonts": [[0, "", 10, null]],
        })).unwrap();
        let target = editor.objects[0].target;
        editor.start_text(target, Some(5));
        frame(&ctx, &mut editor, size, vec![]);
        let (before, _) = frame(&ctx, &mut editor, size, vec![]);
        let key = Event::Key {
            key: Key::Enter,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: Modifiers::SHIFT,
        };
        frame(&ctx, &mut editor, size, vec![key]);
        frame(&ctx, &mut editor, size, vec![Event::Text("Second".into())]);
        let (after, _) = frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.text.as_ref().unwrap().value, "First\nSecond");

        fn rendered_text<'a>(
            output: &'a FullOutput,
            value: &str,
        ) -> (&'a epaint::TextShape, Rect) {
            output.shapes.iter().find_map(|shape| match &shape.shape {
                Shape::Text(text) if text.galley.job.text == value => Some((text, shape.clip_rect)),
                _ => None,
            }).unwrap_or_else(|| panic!("Missing canvas text: {value:?}"))
        }
        let (first, _) = rendered_text(&before, "First");
        let (edited, clip) = rendered_text(&after, "First\nSecond");
        assert!(edited.galley.rows[1].visuals.mesh.vertices.iter()
            .any(|vertex| vertex.color.a() != 0));
        assert_eq!(edited.galley.job.sections[0].format.font_id,
                   first.galley.job.sections[0].format.font_id);
        let second = &edited.galley.rows[1];
        let ink = second.visuals.mesh_bounds.translate(edited.pos.to_vec2() + second.pos.to_vec2());
        assert!(clip.bottom() >= ink.bottom());
    }

    #[test]
    fn hangul_enter_reflows_later_paragraphs_and_keeps_input_during_refresh() {
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        let first = |text, bottom| json!({
            "id": 1, "box": [0.2, 0.3, 0.8, bottom], "text": text, "size": 16,
            "ink": [0.2, 0.3, 0.26, 0.317],
        });
        let next = json!({"id": 2, "box": [0.2, 0.33, 0.8, 0.35], "text": "Following glyphs"});
        let reply = |count, digest, objects| json!({
            "page": 1, "count": count, "edit_digest": digest, "width": 612, "height": 792,
            "hangul_body_bottom": 0.9, "objects": objects, "undo": count == 2,
        });
        let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
        editor.update_background(&ctx,
            &reply(1, "original", vec![first("gypsy", 0.32), next]), Some(page.clone())).unwrap();
        let texture = editor.image.as_ref().unwrap().id();
        editor.start_text(editor.objects[0].target, Some(0));
        frame(&ctx, &mut editor, size, vec![]);
        let enter = Event::Key {
            key: Key::Enter, physical_key: None, pressed: true, repeat: false,
            modifiers: Modifiers::SHIFT,
        };
        let (output, request) = frame(&ctx, &mut editor, size, vec![enter.clone()]);
        let Some(Command::Page(request)) = request else {
            panic!("Enter before following text must request pagination");
        };
        assert_eq!(request["text_edit"]["text"], "\ngypsy");
        assert!(!output.shapes.iter().any(|entry| {
            matches!(&entry.shape, Shape::Text(text) if text.galley.job.text == "\ngypsy")
        }), "do not paint a draft clipped at the previous paragraph boundary");
        assert_eq!(editor.edit_digest, "original");
        assert_eq!(editor.count, 1);
        assert!(frame(&ctx, &mut editor, size, vec![enter]).1.is_none());
        assert_eq!(editor.text_edit().unwrap()["text"], "\ngypsy");
        assert_eq!(editor.hangul_queued_input.len(), 1);

        let mut changed = (*page).clone();
        changed.pixels[16 * 6 + 3] = Color32::BLACK;
        editor.update_background(&ctx,
            &reply(2, "first-enter", vec![first("\ngypsy", 0.35)]),
            Some(std::sync::Arc::new(changed))).unwrap();
        assert_eq!(editor.image.as_ref().unwrap().id(), texture);
        assert_eq!(editor.count, 2);
        assert_eq!(editor.selection(&ctx), Some([1, 1]));
        let (output, request) = frame(&ctx, &mut editor, size, vec![]);
        let (_, patch) = output.textures_delta.set.iter()
            .find(|(id, _)| *id == texture).expect("updated page texture");
        assert_eq!(patch.pos, Some([3, 6]));
        assert_eq!(patch.image.size(), [1, 1]);
        let Some(Command::Page(request)) = request else {
            panic!("the queued Enter must reflow the updated page");
        };
        assert_eq!(request["text_edit"]["text"], "\n\ngypsy");
        editor.update_background(&ctx,
            &reply(2, "second-enter", vec![first("\n\ngypsy", 0.38)]), Some(page)).unwrap();
        assert!(editor.text_edit().is_none());
        assert_eq!(editor.edit_digest, "second-enter");
        assert_eq!(editor.selection(&ctx), Some([2, 2]));
        assert!(matches!(editor.step_history(&ctx, false), Some(Command::Page(request))
            if request["operation"] == "undo"));
    }

    #[test]
    fn hangul_wrapping_follows_fragment_and_replays_ime_at_the_new_caret() {
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.count = 1;
        editor.hangul_body_bottom = Some(0.88);
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.8, 0.8, 0.84], "text": "시작", "size": 14,
        })).unwrap();
        editor.start_text(editor.objects[0].target, Some(2));
        frame(&ctx, &mut editor, size, vec![]);
        let paste = "가나다라마바사".repeat(80);
        let (_, request) = frame(&ctx, &mut editor, size, vec![Event::Paste(paste.clone())]);
        let Some(Command::Page(request)) = request else {
            panic!("automatic wrapping must request pagination");
        };
        assert_eq!(request["text_edit"]["hangul_caret"], 562);
        assert_eq!(request["text_edit"]["text"], format!("시작{paste}"));
        let request = editor.sequence_request(request);
        let input = vec![
            Event::Ime(ImeEvent::Enabled),
            Event::Ime(ImeEvent::Preedit("한".into())),
            Event::Ime(ImeEvent::Commit("한글".into())),
            Event::Ime(ImeEvent::Disabled),
            Event::Text("끝".into()),
        ];
        let input_count = input.len();
        assert!(frame(&ctx, &mut editor, size, input).1.is_none());
        assert_eq!(editor.hangul_queued_input.len(), input_count);
        let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
        let reply = json!({
            "page": 2, "count": 2, "edit_digest": "wrapped",
            "request_sequence": request["sequence"],
            "hangul_body_bottom": 0.88,
            "objects": [{"id": 1, "text": "마바사", "size": 14, "box": [0.2, 0.2, 0.8, 0.24],
                         "hangul_fragment": [559, 562]}],
            "selected": {"id": 1}, "hangul_selection": [3, 3],
        });
        let mut wrong = reply.clone();
        wrong["hangul_selection"] = json!([2, 2]);
        assert!(editor.update_background(&ctx, &wrong, Some(page.clone())).is_err());
        assert_eq!(editor.page, 1);
        editor.update_background(&ctx, &reply, Some(page)).unwrap();
        assert_eq!((editor.page, editor.count), (2, 2));
        assert_eq!(editor.selection(&ctx), Some([3, 3]));
        let (_, command) = frame(&ctx, &mut editor, size, vec![]);
        let Some(Command::Page(request)) = command else {
            panic!("confirmed input must be submitted in the first frame at the new caret");
        };
        assert_eq!(request["text_edit"]["text"], "마바사한글끝");
        assert_eq!(request["text_edit"]["hangul_caret"], 6);
        assert!(editor.hangul_queued_input.is_empty());
        assert!(editor.docx_selection.deferred_input.is_empty());
    }

    #[test]
    fn hwpx_reflowing_input_stays_painted_until_the_new_frame() {
        fn draft<'a>(output: &'a FullOutput, value: &str) -> Option<&'a epaint::TextShape> {
            output.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == value => Some(text),
                _ => None,
            })
        }
        fn colors(text: &epaint::TextShape) -> Vec<Color32> {
            text.galley.rows.iter()
                .flat_map(|row| row.visuals.mesh.vertices.iter().map(|vertex| vertex.color))
                .filter(|color| color.a() != 0)
                .collect()
        }
        // Default ink follows the light page; explicit white stays the document's color.
        for (ink, expected) in [(json!(null), Color32::BLACK), (json!([255, 255, 255]), Color32::WHITE)] {
            let ctx = Context::default();
            let size = vec2(1100.0, 900.0);
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.extension = "HWPX".into();
            editor.count = 1;
            editor.hangul_body_bottom = Some(0.88);
            let object = |text: &str| json!({
                "id": 1, "box": [0.2, 0.3, 0.8, 0.34], "text": text, "size": 14,
                "fonts": [[0, "", 14, ink]], "hangul_fragment": [0, text.chars().count()],
            });
            editor.objects[0] = Object::read(&object("Body")).unwrap();
            editor.start_text(editor.objects[0].target, Some(4));
            frame(&ctx, &mut editor, size, vec![]);

            // The fragment reflows on every edit. Its frame still paints the typed glyph.
            let (output, command) = frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
            assert!(matches!(&command, Some(Command::Page(request))
                if request["text_edit"]["text"] == "BodyX" && request["text_edit"]["hangul_caret"] == 5));
            let text = draft(&output, "BodyX").expect("typed draft while pagination starts");
            assert!(!colors(text).is_empty() && colors(text).iter().all(|&color| color == expected));
            let layout = editor.hangul_draft_layout.as_ref().expect("caret rows of the painted draft");
            assert_eq!(layout.text, "BodyX");

            // Waiting for the engine keeps the same pixels and caret rows. Later input waits.
            let rows = layout.rows.iter().map(|row| (row.0, row.2.clone())).collect::<Vec<_>>();
            let (output, command) = frame(&ctx, &mut editor, size, vec![Event::Text("Y".into())]);
            assert!(command.is_none());
            let text = draft(&output, "BodyX").expect("confirmed draft while waiting");
            assert!(colors(text).iter().all(|&color| color == expected));
            assert_eq!(editor.hangul_queued_input.len(), 1);
            let layout = editor.hangul_draft_layout.as_ref().unwrap();
            assert_eq!(layout.rows.iter().map(|row| (row.0, row.2.clone())).collect::<Vec<_>>(), rows);
            assert_eq!(editor.selection(&ctx), Some([5, 5]));

            let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
            editor.update_background(&ctx, &json!({
                "page": 1, "count": 1, "edit_digest": "typed", "hangul_body_bottom": 0.88,
                "objects": [object("BodyX")], "selected": {"id": 1}, "hangul_selection": [5, 5],
            }), Some(page)).unwrap();
            let (output, command) = frame(&ctx, &mut editor, size, vec![]);
            assert!(matches!(&command, Some(Command::Page(request))
                if request["text_edit"]["text"] == "BodyXY"));
            assert!(draft(&output, "BodyXY").is_some_and(|text| !colors(text).is_empty()));
        }
    }

    fn hangul_page_bounds(output: &FullOutput, texture: TextureId) -> (Rect, Rect) {
        output.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Mesh(mesh) if mesh.texture_id == texture => Some((mesh.calc_bounds(), entry.clip_rect)),
            _ => None,
        }).expect("visible Hangul page")
    }

    #[test]
    fn hangul_scroll_keeps_adjacent_pages_and_the_composing_caret() {
        let ctx = Context::default();
        let mut editor = fixture(Format::Hangul, &ctx);
        let size = vec2(1100.0, 900.0);
        let pixels = std::sync::Arc::new(ColorImage::filled([30, 40], Color32::WHITE));
        let reply = |page| json!({
            "page": page, "count": 100, "edit_digest": "synthetic", "width": 612, "height": 792,
            "objects": [{"id": page, "box": [0.2, 0.2, 0.8, 0.24], "text": "Body"}],
        });
        editor.update_background(&ctx, &reply(1), Some(pixels.clone())).unwrap();
        editor.zoom = 55.0;
        let first = editor.objects[0].target;
        editor.start_text(first, Some(2));
        frame(&ctx, &mut editor, size, vec![]);
        let preedit = vec![Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("한".into()))];
        assert!(frame(&ctx, &mut editor, size, preedit).1.is_none());
        assert!(editor.text.as_ref().unwrap().history.composing());
        let draft = editor.text.as_ref().unwrap().value.clone();
        let selection = editor.selection(&ctx);

        let request = editor.hangul_preview_request().unwrap();
        assert_eq!(request["number"], 2);
        assert!(editor.hangul_preview_request().is_none(), "only one render may be in flight");
        editor.hangul_preview_reply(&ctx, Ok(reply(2)), Some(pixels));
        let (before, _) = frame(&ctx, &mut editor, size, vec![]);
        let texture = editor.image.as_ref().unwrap().id();
        let next_texture = editor.hangul_pages.preview_texture(2).unwrap();
        let (paper, viewport) = hangul_page_bounds(&before, texture);
        let (next, _) = hangul_page_bounds(&before, next_texture);
        assert!(viewport.intersects(paper) && viewport.intersects(next));
        assert!((next.top() - paper.bottom() - 12.0).abs() < 0.1);

        let move_pointer = Event::PointerMoved(viewport.center());
        let wheel = |unit, dy| Event::MouseWheel {
            unit, delta: vec2(0.0, dy), modifiers: Modifiers::NONE,
        };
        frame(&ctx, &mut editor, size, vec![move_pointer]);
        let before = editor.hangul_pages.offset();
        assert!(frame(&ctx, &mut editor, size, vec![wheel(MouseWheelUnit::Point, -1.0)]).1.is_none());
        assert!((editor.hangul_pages.offset() - before - 1.0).abs() < 0.1);
        assert!(frame(&ctx, &mut editor, size, vec![wheel(MouseWheelUnit::Point, 1.0)]).1.is_none());
        assert!((editor.hangul_pages.offset() - before).abs() < 0.1);
        assert!(frame(&ctx, &mut editor, size, vec![wheel(MouseWheelUnit::Line, -80.0)]).1.is_none());
        assert!(editor.hangul_pages.offset() > before);
        assert_eq!(editor.page, 1);
        assert_eq!(editor.text.as_ref().unwrap().value, draft);
        assert_eq!(editor.selection(&ctx), selection);
        assert!(editor.text.as_ref().unwrap().history.composing());

        editor.scroll_to_hangul_page(&ctx, 100);
        let (offscreen, command) = frame(&ctx, &mut editor, size, vec![]);
        assert!(offscreen.platform_output.ime.is_some(), "keep the OS input method enabled offscreen");
        assert!(command.is_none());
        assert_eq!(editor.viewport_page(), 100);
        assert_eq!(editor.page, 1);
        assert!(press_control(&ctx, &mut editor, size, "‹ 이전").is_none());
        frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.viewport_page(), 99);
        assert!(editor.text.as_ref().unwrap().target == first);
        assert!(editor.text.as_ref().unwrap().history.composing());
    }

    #[test]
    fn hwpx_passive_page_click_keeps_ime_on_until_the_new_caret() {
        let ctx = Context::default();
        let size = vec2(1100.0, 900.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = "HWPX".into();
        editor.zoom = 55.0;
        let pixels = std::sync::Arc::new(ColorImage::filled([30, 40], Color32::WHITE));
        let reply = |page| json!({
            "page": page, "count": 2, "edit_digest": "synthetic", "width": 612, "height": 792,
            "objects": [{"id": page, "box": [0.20, 0.22, 0.8, 0.26], "text": "B",
                         "ink": [0.20, 0.22, 0.25, 0.26],
                         "glyph_boxes": [[0, [0.20, 0.22, 0.25, 0.26]]]}],
        });
        editor.update_background(&ctx, &reply(1), Some(pixels.clone())).unwrap();
        editor.scroll_to_hangul_page(&ctx, 2);
        frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.hangul_preview_request().unwrap()["number"], 2);
        editor.hangul_preview_reply(&ctx, Ok(reply(2)), Some(pixels.clone()));
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(output.platform_output.ime.is_none());
        let texture = editor.hangul_pages.preview_texture(2).unwrap();
        let (paper, viewport) = hangul_page_bounds(&output, texture);
        let point = paper.min + paper.size() * vec2(0.24, 0.24);
        assert!(viewport.contains(point));
        let button = |pressed| Event::PointerButton {
            pos: point, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
        };
        let (pressed, command) = frame(&ctx, &mut editor, size, vec![
            Event::PointerMoved(point), button(true), Event::Ime(ImeEvent::Enabled),
            Event::Ime(ImeEvent::Preedit("ㅎ".into())),
        ]);
        assert!(command.is_none());
        assert!(pressed.platform_output.ime.is_some());
        let (released, command) = frame(&ctx, &mut editor, size, vec![button(false)]);
        let Some(Command::Page(request)) = command else { panic!("activate the clicked page") };
        assert!(released.platform_output.ime.is_some());
        assert_eq!(request["number"], 2);
        let request = editor.sequence_request(request);
        let (waiting, _) = frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Preedit("하".into())), Event::Ime(ImeEvent::Preedit("한".into())),
        ]);
        assert!(waiting.platform_output.ime.is_some());
        let mut next = reply(2);
        next["request_sequence"] = request["sequence"].clone();
        editor.update_background(&ctx, &next, Some(pixels)).unwrap();
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![]);
        assert!(editor.text.as_ref().unwrap().history.composing());
        frame(&ctx, &mut editor, size, vec![
            Event::Ime(ImeEvent::Preedit(String::new())), Event::Ime(ImeEvent::Commit("한".into())),
        ]);
        assert_eq!(editor.text.as_ref().unwrap().value, "B한");
        assert!(editor.hangul_queued_input.is_empty());
    }

    #[test]
    fn hangul_scrollbar_drag_moves_without_switching_edit_pages() {
        let ctx = Context::default();
        ctx.style_mut(|style| {
            style.animation_time = 0.0;
            style.spacing.scroll = style::ScrollStyle::solid();
        });
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.count = 4;
        editor.zoom = 55.0;
        let size = vec2(1100.0, 900.0);
        frame(&ctx, &mut editor, size, vec![]);
        let (output, _) = frame(&ctx, &mut editor, size, vec![]);
        let (_, viewport) = hangul_page_bounds(&output, editor.image.as_ref().unwrap().id());
        let handle = output.shapes.iter().filter_map(|entry| match &entry.shape {
            Shape::Rect(shape) if shape.rect.width() < 25.0 && shape.rect.height() > 30.0
                && shape.rect.left() > viewport.right() - 22.0
                && shape.rect.center().y > viewport.top()
                && shape.rect.bottom() <= viewport.bottom() => Some(shape.rect),
            _ => None,
        }).min_by(|a, b| a.height().total_cmp(&b.height())).expect("vertical scroll handle");
        let start = handle.center();
        let pointer = |pos, pressed| Event::PointerButton {
            pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE,
        };
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(start)]);
        frame(&ctx, &mut editor, size, vec![pointer(start, true)]);
        let before = editor.hangul_pages.offset();
        assert!(frame(&ctx, &mut editor, size, vec![Event::PointerMoved(start + vec2(0.0, 1.0))]).1.is_none());
        let first = editor.hangul_pages.offset();
        assert!(first > before && first - before < 10.0);
        assert!(frame(&ctx, &mut editor, size, vec![Event::PointerMoved(start + vec2(0.0, 2.0))]).1.is_none());
        let second = editor.hangul_pages.offset();
        assert!(second > first && (second - first - (first - before)).abs() < 0.15);
        let far = start + vec2(0.0, viewport.height() * 0.55);
        frame(&ctx, &mut editor, size, vec![Event::PointerMoved(far)]);
        assert!(frame(&ctx, &mut editor, size, vec![pointer(far, false)]).1.is_none());
        assert!(editor.viewport_page() > 1);
        assert_eq!(editor.page, 1);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires macOS offscreen rendering, rhwp and a new synthetic DOCVERS_DB"]
    fn hangul_continuous_widget_edits_later_text_and_cells_and_reopens() {
        check_hangul_continuous_widget(true);
    }

    #[cfg(target_os = "macos")]
    #[test]
    #[ignore = "requires macOS offscreen rendering, the native Hangul worker and a new synthetic DOCVERS_DB"]
    fn native_hangul_continuous_body_drafts_save_and_reopen() {
        check_hangul_continuous_widget(false);
    }

    #[cfg(target_os = "macos")]
    fn check_hangul_continuous_widget(test_cells: bool) {
        use std::{path::{Path, PathBuf}, process::Command as Process, time::Duration};
        let db = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let directory = db.parent().unwrap();
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let python = crate::python(&root, None);
        assert!(Process::new(&python).current_dir(&root).args(["-c", r#"
import sys
from pathlib import Path
sys.path.insert(0, 'tests')
from qa.engine_contracts.hangul_regressions.test_hangul_continuous_pages import continuous_hangul_sample
continuous_hangul_sample(Path(sys.argv[1]))
"#]).arg(directory).status().unwrap().success());
        let ctx = Context::default();
        crate::configure(&ctx);
        let (bridge, worker) = crate::bridge::Bridge::start_worker(root, python, None, ctx.clone());
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, scope: 1, params }).unwrap();
            let reply = bridge.read.recv_timeout(Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            (reply.result.unwrap_or_else(|error| panic!("{op}: {error}")), reply.images.into_iter().next().flatten())
        };
        call("desktop_review", json!({"enabled": false}));
        let size = vec2(1200.0, 960.0);
        let mut raster = super::super::pixel_qa::Offscreen::new([1200, 960]);
        println!("Offscreen renderer {}", raster.renderer());
        for extension in qa_formats(&["hwp", "hwpx"]) {
            let file = directory.join(format!("continuous-4.{extension}"));
            let doc = call("register", json!({"file": file, "title": format!("Synthetic continuous {extension}")})).0;
            let base = call("detail", json!({"doc": doc, "branch": "main"})).0["branch"]["head_id"].clone();
            let open = |base, number| call("deck_open", json!({"doc": doc, "branch": "main", "base": base, "number": number}));
            let (opened, image) = open(base, 1);
            assert_eq!(opened["count"], 4);
            let mut editor = Editor::new(1, Id::new((extension, "continuous")), Format::Hangul, extension.to_uppercase());
            editor.update_background(&ctx, &opened, image).unwrap();
            editor.zoom = 55.0;
            let paint = |editor: &mut Editor, raster: &mut super::super::pixel_qa::Offscreen, events| {
                let (output, command) = frame(&ctx, editor, size, events);
                let visible = output.shapes.iter().filter_map(|entry| match &entry.shape {
                    Shape::Mesh(mesh) if mesh.texture_id != TextureId::default() =>
                        Some((mesh.texture_id, mesh.calc_bounds(), entry.clip_rect)),
                    _ => None,
                }).collect::<Vec<_>>();
                (visible, raster.render(&ctx, output), command)
            };
            let fill = |editor: &mut Editor| {
                let mut frames = Vec::new();
                while let Some(args) = editor.hangul_preview_request() {
                    let (frame, pixels) = call("hangul_page_preview", args);
                    editor.hangul_preview_reply(&ctx, Ok(frame.clone()), pixels);
                    frames.push(frame);
                }
                frames
            };
            let page_command = |editor: &mut Editor, command| {
                let Some(Command::Page(params)) = command else { panic!("expected a page command") };
                let args = editor.sequence_request(params);
                let (reply, image) = call("deck_page", args);
                editor.update_background(&ctx, &reply, image).unwrap();
                reply
            };
            let pointer = |point, pressed| Event::PointerButton {
                pos: point, button: PointerButton::Primary, pressed, modifiers: Modifiers::NONE,
            };

            let (initial, _, _) = paint(&mut editor, &mut raster, vec![]);
            let first_texture = editor.image.as_ref().unwrap().id();
            let viewport = initial.iter().find(|(id, _, _)| *id == first_texture).unwrap().2;
            let wheel = |unit, y| Event::MouseWheel { unit, delta: vec2(0.0, y), modifiers: Modifiers::NONE };
            let (_, _, command) = paint(&mut editor, &mut raster, vec![
                Event::PointerMoved(viewport.center()), wheel(MouseWheelUnit::Line, -1.0),
            ]);
            assert!(command.is_none());
            let offset = editor.hangul_pages.offset();
            paint(&mut editor, &mut raster, vec![wheel(MouseWheelUnit::Point, -1.0)]);
            assert!(editor.hangul_pages.offset() > offset);
            fill(&mut editor);
            let (visible, boundary, _) = paint(&mut editor, &mut raster, vec![]);
            let first = visible.iter().find(|(id, _, _)| *id == first_texture).unwrap();
            let second_texture = editor.hangul_pages.preview_texture(2).unwrap();
            let second = visible.iter().find(|(id, _, _)| *id == second_texture).unwrap();
            assert!(first.1.intersects(first.2) && second.1.intersects(second.2));
            assert!((second.1.top() - first.1.bottom() - 12.0).abs() < 0.1);
            boundary.save(directory.join(format!("{extension}-boundary.png"))).unwrap();
            println!("{extension} boundary page1 bottom {:.2}, page2 top {:.2}, viewport {:.2}..{:.2}",
                     first.1.bottom(), second.1.top(), viewport.top(), viewport.bottom());

            for number in [2, 3] {
                editor.scroll_to_hangul_page(&ctx, number);
                paint(&mut editor, &mut raster, vec![]);
                let frames = fill(&mut editor);
                // The bound frame may have arrived as a neighbor on the previous pass.
                let preview = frames.into_iter().find(|frame| frame["page"] == number)
                    .unwrap_or_else(|| call("hangul_page_preview",
                        json!({"number": number, "revision": editor.edit_digest})).0);
                let (visible, _, _) = paint(&mut editor, &mut raster, vec![]);
                let texture = editor.hangul_pages.preview_texture(number).unwrap();
                let canvas = visible.iter().find(|(id, _, _)| *id == texture).unwrap().1;
                let item = preview["objects"].as_array().unwrap().iter()
                    .filter_map(Object::read).find(|item| item.text.as_deref() == Some(&format!("본문 {number} 가나다"))).unwrap();
                let rows = super::super::docx_selection::hangul_rows(&item);
                let row = &rows[0];
                let point = canvas.lerp_inside(vec2(row.2[0], row.1));
                paint(&mut editor, &mut raster, vec![Event::PointerMoved(point), pointer(point, true)]);
                let (_, _, command) = paint(&mut editor, &mut raster, vec![pointer(point, false)]);
                assert!(matches!(&command, Some(Command::Page(args)) if args["number"] == number));
                let (_, _, waiting) = paint(&mut editor, &mut raster, vec![Event::Text("새".into())]);
                assert!(waiting.is_none());
                page_command(&mut editor, command);
                assert_eq!(editor.page, number);
                let (_, _, command) = paint(&mut editor, &mut raster, vec![]);
                assert!(command.is_none());
                let draft = editor.text_edit().unwrap();
                assert_eq!(draft["target"]["id"], item.target.id);
                assert_eq!(draft["text"], format!("새본문 {number} 가나다"));
                let rendered_draft = editor.hangul_draft_request(&ctx).map(|request| {
                    let (draft_frame, pixels) = call("deck_hangul_draft", request);
                    editor.apply_hangul_draft(&ctx, &draft_frame, pixels.clone());
                    let texture = editor.native_input_frame
                        .texture(editor.page, &editor.edit_digest, editor.text.as_ref().unwrap())
                        .expect("active native draft texture");
                    let (visible, edited, _) = paint(&mut editor, &mut raster, vec![]);
                    assert!(visible.iter().any(|(id, _, _)| *id == texture));
                    edited.save(directory.join(format!("{extension}-page-{number}-native-draft.png"))).unwrap();
                    (draft_frame, pixels)
                });
                if !test_cells {
                    assert!(rendered_draft.is_some(), "expected a native body draft on page {number}");
                }
                let apply = editor.request(&ctx, "page", json!(1));
                page_command(&mut editor, Some(apply));
                if let Some((frame, pixels)) = rendered_draft {
                    editor.apply_hangul_draft(&ctx, &frame, pixels);
                    assert!(editor.native_hangul_geometry(item.target).is_none());
                }

                if !test_cells {
                    continue;
                }
                paint(&mut editor, &mut raster, vec![]);
                let frames = fill(&mut editor);
                let cell_page = frames.iter().find(|frame| frame["page"] == number).unwrap();
                let (visible, _, _) = paint(&mut editor, &mut raster, vec![]);
                let texture = editor.hangul_pages.preview_texture(number).unwrap();
                let canvas = visible.iter().find(|(id, _, _)| *id == texture).unwrap().1;
                let table = &cell_page["tables"][0];
                let cell = &table["cells"][0];
                let row: super::super::docx_selection::Row = serde_json::from_value(cell["inline"]["rows"][0].clone()).unwrap();
                let point = canvas.lerp_inside(vec2((row.2[0] + row.2[1]) * 0.5, row.1));
                let address = &table["address"];
                paint(&mut editor, &mut raster, vec![Event::PointerMoved(point), pointer(point, true)]);
                let (_, _, command) = paint(&mut editor, &mut raster, vec![pointer(point, false)]);
                assert!(matches!(&command, Some(Command::Page(args)) if args["number"] == number));
                page_command(&mut editor, command);
                let (_, edited, command) = paint(&mut editor, &mut raster, vec![Event::Text("Q".into())]);
                assert!(command.is_none());
                edited.save(directory.join(format!("{extension}-page-{number}-edited.png"))).unwrap();
                let (_, _, command) = paint(&mut editor, &mut raster, doc_key(Key::Enter, Modifiers::NONE));
                assert!(matches!(&command, Some(Command::Page(args)) if args["number"] == number
                    && args["value"]["address"] == *address && args["value"]["coordinate"] == json!([0,0])));
                let committed = page_command(&mut editor, command);
                assert_eq!(committed["tables"][0]["cells"][0]["inline"]["text"].as_str().unwrap().matches('Q').count(), 1);
            }

            editor.scroll_to_hangul_page(&ctx, 4);
            paint(&mut editor, &mut raster, vec![]);
            fill(&mut editor);
            assert_eq!(editor.viewport_page(), 4);
            assert_eq!(editor.page, if test_cells { 3 } else { 1 });
            let save = editor.sequence_request(json!({"number": editor.page, "reason": "Continuous Hangul QA"}));
            let saved = call("deck_save", save).0;
            let (first, _) = open(saved["id"].clone(), 1);
            assert!(first["objects"].as_array().unwrap().iter().any(|item| item["text"] == "원본 첫 문단"));
            for number in [2, 3] {
                let (frame, _) = call("deck_page", json!({"number": number}));
                assert!(frame["objects"].as_array().unwrap().iter()
                    .any(|item| item["text"] == format!("새본문 {number} 가나다")));
                let text = frame["tables"][0]["cells"][0]["inline"]["text"].as_str().unwrap();
                assert_eq!(text.matches('Q').count(), usize::from(test_cells));
            }
            call("deck_close", json!({}));
            editor.release_fonts(&ctx);
        }
        bridge.shutdown();
        drop(bridge);
        worker.join().unwrap();
    }

    #[test]
    fn hangul_enter_before_existing_break_moves_following_line() {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.hangul_body_bottom = Some(0.9);
        editor.count = 1;
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.3, 0.8, 0.34], "text": "First\nSecond",
            "size": 10, "fonts": [[0, "", 10, null]],
            "baselines": [[0, 0.2, 0.313], [6, 0.2, 0.327]],
        }))
        .unwrap();
        editor.start_text(editor.objects[0].target, Some(5));
        frame(&ctx, &mut editor, size, vec![]);
        let baseline = |output: FullOutput, value: &str| {
            output
                .shapes
                .iter()
                .find_map(|entry| match &entry.shape {
                    Shape::Text(text) if text.galley.job.text == value => {
                        let row = text.galley.rows.last().unwrap();
                        Some(text.pos.y + row.pos.y + row.glyphs[0].pos.y)
                    }
                    _ => None,
                })
                .unwrap()
        };
        let before = baseline(frame(&ctx, &mut editor, size, vec![]).0, "First\nSecond");
        let enter = Event::Key {
            key: Key::Enter,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: Modifiers::SHIFT,
        };
        let after = baseline(
            frame(&ctx, &mut editor, size, vec![enter]).0,
            "First\n\nSecond",
        );
        assert!(
            after > before + 5.0,
            "the original second line moves below the inserted blank line"
        );
    }

    #[test]
    fn hangul_enter_and_typing_keep_the_middle_font_span() {
        let ctx = Context::default();
        let size = vec2(1050.0, 820.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.3, 0.8, 0.34], "text": "가나 다라 마바",
            "size": 10, "fonts": [[0, "", 10, null], [3, "", 18, null], [5, "", 10, null]],
        })).unwrap();
        editor.start_text(editor.objects[0].target, Some(2));
        frame(&ctx, &mut editor, size, vec![]);
        let font = |output: FullOutput, value: &str| {
            let byte = value.find('다').unwrap();
            output.shapes.iter().find_map(|shape| match &shape.shape {
                Shape::Text(text) if text.galley.job.text == value => text.galley.job.sections
                    .iter().find(|section| section.byte_range.contains(&byte))
                    .map(|section| section.format.font_id.clone()),
                _ => None,
            }).unwrap()
        };
        let before = font(frame(&ctx, &mut editor, size, vec![]).0, "가나 다라 마바");
        let key = |key| Event::Key {
            key, physical_key: None, pressed: true, repeat: false, modifiers: Modifiers::NONE,
        };
        let line_break = Event::Key {
            key: Key::Enter, physical_key: None, pressed: true, repeat: false, modifiers: Modifiers::SHIFT,
        };
        frame(&ctx, &mut editor, size, vec![line_break.clone()]);
        frame(&ctx, &mut editor, size, vec![Event::Text("첫".into())]);
        for _ in 0..3 {
            frame(&ctx, &mut editor, size, vec![key(Key::ArrowRight)]);
        }
        frame(&ctx, &mut editor, size, vec![line_break]);
        frame(&ctx, &mut editor, size, vec![Event::Text("둘".into())]);
        let (after, _) = frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.text.as_ref().unwrap().value, "가나\n첫 다라\n둘 마바");
        assert_eq!(font(after, "가나\n첫 다라\n둘 마바"), before);
    }

    #[test]
    fn hangul_enter_splits_the_paragraph_after_ime_commit_and_types_in_the_new_one() {
        let ctx = Context::default();
        let size = vec2(1080.0, 870.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.edit_digest = "before-split".into();
        editor.start_text(editor.objects[0].target, Some(2));
        frame(&ctx, &mut editor, size, vec![]);
        let enter = Event::Key {
            key: Key::Enter, physical_key: None, pressed: true, repeat: false, modifiers: Modifiers::NONE,
        };
        // The input method commits before Enter. The syllable stays in the first
        // paragraph, the split happens once and later typing waits for the new caret.
        let input = vec![
            Event::Ime(ImeEvent::Enabled),
            Event::Ime(ImeEvent::Preedit("한".into())),
            Event::Ime(ImeEvent::Commit("한".into())),
            Event::Ime(ImeEvent::Disabled),
            enter,
            Event::Text("다".into()),
        ];
        assert!(frame(&ctx, &mut editor, size, input).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "Bo한dy");
        let Some(Command::Page(request)) = frame(&ctx, &mut editor, size, vec![]).1 else {
            panic!("Hangul Enter must request a source paragraph split");
        };
        assert_eq!(request["operation"], "hangul_text_break");
        assert_eq!(request["value"]["digest"], "before-split");
        assert_eq!(request["selection"], json!([3, 3]));
        assert_eq!(request["text_edit"]["text"], "Bo한dy");
        let (waiting, command) = frame(&ctx, &mut editor, size, vec![Event::Text("라".into())]);
        assert!(command.is_none());
        let texture = editor.image.as_ref().unwrap().id();
        assert!(waiting.shapes.iter().any(|entry| matches!(
            &entry.shape, Shape::Mesh(mesh) if mesh.texture_id == texture
        )));
        assert!(waiting.shapes.iter().all(|entry| !matches!(
            &entry.shape, Shape::Text(draft) if draft.galley.job.text == "Bo한dy"
                && draft.galley.job.sections.iter().any(|section| section.format.color != Color32::TRANSPARENT)
        )), "the waiting frame must leave the existing page glyphs on its original raster");
        assert_eq!(editor.text.as_ref().unwrap().value, "Bo한dy");

        let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
        editor.update_background(&ctx, &json!({
            "page": 1, "count": 1, "edit_digest": "split", "width": 612, "height": 792,
            "objects": [
                {"id": 1, "box": [0.2, 0.3, 0.8, 0.32], "text": "Bo한"},
                {"id": 2, "box": [0.2, 0.33, 0.8, 0.35], "text": "dy"},
            ],
            "selected": {"id": 2}, "hangul_selection": [0, 0], "undo": true,
        }), Some(page)).unwrap();
        assert_eq!(editor.text.as_ref().unwrap().target.id, 2);
        assert!(frame(&ctx, &mut editor, size, vec![]).1.is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, "다라dy");
        assert_eq!(editor.selection(&ctx), Some([2, 2]));
    }

    #[test]
    fn hangul_enter_keeps_the_next_ime_composition_in_the_new_paragraph() {
        for commit_in_enter_frame in [false, true] {
            let ctx = Context::default();
            let size = vec2(1080.0, 870.0);
            let mut editor = fixture(Format::Hangul, &ctx);
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": [0.2, 0.3, 0.8, 0.32], "text": "앞뒤문단 B34",
                "native_body": true,
            })).unwrap();
            editor.start_text(editor.objects[0].target, Some(1));
            frame(&ctx, &mut editor, size, vec![]);
            frame(&ctx, &mut editor, size, vec![
                Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("한".into())),
            ]);
            assert!(editor.text.as_ref().unwrap().history.composing());

            let mut events = vec![
                Event::Ime(ImeEvent::Disabled), Event::Ime(ImeEvent::Commit("한".into())),
            ];
            if !commit_in_enter_frame {
                assert!(frame(&ctx, &mut editor, size, std::mem::take(&mut events)).1.is_none());
            }
            events.extend(doc_key(Key::Enter, Modifiers::NONE));
            events.extend([Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㄱ".into()))]);
            let mut command = frame(&ctx, &mut editor, size, events).1;
            if commit_in_enter_frame {
                assert!(command.is_none());
                command = frame(&ctx, &mut editor, size, vec![]).1;
            }
            let Some(Command::Page(request)) = command else {
                panic!("Enter must split the paragraph before the next IME composition");
            };
            assert_eq!(request["operation"], "hangul_text_break");
            assert_eq!(request["selection"], json!([2, 2]));
            assert_eq!(request["text_edit"]["text"], "앞한뒤문단 B34");

            assert!(frame(&ctx, &mut editor, size, vec![
                Event::Ime(ImeEvent::Disabled), Event::Ime(ImeEvent::Commit("글".into())),
            ]).1.is_none());
            let page = std::sync::Arc::new(ColorImage::filled([16, 16], Color32::WHITE));
            editor.update_background(&ctx, &json!({
                "page": 1, "count": 1, "edit_digest": "split", "width": 612, "height": 792,
                "objects": [
                    {"id": 1, "box": [0.2, 0.3, 0.8, 0.32], "text": "앞한", "native_body": true},
                    {"id": 2, "box": [0.2, 0.33, 0.8, 0.35], "text": "뒤문단 B34", "native_body": true},
                ],
                "selected": {"id": 2}, "hangul_selection": [0, 0], "undo": true,
            }), Some(page)).unwrap();
            for _ in 0..2 {
                assert!(frame(&ctx, &mut editor, size, vec![]).1.is_none());
            }
            let edit = editor.text.as_ref().unwrap();
            assert_eq!(edit.target.id, 2);
            assert_eq!(edit.value, "글뒤문단 B34");
            assert!(!edit.history.composing());
            assert_eq!(editor.selection(&ctx), Some([1, 1]));
        }
    }

    #[test]
    #[ignore = "requires document renderers and a fresh synthetic DOCVERS_DB"]
    fn vertical_key_inputs_survive_same_format_save_and_reopen() {
        use std::{path::{Path, PathBuf}, process::Command as Process, time::Duration};
        let db = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("synthetic DOCVERS_DB"));
        assert!(db.is_absolute() && !db.exists());
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..").canonicalize().unwrap();
        let shared = crate::shared_checkout(&root);
        let python = crate::python(&root, shared.as_deref());
        let ctx = Context::default();
        crate::configure(&ctx);
        let bridge = crate::bridge::Bridge::start(root.clone(), python.clone(), shared, ctx.clone());
        let call = |op, params| {
            bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
            let reply = bridge.read.recv_timeout(Duration::from_secs(45)).unwrap();
            assert_eq!(reply.op, op);
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}"))
        };
        call("desktop_review", json!({"enabled": false}));
        let size = vec2(1200.0, 960.0);
        for extension in qa_formats(&["hwp", "hwpx", "docx"]) {
            let hangul = extension != "docx";
            let line = if hangul { "가가가가가가" } else { "mmmmmm" };
            let ch = if hangul { "가" } else { "m" };
            let body = if hangul { format!("{line}\n{line}") } else { line.to_owned() };
            let path = db.with_extension(format!("source.{extension}"));
            assert!(Process::new(&python).current_dir(&root).args(["-c", r#"
import sys
from pathlib import Path
path = Path(sys.argv[1])
body = sys.argv[2]
sys.path.insert(0, 'tests')
if path.suffix == '.docx':
    from lxml import etree
    from test_docx_editor_selection import W, PART, run, blank_bytes, open_package, parse_part, rewrite_package
    with open_package(blank_bytes('docx')) as package:
        root = parse_part(package, PART)
        word_body = root.find(W + 'body')
        section = word_body.find(W + 'sectPr')
        for node in list(word_body):
            if node != section:
                word_body.remove(node)
        for value in (body, body + '2'):
            paragraph = etree.Element(W + 'p')
            section.addprevious(paragraph)
            run(paragraph, value)
        path.write_bytes(rewrite_package(package, {PART: root}))
else:
    from blank_documents import blank_hangul
    from desktop.exporting import convert_format
    from qa.engine_contracts.hwpx_ranges import rendered_sample
    data = rendered_sample(blank_hangul('hwpx'), body)
    path.write_bytes(convert_format('hwpx', 'hwp', data) if path.suffix == '.hwp' else data)
"#]).arg(&path).arg(&body).status().unwrap().success());
            let cases: &[(_, _, _, _, Option<&str>)] = if hangul {
                &[
                    ("within-up", Key::ArrowUp, 9, 3, None),
                    ("within-down", Key::ArrowDown, 2, 11, None),
                    ("paragraph-up", Key::ArrowUp, 0, 1, Some("보호 R78")),
                    ("paragraph-down", Key::ArrowDown, 7, 1, Some("후속 S90")),
                ]
            } else {
                &[
                    ("paragraph-up", Key::ArrowUp, 2, 3, Some("mmmmmm")),
                    ("paragraph-down", Key::ArrowDown, 2, 3, Some("mmmmmm2")),
                ]
            };
            for &(case, key, start, destination, neighbor) in cases {
                let source_body = if !hangul && key == Key::ArrowUp { "mmmmmm2" } else { &body };
                let doc = call("register", json!({"file": path, "title": format!("Synthetic {extension} {case}")}));
                let base = call("detail", json!({"doc": doc, "branch": "main"}))["branch"]["head_id"].clone();
                let opened = call("deck_open", json!({"doc": doc, "branch": "main", "base": base, "number": 1}));
                let mut editor = Editor::new(1, Id::new((extension, key)),
                    if hangul { Format::Hangul } else { Format::Word }, extension.to_uppercase());
                editor.update(&ctx, &opened).unwrap();
                let target = editor.objects.iter().find(|item| item.text.as_deref() == Some(source_body))
                    .expect("fixture source paragraph").target;
                editor.select(&ctx, Some(target), false, Some(start));
                frame(&ctx, &mut editor, size, vec![]);
                let mut typed = doc_key(Key::M, Modifiers::NONE);
                typed.insert(1, Event::Text(ch.into()));
                let arrows = doc_key(key, Modifiers::NONE);
                let arrow_frame = if !hangul && key == Key::ArrowDown {
                    typed.extend(arrows);
                    vec![]
                } else {
                    arrows
                };
                frame(&ctx, &mut editor, size, typed);
                assert_eq!(editor.selection(&ctx), Some([start + 1; 2]));
                let (_, page) = frame(&ctx, &mut editor, size, arrow_frame);
                let source = if let Some(neighbor) = neighbor {
                    let Some(Command::Page(params)) = page else {
                        panic!("{extension} {case}: first arrow must submit the departing paragraph");
                    };
                    frame(&ctx, &mut editor, size, vec![]);
                    assert_eq!(editor.text.as_ref().unwrap().value, neighbor);
                    Some(params)
                } else {
                    assert!(page.is_none());
                    None
                };
                let caret = editor.selection(&ctx);
                eprintln!("{extension} {case}: typed at {start}, first {key:?} -> {caret:?}, document revision {}", editor.edit_digest);
                assert_eq!(caret, Some([destination; 2]));
                let mut mark = doc_key(Key::X, Modifiers::NONE);
                mark.insert(1, Event::Text("X".into()));
                frame(&ctx, &mut editor, size, mark);
                let mut edited_body: Vec<char> = source_body.chars().collect();
                edited_body.insert(start, ch.chars().next().unwrap());
                let edited_body: String = edited_body.into_iter().collect();
                let mut expected: Vec<char> = neighbor.unwrap_or(&edited_body).chars().collect();
                expected.insert(destination, 'X');
                let expected: String = expected.into_iter().collect();
                if let Some(params) = source {
                    let rendered = call("deck_page", params);
                    editor.update(&ctx, &rendered).unwrap();
                    assert_eq!(editor.selection(&ctx), Some([destination + 1; 2]));
                }
                assert_eq!(editor.text.as_ref().unwrap().value, expected);
                assert!(editor.step_history(&ctx, false).is_none());
                assert!(!editor.text.as_ref().unwrap().value.contains('X'));
                assert!(editor.step_history(&ctx, true).is_none());
                assert_eq!(editor.text.as_ref().unwrap().value, expected);
                let saved = call("deck_save", json!({"number": 1, "reason": "Synthetic arrow QA", "text_edit": editor.text_edit()}));
                let exported = db.with_extension(format!("reopened-{case}.{extension}"));
                call("save", json!({"doc": doc, "version": saved["id"], "path": exported,
                    "format": extension, "overwrite": false}));
                let imported = call("register", json!({"file": exported, "title": "Reopened synthetic arrow QA"}));
                let version = call("detail", json!({"doc": imported, "branch": "main"}))["branch"]["head_id"].clone();
                let reopened = call("deck_open", json!({"doc": imported, "branch": "main", "base": version, "number": 1}));
                assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == expected));
                if neighbor.is_some() {
                    assert!(reopened["objects"].as_array().unwrap().iter().any(|item| item["text"] == edited_body));
                }
                eprintln!("{extension} {case}: reopened {expected:?}");
                call("deck_close", json!({}));
            }
        }
    }

    #[test]
    fn hangul_vertical_key_crosses_paragraph_with_unsaved_input() {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = "HWP".into();
        for (index, value) in ["aaaaaa", "bb", "cccccc"].into_iter().enumerate() {
            let top = 0.3 + index as f32 * 0.04;
            let glyphs: Vec<_> = value.chars().enumerate().map(|(offset, _)| {
                let left = 0.2 + offset as f32 * 0.012;
                json!([offset, [left, top, left + 0.012, top + 0.025]])
            }).collect();
            let object = Object::read(&json!({
                "id": index + 1, "box": [0.2, top, 0.8, top + 0.025],
                "text": value, "glyph_boxes": glyphs
            })).unwrap();
            if index == 0 {
                editor.objects.clear();
            }
            editor.objects.push(object);
        }
        let first = editor.objects[0].target;
        let short = editor.objects[1].target;
        let last = editor.objects[2].target;
        editor.select(&ctx, Some(first), false, Some(5));
        frame(&ctx, &mut editor, size, vec![]);
        frame(&ctx, &mut editor, size, vec![Event::Text("a".into())]);
        let (_, submitted) = frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, Modifiers::NONE));
        eprintln!("HWP Down after text: target {:?}, caret {:?}", editor.selected.map(|target| target.id), editor.selection(&ctx));
        let Some(Command::Page(params)) = submitted else {
            panic!("first Down should submit the edited paragraph and focus the next one");
        };
        assert_eq!(params["text_edit"]["text"], "aaaaaaa");
        assert!(editor.selected == Some(short));
        frame(&ctx, &mut editor, size, vec![]);
        assert_eq!(editor.selection(&ctx), Some([2; 2]));
        // A second arrow can arrive while the preceding paragraph is being rendered.
        frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, Modifiers::NONE));
        assert!(editor.selected == Some(short));
        editor.waiting = false;
        editor.pending_paragraph = None;
        frame(&ctx, &mut editor, size, vec![]);
        assert!(editor.selected == Some(last));
        assert!(editor.selection(&ctx).unwrap()[0] > 2, "preferred X should survive the short line");
        let boundary = editor.selection(&ctx);
        frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, Modifiers::NONE));
        assert_eq!(editor.selection(&ctx), boundary);
    }

    #[test]
    fn hangul_vertical_key_uses_reflowed_mixed_size_rows_and_keeps_shift_anchor() {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        let value = "wide word ".repeat(16);
        editor.objects[0] = Object::read(&json!({
            "id": 1, "box": [0.2, 0.25, 0.48, 0.8], "text": value, "size": 18,
        })).unwrap();
        let target = editor.objects[0].target;
        editor.select(&ctx, Some(target), false, Some(5));
        frame(&ctx, &mut editor, size, vec![]);
        editor.apply_text_size(&ctx, 36);
        let (paint, _) = frame(&ctx, &mut editor, size, vec![Event::Text("X".into())]);
        let draft = editor.text.as_ref().unwrap().value.clone();
        let galley = paint.shapes.iter().find_map(|entry| match &entry.shape {
            Shape::Text(shape) if shape.galley.text() == draft => Some(shape.galley.clone()),
            _ => None,
        }).expect("current draft galley");
        assert!(galley.rows.len() >= 3);
        let position = |editor: &Editor| {
            galley.layout_from_cursor(editor.text_range(&ctx).unwrap().primary).row
        };
        let original = editor.text_range(&ctx).unwrap().primary.index;
        let first = position(&editor);
        frame(&ctx, &mut editor, size, doc_key(Key::ArrowDown, Modifiers::SHIFT));
        assert_eq!(position(&editor), first + 1);
        assert_eq!(editor.text_range(&ctx).unwrap().secondary.index, original);
        frame(&ctx, &mut editor, size, doc_key(Key::ArrowUp, Modifiers::SHIFT));
        assert_eq!(editor.selection(&ctx), Some([original; 2]));
        frame(&ctx, &mut editor, size, doc_key(Key::ArrowUp, Modifiers::NONE));
        assert_eq!(position(&editor), first);
        assert_eq!(editor.text.as_ref().unwrap().value, draft);
    }

    #[test]
    fn hangul_vertical_key_after_text() {
        verify_hangul_vertical_after_input(false);
    }

    #[test]
    fn hangul_vertical_key_after_ime_commit() {
        verify_hangul_vertical_after_input(true);
    }

    fn verify_hangul_vertical_after_input(ime: bool) {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        editor.extension = "HWPX".into();
        let caret = |editor: &Editor| editor.selection(&ctx).unwrap()[1];
        for (key, destination) in [(Key::ArrowUp, 2), (Key::ArrowDown, 13)] {
            let original = if ime { "가가가가\n가가가가\n가가가가" } else { "aaaa\naaaa\naaaa" };
            editor.objects[0] = Object::read(&json!({
                "id": 1, "box": [0.2, 0.3, 0.8, 0.5], "text": original,
            })).unwrap();
            let target = editor.objects[0].target;
            editor.text = None;
            editor.select(&ctx, Some(target), false, Some(6));
            frame(&ctx, &mut editor, size, vec![]);
            let mut events = if ime {
                frame(&ctx, &mut editor, size, vec![
                    Event::Ime(ImeEvent::Enabled), Event::Ime(ImeEvent::Preedit("ㅎ".into())),
                ]);
                frame(&ctx, &mut editor, size, doc_key(key, Modifiers::NONE));
                assert_eq!(caret(&editor), 7, "candidate navigation must stay with the IME");
                vec![
                    Event::Ime(ImeEvent::Preedit(String::new())),
                    Event::Ime(ImeEvent::Commit("한".into())),
                ]
            } else {
                let mut events = doc_key(Key::A, Modifiers::NONE);
                events.insert(1, Event::Text("a".into()));
                events
            };
            events.extend(doc_key(key, Modifiers::NONE));
            events.push(Event::Text("!".into()));
            frame(&ctx, &mut editor, size, events);
            let immediate = caret(&editor);
            frame(&ctx, &mut editor, size, vec![]);
            eprintln!("HWPX {key:?} ime={ime} caret after first key: {immediate} -> {}", caret(&editor));
            assert_eq!(caret(&editor), destination, "{key:?}, IME={ime}");
            frame(&ctx, &mut editor, size, vec![]);
            let mut expected: Vec<char> = original.chars().collect();
            expected.insert(6, if ime { '한' } else { 'a' });
            expected.insert(destination, '!');
            assert_eq!(editor.text.as_ref().unwrap().value, expected.into_iter().collect::<String>());
        }
    }

    #[test]
    fn hangul_paragraph_navigation_reselects_without_losing_unsaved_text() {
        let ctx = Context::default();
        let size = vec2(940.0, 720.0);
        let mut editor = fixture(Format::Hangul, &ctx);
        frame(&ctx, &mut editor, size, vec![]);
        let (ui, _) = frame(&ctx, &mut editor, size, vec![]);
        assert!(
            !ui.shapes.iter().any(
                |shape| matches!(&shape.shape, Shape::Text(text) if text.galley.job.text == "B")
            )
        );
        let location = find_text(&ui.shapes, "1. Body");
        assert!(click(&ctx, &mut editor, size, location).is_none());
        assert!(matches!(editor.selected, Some(Target { id: 1, .. })));
        frame(&ctx, &mut editor, size, vec![Event::Text(" text".into())]);
        let edited = editor.text.as_ref().unwrap().value.clone();
        assert!(edited.contains(" text"));
        assert!(click(&ctx, &mut editor, size, location).is_none());
        assert_eq!(editor.text.as_ref().unwrap().value, edited);
    }
}
