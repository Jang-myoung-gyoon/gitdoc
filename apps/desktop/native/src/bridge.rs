use crate::pages::{self, PageImage, Pages};
use eframe::egui;
use serde_json::{Value, json};
use std::{
    ffi::OsString,
    io::{BufRead, BufReader, Read, Write},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        Arc, Mutex, PoisonError,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, Sender},
    },
    time::{Duration, Instant},
};

/// Upper bound for stopping this window's document engine and the work it started on exit.
pub const SHUTDOWN_LIMIT: Duration = Duration::from_secs(3);
/// Part of the limit given to a polite stop before remaining processes are killed.
#[cfg(unix)]
const SHUTDOWN_GRACE: Duration = Duration::from_millis(1500);

pub struct Message {
    pub op: &'static str,
    pub scope: u64,
    pub params: Value,
}

pub struct Reply {
    pub op: &'static str,
    pub scope: u64,
    pub result: Result<Value, String>,
    pub images: Vec<Option<PageImage>>,
    pub page: Option<usize>,
    pub preview_font: Option<crate::editor_fonts::PreviewFont>,
}

fn decode_preview(path: &str) -> Result<PageImage, String> {
    let rgba = image::open(path)
        .map_err(|error| error.to_string())?
        .into_rgba8();
    Ok(egui::ColorImage::from_rgba_unmultiplied(
        [rgba.width() as usize, rgba.height() as usize],
        rgba.as_raw(),
    )
    .into())
}

/// Whether `GITDOC_RENDER_TRACE` asks for content-free frame timing events.
pub(crate) fn tracing() -> bool {
    std::env::var_os("GITDOC_RENDER_TRACE").is_some_and(|path| !path.is_empty())
}

/// Append one event to the trace file shared with `render_trace.py`. Only the
/// request ID, a 12-character edit version, the page and timings are written.
pub(crate) fn trace_frame(name: &str, value: &Value, ms: f64) {
    let Some(path) = std::env::var_os("GITDOC_RENDER_TRACE").filter(|path| !path.is_empty()) else {
        return;
    };
    let end_wall_ms = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |elapsed| elapsed.as_secs_f64() * 1000.0);
    let version: Option<String> = value["edit_digest"]
        .as_str()
        .map(|digest| digest.chars().take(12).collect());
    let event = json!({
        "request": value["trace"]["request"], "name": name, "ms": ms, "end_wall_ms": end_wall_ms,
        "version": version, "page": value["page"], "draft_generation": value["draft_generation"], "process": "shell",
        "sequence": value["request_sequence"], "break_backend": value["break_backend"],
        "break_render_backend": value["break_render_backend"],
    });
    if let Ok(mut file) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let line = format!("{event}\n");
        let _ = file.write_all(line.as_bytes());
    }
}

pub(crate) fn decode_canvas_preview(value: &Value) -> Result<Option<PageImage>, String> {
    let frame = &value["native_frame"];
    if frame.is_null() {
        return value["image"].as_str().map(decode_preview).transpose();
    }
    if !crate::frame_identity::same_revision(
        value["edit_digest"].as_str(), frame["revision"].as_str(),
        value["page"].as_u64(), frame["page"].as_u64(),
    ) {
        return Err("한글 프레임과 편집 좌표의 버전이 일치하지 않습니다.".into());
    }
    let generation = |field: &Value| {
        if field.is_null() {
            Ok(None)
        } else {
            field.as_u64().map(Some).ok_or(())
        }
    };
    if !crate::frame_identity::same_generation(
        generation(&value["draft_generation"]), generation(&frame["draft_generation"]),
    ) {
        return Err("한글 프레임과 편집 좌표의 입력 세대가 일치하지 않습니다.".into());
    }
    let dimension = |name| {
        frame[name].as_u64().filter(|value| (1..=4096).contains(value))
            .map(|value| value as usize).ok_or("한글 프레임 크기를 확인할 수 없습니다.")
    };
    let size = [dimension("width")?, dimension("height")?];
    let pixels = size[0] * size[1];
    if pixels > 4 * 1024 * 1024 {
        return Err("한글 프레임의 픽셀 수가 최대 크기를 초과했습니다.".into());
    }
    let path = frame["path"].as_str().ok_or("한글 프레임 경로가 없습니다.")?;
    let file = std::fs::File::open(path).map_err(|error| error.to_string())?;
    let length = pixels * 4;
    let mut data = Vec::with_capacity(length + 1);
    file.take((length + 1) as u64).read_to_end(&mut data).map_err(|error| error.to_string())?;
    if data.len() != length {
        return Err("한글 프레임의 픽셀 수가 올바르지 않습니다.".into());
    }
    // This loop also runs in the optimized editor crate in desktop dev builds.
    let pixels = data.chunks_exact(4).map(|rgba| {
        egui::Color32::from_rgba_premultiplied(rgba[0], rgba[1], rgba[2], rgba[3])
    }).collect();
    Ok(Some(egui::ColorImage::new(size, pixels).into()))
}

