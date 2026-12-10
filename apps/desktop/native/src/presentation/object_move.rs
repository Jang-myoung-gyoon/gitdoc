use super::*;

#[derive(serde::Deserialize)]
pub(super) struct Destination {
    address: Vec<u32>,
    edge: String,
    line: Option<[f32; 3]>,
    offset: Option<u32>,
    row: Option<[f32; 2]>,
    #[serde(default)]
    stops: Vec<(u32, f32)>,
    /// Rendered whitespace between the two source blocks of a paragraph boundary.
    #[serde(default)]
    band: Option<[f32; 2]>,
}

#[derive(serde::Deserialize)]
pub(super) struct PageObject {
    kind: String,
    address: Vec<u32>,
    #[serde(rename = "box")]
    bounds: [f32; 4],
    targets: Vec<Destination>,
    reason: Option<String>,
    #[serde(default)]
    resize: bool,
}

struct Drag {
    index: usize,
    press: Pos2,
    canvas: Rect,
    /// Axes a resize drag changes: `[width, height]`. `None` for a move.
    resize: Option<[bool; 2]>,
}

/// Width of the grab band on each side of a resizable edge, in screen points.
const EDGE_GRAB: f32 = 5.0;

/// Which size axes a press at `point` grabs on `bounds`: the bottom-right corner
/// (including the drawn handle), the right edge or the bottom edge.
fn resize_axes(bounds: Rect, point: Pos2) -> Option<[bool; 2]> {
    let corner = Rect::from_min_max(bounds.max - vec2(6.0, 6.0), bounds.max + vec2(12.0, 12.0));
    if corner.contains(point) || resize_handle(bounds).contains(point) {
        return Some([true, true]);
    }
    let right = (point.x - bounds.right()).abs() <= EDGE_GRAB
        && (bounds.top()..=bounds.bottom()).contains(&point.y);
    let bottom = (point.y - bounds.bottom()).abs() <= EDGE_GRAB
        && (bounds.left()..=bounds.right()).contains(&point.x);
    (right || bottom).then_some([right, bottom])
}

fn resize_cursor(axes: [bool; 2]) -> CursorIcon {
    match axes {
        [true, false] => CursorIcon::ResizeHorizontal,
        [false, true] => CursorIcon::ResizeVertical,
        _ => CursorIcon::ResizeNwSe,
    }
}

#[derive(Default)]
pub(super) struct PageMoves {
    objects: Vec<PageObject>,
    layout: Option<String>,
    selected: Option<usize>,
    drag: Option<Drag>,
    suppress_release: bool,
    status: Option<String>,
}

fn table_handle(bounds: Rect) -> Rect {
    Rect::from_center_size(bounds.left_top() - vec2(0.0, 7.0), vec2(13.0, 13.0))
}

fn inline_shape_handle(bounds: Rect) -> Rect {
    Rect::from_center_size(bounds.center_top() - vec2(0.0, 7.0), vec2(12.0, 12.0))
}

fn resize_handle(bounds: Rect) -> Rect {
    Rect::from_center_size(bounds.right_bottom() + vec2(6.0, 6.0), vec2(11.0, 11.0))
}

fn project_point(canvas: Rect, x: f32, y: f32) -> Pos2 {
    canvas.min + vec2(x * canvas.width(), y * canvas.height())
}

fn horizontal_line(canvas: Rect, [left, y, right]: [f32; 3]) -> [Pos2; 2] {
    [
        project_point(canvas, left, y),
        project_point(canvas, right, y),
    ]
}

struct DropTarget<'a> {
    address: &'a [u32],
    edge: &'a str,
    offset: Option<u32>,
    line: [Pos2; 2],
    distance: f32,
}

impl DropTarget<'_> {
    fn same_address(&self, other: &Self) -> bool {
        self.address == other.address && self.edge == other.edge && self.offset == other.offset
    }
}

