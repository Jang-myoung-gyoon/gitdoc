use super::{Command, Editor, Format};
use crate::pages::PageImage;
use eframe::egui::*;
use serde_json::{Value, json};
use std::{collections::BTreeMap, ops::Range};

const MARGIN: f32 = 12.0;
const GAP: f32 = 12.0;
const CACHE_PAGES: usize = 8;
const CACHE_PIXELS: usize = 16 * 1024 * 1024;

#[derive(Clone, Copy)]
struct PageSlot {
    top: f32,
    height: f32,
}

impl PageSlot {
    fn bottom(self) -> f32 {
        self.top + self.height
    }
}

struct Geometry {
    slots: Vec<PageSlot>,
    height: f32,
}

impl Geometry {
    fn new(ratios: &[f32], width: f32) -> Self {
        let mut top = MARGIN;
        let slots = ratios
            .iter()
            .map(|ratio| {
                let slot = PageSlot {
                    top,
                    height: width * ratio,
                };
                top = slot.bottom() + GAP;
                slot
            })
            .collect();
        Self {
            slots,
            height: top - GAP + MARGIN,
        }
    }

    fn visible(&self, viewport: Range<f32>) -> Range<usize> {
        let start = self
            .slots
            .partition_point(|slot| slot.bottom() <= viewport.start);
        let end = self.slots.partition_point(|slot| slot.top < viewport.end);
        start..end
    }

    fn page_at(&self, offset: f32) -> usize {
        self.slots
            .partition_point(|slot| slot.bottom() + GAP <= offset)
            .min(self.slots.len() - 1)
            + 1
    }

    fn anchor(&self, offset: f32) -> Anchor {
        let page = self.page_at(offset);
        let slot = self.slots[page - 1];
        let within = offset - slot.top;
        Anchor {
            page,
            fraction: (within / slot.height).clamp(0.0, 1.0),
            padding: within - within.clamp(0.0, slot.height),
        }
    }

    fn offset(&self, anchor: Anchor) -> f32 {
        let survived = anchor.page <= self.slots.len();
        let slot = self.slots[anchor.page.min(self.slots.len()) - 1];
        slot.top + slot.height * if survived { anchor.fraction } else { 1.0 } + anchor.padding
    }
}

#[derive(Clone, Copy)]
struct Anchor {
    page: usize,
    fraction: f32,
    padding: f32,
}

struct Preview {
    image: TextureHandle,
    geometry: HitGeometry,
    pixels: usize,
}

#[derive(Clone, PartialEq)]
struct HitGeometry {
    objects: Value,
    tables: Value,
}

impl HitGeometry {
    fn read(frame: &Value) -> Self {
        Self {
            objects: frame["objects"].clone(),
            tables: frame["tables"].clone(),
        }
    }
}

struct Click {
    page: usize,
    point: [f32; 2],
    extend: bool,
    geometry: HitGeometry,
}

#[derive(Default)]
pub(super) struct Strip {
    ratios: Vec<Option<f32>>,
    default_ratio: Option<f32>,
    geometry_dirty: bool,
    geometry: Option<Geometry>,
    width: f32,
    offset: f32,
    current: usize,
    jump: Option<usize>,
    jumped_to: Option<usize>,
    scroll_id: Option<Id>,
    previews: BTreeMap<usize, Preview>,
    active_geometry: Option<HitGeometry>,
    native: bool,
    pub(super) active_viewport: Option<(usize, f32, [f32; 4])>,
    wanted: Vec<usize>,
    failed: Vec<usize>,
    in_flight: Option<(String, usize)>,
    click: Option<Click>,
    pressing_page: bool,
}

fn ratio(width: f32, height: f32) -> Option<f32> {
    let ratio = height / width;
    (width > 0.0 && height > 0.0 && ratio.is_finite()).then_some(ratio)
}

impl Strip {
    pub(super) fn clicking(&self) -> bool {
        self.click.is_some()
    }

    pub(super) fn pressing_page(&self) -> bool {
        self.pressing_page
    }

    pub(super) fn cancel_click(&mut self) -> bool {
        let was_clicking = self.click.take().is_some();
        std::mem::take(&mut self.pressing_page) || was_clicking
    }