#[cfg(test)]
#[test]
fn native_canvas_rejects_stale_revision_and_wrong_page() {
    let revision = "a".repeat(64);
    let mut value = json!({
        "page": 2,
        "edit_digest": revision,
        "native_frame": { "page": 2, "revision": revision },
    });
    let bounds_error = decode_canvas_preview(&value).unwrap_err();
    let resident_revision = "a".repeat(32);
    value["edit_digest"] = json!(resident_revision);
    value["native_frame"]["revision"] = json!(resident_revision);
    assert_eq!(decode_canvas_preview(&value).unwrap_err(), bounds_error);
    value["edit_digest"] = json!(revision);

    value["native_frame"]["revision"] = json!("b".repeat(64));
    let stale_error = decode_canvas_preview(&value).unwrap_err();
    assert_ne!(stale_error, bounds_error);

    value["native_frame"]["revision"] = json!(revision);
    value["native_frame"]["page"] = json!(1);
    assert_eq!(decode_canvas_preview(&value).unwrap_err(), stale_error);
}

#[cfg(all(test, unix))]
#[test]
fn shutdown_reaps_owned_engine_and_stubborn_helper_but_keeps_unrelated_work() {
    use std::os::unix::process::CommandExt;
    let alive = |pid: i32| {
        unsafe extern "C" {
            fn kill(pid: i32, signal: i32) -> i32;
        }
        // SAFETY: signal 0 only checks that the process exists.
        unsafe { kill(pid, 0) == 0 }
    };
    let mut unrelated = Command::new("sleep").arg("60").spawn().unwrap();
    // The engine ignores SIGTERM and its helper (like a busy OCR converter) does too.
    let mut engine = Command::new("sh")
        .args(["-c", "trap '' TERM; (trap '' TERM; exec sleep 60) & echo $!; wait"])
        .stdout(Stdio::piped())
        .process_group(0)
        .spawn()
        .unwrap();
    let engine_pid = engine.id() as i32;
    let mut helper = String::new();
    BufReader::new(engine.stdout.take().unwrap()).read_line(&mut helper).unwrap();
    let helper_pid: i32 = helper.trim().parse().unwrap();
    assert!(alive(engine_pid) && alive(helper_pid));

    let owned = Owned::default();
    *owned.child.lock().unwrap() = Some(engine);
    let started = Instant::now();
    owned.stop();
    let elapsed = started.elapsed();
    assert!(elapsed <= SHUTDOWN_LIMIT + Duration::from_millis(250), "{elapsed:?}");
    assert!(!alive(engine_pid), "engine {engine_pid} survived");
    assert!(!signal_group(engine_pid, 0), "helper {helper_pid} survived");
    assert!(owned.closing() && owned.child.lock().unwrap().is_none());
    owned.stop();

    assert!(matches!(unrelated.try_wait(), Ok(None)), "unrelated process was stopped");
    unrelated.kill().unwrap();
    unrelated.wait().unwrap();
}

#[cfg(all(test, unix))]
#[test]
fn idle_engine_stops_politely_before_the_grace_period() {
    use std::os::unix::process::CommandExt;
    let engine = Command::new("sleep").arg("60").process_group(0).spawn().unwrap();
    let pid = engine.id() as i32;
    let owner = Owner::default();
    *owner.0.child.lock().unwrap() = Some(engine);
    let started = Instant::now();
    drop(owner);
    assert!(started.elapsed() < SHUTDOWN_GRACE, "{:?}", started.elapsed());
    assert!(!signal_group(pid, 0));
}

/// The engine process this window started. On Unix it leads its own process group, so the
/// converters and OCR helpers it launches can be stopped without touching other windows or jobs.
#[derive(Default)]
struct Owned {
    child: Mutex<Option<Child>>,
    closing: AtomicBool,
}

