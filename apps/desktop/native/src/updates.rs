use eframe::egui;
use std::{
    ffi::OsString,
    path::Path,
    sync::mpsc::{self, Receiver, Sender},
    time::{Duration, Instant},
};

#[derive(Debug, PartialEq)]
enum State {
    Idle,
    Available {
        version: String,
        notes: String,
        digest: String,
        can_install: bool,
    },
    Older(String),
    Manual(String),
    Installed,
    Error(String),
    Installing,
}

enum Request {
    Info,
    Approve {
        version: String,
        digest: String,
        native: bool,
    },
}

#[derive(Clone, Copy, PartialEq)]
enum WorkerKind {
    Sparkle,
    Windows,
    Release,
}

#[derive(Clone, Copy, PartialEq)]
enum Interaction {
    None,
    Local,
}

const APPROVAL_TTL: Duration = Duration::from_secs(300);
const VERSION: &str = env!("CARGO_PKG_VERSION");

pub struct Updates {
    worker: Sender<Request>,
    kind: WorkerKind,
    replies: Receiver<State>,
    state: State,
    next_check: Instant,
    busy: bool,
    interaction: Interaction,
    idle: bool,
    confirming: bool,
    approving: bool,
    checked_at: Instant,
}

impl Updates {
    pub fn new(root: &Path, python: &OsString, ctx: &egui::Context) -> Self {
        let (replies, receiver) = mpsc::channel();
        let (request, work) = mpsc::channel();
        let kind = if cfg!(target_os = "macos")
            && std::env::var("DOCVERS_SPARKLE_PIPE").as_deref() == Ok("1")
        {
            WorkerKind::Sparkle
        } else if cfg!(windows) && root.join("PACKAGED").is_file() {
            WorkerKind::Windows
        } else {
            WorkerKind::Release
        };
        if kind == WorkerKind::Sparkle {
            mac_worker(ctx.clone(), work, replies);
        } else {
            python_worker(root, python, kind, ctx.clone(), work, replies);
        }
        let restart = if cfg!(windows) {
            match std::env::var("GITDOC_UPDATE_RESTART_STATUS").as_deref() {
                Ok("installed") => Some(State::Installed),
                Ok("failed") => Some(State::Error(
                    "업데이트가 중단되어 기존 설치본으로 다시 시작했습니다.".into(),
                )),
                _ => None,
            }
        } else {
            None
        };
        let show_restart = restart.is_some();
        Self {
            worker: request,
            kind,
            replies: receiver,
            state: restart.unwrap_or(State::Idle),
            next_check: Instant::now() + Duration::from_secs(4),
            busy: false,
            interaction: if show_restart {
                Interaction::Local
            } else {
                Interaction::None
            },
            idle: false,
            confirming: false,
            approving: false,
            checked_at: Instant::now(),
        }
    }

    pub fn tick(&mut self, ctx: &egui::Context, idle: bool) {
        self.idle = idle;
        while let Ok(mut reply) = self.replies.try_recv() {
            if matches!(reply, State::Installing | State::Manual(_)) && !self.approving {
                reply = check_error();
            }
            if reply == State::Installing {
                // The supervisor waits for this process to exit before touching installed files.
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                self.state = reply;
                return;
            }
            if let State::Manual(version) = &reply {
                if self.idle && !ctx.input(|input| input.viewport().close_requested()) {
                    ctx.open_url(egui::OpenUrl::new_tab(format!(
                        "https://github.com/Jang-myoung-gyoon/gitdoc/releases/tag/v{version}"
                    )));
                    self.interaction = Interaction::None;
                } else {
                    reply = State::Idle;
                }
            }
            self.checked_at = Instant::now();
            self.state = reply;
            self.busy = false;
            self.approving = false;
        }
        if self.approving && ctx.input(|input| input.viewport().close_requested()) {
            ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
        }
        if self.kind != WorkerKind::Release && !self.busy && self.interaction == Interaction::None {
            if idle && Instant::now() >= self.next_check {
                self.next_check = Instant::now() + Duration::from_secs(24 * 3600);
                self.start(Request::Info, Interaction::None);
            }
            ctx.request_repaint_after(
                self.next_check
                    .saturating_duration_since(Instant::now())
                    .max(Duration::from_millis(250)),
            );
        }
    }

    fn start(&mut self, request: Request, interaction: Interaction) {
        let approving = matches!(request, Request::Approve { .. });
        self.busy = self.worker.send(request).is_ok();
        self.approving = self.busy && approving;
        self.interaction = interaction;
        self.confirming = false;
        if !self.busy {
            self.state = State::Error("업데이트 도우미에 연결할 수 없습니다.".into());
        }
    }