    #[cfg(test)]
    pub(super) fn offset(&self) -> f32 {
        self.offset
    }

    #[cfg(test)]
    pub(super) fn preview_texture(&self, page: usize) -> Option<TextureId> {
        self.previews.get(&page).map(|preview| preview.image.id())
    }

    pub(super) fn retain_active(&mut self, page: usize, image: &TextureHandle, pixels: &PageImage) {
        let Some(geometry) = self.active_geometry.take() else {
            return;
        };
        let pixels = pixels.size[0] * pixels.size[1];
        if self.previews.len() < CACHE_PAGES
            && self
                .previews
                .values()
                .map(|preview| preview.pixels)
                .sum::<usize>()
                + pixels
                <= CACHE_PIXELS
        {
            self.previews.insert(
                page,
                Preview {
                    image: image.clone(),
                    geometry,
                    pixels,
                },
            );
        }
    }

    pub(super) fn update(
        &mut self,
        page: usize,
        count: usize,
        revision_changed: bool,
        size: [f32; 2],
        frame: &Value,
        retained_prefix: usize,
    ) {
        if self.geometry.is_none() && self.jump.is_none() {
            self.jump = Some(page);
        }
        let native = frame["native_frame"].is_object();
        if revision_changed || native != self.native {
            let prefix = if native == self.native { retained_prefix } else { 0 };
            self.ratios.truncate(prefix);
            self.previews.retain(|&page, _| page <= prefix);
            self.wanted.clear();
            self.failed.clear();
        }
        self.native = native;
        self.geometry_dirty = true;
        self.ratios.resize(count, None);
        if let Some(sizes) = frame["hangul_page_sizes"]
            .as_array()
            .filter(|sizes| sizes.len() == count)
        {
            for (slot, size) in self.ratios.iter_mut().zip(sizes) {
                if let (Some(w), Some(h)) = (size[0].as_f64(), size[1].as_f64()) {
                    *slot = ratio(w as f32, h as f32);
                }
            }
        }
        self.remember_ratio(page, size);
        self.default_ratio = self.default_ratio.or_else(|| ratio(size[0], size[1]));
        self.previews.remove(&page);
        self.active_geometry = Some(HitGeometry::read(frame));
    }

    fn remember_ratio(&mut self, page: usize, [width, height]: [f32; 2]) {
        if let Some(next) = ratio(width, height)
            && let Some(previous) = self.ratios.get_mut(page - 1)
            && previous.is_none_or(|previous| (previous - next).abs() > 0.001)
        {
            *previous = Some(next);
            self.geometry_dirty = true;
        }
    }

    fn arrange(&mut self, count: usize, width: f32, fallback: f32) -> Option<f32> {
        let changed = self.geometry_dirty
            || width != self.width
            || self
                .geometry
                .as_ref()
                .is_none_or(|old| old.slots.len() != count);
        let anchor = changed
            .then(|| self.geometry.as_ref().map(|old| old.anchor(self.offset)))
            .flatten();
        if changed {
            self.width = width;
            self.ratios.resize(count, None);
            let fallback = *self.default_ratio.get_or_insert(fallback);
            let ratios: Vec<_> = self
                .ratios
                .iter()
                .map(|ratio| ratio.unwrap_or(fallback))
                .collect();
            self.geometry = Some(Geometry::new(&ratios, width));
            self.geometry_dirty = false;
        }
        let geometry = self.geometry.as_ref().unwrap();
        if let Some(page) = self.jump.take() {
            self.jumped_to = Some(page.min(count));
            return Some(if page <= 1 {
                0.0
            } else {
                geometry.slots[page.min(count) - 1].top
            });
        }
        anchor.map(|anchor| geometry.offset(anchor))
    }

