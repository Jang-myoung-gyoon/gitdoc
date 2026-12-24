//! Opt-in evidence from the backing layer of the real native editor window.

use eframe::{egui, egui_wgpu};
use serde_json::{Value, json};
use std::{
    cell::{Cell, RefCell},
    collections::BTreeMap,
    env,
    ffi::c_void,
    fs::File,
    io::{self, Write},
    path::PathBuf,
    sync::{
        Arc, Mutex, OnceLock,
        atomic::{AtomicBool, Ordering},
    },
};

const ENV: &str = "GITDOC_HANGUL_DISPLAY_QA";
const DRAFT_BITS: u32 = 10;
const MAX_BODY_REVISION: u64 = (1 << 20) - 1;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Revisions {
    body: u64,
    cursor: u64,
}

#[derive(Default)]
struct PreparedFrame {
    revisions: Revisions,
    pass_seen: Option<Arc<AtomicBool>>,
}

// Matches GitDocDrawableResult in hangul_display_qa.m.
const DRAWABLE_UNAVAILABLE: u8 = 0;
const DRAWABLE_MISMATCH: u8 = 1;
const DRAWABLE_CALLBACK: u8 = 2;

#[derive(PartialEq, Eq)]
enum Observation {
    Waiting,
    Recording,
    Ended,
}

struct Session {
    file: File,
    error: Option<io::Error>,
    document: i64,
    observation: Observation,
    // Every layer has its own counter, including layers that haven't painted yet.
    surfaces: BTreeMap<u64, u64>,
    pending_paints: BTreeMap<(u64, u64), Arc<AtomicBool>>,
}

impl Session {
    fn write(&mut self, event: Value) {
        if self.error.is_none() {
            self.error = self.file.write_all(format!("{event}\n").as_bytes()).err();
        }
    }

    fn end(&mut self) {
        if self.observation != Observation::Recording {
            return;
        }
        self.observation = Observation::Ended;
        self.pending_paints.clear();
        let surfaces = self.surfaces.clone();
        for (surface, last_frame) in surfaces.into_iter().filter(|&(_, last)| last > 0) {
            self.write(json!({
                "name": "hangul_display_end", "surface": surface,
                "first_frame": 1, "last_frame": last_frame,
            }));
        }
    }
}

static SESSION: OnceLock<Mutex<Session>> = OnceLock::new();

thread_local! {
    static COLLECT_PAINT: Cell<bool> = const { Cell::new(false) };
    static PREPARED: RefCell<Option<PreparedFrame>> = const { RefCell::new(None) };
}

const PROBE_ENV: &str = "GITDOC_HANGUL_DISPLAY_PROBE";
const PROBE_FRAMES: u32 = 120;

// Matches GitDocProbeSummary in hangul_display_qa.m.
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct ProbeSummary {
    frames: u32,
    device: u32,
    unavailable: u32,
    callbacks: u32,
    positive: u32,
    zero: u32,
    invalid: u32,
    ordered: u32,
    visible: u32,
}

unsafe extern "C" {
    fn gitdoc_hangul_display_new_layer() -> *mut c_void;
    fn gitdoc_hangul_display_probe(frames: u32) -> ProbeSummary;
}

/// Runs the document-free Metal presentation control and writes one JSON line.
/// The record holds only counts, so it can't carry document text or paths.
pub(crate) fn probe() -> io::Result<()> {
    let path = env::var_os(PROBE_ENV)
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or_else(|| io::Error::other(format!("{PROBE_ENV} must be an absolute JSONL path")))?;
    let mut file = File::create_new(path)?;
    let summary = unsafe { gitdoc_hangul_display_probe(PROBE_FRAMES) };
    let passed = summary.device == 1
        && summary.unavailable == 0
        && summary.callbacks == summary.frames
        && summary.positive == summary.frames
        && summary.ordered == 1;
    let event = json!({
        "name": "hangul_display_probe",
        "check": "editor.hangul.macos-display-completion",
        "frames": summary.frames,
        "metal_device": summary.device == 1,
        "drawable_unavailable": summary.unavailable,
        "presented_callbacks": summary.callbacks,
        "positive_presented_time": summary.positive,
        "zero_presented_time": summary.zero,
        "invalid_presented_time": summary.invalid,
        "strictly_increasing": summary.ordered == 1,
        "window_visible": summary.visible == 1,
        "result": if passed { "presented" } else { "failed" },
    });
    file.write_all(format!("{event}\n").as_bytes())?;
    file.sync_all()
}

extern "C" fn new_layer() -> *mut c_void {
    unsafe { gitdoc_hangul_display_new_layer() }
}