    pub fn control(&mut self, ui: &mut egui::Ui) {
        if ui
            .add_enabled(!self.busy, egui::Button::new("업데이트 확인…"))
            .on_disabled_hover_text("업데이트 확인 또는 설치가 진행 중입니다.")
            .clicked()
        {
            self.start(Request::Info, Interaction::Local);
            if egui::containers::menu::is_in_menu(ui) {
                ui.close();
            }
        }
    }

    pub fn dialog(&mut self, ctx: &egui::Context) -> bool {
        if self.interaction == Interaction::None {
            return false;
        }
        let mut close = false;
        let mut install = None;
        let modal = egui::Modal::new(egui::Id::new("gitdoc-updates")).show(ctx, |ui| {
            ui.set_width((ctx.content_rect().width() - 32.0).clamp(120.0, 390.0));
            ui.heading("GitDoc 업데이트");
            if self.busy {
                ui.spinner();
                ui.label("업데이트를 확인하거나 검증하고 있습니다.");
                return;
            }
            match &self.state {
                State::Available {
                    version,
                    notes,
                    digest,
                    can_install,
                } => {
                    ui.label(format!("현재 GitDoc {VERSION} · 최신 GitDoc {version}"));
                    let same = version == VERSION;
                    if same {
                        ui.label("최신 버전을 사용 중입니다");
                    }
                    let action = if same { "같은 버전 다시 설치" } else { "새 버전 설치" };
                    egui::ScrollArea::vertical().max_height(160.0).show(ui, |ui| {
                        if !notes.is_empty() {
                            ui.label(notes);
                        }
                    });
                    let remaining = APPROVAL_TTL.saturating_sub(self.checked_at.elapsed());
                    let fresh = !remaining.is_zero();
                    if fresh {
                        ctx.request_repaint_after(remaining);
                    }
                    if self.confirming {
                        if *can_install {
                            ui.label(format!("GitDoc {version} 설치를 진행하시겠습니까?"));
                        } else {
                            ui.label(format!("GitDoc {version}의 공식 릴리스 페이지를 열어 직접 설치하시겠습니까?"));
                        }
                    }
                    let label = match (self.confirming, can_install) {
                        (true, true) => "설치 확인",
                        (true, false) => "공식 릴리스 페이지 열기",
                        (false, _) => action,
                    };
                    if ui.add_enabled(self.idle && fresh, egui::Button::new(label))
                        .on_disabled_hover_text("문서 편집을 마친 뒤 업데이트를 다시 확인하세요.")
                        .clicked()
                    {
                        if self.confirming {
                            install = Some(Request::Approve {
                                version: version.clone(),
                                digest: digest.clone(),
                                native: *can_install,
                            });
                        } else {
                            self.confirming = true;
                        }
                    }
                    if !fresh {
                        ui.label("확인 결과가 만료되었습니다. 업데이트를 다시 확인하세요.");
                    }
                }
                State::Installed => {
                    ui.label("업데이트를 완료했습니다.");
                }
                State::Older(version) => {
                    ui.label(format!("현재 GitDoc {VERSION} · 최신 GitDoc {version}"));
                    ui.label("현재 설치본이 정식 릴리스보다 새 버전입니다.");
                }
                State::Idle => {
                    ui.label("업데이트가 취소되었습니다.");
                }
                State::Error(message) => {
                    ui.label(message);
                }
                _ => {}
            }
            close = ui.button(if self.confirming { "취소" } else { "닫기" }).clicked();
        });
        if let Some(request) = install {
            self.start(request, Interaction::Local);
        } else if !self.busy && (close || modal.should_close()) {
            self.interaction = Interaction::None;
        }
        true
    }
}

fn mac_worker(ctx: egui::Context, work: Receiver<Request>, replies: Sender<State>) {
    use std::io::{BufRead, Write};
    std::thread::spawn(move || {
        let stdin = std::io::stdin();
        let mut response = stdin.lock().lines();
        for request in work {
            let command = match request {
                Request::Info => "info".into(),
                Request::Approve {
                    version,
                    digest,
                    native: true,
                } => format!("install {version} {digest}"),
                Request::Approve { .. } => continue,
            };
            let sent = {
                let mut output = std::io::stdout().lock();
                writeln!(output, "{command}")
                    .and_then(|_| output.flush())
                    .is_ok()
            };
            let state = if sent {
                match response.next().and_then(Result::ok).as_deref() {
                    Some(line) => decode_mac(line),
                    None => check_error(),
                }
            } else {
                State::Error("업데이트 도우미에 연결할 수 없습니다.".into())
            };
            if replies.send(state).is_err() {
                break;
            }
            ctx.request_repaint();
        }
    });
}