    fn keep_near(&mut self, viewport_height: f32, count: usize, active: usize) {
        let geometry = self.geometry.as_ref().unwrap();
        let visible = geometry.visible(self.offset..self.offset + viewport_height);
        self.current =
            if let Some(page) = self.jumped_to.filter(|&page| visible.contains(&(page - 1))) {
                page
            } else if self.offset > 0.0 && self.offset + viewport_height >= geometry.height - 0.5 {
                count
            } else {
                geometry.page_at(self.offset + 1.0)
            };
        let nearby = visible.start.saturating_sub(1)..(visible.end + 1).min(count);
        self.wanted = visible
            .clone()
            .chain(nearby.filter(|index| !visible.contains(index)))
            .map(|index| index + 1)
            .filter(|&page| page != active)
            .take(CACHE_PAGES)
            .collect();
        self.failed.retain(|page| self.wanted.contains(page));
        self.previews.retain(|page, _| self.wanted.contains(page));
    }

    fn insert_preview(&mut self, ctx: &Context, page: usize, frame: &Value, image: PageImage) {
        let pixels = image.size[0] * image.size[1];
        let rank = |page| {
            self.wanted
                .iter()
                .position(|&wanted| wanted == page)
                .unwrap_or(usize::MAX)
        };
        while self
            .previews
            .values()
            .map(|preview| preview.pixels)
            .sum::<usize>()
            + pixels
            > CACHE_PIXELS
            || self.previews.len() >= CACHE_PAGES
        {
            let Some(last) = self.previews.keys().copied().max_by_key(|&page| rank(page)) else {
                return;
            };
            if rank(last) < rank(page) {
                self.failed.push(page);
                return;
            }
            self.previews.remove(&last);
        }
        self.previews.insert(
            page,
            Preview {
                image: ctx.load_texture(
                    "hangul-page-preview",
                    ImageData::Color(image),
                    TextureOptions::LINEAR,
                ),
                geometry: HitGeometry::read(frame),
                pixels,
            },
        );
    }
}

impl Editor {
    pub(crate) fn needs_font_preview(&self) -> bool {
        !self.hangul_pages.native
    }

    pub(crate) fn viewport_page(&self) -> usize {
        if self.format == Format::Hangul && self.hangul_pages.current > 0 {
            self.hangul_pages.current
        } else {
            self.page
        }
    }

    pub(super) fn scroll_to_hangul_page(&mut self, ctx: &Context, page: usize) {
        self.hangul_pages.jump = Some(page);
        self.hangul_reveal_caret = false;
        ctx.request_repaint();
    }

    pub(crate) fn hangul_preview_request(&mut self) -> Option<Value> {
        if self.format != Format::Hangul
            || !self.engine_ready()
            || self.saving
            || self.closing
            || self.edit_digest.is_empty()
            || self.hangul_pages.in_flight.is_some()
        {
            return None;
        }
        let strip = &mut self.hangul_pages;
        let number = strip
            .wanted
            .iter()
            .copied()
            .find(|page| !strip.previews.contains_key(page) && !strip.failed.contains(page))?;
        strip.in_flight = Some((self.edit_digest.clone(), number));
        Some(json!({"number": number, "revision": self.edit_digest}))
    }

    pub(crate) fn hangul_preview_reply(
        &mut self,
        ctx: &Context,
        result: Result<Value, String>,
        image: Option<PageImage>,
    ) {
        let strip = &mut self.hangul_pages;
        let Some((revision, page)) = strip.in_flight.take() else {
            return;
        };
        if revision == self.edit_digest && page != self.page && strip.wanted.contains(&page) {
            match (result, image) {
                (Ok(frame), Some(image))
                    if frame["edit_digest"].as_str() == Some(revision.as_str())
                        && frame["page"].as_u64() == Some(page as u64)
                        && frame["native_frame"].is_object() == strip.native =>
                {
                    strip.remember_ratio(
                        page,
                        [
                            frame["width"].as_f64().unwrap_or_default() as f32,
                            frame["height"].as_f64().unwrap_or_default() as f32,
                        ],
                    );
                    strip.insert_preview(ctx, page, &frame, image);
                }
                _ => strip.failed.push(page),
            }
        }
        ctx.request_repaint();
    }

