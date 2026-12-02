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
    Current,
    Installed,
    Error(String),
    Installing,
}

enum Request {
    Info,
    Manual,
    Install { version: String, digest: String },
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
    Sparkle,
}

pub struct Updates {
    worker: Sender<Request>,
    kind: WorkerKind,
    replies: Receiver<State>,
    state: State,
    next_check: Instant,
    busy: bool,
    interaction: Interaction,
    idle: bool,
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
        }
    }

    pub fn tick(&mut self, ctx: &egui::Context, idle: bool) {
        self.idle = idle;
        while let Ok(reply) = self.replies.try_recv() {
            if reply == State::Installing {
                // The supervisor waits for this process to exit before touching installed files.
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                self.state = reply;
                return;
            }
            if self.interaction == Interaction::Sparkle {
                self.interaction = if matches!(reply, State::Error(_)) {
                    Interaction::Local
                } else {
                    Interaction::None
                };
            }
            self.state = reply;
            self.busy = false;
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
        self.busy = self.worker.send(request).is_ok();
        self.interaction = interaction;
        if !self.busy {
            if interaction == Interaction::Sparkle {
                self.interaction = Interaction::Local;
            }
            self.state = State::Error("업데이트 도우미에 연결할 수 없습니다.".into());
        }
    }

    pub fn control(&mut self, ui: &mut egui::Ui, idle: bool) {
        let label = if matches!(self.state, State::Available { .. }) {
            "새 업데이트"
        } else {
            "업데이트 확인…"
        };
        if ui
            .add_enabled(!self.busy, egui::Button::new(label))
            .on_disabled_hover_text("업데이트 확인 또는 설치가 진행 중입니다.")
            .clicked()
        {
            if self.kind == WorkerKind::Sparkle {
                // A Sparkle interactive check can offer installation immediately.
                if idle {
                    self.start(Request::Manual, Interaction::Sparkle);
                } else {
                    self.start(Request::Info, Interaction::Local);
                }
            } else {
                self.start(Request::Manual, Interaction::Local);
            }
            if egui::containers::menu::is_in_menu(ui) {
                ui.close();
            }
        }
        if let State::Error(message) = &self.state {
            ui.label(message);
        }
    }

    pub fn dialog(&mut self, ctx: &egui::Context) -> bool {
        if self.interaction == Interaction::None {
            return false;
        }
        let mut close = false;
        let mut install = None;
        let modal = egui::Modal::new(egui::Id::new("gitdoc-updates")).show(ctx, |ui| {
            ui.set_width(390.0);
            ui.heading("GitDoc 업데이트");
            if self.busy {
                ui.spinner();
                ui.label(if self.interaction == Interaction::Sparkle {
                    "macOS 업데이트 창에서 확인하세요."
                } else {
                    "업데이트를 확인하거나 검증하고 있습니다."
                });
                return;
            }
            match &self.state {
                State::Available {
                    version,
                    notes,
                    digest,
                    can_install,
                } => {
                    ui.label(format!("GitDoc {version}"));
                    egui::ScrollArea::vertical()
                        .max_height(200.0)
                        .show(ui, |ui| {
                            ui.label(if notes.is_empty() {
                                "변경 사항은 릴리스 페이지에서 확인할 수 있습니다."
                            } else {
                                notes
                            });
                        });
                    if *can_install
                        && ui.add_enabled(self.idle, egui::Button::new("다운로드 및 설치"))
                            .on_disabled_hover_text("문서 편집과 진행 중인 작업을 마친 뒤 설치할 수 있습니다.")
                            .clicked()
                    {
                        install = Some(Request::Install {
                            version: version.clone(),
                            digest: digest.clone(),
                        });
                    }
                    if !can_install {
                        let label = if self.kind == WorkerKind::Windows {
                            ui.label("Windows 설치 파일은 GitHub에서 받아 직접 설치하세요.");
                            "공식 Windows 다운로드"
                        } else {
                            "공식 GitDoc 다운로드"
                        };
                        ui.hyperlink_to(
                            label,
                            format!("https://github.com/Jang-myoung-gyoon/gitdoc/releases/tag/v{version}"),
                        );
                    }
                }
                State::Installed => {
                    ui.label("업데이트를 완료했습니다.");
                }
                State::Current => {
                    ui.label("현재 버전보다 새로운 정식 릴리스가 없습니다.");
                }
                State::Error(message) => {
                    ui.label(message);
                }
                _ => {}
            }
            close = ui.button("닫기").clicked();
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
                Request::Info => "info",
                Request::Manual => "check",
                Request::Install { .. } => continue,
            };
            let sent = {
                let mut output = std::io::stdout().lock();
                writeln!(output, "{command}")
                    .and_then(|_| output.flush())
                    .is_ok()
            };
            let state = if sent {
                match response.next().and_then(Result::ok).as_deref() {
                    Some("idle") => State::Current,
                    Some("dismissed") => State::Idle,
                    Some("other-windows") => {
                        State::Error("다른 GitDoc 창을 닫은 뒤 업데이트를 확인하세요.".into())
                    }
                    Some(line) => line
                        .strip_prefix("available ")
                        .filter(|version| numeric_version(version))
                        .map(|version| State::Available {
                            version: version.into(),
                            notes: String::new(),
                            digest: String::new(),
                            can_install: false,
                        })
                        .unwrap_or_else(check_error),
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
                (WorkerKind::Release, Request::Manual) => {
                    command.args(["check-release", env!("CARGO_PKG_VERSION")]);
                }
                (WorkerKind::Windows, Request::Info | Request::Manual) => {
                    command.arg("check");
                }
                (WorkerKind::Windows, Request::Install { version, digest }) => {
                    command.args([
                        "install",
                        &version,
                        &digest,
                        &std::process::id().to_string(),
                    ]);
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

fn numeric_version(version: &str) -> bool {
    let parts: Vec<_> = version.split('.').collect();
    parts.len() == 3
        && parts.iter().all(|part| {
            (1..=9).contains(&part.len())
                && part.bytes().all(|byte| byte.is_ascii_digit())
                && (part.len() == 1 || !part.starts_with('0'))
        })
}

fn decode_python(kind: WorkerKind, result: serde_json::Value) -> State {
    let string = |key| result[key].as_str().unwrap_or("");
    match result["status"].as_str() {
        Some("current") => State::Current,
        Some("available") if numeric_version(string("version")) => State::Available {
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
                egui::CentralPanel::default().show(ctx, |ui| updates.control(ui, updates.idle));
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
        };
        (updates, work, reply)
    }

    #[test]
    fn desktop_controls_require_idle_and_an_explicit_install_click() {
        let ctx = egui::Context::default();
        let (mut updates, work, _) = fixture(WorkerKind::Windows);
        click(&ctx, &mut updates, "업데이트 확인…");
        assert!(matches!(work.try_recv(), Ok(Request::Manual)));
        let result = |can_install| State::Available {
            version: "0.1.4".into(),
            notes: "Release notes".into(),
            digest: "approved-hash".into(),
            can_install,
        };
        updates.state = result(false);
        updates.busy = false;
        let link = click(&ctx, &mut updates, "공식 Windows 다운로드");
        assert!(link.platform_output.commands.iter().any(|command| {
            matches!(command, egui::OutputCommand::OpenUrl(url)
                if url.url == "https://github.com/Jang-myoung-gyoon/gitdoc/releases/tag/v0.1.4")
        }));
        assert!(!link.shapes.iter().any(|shape| {
            matches!(&shape.shape, egui::Shape::Text(value) if value.galley.job.text == "다운로드 및 설치")
        }));
        assert!(work.try_recv().is_err());
        updates.state = result(true);
        click(&ctx, &mut updates, "다운로드 및 설치");
        assert!(work.try_recv().is_err());
        updates.tick(&ctx, true);
        click(&ctx, &mut updates, "다운로드 및 설치");
        assert!(
            matches!(work.try_recv(), Ok(Request::Install { version, digest })
                         if version == "0.1.4" && digest == "approved-hash")
        );
    }

    #[test]
    fn background_results_and_manual_approval_are_separate() {
        let ctx = egui::Context::default();
        let (mut updates, work, reply) = fixture(WorkerKind::Windows);
        updates.tick(&ctx, false);
        assert!(work.try_recv().is_err());
        updates.tick(&ctx, true);
        assert!(matches!(work.try_recv(), Ok(Request::Info)));
        reply
            .send(State::Available {
                version: "0.1.4".into(),
                notes: "notes".into(),
                digest: "hash".into(),
                can_install: true,
            })
            .unwrap();
        updates.tick(&ctx, true);
        assert!(updates.interaction == Interaction::None);
        assert!(work.try_recv().is_err());
        updates.start(Request::Manual, Interaction::Local);
        assert!(matches!(work.try_recv(), Ok(Request::Manual)));
        assert!(updates.interaction == Interaction::Local);
    }

    #[test]
    fn fallback_click_while_busy_shows_results_and_can_retry() {
        use serde_json::json;

        let ctx = egui::Context::default();
        let (mut updates, work, reply) = fixture(WorkerKind::Release);
        updates.tick(&ctx, true);
        assert!(work.try_recv().is_err());
        updates.tick(&ctx, false);

        for (result, expected) in [
            (
                json!({"status": "current"}),
                "현재 버전보다 새로운 정식 릴리스가 없습니다.",
            ),
            (
                json!({"status": "error", "error": "네트워크 오류"}),
                "네트워크 오류",
            ),
            (
                json!({"status": "available", "version": "0.1.10", "can_install": true}),
                "GitDoc 0.1.10",
            ),
        ] {
            click(&ctx, &mut updates, "업데이트 확인…");
            assert!(matches!(work.try_recv(), Ok(Request::Manual)));
            assert!(updates.busy);
            reply
                .send(decode_python(WorkerKind::Release, result))
                .unwrap();
            updates.tick(&ctx, false);
            assert!(!updates.busy);
            let _ = frame(&ctx, &mut updates, vec![]);
            let output = frame(&ctx, &mut updates, vec![]);
            assert!(
                output.shapes.iter().any(|shape| {
                    matches!(&shape.shape, egui::Shape::Text(text) if text.galley.job.text == expected)
                }),
                "Missing update result {expected}"
            );
            assert!(!output.shapes.iter().any(|shape| {
                matches!(&shape.shape, egui::Shape::Text(text) if text.galley.job.text == "다운로드 및 설치")
            }));
            if matches!(updates.state, State::Available { .. }) {
                let link = click(&ctx, &mut updates, "공식 GitDoc 다운로드");
                assert!(link.platform_output.commands.iter().any(|command| {
                    matches!(command, egui::OutputCommand::OpenUrl(url)
                        if url.url == "https://github.com/Jang-myoung-gyoon/gitdoc/releases/tag/v0.1.10")
                }));
            }
            click(&ctx, &mut updates, "닫기");
            assert!(work.try_recv().is_err());
        }
        assert_eq!(
            decode_python(WorkerKind::Release, json!({"status": "installing"})),
            check_error()
        );
        assert_eq!(
            decode_python(WorkerKind::Release, json!({"status": "available"})),
            check_error()
        );
    }

    #[test]
    fn sparkle_checks_information_while_busy_and_stays_interactive_when_idle() {
        let ctx = egui::Context::default();
        let (mut updates, work, reply) = fixture(WorkerKind::Sparkle);
        click(&ctx, &mut updates, "업데이트 확인…");
        assert!(matches!(work.try_recv(), Ok(Request::Info)));
        assert!(updates.interaction == Interaction::Local);
        reply.send(State::Current).unwrap();
        updates.tick(&ctx, false);
        click(&ctx, &mut updates, "닫기");
        updates.next_check += Duration::from_secs(60);
        updates.tick(&ctx, true);
        click(&ctx, &mut updates, "업데이트 확인…");
        assert!(matches!(work.try_recv(), Ok(Request::Manual)));
        assert!(updates.interaction == Interaction::Sparkle);
    }
}