fn python_worker(
    root: &Path,
    python: &OsString,
    kind: WorkerKind,
    ctx: egui::Context,
    work: Receiver<Request>,
    replies: Sender<State>,
) {
    use std::process::Command;
    let root = root.to_owned();
    let python = python.clone();
    std::thread::spawn(move || {
        for request in work {
            let mut command = Command::new(&python);
            command
                .current_dir(&root)
                .args(["-E", "-s", "-B", "-m", "desktop.update_windows"]);
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                command.creation_flags(0x08000000);
            }
            match (kind, request) {
                (WorkerKind::Release, Request::Info) => {
                    command.args(["check-release", VERSION]);
                }
                (
                    WorkerKind::Release,
                    Request::Approve {
                        version,
                        native: false,
                        ..
                    },
                ) => {
                    command.args(["open-release", VERSION, &version]);
                }
                (WorkerKind::Windows, Request::Info) => {
                    command.args(["check", VERSION]);
                }
                (
                    WorkerKind::Windows,
                    Request::Approve {
                        version,
                        digest,
                        native,
                    },
                ) => {
                    if native {
                        command.args([
                            "install",
                            VERSION,
                            &version,
                            &digest,
                            &std::process::id().to_string(),
                        ]);
                    } else {
                        command.args(["open-windows-release", VERSION, &version, &digest]);
                    }
                }
                _ => continue,
            }
            let state = command
                .output()
                .ok()
                .filter(|result| result.status.success())
                .and_then(|result| serde_json::from_slice(&result.stdout).ok())
                .map(|reply| decode_python(kind, reply))
                .unwrap_or_else(check_error);
            if replies.send(state).is_err() {
                break;
            }
            ctx.request_repaint();
        }
    });
}

fn check_error() -> State {
    State::Error("업데이트 정보를 확인할 수 없습니다. 잠시 후 다시 시도하세요.".into())
}

fn version_parts(version: &str) -> Option<[u32; 3]> {
    let mut parts = version.split('.');
    let mut version = [0; 3];
    for value in &mut version {
        let part = parts.next()?;
        if !(1..=9).contains(&part.len())
            || !part.bytes().all(|byte| byte.is_ascii_digit())
            || (part.len() > 1 && part.starts_with('0'))
        {
            return None;
        }
        *value = part.parse().ok()?;
    }
    parts.next().is_none().then_some(version)
}

fn available_version(version: &str) -> bool {
    version_parts(version).is_some_and(|parts| Some(parts) >= version_parts(VERSION))
}

fn older_version(version: &str) -> bool {
    version_parts(version).is_some_and(|parts| Some(parts) < version_parts(VERSION))
}

fn decode_mac(line: &str) -> State {
    let fields: Vec<_> = line.split_ascii_whitespace().collect();
    match fields.as_slice() {
        ["dismissed"] => State::Idle,
        ["other-windows"] => State::Error("다른 GitDoc 창을 닫은 뒤 업데이트를 확인하세요.".into()),
        ["older", version] if older_version(version) => State::Older((*version).into()),
        ["available", version, token]
            if available_version(version)
                && token.len() == 36
                && token.bytes().all(|c| c.is_ascii_hexdigit() || c == b'-') =>
        {
            State::Available {
                version: (*version).into(),
                notes: String::new(),
                digest: (*token).into(),
                can_install: true,
            }
        }
        _ => check_error(),
    }
}