    pub(super) fn hangul_strip(
        &mut self, ui: &mut Ui, mut scroll: ScrollArea, keep_body_focus: bool,
    ) -> Option<Command> {
        if self.count == 0 || self.image.is_none() {
            return None;
        }
        let width = (ui.available_width() - 24.0).clamp(180.0, 700.0) * self.zoom / 100.0;
        let left = ((ui.available_width() - width) / 2.0).max(0.0);
        let offset = self
            .hangul_pages
            .arrange(self.count, width, self.height / self.width);
        let max =
            (self.hangul_pages.geometry.as_ref().unwrap().height - ui.available_height()).max(0.0);
        if let Some(offset) = offset {
            scroll = scroll.vertical_scroll_offset(offset.clamp(0.0, max));
        }

        let on_scroll_bar = self.hangul_pages.scroll_id.is_some_and(|id| {
            ui.input(|input| input.pointer.interact_pos())
                .is_some_and(|point| {
                    (0..2_usize).any(|axis| {
                        ui.ctx()
                            .read_response(id.with(axis))
                            .is_some_and(|bar| bar.interact_rect.contains(point))
                    })
                })
        });
        let output = scroll.show_viewport(ui, |ui, viewport| {
            let geometry = self.hangul_pages.geometry.as_ref().unwrap();
            let origin = ui.max_rect().min + vec2(left, 0.0);
            let rect = |slot: PageSlot| {
                Rect::from_min_size(origin + vec2(0.0, slot.top), vec2(width, slot.height))
            };
            let active = rect(geometry.slots[self.page - 1]);
            let clipped = active.intersect(ui.clip_rect());
            self.hangul_pages.active_viewport = clipped.is_positive().then(|| (
                self.page, self.zoom, [
                    (clipped.left() - active.left()) / active.width(),
                    (clipped.top() - active.top()) / active.height(),
                    (clipped.right() - active.left()) / active.width(),
                    (clipped.bottom() - active.top()) / active.height(),
                ],
            ));
            let visible = geometry.visible(viewport.top()..viewport.bottom());
            ui.set_min_size(vec2(left + width, geometry.height));
            let mut click = None;
            let mut press_position = None;
            let can_queue_press = self.hangul_click_allows_ime(ui) && !self.hangul_composing();
            for index in visible {
                let number = index + 1;
                if number == self.page {
                    continue;
                }
                let canvas = rect(geometry.slots[index]);
                let preview = self.hangul_pages.previews.get(&number);
                self.paint_paper(ui, canvas, preview.map(|preview| preview.image.id()));
                if let Some(preview) = preview {
                    #[cfg(target_os = "macos")]
                    if can_queue_press {
                        crate::ime_reset::register_hangul_body_click_area(ui, canvas);
                    }
                    let response = ui.interact(
                        canvas,
                        ui.id().with(("hangul-sheet", number)),
                        Sense::click(),
                    );
                    if can_queue_press && response.is_pointer_button_down_on()
                        && ui.input(|input| input.pointer.primary_down())
                    {
                        press_position = ui.input(|input| input.pointer.press_origin());
                    }
                    if response.clicked() && let Some(point) = response.interact_pointer_pos()
                    {
                        click = Some(Click {
                            page: number,
                            point: [
                                (point.x - canvas.left()) / width,
                                (point.y - canvas.top()) / canvas.height(),
                            ],
                            extend: ui.input(|input| input.modifiers.shift),
                            geometry: preview.geometry.clone(),
                        });
                    }
                }
            }

            let click_position = self.hangul_pages.click.as_ref().or(click.as_ref()).and_then(|click| {
                let canvas = rect(*geometry.slots.get(click.page - 1)?);
                Some(canvas.lerp_inside(vec2(click.point[0], click.point[1])))
            });
            let preserve_focus = keep_body_focus || on_scroll_bar || click.is_some() && self.hangul_composing();
            let command = self
                .resolve_hangul_click(ui, active)
                .or_else(|| click.and_then(|click| self.begin_hangul_click(ui.ctx(), click)));
            let was_pressing = std::mem::replace(&mut self.hangul_pages.pressing_page, press_position.is_some());
            if self.hangul_pages.pressing_page {
                self.defer_hangul_input(ui.ctx());
            } else if was_pressing && !self.hangul_pages.clicking() {
                self.hangul_queued_input.clear();
            }
            if let Some(point) = press_position.or(click_position.filter(|_| self.hangul_pages.clicking()))
                && self.pending_insertion.is_none() && self.inline_cell.is_none()
                && ui.input(|input| input.focused)
            {
                // The real caret is resolved against the new page. Keep native
                // composition alive in the meantime while keyboard input queues.
                publish_ime_at(ui, point, 1.0);
                #[cfg(target_os = "macos")]
                crate::ime_reset::accept_hangul_body_input(ui.ctx());
            }
            if let Some(command) = command {
                self.defer_hangul_input(ui.ctx());
                self.paint_paper(ui, active, self.canvas_texture());
                return Some(command);
            }
            // Keep the active text widget alive, including when it is clipped by
            // scrolling, so its focus, selection and IME keep their address.
            if ui.is_rect_visible(active)
                || self.text.is_some()
                || self.inline_cell.is_some()
                || self.reveal.is_some()
                || self.reveal_table
                || self.hangul_reveal_caret
            {
                let mut child = ui.new_child(
                    UiBuilder::new()
                        .id_salt(("hangul-active", self.page))
                        .max_rect(active),
                );
                child.set_clip_rect(ui.clip_rect());
                if preserve_focus {
                    let previous = ui.memory_mut(|memory| {
                        std::mem::replace(
                            &mut memory.options.input_options.surrender_focus_on,
                            SurrenderFocusOn::Never,
                        )
                    });
                    let command = self.canvas_at(&mut child, active);
                    ui.memory_mut(|memory| {
                        memory.options.input_options.surrender_focus_on = previous
                    });
                    return command;
                }
                return self.canvas_at(&mut child, active);
            }
            None
        });
        // A jump to the end can show several short pages at the same offset.
        // Keep the requested page selected until the viewport actually moves.
        let expected = offset.unwrap_or(self.hangul_pages.offset).clamp(0.0, max);
        if (output.state.offset.y - expected).abs() > 0.01 {
            self.hangul_pages.jumped_to = None;
        }
        self.hangul_pages.scroll_id = Some(output.id);
        self.hangul_pages.offset = output.state.offset.y;
        self.hangul_pages
            .keep_near(output.inner_rect.height(), self.count, self.page);
        output.inner
    }