impl Owned {
    fn closing(&self) -> bool {
        self.closing.load(Ordering::SeqCst)
    }

    /// Stops new requests, then terminates and reaps the engine and its helpers within
    /// `SHUTDOWN_LIMIT`. Later callers wait for an earlier stop to finish.
    fn stop(&self) {
        self.closing.store(true, Ordering::SeqCst);
        let mut slot = self.child.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some(child) = slot.take() {
            Self::reap(child, Instant::now());
        }
    }

    fn reap(mut child: Child, started: Instant) {
        let running = |child: &mut Child| matches!(child.try_wait(), Ok(None));
        let pause = || std::thread::sleep(Duration::from_millis(15));
        #[cfg(unix)]
        let group = i32::try_from(child.id()).ok().filter(|pid| *pid > 1);
        #[cfg(unix)]
        if let Some(group) = group {
            signal_group(group, SIGTERM);
            while started.elapsed() < SHUTDOWN_GRACE && running(&mut child) {
                pause();
            }
            // Helpers that ignored the polite request are killed with the rest of the group.
            signal_group(group, SIGKILL);
        }
        #[cfg(windows)]
        kill_tree(&child, started);
        let _ = child.kill();
        while started.elapsed() < SHUTDOWN_LIMIT && running(&mut child) {
            pause();
        }
        #[cfg(unix)]
        if let Some(group) = group {
            // Orphaned helpers are reaped by the system once killed; wait until the group is empty.
            while started.elapsed() < SHUTDOWN_LIMIT && signal_group(group, 0) {
                pause();
            }
        }
    }
}

#[cfg(unix)]
const SIGTERM: i32 = 15;
#[cfg(unix)]
const SIGKILL: i32 = 9;

/// Signals every process in the group led by this app's engine. Returns whether any member exists.
#[cfg(unix)]
fn signal_group(group: i32, signal: i32) -> bool {
    unsafe extern "C" {
        fn kill(pid: i32, signal: i32) -> i32;
    }
    // SAFETY: `kill` only reads its integer arguments; a negative id addresses one process group.
    unsafe { kill(-group, signal) == 0 }
}