pub(crate) fn configure(
    options: &mut eframe::NativeOptions,
    document: Option<i64>,
) -> io::Result<()> {
    let Some(trace) = env::var_os(ENV) else {
        return Ok(());
    };
    let trace = PathBuf::from(trace);
    let database = env::var_os("DOCVERS_DB").map(PathBuf::from);
    let document = document.filter(|_| {
        trace.is_absolute()
            && database.as_ref().is_some_and(|database| {
                database.is_absolute()
                    && database.is_file()
                    && database.parent() == trace.parent()
            })
    }).ok_or_else(|| io::Error::other(
        "Hangul display QA requires a synthetic document link and absolute DOCVERS_DB and trace paths in the same job directory",
    ))?;
    let file = File::create_new(trace)?;
    SESSION
        .set(Mutex::new(Session {
            file,
            error: None,
            document,
            observation: Observation::Waiting,
            surfaces: BTreeMap::new(),
            pending_paints: BTreeMap::new(),
        }))
        .map_err(|_| io::Error::other("Hangul display QA already configured"))?;

    // The patched window factory is consumed by the root window before wgpu
    // creates its surface. Metal uses this explicit backing layer directly.
    unsafe { winit::platform::macos::set_next_backing_layer_factory(new_layer) };
    let mut setup = egui_wgpu::WgpuSetupCreateNew::default();
    setup.instance_descriptor.backends = wgpu::Backends::METAL;
    options.renderer = eframe::Renderer::Wgpu;
    options.wgpu_options = egui_wgpu::WgpuConfiguration {
        wgpu_setup: setup.into(),
        ..Default::default()
    };
    Ok(())
}

pub(crate) fn finish() -> io::Result<()> {
    if let Some(session) = SESSION.get() {
        let mut session = session.lock().unwrap();
        session.end();
        if let Some(error) = session.error.take() {
            return Err(error);
        }
    }
    Ok(())
}

pub(crate) fn enabled() -> bool {
    SESSION.get().is_some()
}

pub(crate) fn begin_pass(ctx: &egui::Context, document: i64) {
    PREPARED.with(|prepared| *prepared.borrow_mut() = None);
    COLLECT_PAINT.set(false);
    let Some(session) = SESSION.get() else { return };
    let mut session = session.lock().unwrap();
    if ctx.viewport_id() != egui::ViewportId::ROOT {
        return;
    }
    if session.observation == Observation::Recording
        && ctx.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::F9))
    {
        session.end();
    }
    if session.document == document
        && session.observation == Observation::Waiting
        && ctx.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::F8))
    {
        session.observation = Observation::Recording;
    }
}

pub(crate) fn select_editor(document: i64) {
    if let Some(session) = SESSION.get() {
        let session = session.lock().unwrap();
        COLLECT_PAINT
            .set(session.observation == Observation::Recording && session.document == document);
    }
}

pub(crate) fn body_revision(epoch: u64, draft: u64) -> u64 {
    if epoch == 0 || epoch > MAX_BODY_REVISION >> DRAFT_BITS || draft >= 1 << DRAFT_BITS {
        return 0;
    }
    (epoch << DRAFT_BITS) | draft
}

pub(crate) struct FramePaint(Arc<Mutex<Revisions>>);

impl FramePaint {
    pub(crate) fn begin(ui: &egui::Ui, rect: egui::Rect, body: u64) -> Option<Self> {
        if !COLLECT_PAINT.get()
            || ui.ctx().viewport_id() != egui::ViewportId::ROOT
            || !ui.is_rect_visible(rect)
        {
            return None;
        }
        let revisions = Arc::new(Mutex::new(Revisions { body, cursor: 0 }));
        ui.painter().add(egui_wgpu::Callback::new_paint_callback(
            rect,
            PreparedPaint {
                revisions: Arc::clone(&revisions),
                pass_seen: Mutex::new(None),
            },
        ));
        Some(Self(revisions))
    }

    pub(crate) fn unsupported(&self) {
        *self.0.lock().unwrap() = Revisions::default();
    }

    pub(crate) fn cursor(
        &self,
        source: u64,
        object: usize,
        range: egui::text::CCursorRange,
        composing: bool,
    ) {
        let mut revisions = self.0.lock().unwrap();
        let Ok(target) = u8::try_from(object) else {
            *revisions = Revisions::default();
            return;
        };
        let (Ok(primary), Ok(secondary)) = (
            u16::try_from(range.primary.index),
            u16::try_from(range.secondary.index),
        ) else {
            *revisions = Revisions::default();
            return;
        };
        if source == 0 {
            *revisions = Revisions::default();
            return;
        }
        revisions.cursor = (source << 43)
            | (u64::from(target) << 35)
            | (u64::from(primary) << 19)
            | (u64::from(secondary) << 3)
            | (u64::from(range.primary.prefer_next_row) << 2)
            | (u64::from(range.secondary.prefer_next_row) << 1)
            | u64::from(composing);
    }
}

/// Read the painter's shape boundary before and after the actual caret/selection
/// draw to preserve egui's blink and clipping decisions.
pub(crate) fn shape_boundary(painter: &egui::Painter) -> usize {
    painter.ctx().graphics(|graphics| {
        graphics
            .get(painter.layer_id())
            .map_or(0, |list| list.next_idx().0)
    })
}

pub(crate) fn has_visible_shape(painter: &egui::Painter, start: usize) -> bool {
    painter.ctx().graphics(|graphics| {
        graphics.get(painter.layer_id()).is_some_and(|list| {
            list.all_entries().skip(start).any(|entry| {
                entry
                    .shape
                    .visual_bounding_rect()
                    .intersect(entry.clip_rect)
                    .is_positive()
            })
        })
    })
}