    fn hangul_composing(&self) -> bool {
        self.text
            .as_ref()
            .is_some_and(|edit| edit.history.composing())
            || self
                .inline_cell
                .as_ref()
                .is_some_and(super::table_cells::InlineCell::composing)
    }

    fn begin_hangul_click(&mut self, ctx: &Context, click: Click) -> Option<Command> {
        if !self.engine_ready()
            || self.saving
            || self.closing
            || self.hangul_pages.clicking()
            || self.hangul_composing()
        {
            return None;
        }
        self.hangul_pages.click = Some(click);
        if self
            .inline_cell
            .as_ref()
            .is_some_and(super::table_cells::InlineCell::changed)
        {
            return self.finish_inline(ctx, None);
        }
        self.request_hangul_click_page(ctx)
    }

    fn request_hangul_click_page(&mut self, ctx: &Context) -> Option<Command> {
        let page = self.hangul_pages.click.as_ref()?.page;
        let insertion = self.pending_insertion.clone();
        let command = self.request(ctx, "page", json!(page));
        self.pending_insertion = insertion;
        Some(command)
    }

    fn resolve_hangul_click(&mut self, ui: &mut Ui, canvas: Rect) -> Option<Command> {
        if !self.engine_ready() {
            return None;
        }
        let click = self.hangul_pages.click.as_ref()?;
        if click.page != self.page && click.page <= self.count {
            return self.request_hangul_click_page(ui.ctx());
        }
        let click = self.hangul_pages.click.take().unwrap();
        // Even unchanged bytes can be laid out by a different backend after a
        // fallback. Resolve the click only against matching authoritative geometry.
        if click.page != self.page
            || self.hangul_pages.active_geometry.as_ref() != Some(&click.geometry)
        {
            self.error = Some(
                "편집을 반영한 뒤 쪽 배치가 변경되었습니다. 입력 위치를 다시 선택하세요.".into(),
            );
            self.hangul_queued_input.clear();
            return None;
        }
        let point = canvas.lerp_inside(vec2(click.point[0], click.point[1]));
        if self.pending_insertion.is_none()
            && !click.extend
            && !self.text.as_ref().is_some_and(|edit| edit.changed() || edit.history.composing())
        {
            // A click on a shape or table border of another page selects that object
            // once the page is active, as the same click would on the active canvas.
            let objects = &self.objects;
            let text_at = |point| objects.iter().any(|item| {
                item.text.is_some() && item.ink.is_some_and(|ink| super::project(canvas, ink).contains(point))
            });
            if let Some((kind, address)) = self.page_moves.select_at(canvas, point, text_at) {
                if kind == "shape"
                    && let Some(index) = self.page_shapes.iter().position(|shape| shape.address == address)
                {
                    self.selected_shape = Some(index);
                    self.shape_size = self.page_shapes[index].size;
                    self.doc_picture_xy = self.page_shapes[index].xy;
                    self.doc_picture_crop = self.page_shapes[index].crop;
                }
                self.hangul_queued_input.clear();
                ui.ctx().request_repaint();
                return None;
            }
        }
        let caret = self.rendered_cursor_at(canvas, point).or_else(|| {
            self.hit(canvas, point)
                .filter(|target| {
                    self.objects
                        .iter()
                        .any(|item| item.target == *target && item.blank_caret)
                })
                .map(|target| (target, text::CCursor::new(0)))
        });
        let command = if let Some((operation, value)) = self.pending_insertion.take() {
            if let Some((target, cursor)) =
                caret.filter(|(target, _)| self.can_anchor_insertion(*target))
            {
                Some(self.request_at(ui.ctx(), operation, value, Some((target, cursor.index))))
            } else {
                self.pending_insertion = Some((operation, value));
                self.error = Some("삽입 위치를 확인할 수 있는 본문 줄을 클릭하세요.".into());
                None
            }
        } else {
            let (handled, command) = self.click_inline_cell(ui, canvas, point, click.extend);
            if handled {
                command
            } else if let Some((target, cursor)) = caret {
                let command =
                    self.move_doc_caret(ui.ctx(), target, text::CCursorRange::one(cursor));
                self.reveal = None;
                command
            } else {
                None
            }
        };
        if self.text.is_some() || self.inline_cell.is_some() {
            ui.input_mut(|input| {
                input
                    .events
                    .splice(0..0, self.hangul_queued_input.drain(..));
            });
        } else {
            self.hangul_queued_input.clear();
        }
        command
    }
}