fn decode_python(kind: WorkerKind, result: serde_json::Value) -> State {
    let string = |key| result[key].as_str().unwrap_or("");
    match result["status"].as_str() {
        Some("older") if older_version(string("version")) => State::Older(string("version").into()),
        Some("manual") if available_version(string("version")) => {
            State::Manual(string("version").into())
        }
        Some("available") if available_version(string("version")) => State::Available {
            version: string("version").into(),
            notes: string("notes").into(),
            digest: string("digest").into(),
            can_install: kind == WorkerKind::Windows && result["can_install"] == true,
        },
        Some("installing") if kind == WorkerKind::Windows => State::Installing,
        Some("error") if !string("error").is_empty() => State::Error(string("error").into()),
        _ => check_error(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frame(
        ctx: &egui::Context,
        updates: &mut Updates,
        events: Vec<egui::Event>,
    ) -> egui::FullOutput {
        ctx.run(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(640.0, 440.0),
                )),
                events,
                ..Default::default()
            },
            |ctx| {
                if updates.dialog(ctx) {
                    return;
                }
                egui::CentralPanel::default().show(ctx, |ui| updates.control(ui));
            },
        )
    }

    fn click(ctx: &egui::Context, updates: &mut Updates, label: &str) -> egui::FullOutput {
        let _ = frame(ctx, updates, vec![]);
        let output = frame(ctx, updates, vec![]);
        let pos = output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::Shape::Text(text) if text.galley.job.text == label => {
                    Some(text.pos + text.galley.size() / 2.0)
                }
                _ => None,
            })
            .unwrap_or_else(|| panic!("Missing control {label}"));
        for pressed in [true, false] {
            let output = frame(
                ctx,
                updates,
                vec![
                    egui::Event::PointerMoved(pos),
                    egui::Event::PointerButton {
                        pos,
                        button: egui::PointerButton::Primary,
                        pressed,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
            );
            if !pressed {
                return output;
            }
        }
        unreachable!();
    }

    fn fixture(kind: WorkerKind) -> (Updates, Receiver<Request>, Sender<State>) {
        let (worker, work) = mpsc::channel();
        let (reply, replies) = mpsc::channel();
        let updates = Updates {
            worker,
            kind,
            replies,
            state: State::Idle,
            next_check: Instant::now(),
            busy: false,
            interaction: Interaction::None,
            idle: false,
            confirming: false,
            approving: false,
            checked_at: Instant::now(),
        };
        (updates, work, reply)
    }

    fn desktop_offer(kind: WorkerKind, version: &str) -> State {
        if kind == WorkerKind::Sparkle {
            decode_mac(&format!(
                "available {version} AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
            ))
        } else {
            decode_python(
                kind,
                serde_json::json!({
                    "status": "available", "version": version, "can_install": false, "digest": "approved"
                }),
            )
        }
    }

    #[test]
    fn same_version_requires_separate_confirmation_on_each_platform() {
        for kind in [
            WorkerKind::Windows,
            WorkerKind::Sparkle,
            WorkerKind::Release,
        ] {
            let ctx = egui::Context::default();
            let (mut updates, work, replies) = fixture(kind);
            click(&ctx, &mut updates, "업데이트 확인…");
            assert!(matches!(work.try_recv(), Ok(Request::Info)));
            assert!(work.try_recv().is_err());
            replies.send(desktop_offer(kind, VERSION)).unwrap();
            updates.tick(&ctx, true);
            let output = click(&ctx, &mut updates, "같은 버전 다시 설치");
            assert!(output.shapes.iter().any(|shape| {
                matches!(&shape.shape, egui::Shape::Text(text) if text.galley.job.text == "최신 버전을 사용 중입니다")
            }));
            assert!(work.try_recv().is_err());
            let approval = if kind == WorkerKind::Sparkle {
                "설치 확인"
            } else {
                "공식 릴리스 페이지 열기"
            };
            click(&ctx, &mut updates, approval);
            assert!(
                matches!(work.try_recv(), Ok(Request::Approve { version, native, .. })
                if version == VERSION && native == (kind == WorkerKind::Sparkle))
            );
            assert!(work.try_recv().is_err());
            replies.send(check_error()).unwrap();
            updates.tick(&ctx, true);
            assert!(!updates.confirming);
            assert!(work.try_recv().is_err());
        }
    }

    #[test]
    fn newer_update_requires_idle_and_a_live_offer_and_can_be_canceled() {
        let ctx = egui::Context::default();
        let (mut updates, work, replies) = fixture(WorkerKind::Windows);
        for (idle, stale, cancel) in [
            (false, false, false),
            (true, true, false),
            (true, false, true),
        ] {
            click(&ctx, &mut updates, "업데이트 확인…");
            assert!(matches!(work.try_recv(), Ok(Request::Info)));
            replies
                .send(desktop_offer(WorkerKind::Windows, "999.0.0"))
                .unwrap();
            updates.tick(&ctx, true);
            click(&ctx, &mut updates, "새 버전 설치");
            updates.tick(&ctx, idle);
            if stale {
                updates.checked_at -= APPROVAL_TTL;
            }
            if !cancel {
                click(&ctx, &mut updates, "공식 릴리스 페이지 열기");
            }
            assert!(work.try_recv().is_err());
            click(&ctx, &mut updates, "취소");
            assert!(!updates.busy);
        }
    }

    #[test]
    fn background_results_do_not_start_install_and_only_older_versions_are_accepted_as_older() {
        let ctx = egui::Context::default();
        let (mut updates, work, replies) = fixture(WorkerKind::Sparkle);
        updates.tick(&ctx, false);
        assert!(work.try_recv().is_err());
        updates.tick(&ctx, true);
        assert!(matches!(work.try_recv(), Ok(Request::Info)));
        replies
            .send(desktop_offer(WorkerKind::Sparkle, VERSION))
            .unwrap();
        updates.tick(&ctx, true);
        assert!(updates.interaction == Interaction::None);
        assert!(work.try_recv().is_err());
        assert_eq!(decode_mac("older 0.0.1"), State::Older("0.0.1".into()));
        assert_eq!(
            decode_mac("available 0.0.1 AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"),
            check_error()
        );
        assert_eq!(decode_mac("available 999.0.0 bad-token"), check_error());
    }
}