/// Ends the engine and the processes it started, using the system tool by its fixed path.
#[cfg(windows)]
fn kill_tree(child: &Child, started: Instant) {
    use std::os::windows::process::CommandExt;
    let Some(system) = std::env::var_os("SystemRoot") else {
        return;
    };
    let tool = PathBuf::from(system).join("System32").join("taskkill.exe");
    let Ok(mut taskkill) = Command::new(tool)
        .args(["/PID", &child.id().to_string(), "/T", "/F"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(0x08000000)
        .spawn()
    else {
        return;
    };
    while started.elapsed() < SHUTDOWN_LIMIT && matches!(taskkill.try_wait(), Ok(None)) {
        std::thread::sleep(Duration::from_millis(15));
    }
    let _ = taskkill.kill();
    let _ = taskkill.wait();
}

/// Stops the owned engine when the last handle goes away, even if the app skipped `on_exit`.
#[derive(Default)]
struct Owner(Arc<Owned>);

impl Drop for Owner {
    fn drop(&mut self) {
        self.0.stop();
    }
}

pub struct Bridge {
    pub send: Sender<Message>,
    pub read: Receiver<Reply>,
    owner: Owner,
}

fn queued_previews(first: Message, input: &Receiver<Message>) -> (Value, Option<Message>) {
    let mut requests = vec![first.params];
    while requests.len() < 32 {
        let Ok(next) = input.try_recv() else { break };
        if next.op != "deck_previews" || next.scope != first.scope {
            return (json!({"generation": first.scope, "requests": requests}), Some(next));
        }
        requests.push(next.params);
    }
    (json!({"generation": first.scope, "requests": requests}), None)
}

#[cfg(test)]
#[test]
fn writer_preview_batches_stop_at_the_next_command_or_session() {
    let (send, input) = mpsc::channel();
    let preview = |scope, sequence| Message {
        op: "deck_previews", scope, params: json!({"sequence": sequence}),
    };
    send.send(preview(2, 2)).unwrap();
    send.send(Message { op: "deck_page", scope: 2, params: json!({"number": 1}) }).unwrap();
    send.send(preview(2, 3)).unwrap();
    send.send(preview(3, 1)).unwrap();
    let (batch, barrier) = queued_previews(preview(2, 1), &input);
    assert_eq!(batch, json!({"generation": 2, "requests": [{"sequence":1}, {"sequence":2}]}));
    assert_eq!(barrier.unwrap().op, "deck_page");
    let (batch, next) = queued_previews(input.try_recv().unwrap(), &input);
    assert_eq!(batch["requests"], json!([{"sequence":3}]));
    assert_eq!(next.unwrap().scope, 3);
}

fn latest_hangul_draft(mut draft: Message, input: &Receiver<Message>) -> (Message, Option<Message>) {
    // Read only a bounded batch and leave commit, page and save commands in order.
    for _ in 0..31 {
        let Ok(next) = input.try_recv() else { break };
        if next.op != draft.op || next.scope != draft.scope
            || next.params["revision"] != draft.params["revision"]
        {
            return (draft, Some(next));
        }
        if next.params["draft_generation"].as_u64() >= draft.params["draft_generation"].as_u64() {
            draft = next;
        }
    }
    (draft, None)
}

#[cfg(test)]
#[test]
fn hangul_drafts_coalesce_by_generation_until_a_commit() {
    let (send, input) = mpsc::channel();
    let draft = |generation| Message {
        op: "deck_hangul_draft", scope: 1, params: json!({
            "revision": "base", "draft_generation": generation,
        }),
    };
    send.send(draft(4)).unwrap();
    send.send(draft(3)).unwrap();
    send.send(Message {op: "deck_page", scope: 1, params: json!({})}).unwrap();
    send.send(draft(5)).unwrap();
    let (ready, barrier) = latest_hangul_draft(draft(2), &input);
    assert_eq!(ready.params["draft_generation"], 4);
    assert_eq!(barrier.unwrap().op, "deck_page");
    assert_eq!(input.try_recv().unwrap().params["draft_generation"], 5);
}

#[cfg(test)]
#[test]
fn native_canvas_rejects_pixels_from_another_draft_generation() {
    let revision = "a".repeat(64);
    let mut value = json!({
        "page": 1, "edit_digest": revision, "draft_generation": 7,
        "native_frame": {"page": 1, "revision": revision, "draft_generation": 6},
    });
    let generation_error = decode_canvas_preview(&value).unwrap_err();
    value["native_frame"]["draft_generation"] = json!(7);
    assert_ne!(decode_canvas_preview(&value).unwrap_err(), generation_error);
}

#[cfg(all(test, target_os = "macos"))]
#[test]
fn development_and_installed_engines_require_the_native_hangul_worker() {
    let root = std::env::temp_dir().join(format!("gitdoc-native-required-{}", std::process::id()));
    std::fs::create_dir_all(&root).unwrap();
    for packaged in [false, true] {
        if packaged {
            std::fs::write(root.join("PACKAGED"), "").unwrap();
        }
        let command = engine_command(&root, "python3".into(), None);
        assert!(command.get_envs().any(|(name, value)| {
            name == "DOCVERS_REQUIRE_NATIVE_HANGUL" && value == Some(std::ffi::OsStr::new("1"))
        }), "packaged: {packaged}");
    }
    std::fs::remove_dir_all(root).unwrap();
}

pub(crate) fn engine_command(
    root: &std::path::Path,
    executable: OsString,
    shared_checkout: Option<&std::path::Path>,
) -> Command {
    let mut command = Command::new(executable);
    // A release package ignores the user's own Python settings and packages, and writes no bytecode.
    if root.join("PACKAGED").is_file() {
        command.args(["-E", "-s", "-B"]);
    }
    // Installed and development runs both edit HWP/HWPX only in the native worker.
    #[cfg(target_os = "macos")]
    command.env("DOCVERS_REQUIRE_NATIVE_HANGUL", "1");
    if let Some(checkout) = shared_checkout {
        command.env("DOCVERS_SHARED_CHECKOUT", checkout);
    }
    command.current_dir(root).args(["-m", "desktop.bridge"]);
    if std::env::var_os("DOCVERS_PDF_EDITOR").is_none()
        && let Ok(executable) = std::env::current_exe()
    {
        let mut editor = executable.with_file_name("gitdoc-pdf");
        editor.set_extension(std::env::consts::EXE_EXTENSION);
        if editor.is_file() {
            command.env("DOCVERS_PDF_EDITOR", editor);
        }
    }
    if std::env::var_os("DOCVERS_DOCX_LAYOUT").is_none()
        && let Ok(executable) = std::env::current_exe()
    {
        let mut layout = executable.with_file_name("gitdoc-pdf");
        layout.set_extension(std::env::consts::EXE_EXTENSION);
        if layout.is_file() {
            command.env("DOCVERS_DOCX_LAYOUT", layout);
        }
    }
    #[cfg(target_os = "macos")]
    if std::env::var_os("DOCVERS_NATIVE_HANGUL_WORKER").is_none()
        && let Ok(executable) = std::env::current_exe()
    {
        let worker = executable.with_file_name("gitdoc-hangul-native");
        if worker.is_file() {
            command.env("DOCVERS_NATIVE_HANGUL_WORKER", worker);
        }
    }
    command
}

impl Bridge {
    /// A bridge backed by plain channels, for tests that answer requests themselves.
    #[cfg(test)]
    pub fn from_channels(send: Sender<Message>, read: Receiver<Reply>) -> Self {
        Self { send, read, owner: Owner::default() }
    }

    /// Called once the window close is confirmed: cancels this window's engine work and reaps
    /// the engine and its helper processes within `SHUTDOWN_LIMIT`.
    pub fn shutdown(&self) {
        self.owner.0.stop();
    }

    pub fn start(
        root: PathBuf,
        executable: OsString,
        shared_checkout: Option<PathBuf>,
        ui: egui::Context,
    ) -> Self {
        Self::start_worker(root, executable, shared_checkout, ui).0
    }

    pub(crate) fn start_worker(
        root: PathBuf,
        executable: OsString,
        shared_checkout: Option<PathBuf>,
        ui: egui::Context,
    ) -> (Self, std::thread::JoinHandle<()>) {
        let (requests, input) = mpsc::channel::<Message>();
        let (output, replies) = mpsc::channel();
        let owner = Owner::default();
        let owned = owner.0.clone();
        let worker = std::thread::spawn(move || {
            let mut command = engine_command(&root, executable, shared_checkout.as_deref());
            command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit());
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                command.creation_flags(0x08000000);
            }
            #[cfg(unix)]
            {
                use std::os::unix::process::CommandExt;
                command.process_group(0);
            }
            // Holding the slot while spawning makes a concurrent stop wait for, then reap, the engine.
            let mut slot = owned.child.lock().unwrap_or_else(PoisonError::into_inner);
            if owned.closing() {
                return;
            }
            let mut child = match command.spawn() {
                Ok(child) => child,
                Err(error) => {
                    let _ = output.send(Reply {
                        op: "startup",
                        scope: 0,
                        result: Err(error.to_string()),
                        images: vec![],
                        page: None,
                        preview_font: None,
                    });
                    ui.request_repaint();
                    return;
                }
            };
            let mut stdin = child.stdin.take().expect("piped stdin");
            let mut stdout = BufReader::new(child.stdout.take().expect("piped stdout"));
            *slot = Some(child);
            drop(slot);
            let mut line = String::new();
            let mut renderer = None;
            let mut editor_image: Option<(String, PageImage)> = None;
            let mut pending: Option<Message> = None;
            while let Some(mut request) = pending.take().or_else(|| input.recv().ok()) {
                if owned.closing() {
                    break;
                }
                if request.op == "deck_hangul_draft" {
                    (request, pending) = latest_hangul_draft(request, &input);
                }
                if matches!(request.op, "deck_open" | "deck_close" | "deck_save") {
                    editor_image = None;
                }
                let mut call = |op: &str, params: &Value| {
                    writeln!(stdin, "{}", json!({"op":op,"params":params}))
                        .map_err(|error| error.to_string())?;
                    stdin.flush().map_err(|error| error.to_string())?;
                    line.clear();
                    if stdout
                        .read_line(&mut line)
                        .map_err(|error| error.to_string())?
                        == 0
                    {
                        return Err(
                            "문서 처리 엔진이 종료되었습니다. 설치 환경을 확인하세요.".into()
                        );
                    }
                    let mut value: Value =
                        serde_json::from_str(&line).map_err(|error| error.to_string())?;
                    if let Some(error) = value["error"].as_str() {
                        return Err(error.into());
                    }
                    value
                        .as_object_mut()
                        .and_then(|object| object.remove("result"))
                        .ok_or_else(|| "문서 처리 엔진 응답을 읽을 수 없습니다.".into())
                };
                if request.op == "deck_previews" {
                    let params;
                    (params, pending) = queued_previews(request, &input);
                    // Speculative replies only warm the cache. They never publish a frame.
                    let _ = call("deck_previews", &params);
                    continue;
                }
                if matches!(
                    request.op,
                    "deck_open" | "deck_page" | "deck_save" | "deck_close"
                        | "hangul_page_preview" | "deck_hangul_draft"
                ) {
                    request.params["generation"] = json!(request.scope);
                }
                let mut images = Vec::new();
                let result = match request.op {
                    "page" | "changes" => render(&request, &mut renderer, &mut images, call),
                    "pdf_objects" => call(request.op, &request.params).and_then(|value| {
                        let path = value["image"]
                            .as_str()
                            .ok_or("PDF 미리보기 경로가 없습니다.")?;
                        images.push(Some(decode_preview(path)?));
                        Ok(value)
                    }),
                    "deck_open" | "deck_page" => {
                        let started = std::time::Instant::now();
                        call(request.op, &request.params).and_then(|value| {
                            if tracing() {
                                trace_frame("shell_reply", &value, started.elapsed().as_secs_f64() * 1000.0);
                            }
                            let decoding = std::time::Instant::now();
                            // Copy the bounded frame before the next request can reuse the canvas file.
                            if value["native_frame"].is_null() {
                                if let Some(path) = value["image"].as_str() {
                                    let immutable = value["immutable_image"] == true;
                                    let cached = editor_image
                                        .as_ref()
                                        .filter(|(previous, _)| immutable && previous == path)
                                        .map(|(_, image)| image.clone());
                                    let image = cached.or_else(|| decode_preview(path).ok());
                                    editor_image = image
                                        .as_ref()
                                        .filter(|_| immutable)
                                        .map(|image| (path.to_owned(), image.clone()));
                                    images.push(image);
                                }
                            } else {
                                editor_image = None;
                                images.push(decode_canvas_preview(&value)?);
                            }
                            if tracing() {
                                trace_frame("shell_decode", &value, decoding.elapsed().as_secs_f64() * 1000.0);
                            }
                            Ok(value)
                        })
                    }
                    "deck_hangul_draft" => call(request.op, &request.params).and_then(|value| {
                        if value["edit_digest"] != request.params["revision"]
                            || value["draft_generation"] != request.params["draft_generation"]
                        {
                            return Err("한글 초안 응답의 버전이 일치하지 않습니다.".into());
                        }
                        if value["draft_rejected"] != true {
                            if !value["native_frame"].is_object() {
                                return Err("한글 초안 프레임이 없습니다.".into());
                            }
                            images.push(decode_canvas_preview(&value)?);
                        }
                        Ok(value)
                    }),
                    "deck_save" => call(request.op, &request.params).map(|mut value| {
                        if let Some(frame) = value.as_object_mut().and_then(|v| v.remove("committed_frame")) {
                            images.push(decode_canvas_preview(&frame).ok().flatten());
                            value["preview_page"] = frame["page"].clone();
                            // A committed version must still be reported when its preview cannot be read.
                            let _ = call("deck_close", &json!({"generation": request.scope}));
                        }
                        value
                    }),
                    "hangul_page_preview" => call(request.op, &request.params).and_then(|value| {
                        if value["page"] != request.params["number"]
                            || value["edit_digest"] != request.params["revision"]
                        {
                            return Err("한글 미리보기 쪽 또는 리비전이 일치하지 않습니다.".into());
                        }
                        images.push(decode_canvas_preview(&value)?);
                        Ok(value)
                    }),
                    _ => call(request.op, &request.params),
                };
                let preview_font = (request.op == "deck_font_preview")
                    .then(|| result.as_ref().ok().and_then(crate::editor_fonts::PreviewFont::load))
                    .flatten();
                if owned.closing() {
                    break;
                }
                if output
                    .send(Reply {
                        op: request.op,
                        scope: request.scope,
                        result,
                        images,
                        preview_font,
                        page: request.params["number"].as_u64().map(|n| n as usize),
                    })
                    .is_err()
                {
                    break;
                }
                ui.request_repaint();
            }
            drop(stdin);
            owned.stop();
        });
        (
            Self {
                send: requests,
                read: replies,
                owner,
            },
            worker,
        )
    }
}