pub(super) fn keep_ime_on_clipped_page(ui: &Ui, rendered: &text_edit::TextEditOutput) {
    if rendered.response.has_focus() && let Some(range) = rendered.cursor_range {
        publish_caret_ime(ui, rendered, range);
    }
}

/// A click that places the body caret makes the text widget hover-only for the
/// press and release frames, so egui publishes no IME request and winit turns the
/// OS input method off. eframe only runs another frame when an event arrives, so
/// the first key after the click could reach the window with the input method still
/// off: 2-Set Korean then delivers `r` as a bare ㄱ, and the next key starts a new
/// syllable (ㄱㅏ instead of 가). Keep the input method on at the caret the click
/// is placing; keyboard input of these frames is replayed to the focused editor.
pub(super) fn keep_ime_through_caret_click(
    ui: &Ui,
    rendered: &text_edit::TextEditOutput,
    range: Option<text::CCursorRange>,
) {
    let range = range.unwrap_or_else(|| text::CCursorRange::one(text::CCursor::new(0)));
    publish_caret_ime(ui, rendered, range);
}

fn publish_caret_ime(ui: &Ui, rendered: &text_edit::TextEditOutput, range: text::CCursorRange) {
    let caret = rendered
        .galley
        .pos_from_cursor(range.primary)
        .translate(rendered.galley_pos.to_vec2());
    publish_ime_at(ui, caret.center(), caret.height());
}