impl PageMoves {
    fn read(result: &Value) -> Self {
        Self {
            objects: serde_json::from_value(result["object_moves"].clone()).unwrap_or_default(),
            layout: result["move_layout"].as_str().map(str::to_owned),
            ..Self::default()
        }
    }

    pub(super) fn replace_layout(&mut self, result: &Value) {
        let cancelled = self.drag.is_some() || self.suppress_release;
        *self = Self::read(result);
        if cancelled {
            self.suppress_release = true;
            self.status = Some("쪽이나 레이아웃이 바뀌어 개체 이동을 취소했습니다.".into());
        }
    }

    /// The table selected as a whole object, as addressed by the engine's move layout.
    pub(super) fn selected_table(&self) -> Option<Value> {
        let object = self.objects.get(self.selected?)?;
        (object.kind == "table" && object.reason.is_none() && self.drag.is_none() && self.layout.is_some())
            .then(|| json!({"kind": "table", "address": object.address, "layout": self.layout}))
    }

    pub(super) fn select_table(&mut self, address: &[u32]) {
        self.selected = self.objects.iter().position(|object| {
            object.kind == "table" && object.reason.is_none() && object.address == address
        });
    }

    pub(super) fn clear_selection(&mut self) {
        self.selected = None;
    }

    /// Select the page object under a click that was made before its page became active.
    /// Uses the same hit rules as a press on the active canvas and returns the object address.
    pub(super) fn select_at(
        &mut self,
        canvas: Rect,
        point: Pos2,
        text_at: impl Fn(Pos2) -> bool,
    ) -> Option<(String, Vec<u32>)> {
        if self.layout.is_none() || self.drag.is_some() {
            return None;
        }
        let index = self.hit(canvas, point).ok().flatten()?;
        let object = &self.objects[index];
        let inline_handle = object.kind == "shape"
            && object.address.len() == 3
            && inline_shape_handle(project(canvas, object.bounds)).contains(point);
        if object.reason.is_some() || (!inline_handle && text_at(point)) {
            return None;
        }
        self.selected = Some(index);
        Some((object.kind.clone(), object.address.clone()))
    }

    pub(super) fn notify(&mut self, message: impl Into<String>) {
        self.status = Some(message.into());
    }

    pub(super) fn cancel_on_escape(&mut self, ctx: &Context) {
        if self.drag.is_some()
            && ctx.input_mut(|input| input.consume_key(Modifiers::NONE, Key::Escape))
        {
            self.drag = None;
            self.suppress_release = true;
            self.status = Some("개체 이동을 취소했습니다.".into());
        }
    }

    fn hit(&self, canvas: Rect, point: Pos2) -> Result<Option<usize>, ()> {
        let mut matches = self.objects.iter().enumerate().filter(|(index, object)| {
            let bounds = project(canvas, object.bounds);
            if object.kind == "table" {
                (!bounds.contains(point) && bounds.expand(4.0).contains(point))
                    || (self.selected == Some(*index) && table_handle(bounds).contains(point))
            } else {
                bounds.contains(point)
                    || (object.address.len() == 3 && inline_shape_handle(bounds).contains(point))
            }
        });
        let first = matches.next().map(|(index, _)| index);
        if matches.next().is_some()
            || first.is_some_and(|chosen| {
                self.objects.iter().enumerate().any(|(index, object)| {
                    index != chosen && project(canvas, object.bounds).contains(point)
                })
            })
        {
            Err(())
        } else {
            Ok(first)
        }
    }