fn render(
    request: &Message,
    renderer: &mut Option<Pages>,
    images: &mut Vec<Option<PageImage>>,
    mut call: impl FnMut(&str, &Value) -> Result<Value, String>,
) -> Result<Value, String> {
    let params = &request.params;
    let renderer = match renderer {
        Some(renderer) => renderer,
        None => renderer.insert(Pages::new(
            params["pdfium_directory"]
                .as_str()
                .ok_or("PDFium 경로를 읽을 수 없습니다.")?,
        )?),
    };
    let paths = params["paths"]
        .as_array()
        .ok_or("문서 미리보기 경로를 읽을 수 없습니다.")?;
    let physical_pages = params["pages"]
        .as_array()
        .ok_or("비교 페이지를 찾을 수 없습니다.")?;
    if request.op == "changes"
        && paths.first() == paths.get(1)
        && physical_pages.first() == physical_pages.get(1)
    {
        return Ok(json!({"count":0, "footer_only":false}));
    }
    let reused = params["reused"] == true && paths.len() == 2;
    let compare = request.op == "changes" || params["comparable"] == true;
    let native_hangul = params["native_hangul"] == true && paths.len() == 1;
    let delimited_pages = params["delimited_pages"] == true;
    let pdf_difference = (params["text_comparison"] == true
        && !reused
        && compare
        && physical_pages.len() == 2
        && physical_pages.iter().any(Value::is_u64))
    .then(|| {
        let value = call(
            "pdf_changes",
            &json!({"paths": paths, "pages": physical_pages, "footer": params["footer"],
                    "recorded": params["recorded"] == true}),
        )
        .ok()?;
        let regions =
            serde_json::from_value::<Vec<pages::Region>>(value["regions"].clone()).ok()?;
        Some((regions, value["footer_only"].as_bool()?, value["marks"].clone()))
    })
    .flatten();
    if request.op == "changes"
        && let Some((regions, footer_only, _)) = &pdf_difference
    {
        let count = if *footer_only { 0 } else { regions.len() };
        return Ok(json!({"count": count, "footer_only": footer_only}));
    }
    let mut rendered = Vec::new();
    for (path, page) in paths
        .iter()
        .zip(physical_pages)
        .take(if reused { 1 } else { paths.len() })
    {
        rendered.push(path.as_str().zip(page.as_u64()).and_then(|(path, number)| {
            renderer.image(
                path,
                number as usize,
                native_hangul || delimited_pages || params["substitute_fonts"] == true,
                || {
                    let mut args = json!({"path":path, "number":number});
                    if native_hangul {
                        args["doc"] = params["doc"].clone();
                        args["version"] = params["ids"][0].clone();
                    }
                    if delimited_pages {
                        args["prefer_pdfium"] = json!(true);
                    }
                    let result = call("font_raster", &args).ok()?;
                    let rgba = image::open(result.as_str()?).ok()?.into_rgba8();
                    let size = [rgba.width() as usize, rgba.height() as usize];
                    Some(egui::ColorImage::from_rgba_unmultiplied(
                        size,
                        rgba.as_raw(),
                    ))
                },
            )
        }));
    }
    if reused {
        rendered.push(rendered[0].clone());
    }
    let failed = rendered
        .iter()
        .zip(physical_pages)
        .any(|(image, p)| image.is_none() && !p.is_null());
    let (regions, footer_only, marks) = pdf_difference.filter(|_| !failed).unwrap_or_else(|| {
        let regions = match rendered.as_slice() {
            [before, after] if !failed && !reused && compare => {
                pages::regions(before.as_ref(), after.as_ref())
            }
            _ => vec![],
        };
        let footer_only = serde_json::from_value::<pages::Region>(params["footer"].clone())
            .is_ok_and(|footer| pages::only_footer(&regions, footer));
        (regions, footer_only, Value::Null)
    });
    if request.op == "changes" {
        return Ok(if failed {
            Value::Null
        } else {
            json!({"count": if footer_only { 0 } else { regions.len() }, "footer_only": footer_only})
        });
    }
    images.extend(rendered);
    let notes = if params["pdf_notes"] == true {
        call(
            "page_notes",
            &json!({
                "doc": params["doc"], "version": params["ids"][0], "number": physical_pages[0],
            }),
        )
        .unwrap_or_else(|_| json!([]))
    } else {
        json!([])
    };
    Ok(json!({"regions": regions, "marks": marks, "notes": notes, "footer_only":footer_only}))
}