struct PreparedPaint {
    revisions: Arc<Mutex<Revisions>>,
    pass_seen: Mutex<Option<Arc<AtomicBool>>>,
}

impl egui_wgpu::CallbackTrait for PreparedPaint {
    fn prepare(
        &self,
        _device: &wgpu::Device,
        _queue: &wgpu::Queue,
        _screen: &egui_wgpu::ScreenDescriptor,
        _encoder: &mut wgpu::CommandEncoder,
        _resources: &mut egui_wgpu::CallbackResources,
    ) -> Vec<wgpu::CommandBuffer> {
        // egui-wgpu prepares the final tessellated primitives before acquiring
        // their surface texture. A discarded layout pass cannot reach here.
        let revisions = *self.revisions.lock().unwrap();
        let pass_seen = Arc::new(AtomicBool::new(false));
        *self.pass_seen.lock().unwrap() = Some(Arc::clone(&pass_seen));
        PREPARED.with(|prepared| {
            let mut prepared = prepared.borrow_mut();
            if prepared.is_some() {
                // The synthetic case expects one active body canvas per drawable.
                *prepared = Some(PreparedFrame::default());
            } else {
                *prepared = Some(PreparedFrame {
                    revisions,
                    pass_seen: Some(pass_seen),
                });
            }
        });
        Vec::new()
    }

    fn paint(
        &self,
        _info: egui::PaintCallbackInfo,
        _render_pass: &mut wgpu::RenderPass<'static>,
        _resources: &egui_wgpu::CallbackResources,
    ) {
        // This marker runs inside the render pass, after drawable acquisition.
        // The drawable callback still determines whether the frame was shown.
        if let Some(pass_seen) = self.pass_seen.lock().unwrap().take() {
            pass_seen.store(true, Ordering::Release);
        }
    }
}

#[unsafe(no_mangle)]
extern "C" fn gitdoc_hangul_display_surface() -> u64 {
    let mut session = SESSION.get().unwrap().lock().unwrap();
    let surface = session.surfaces.len() as u64 + 1;
    session.surfaces.insert(surface, 0);
    surface
}

fn revisions_json(revisions: Revisions) -> (Option<u64>, Option<u64>) {
    (
        (revisions.body != 0).then_some(revisions.body),
        (revisions.cursor != 0).then_some(revisions.cursor),
    )
}

#[unsafe(no_mangle)]
extern "C" fn gitdoc_hangul_display_attempt(surface: u64, revisions: &mut Revisions) -> u64 {
    let prepared = PREPARED.with(RefCell::take).unwrap_or_default();
    *revisions = prepared.revisions;
    let mut session = SESSION.get().unwrap().lock().unwrap();
    if session.observation != Observation::Recording {
        return 0;
    }
    let last = session.surfaces.get_mut(&surface).unwrap();
    *last += 1;
    let frame = *last;
    if let Some(pass_seen) = prepared.pass_seen {
        session.pending_paints.insert((surface, frame), pass_seen);
    }
    let (body, cursor) = revisions_json(*revisions);
    session.write(json!({
        "name": "hangul_display_attempt", "surface": surface, "frame": frame,
        "body_revision": body, "cursor_revision": cursor,
    }));
    frame
}

#[unsafe(no_mangle)]
extern "C" fn gitdoc_hangul_display_result(
    surface: u64,
    frame: u64,
    revisions: Revisions,
    drawable_result: u8,
    presented_time: f64,
) {
    let mut session = SESSION.get().unwrap().lock().unwrap();
    if session.observation != Observation::Recording {
        return;
    }
    let pass_seen = session
        .pending_paints
        .remove(&(surface, frame))
        .is_some_and(|pass_seen| pass_seen.load(Ordering::Acquire));
    let (timestamp, failure_reason) = match (drawable_result, presented_time) {
        (DRAWABLE_UNAVAILABLE, _) => (None, Some("drawable-unavailable")),
        (DRAWABLE_MISMATCH, _) => (None, Some("drawable-mismatch")),
        (DRAWABLE_CALLBACK, time) if !time.is_finite() || time < 0.0 => {
            (None, Some("invalid-presentation-time"))
        }
        (DRAWABLE_CALLBACK, _) if !pass_seen => (None, Some("render-pass-unconfirmed")),
        // Metal uses zero for a drawable that has not been presented or was dropped.
        (DRAWABLE_CALLBACK, time) if time == 0.0 => (None, Some("drawable-not-presented")),
        (DRAWABLE_CALLBACK, time) => (Some(time), None),
        _ => (None, Some("invalid-drawable-result")),
    };
    let (body, cursor) = revisions_json(revisions);
    session.write(json!({
        "name": "hangul_display_result", "surface": surface, "frame": frame,
        "body_revision": body, "cursor_revision": cursor,
        "result": if timestamp.is_some() { "presented" } else { "failed" },
        "presented_time": timestamp,
        "failure_reason": failure_reason,
    }));
}
