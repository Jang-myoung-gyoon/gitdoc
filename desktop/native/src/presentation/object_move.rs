use super::*;

#[derive(serde::Deserialize)]
pub(super) struct Destination {
    address: Vec<u32>,
    edge: String,
    line: [f32; 3],
}

#[derive(serde::Deserialize)]
pub(super) struct PageObject {
    kind: String,
    address: Vec<u32>,
    #[serde(rename = "box")]
    bounds: [f32; 4],
    targets: Vec<Destination>,
    reason: Option<String>,
}

struct Drag {
    index: usize,
    press: Pos2,
    canvas: Rect,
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

fn line(canvas: Rect, target: &Destination) -> [Pos2; 2] {
    let [left, y, right] = target.line;
    [
        pos2(
            canvas.left() + left * canvas.width(),
            canvas.top() + y * canvas.height(),
        ),
        pos2(
            canvas.left() + right * canvas.width(),
            canvas.top() + y * canvas.height(),
        ),
    ]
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

    fn destination(object: &PageObject, canvas: Rect, point: Pos2) -> Option<&Destination> {
        let mut best = None;
        let mut distance = 18.0;
        let mut tied = false;
        for target in &object.targets {
            let [left, right] = line(canvas, target);
            let delta = (point.y - left.y).abs();
            if point.x < left.x - 10.0 || point.x > right.x + 10.0 {
                continue;
            }
            if delta < distance - 0.5 {
                best = Some(target);
                distance = delta;
                tied = false;
            } else if best.is_some() && (distance - delta).abs() <= 0.5 {
                tied = true;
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
        let (pressed, down, released, pointer, scrolled) = ui.input(|input| {
            let button = PointerButton::Primary;
            (
                input.pointer.button_pressed(button),
                input.pointer.button_down(button),
                input.pointer.button_released(button),
                input.pointer.hover_pos(),
                input.raw_scroll_delta != Vec2::ZERO,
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
            && (point.is_none() || drag.canvas != canvas || scrolled || !ready)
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
            let hit = self.hit(canvas, point);
            let hit = if hit != Ok(None) && text_at(point) {
                Ok(None)
            } else {
                hit
            };
            match hit {
                Ok(Some(index)) => {
                    let object = &self.objects[index];
                    self.selected = object.reason.is_none().then_some(index);
                    if !ready || object.targets.is_empty() {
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
        if let Some(object) = self.selected.and_then(|index| self.objects.get(index)) {
            let bounds = project(canvas, object.bounds);
            painter.rect_stroke(bounds, 0.0, Stroke::new(1.5_f32, blue), StrokeKind::Outside);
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
            let delta = point - drag.press;
            let moving = delta.length_sq() >= 16.0;
            let destination = moving
                .then(|| Self::destination(object, canvas, point))
                .flatten();
            if moving {
                let color = if destination.is_some() {
                    blue
                } else {
                    Color32::from_rgb(188, 58, 54)
                };
                let preview = project(canvas, object.bounds).translate(delta);
                painter.rect_filled(preview, 0.0, color.gamma_multiply(0.12));
                painter.rect_stroke(
                    preview,
                    0.0,
                    Stroke::new(1.5_f32, color),
                    StrokeKind::Inside,
                );
                for target in &object.targets {
                    painter.line_segment(
                        line(canvas, target),
                        Stroke::new(1.0_f32, blue.gamma_multiply(0.45)),
                    );
                }
                if let Some(target) = destination {
                    painter.line_segment(line(canvas, target), Stroke::new(3.0_f32, blue));
                }
            }
            ui.ctx().set_cursor_icon(CursorIcon::Grabbing);
            if released {
                let request = destination.map(|target| {
                    json!({
                        "kind": object.kind, "address": object.address,
                        "destination": target.address, "edge": target.edge,
                        "digest": digest, "layout": self.layout,
                    })
                });
                self.drag = None;
                if moving && request.is_none() {
                    self.status = Some("현재 쪽의 표시된 본문 문단 경계에 놓으세요.".into());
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
            && point.is_some_and(|point| {
                matches!(self.hit(canvas, point), Ok(Some(_))) && !text_at(point)
            })
        {
            ui.ctx().set_cursor_icon(CursorIcon::Grab);
        }
        (false, None)
    }
}