    /// The resizable object whose right edge, bottom edge or bottom-right corner is
    /// under `point`, with the axes it grabs. The selected object wins; an unselected
    /// shape can be grabbed directly, while a table must be selected first because
    /// its border band selects it. Ambiguous or overlapped points never resize.
    fn resize_at(&self, canvas: Rect, point: Pos2) -> Option<(usize, [bool; 2])> {
        let eligible = |index: usize| {
            let object = &self.objects[index];
            if !object.resize
                || object.reason.is_some()
                || (object.kind == "table" && self.selected != Some(index))
            {
                return None;
            }
            let axes = resize_axes(project(canvas, object.bounds), point)?;
            let covered = self.objects.iter().enumerate().any(|(other, object)| {
                other != index && project(canvas, object.bounds).contains(point)
            });
            (!covered).then_some((index, axes))
        };
        if let Some(found) = self.selected.and_then(&eligible) {
            return Some(found);
        }
        let mut found = (0..self.objects.len()).filter_map(&eligible);
        let first = found.next();
        if found.next().is_some() { None } else { first }
    }

    fn destination<'a>(
        object: &'a PageObject,
        canvas: Rect,
        point: Pos2,
    ) -> Option<DropTarget<'a>> {
        let mut best: Option<DropTarget<'a>> = None;
        let mut tied = false;
        let mut consider = |candidate: DropTarget<'a>| {
            if candidate.distance > 18.0 {
                return;
            }
            if let Some(current) = &best {
                if candidate.distance > current.distance + 0.5 {
                    return;
                }
                if (candidate.distance - current.distance).abs() <= 0.5 {
                    tied |= !candidate.same_address(current);
                    return;
                }
            }
            best = Some(candidate);
            tied = false;
        };
        for target in &object.targets {
            if let Some(coords) = target.line {
                let [left, right] = horizontal_line(canvas, coords);
                if (left.x - 10.0..=right.x + 10.0).contains(&point.x) {
                    // Anywhere in the white gap between two rendered blocks is
                    // the same body boundary; outside it, measure to its edges.
                    let distance = match target.band {
                        Some([top, bottom]) => {
                            let top = project_point(canvas, coords[0], top).y;
                            let bottom = project_point(canvas, coords[0], bottom).y;
                            if (top..=bottom).contains(&point.y) {
                                0.0
                            } else {
                                (point.y - top).abs().min((point.y - bottom).abs())
                            }
                        }
                        None => (point.y - left.y).abs(),
                    };
                    consider(DropTarget {
                        address: &target.address,
                        edge: &target.edge,
                        offset: target.offset,
                        line: [left, right],
                        distance,
                    });
                }
            }
            if let Some([top, bottom]) = target.row {
                for &(offset, x) in &target.stops {
                    let start = project_point(canvas, x, top);
                    let end = project_point(canvas, x, bottom);
                    if (start.y..=end.y).contains(&point.y) {
                        consider(DropTarget {
                            address: &target.address,
                            edge: &target.edge,
                            offset: Some(offset),
                            line: [start, end],
                            distance: (point.x - start.x).abs(),
                        });
                    }
                }
            }
        }
        if tied { None } else { best }
    }

    pub(super) fn draw(
        &mut self,
        ui: &Ui,
        canvas: Rect,
        response: &Response,
        enabled: bool,
        ready: bool,
        text_at: impl Fn(Pos2) -> bool,
        digest: &str,
    ) -> (bool, Option<Value>) {
        let visible = canvas.intersect(ui.clip_rect());
        let painter = ui.painter().with_clip_rect(visible);
        if let Some(status) = &self.status {
            let message =
                painter.layout_no_wrap(status.into(), FontId::proportional(14.0), Color32::BLACK);
            let origin = visible.left_top() + vec2(10.0, 10.0);
            painter.rect_filled(
                Rect::from_min_size(origin, message.size()).expand(5.0),
                3.0,
                Color32::WHITE,
            );
            painter.galley(origin, message, Color32::BLACK);
        }
        let (pressed, down, released, pointer) = ui.input(|input| {
            let button = PointerButton::Primary;
            (
                input.pointer.button_pressed(button),
                input.pointer.button_down(button),
                input.pointer.button_released(button),
                input.pointer.hover_pos(),
            )
        });
        if self.suppress_release {
            self.suppress_release = down;
            return (true, None);
        }
        let point = pointer.filter(|point| visible.contains(*point));
        if !enabled || self.layout.is_none() || self.objects.is_empty() {
            self.suppress_release = self.drag.take().is_some() && down;
            return (self.suppress_release, None);
        }
        if let Some(drag) = &self.drag
            && (point.is_none() || drag.canvas.size() != canvas.size() || !ready)
        {
            self.drag = None;
            self.suppress_release = down;
            self.status = Some("개체 이동을 취소했습니다.".into());
            ui.ctx().request_repaint();
            return (true, None);
        }
        if pressed
            && response.contains_pointer()
            && let Some(point) = point
        {
            if self.status.take().is_some() {
                ui.ctx().request_repaint();
            }
            let resize = self.resize_at(canvas, point);
            let hit = if let Some((index, _)) = resize {
                Ok(Some(index))
            } else {
                self.hit(canvas, point)
            };
            let inline_handle = hit.ok().flatten().is_some_and(|index| {
                let object = &self.objects[index];
                object.kind == "shape"
                    && object.address.len() == 3
                    && inline_shape_handle(project(canvas, object.bounds)).contains(point)
            });
            let hit = if resize.is_none() && !inline_handle && hit != Ok(None) && text_at(point) {
                Ok(None)
            } else {
                hit
            };
            match hit {
                Ok(Some(index)) => {
                    let object = &self.objects[index];
                    self.selected = object.reason.is_none().then_some(index);
                    if !ready || object.targets.is_empty() && resize.is_none() {
                        self.status = Some(if !ready {
                            "본문 입력을 반영하고 변경 추적을 끈 뒤 이동하세요.".into()
                        } else {
                            object.reason.clone().unwrap_or_else(|| {
                                "현재 쪽에 놓을 수 있는 본문 문단 경계가 없습니다.".into()
                            })
                        });
                        self.suppress_release = down;
                        ui.ctx().request_repaint();
                        return (true, None);
                    }
                    self.drag = Some(Drag {
                        index,
                        press: point,
                        canvas,
                        resize: resize.map(|(_, axes)| axes),
                    });
                }
                Ok(None) => self.selected = None,
                Err(()) => {
                    self.status = Some("겹치는 개체의 위치를 구분할 수 없습니다.".into());
                    self.suppress_release = down;
                    ui.ctx().request_repaint();
                    return (true, None);
                }
            }
        }
        let blue = Color32::from_rgb(44, 134, 234);
        for object in self.objects.iter().filter(|object| {
            object.kind == "shape" && object.address.len() == 3 && object.reason.is_none()
        }) {
            let bounds = project(canvas, object.bounds);
            let handle = inline_shape_handle(bounds);
            if point.is_some_and(|point| bounds.union(handle).contains(point)) {
                painter.rect_filled(handle, 2.0, blue);
            }
        }
        if let Some(object) = self.selected.and_then(|index| self.objects.get(index)) {
            let bounds = project(canvas, object.bounds);
            painter.rect_stroke(bounds, 0.0, Stroke::new(1.5_f32, blue), StrokeKind::Outside);
            if object.resize {
                painter.rect_filled(resize_handle(bounds), 1.0, blue);
            }
            if object.kind == "table" {
                let handle = table_handle(bounds);
                painter.rect_filled(handle, 2.0, blue);
                painter.text(
                    handle.center(),
                    Align2::CENTER_CENTER,
                    "+",
                    FontId::proportional(12.0),
                    Color32::WHITE,
                );
            }
        }
        if let Some(drag) = &self.drag {
            let Some(point) = point else {
                return (true, None);
            };
            let object = &self.objects[drag.index];
            let translated_press = drag.press + (canvas.min - drag.canvas.min);
            let delta = point - translated_press;
            // An edge drag changes only its own axis.
            let delta = match drag.resize {
                Some([width, height]) => vec2(
                    if width { delta.x } else { 0.0 },
                    if height { delta.y } else { 0.0 },
                ),
                None => delta,
            };
            let moving = delta.length_sq() >= 16.0;
            let inside_table = self.objects.iter().any(|other| {
                other.kind == "table" && project(canvas, other.bounds).contains(point)
            });
            let destination = if moving && drag.resize.is_none() && !inside_table {
                Self::destination(object, canvas, point)
            } else {
                None
            };
            let bounds = project(canvas, object.bounds);
            let resized = Rect::from_min_max(bounds.min, bounds.max + delta);
            let valid_size =
                resized.width() >= 3.0 && resized.height() >= 3.0 && canvas.contains_rect(resized);
            if moving {
                let color = if destination.is_some() || drag.resize.is_some() && valid_size {
                    blue
                } else {
                    Color32::from_rgb(188, 58, 54)
                };
                let preview = if drag.resize.is_some() {
                    resized
                } else {
                    bounds.translate(delta)
                };
                painter.rect_filled(preview, 0.0, color.gamma_multiply(0.12));
                painter.rect_stroke(
                    preview,
                    0.0,
                    Stroke::new(1.5_f32, color),
                    StrokeKind::Inside,
                );
                if drag.resize.is_none() {
                    for target in &object.targets {
                        if let Some(line) = target.line {
                            painter.line_segment(
                                horizontal_line(canvas, line),
                                Stroke::new(1.0_f32, blue.gamma_multiply(0.45)),
                            );
                        }
                    }
                }
                if let Some(target) = &destination {
                    painter.line_segment(target.line, Stroke::new(3.0_f32, blue));
                }
            }
            ui.ctx().set_cursor_icon(drag.resize.map_or(CursorIcon::Grabbing, resize_cursor));
            if released {
                let request = if drag.resize.is_some() {
                    (moving && valid_size).then(|| {
                        json!({
                            "kind": object.kind, "address": object.address,
                            "size_delta": [delta.x / canvas.width(), delta.y / canvas.height()],
                            "digest": digest, "layout": self.layout,
                        })
                    })
                } else {
                    destination.map(|target| json!({
                        "kind": object.kind, "address": object.address,
                        "destination": target.address, "edge": target.edge, "offset": target.offset,
                        "digest": digest, "layout": self.layout,
                    }))
                };
                let resize = drag.resize.is_some();
                self.drag = None;
                if moving && request.is_none() {
                    self.status = Some(if resize {
                        "현재 쪽의 본문 안에서 크기를 조절하세요.".into()
                    } else if inside_table {
                        "표 내부에는 개체를 놓을 수 없습니다.".into()
                    } else {
                        "현재 쪽의 표시된 본문 글자 또는 문단 경계에 놓으세요.".into()
                    });
                    ui.ctx().request_repaint();
                }
                return (true, request);
            }
            if !down {
                self.drag = None;
            }
            return (true, None);
        }
        if ready
            && response.contains_pointer()
            && let Some(point) = point
        {
            if let Some((_, axes)) = self.resize_at(canvas, point) {
                ui.ctx().set_cursor_icon(resize_cursor(axes));
            } else if matches!(self.hit(canvas, point), Ok(Some(_))) && !text_at(point) {
                ui.ctx().set_cursor_icon(CursorIcon::Grab);
            }
        }
        (false, None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_character_and_wrapped_line_targets_after_projection() {
        let objects = PageMoves::read(&json!({
            "object_moves": [{
                "kind": "shape", "address": [0, 2], "box": [0.1, 0.6, 0.2, 0.7],
                "targets": [
                    { "address": [0], "edge": "text", "row": [0.2, 0.215],
                      "stops": [[9, 0.35], [10, 0.375]] },
                    { "address": [0], "edge": "text", "line": [0.1, 0.23, 0.8], "offset": 21 },
                    { "address": [0], "edge": "after", "line": [0.1, 0.28, 0.8] }
                ]
            }]
        }));
        let object = &objects.objects[0];
        for canvas in [
            Rect::from_min_size(pos2(16.0, 60.0), vec2(800.0, 1000.0)),
            Rect::from_min_size(pos2(-75.0, -130.0), vec2(1200.0, 1500.0)),
        ] {
            let glyph = project_point(canvas, 0.374, 0.205);
            let character = PageMoves::destination(object, canvas, glyph).unwrap();
            assert_eq!(
                (character.address, character.edge, character.offset),
                (&[0][..], "text", Some(10))
            );
            assert_eq!(character.line[0].x, character.line[1].x);
            let line =
                PageMoves::destination(object, canvas, project_point(canvas, 0.5, 0.23)).unwrap();
            assert_eq!((line.edge, line.offset), ("text", Some(21)));
            assert_eq!(line.line[0].y, line.line[1].y);
            let paragraph =
                PageMoves::destination(object, canvas, project_point(canvas, 0.5, 0.28)).unwrap();
            assert_eq!((paragraph.edge, paragraph.offset), ("after", None));
        }
    }

    #[test]
    fn click_from_another_page_selects_the_inline_shape_under_it() {
        let canvas = Rect::from_min_size(pos2(16.0, 60.0), vec2(800.0, 1000.0));
        let layout = json!({
            "move_layout": "page-2",
            "object_moves": [
                {"kind": "shape", "address": [0, 7, 0], "box": [0.3, 0.4, 0.5, 0.46], "targets": [],
                 "resize": true},
                {"kind": "shape", "address": [0, 9, 0], "box": [0.3, 0.6, 0.5, 0.66], "targets": [],
                 "reason": "unsafe"}
            ]
        });
        let mut moves = PageMoves::read(&layout);
        let body = project_point(canvas, 0.4, 0.43);
        let handle = project(canvas, [0.3, 0.4, 0.5, 0.46]).center_top() - vec2(0.0, 7.0);
        // Text under the body click keeps the caret, the handle still selects the shape.
        assert!(moves.select_at(canvas, body, |_| true).is_none());
        assert_eq!(
            moves.select_at(canvas, handle, |_| true),
            Some(("shape".to_owned(), vec![0, 7, 0]))
        );
        moves.clear_selection();
        assert_eq!(
            moves.select_at(canvas, body, |_| false),
            Some(("shape".to_owned(), vec![0, 7, 0]))
        );
        assert_eq!(moves.selected, Some(0));
        // Objects the engine cannot move or empty space never take the click.
        assert!(moves.select_at(canvas, project_point(canvas, 0.4, 0.63), |_| false).is_none());
        assert!(moves.select_at(canvas, project_point(canvas, 0.9, 0.9), |_| false).is_none());
        let mut stale = PageMoves::read(&json!({"object_moves": layout["object_moves"]}));
        assert!(stale.select_at(canvas, body, |_| false).is_none());
    }

    #[test]
    fn whole_gap_between_paragraphs_resolves_to_one_boundary() {
        let objects = PageMoves::read(&json!({
            "object_moves": [{
                "kind": "table", "address": [0, 4, 0], "box": [0.1, 0.7, 0.6, 0.8],
                "targets": [
                    { "address": [0, 1], "edge": "before", "line": [0.1, 0.15, 0.8],
                      "band": [0.12, 0.18] },
                    { "address": [0, 2], "edge": "before", "line": [0.1, 0.3, 0.8],
                      "band": [0.26, 0.34] },
                    { "address": [0, 3], "edge": "after", "line": [0.1, 0.6, 0.8] }
                ]
            }]
        }));
        let object = &objects.objects[0];
        for canvas in [
            Rect::from_min_size(pos2(16.0, 60.0), vec2(800.0, 1000.0)),
            // Zoomed and scrolled: the gap is far wider than the line tolerance.
            Rect::from_min_size(pos2(-300.0, -900.0), vec2(3200.0, 4000.0)),
        ] {
            for y in [0.261, 0.3, 0.339] {
                let target =
                    PageMoves::destination(object, canvas, project_point(canvas, 0.5, y)).unwrap();
                assert_eq!((target.address, target.edge), (&[0, 2][..], "before"), "y={y}");
                assert_eq!(target.line[0].y, project_point(canvas, 0.5, 0.3).y);
            }
            let upper =
                PageMoves::destination(object, canvas, project_point(canvas, 0.5, 0.13)).unwrap();
            assert_eq!(upper.address, &[0, 1][..]);
            let plain =
                PageMoves::destination(object, canvas, project_point(canvas, 0.5, 0.6)).unwrap();
            assert_eq!((plain.address, plain.edge), (&[0, 3][..], "after"));
        }
    }

    /// Runs `moves.draw` over a synthetic page for each pointer step and returns
    /// the canvas and the request emitted by the last step.
    fn drive(moves: &mut PageMoves, ctx: &Context, events: Vec<Event>) -> (Rect, Option<Value>) {
        let mut canvas = Rect::NOTHING;
        let mut command = None;
        let _ = ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(800.0, 700.0))),
                events,
                ..Default::default()
            },
            |ctx| {
                CentralPanel::default().show(ctx, |ui| {
                    let (bounds, response) =
                        ui.allocate_exact_size(vec2(760.0, 640.0), Sense::click_and_drag());
                    canvas = bounds;
                    // Body text everywhere: a resize grab must still win over the caret.
                    (_, command) = moves.draw(ui, canvas, &response, true, true, |_| true, "d");
                });
            },
        );
        (canvas, command)
    }

    fn press(pos: Pos2, pressed: bool) -> Event {
        Event::PointerButton { pos, pressed, button: PointerButton::Primary, modifiers: Modifiers::NONE }
    }

    #[test]
    fn hangul_shape_resizes_from_right_edge_and_exact_corner_without_prior_selection() {
        let shape = [0.3, 0.5, 0.42, 0.53];
        let layout = json!({
            "move_layout": "page-2",
            "object_moves": [{
                "kind": "shape", "address": [0, 7, 0], "box": shape, "resize": true,
                "targets": [{ "address": [0, 2], "edge": "after", "line": [0.1, 0.7, 0.8] }]
            }]
        });
        let cases: [(fn(Rect) -> Pos2, [f32; 2]); 3] = [
            (|bounds: Rect| bounds.right_center(), [61.0, 0.0]),
            // The exact corner grabs both axes.
            (|bounds: Rect| bounds.right_bottom(), [61.0, 20.0]),
            (|bounds: Rect| bounds.center_bottom(), [0.0, 20.0]),
        ];
        for (grab, [dx, dy]) in cases {
            let ctx = Context::default();
            let mut moves = PageMoves::read(&layout);
            let (canvas, _) = drive(&mut moves, &ctx, Vec::new());
            let start = grab(project(canvas, shape));
            // Drag diagonally: an edge drag keeps the other axis unchanged.
            let end = start + vec2(61.0, 20.0);
            let (_, request) = drive(&mut moves, &ctx, vec![Event::PointerMoved(start), press(start, true)]);
            assert!(request.is_none());
            assert!(drive(&mut moves, &ctx, vec![Event::PointerMoved(end)]).1.is_none());
            let (_, request) = drive(&mut moves, &ctx, vec![press(end, false)]);
            let request = request.expect("resize request on release");
            assert_eq!(request["kind"], "shape");
            assert_eq!(request["address"], json!([0, 7, 0]));
            assert!(request.get("destination").is_none());
            let size = |axis: usize| request["size_delta"][axis].as_f64().unwrap();
            assert!((size(0) - f64::from(dx / canvas.width())).abs() < 1e-6, "{request}");
            assert!((size(1) - f64::from(dy / canvas.height())).abs() < 1e-6, "{request}");
        }
        // An unresizable shape's edge still moves rather than resizes.
        let ctx = Context::default();
        let mut fixed = layout.clone();
        fixed["object_moves"][0]["resize"] = json!(false);
        let mut moves = PageMoves::read(&fixed);
        let (canvas, _) = drive(&mut moves, &ctx, Vec::new());
        assert!(moves.resize_at(canvas, project(canvas, shape).right_center()).is_none());
    }

    #[test]
    fn selected_table_resizes_only_after_drag_release() {
        let ctx = Context::default();
        let mut moves = PageMoves::read(&json!({
            "move_layout": "synthetic",
            "object_moves": [{
                "kind": "table", "address": [0], "box": [0.2, 0.25, 0.6, 0.45],
                "targets": [], "resize": true
            }]
        }));
        #[cfg(target_os = "macos")]
        let mut evidence = std::env::var_os("DOCVERS_QA_ARTIFACTS").map(|directory| {
            (
                std::path::PathBuf::from(directory),
                super::super::pixel_qa::Offscreen::new([800, 700]),
            )
        });
        let mut frame = |events, _capture| {
            let mut canvas = Rect::NOTHING;
            let mut command = None;
            let _output = ctx.run(
                RawInput {
                    screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(800.0, 700.0))),
                    events,
                    ..Default::default()
                },
                |ctx| {
                    CentralPanel::default().show(ctx, |ui| {
                        let (bounds, response) =
                            ui.allocate_exact_size(vec2(760.0, 640.0), Sense::click_and_drag());
                        canvas = bounds;
                        let table = project(canvas, [0.2, 0.25, 0.6, 0.45]);
                        ui.painter().rect_filled(table, 0.0, Color32::WHITE);
                        ui.painter().rect_stroke(
                            table,
                            0.0,
                            Stroke::new(1.0_f32, Color32::GRAY),
                            StrokeKind::Inside,
                        );
                        for line in [
                            [table.center_top(), table.center_bottom()],
                            [table.left_center(), table.right_center()],
                        ] {
                            ui.painter()
                                .line_segment(line, Stroke::new(1.0_f32, Color32::GRAY));
                        }
                        (_, command) =
                            moves.draw(ui, canvas, &response, true, true, |_| false, "original");
                    });
                },
            );
            #[cfg(target_os = "macos")]
            if let Some((directory, raster)) = evidence.as_mut() {
                let rendered = raster.render(&ctx, _output);
                if _capture {
                    rendered
                        .save(directory.join("synthetic-table-resize-drag.png"))
                        .unwrap();
                }
            }
            (canvas, command)
        };
        let pointer = |pos, pressed| Event::PointerButton {
            pos,
            pressed,
            button: PointerButton::Primary,
            modifiers: Modifiers::NONE,
        };
        let (canvas, _) = frame(Vec::new(), false);
        let table = project(canvas, [0.2, 0.25, 0.6, 0.45]);
        let select = table.left_center() - vec2(2.0, 0.0);
        assert!(
            frame(
                vec![Event::PointerMoved(select), pointer(select, true)],
                false
            )
            .1
            .is_none()
        );
        assert!(frame(vec![pointer(select, false)], false).1.is_none());
        let start = resize_handle(table).center();
        let end = start + vec2(24.0, 16.0);
        assert!(
            frame(
                vec![Event::PointerMoved(start), pointer(start, true)],
                false
            )
            .1
            .is_none()
        );
        assert!(frame(vec![Event::PointerMoved(end)], true).1.is_none());
        let (_, request) = frame(vec![pointer(end, false)], false);
        let request = request.expect("resize on release");
        assert_eq!(request["kind"], "table");
        assert_eq!(request["address"], json!([0]));
        assert_eq!(request["layout"], "synthetic");
        assert!((request["size_delta"][0].as_f64().unwrap() - 24.0 / 760.0).abs() < 1e-6);
        assert!((request["size_delta"][1].as_f64().unwrap() - 16.0 / 640.0).abs() < 1e-6);
    }
}