fn publish_ime_at(ui: &Ui, point: Pos2, height: f32) {
    if ui.ctx().output(|output| output.ime.is_some()) {
        return;
    }
    let rect = Rect::from_center_size(ui.clip_rect().clamp(point), vec2(1.0, height.max(1.0)));
    let transform = ui
        .ctx()
        .layer_transform_to_global(ui.layer_id())
        .unwrap_or_default();
    ui.ctx().output_mut(|output| {
        output.ime = Some(output::IMEOutput {
            rect: transform * rect,
            cursor_rect: transform * rect,
        });
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn estimated_and_mixed_sizes_keep_the_visible_anchor() {
        let mut strip = Strip::default();
        strip.arrange(100, 500.0, 1.4);
        let geometry = strip.geometry.as_ref().unwrap();
        strip.offset = geometry.slots[53].top + 140.0;
        let anchor = geometry.anchor(strip.offset);

        // An earlier page's late frame provides its true height. A delayed
        // raster of an already measured page does not alter its slot.
        strip.remember_ratio(3, [720.0, 420.0]);
        let adjusted = strip.arrange(100, 500.0, 1.4).unwrap();
        let geometry = strip.geometry.as_ref().unwrap();
        assert_eq!(geometry.page_at(adjusted), 54);
        assert!((geometry.anchor(adjusted).fraction - anchor.fraction).abs() < 0.0001);
        strip.offset = adjusted;
        assert!(strip.arrange(100, 500.0, 1.4).is_none());

        strip.offset = strip.arrange(101, 950.0, 1.4).unwrap();
        let geometry = strip.geometry.as_ref().unwrap();
        assert_eq!(geometry.page_at(strip.offset), 54);
        assert!((geometry.anchor(strip.offset).fraction - anchor.fraction).abs() < 0.0001);
        strip.offset = geometry.slots[100].top + 13.0;
        let adjusted = strip.arrange(100, 950.0, 1.4).unwrap();
        assert_eq!(strip.geometry.as_ref().unwrap().page_at(adjusted), 100);
    }

    #[test]
    fn hundred_pages_keep_requests_and_pixels_within_the_visible_window() {
        let ctx = Context::default();
        let mut editor = Editor::new(1, Id::new("large-hangul"), Format::Hangul, "HWPX".into());
        editor.waiting = false;
        editor.edit_digest = "old".into();
        editor.count = 100;
        editor.hangul_pages.arrange(100, 350.0, 1.4);
        let image = std::sync::Arc::new(ColorImage::filled([1024, 1024], Color32::WHITE));
        let frame = |page, revision| {
            json!({
                "page": page, "edit_digest": revision, "width": 500, "height": 700,
            })
        };
        for i in (0..100).chain((0..100).rev()) {
            let strip = &mut editor.hangul_pages;
            strip.offset = strip.geometry.as_ref().unwrap().slots[i].top;
            strip.keep_near(650.0, 100, 1);
            let wanted = strip.wanted.clone();
            assert!(wanted.len() <= 4);
            assert!(
                wanted
                    .iter()
                    .all(|&page| (i.max(1)..=i + 3).contains(&page))
            );
            while let Some(request) = editor.hangul_preview_request() {
                assert!(editor.hangul_preview_request().is_none());
                let page = request["number"].as_u64().unwrap() as usize;
                assert!(wanted.contains(&page));
                editor.hangul_preview_reply(&ctx, Ok(frame(page, "old")), Some(image.clone()));
            }
            let previews = &editor.hangul_pages.previews;
            assert!(previews.len() <= CACHE_PAGES);
            assert!(previews.values().map(|p| p.pixels).sum::<usize>() <= CACHE_PIXELS);
            assert!(previews.keys().all(|page| wanted.contains(page)));
        }
        editor.hangul_pages.previews.clear();
        let pending = editor.hangul_preview_request().unwrap();
        editor.edit_digest = "new".into();
        editor.hangul_preview_reply(
            &ctx,
            Ok(frame(pending["number"].as_u64().unwrap() as usize, "old")),
            Some(image),
        );
        assert!(editor.hangul_pages.previews.is_empty());
        assert_eq!(editor.hangul_preview_request().unwrap()["revision"], "new");
    }
}
