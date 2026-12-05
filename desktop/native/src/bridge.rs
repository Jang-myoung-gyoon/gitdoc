use crate::pages::{self, PageImage, Pages};
use eframe::egui;
use serde_json::{Value, json};
use std::{
    ffi::OsString,
    io::{BufRead, BufReader, Read, Write},
    path::PathBuf,
    process::{Command, Stdio},
    sync::mpsc::{self, Receiver, Sender},
};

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
        "version": version, "page": value["page"], "process": "shell",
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
    let revision = frame["revision"].as_str().filter(|revision| revision.len() == 64);
    if revision.is_none() || revision != value["edit_digest"].as_str()
        || !frame["page"].is_u64() || frame["page"] != value["page"]
    {
        return Err("한글 프레임과 편집 좌표의 버전이 일치하지 않습니다.".into());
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
    Ok(Some(egui::ColorImage::from_rgba_premultiplied(size, &data).into()))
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

    value["native_frame"]["revision"] = json!("b".repeat(64));
    let stale_error = decode_canvas_preview(&value).unwrap_err();
    assert_ne!(stale_error, bounds_error);

    value["native_frame"]["revision"] = json!(revision);
    value["native_frame"]["page"] = json!(1);
    assert_eq!(decode_canvas_preview(&value).unwrap_err(), stale_error);
}

pub struct Bridge {
    pub send: Sender<Message>,
    pub read: Receiver<Reply>,
}

impl Bridge {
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
        let worker = std::thread::spawn(move || {
            let mut command = Command::new(executable);
            // A release package ignores the user's own Python settings and packages, and writes no bytecode.
            if root.join("PACKAGED").is_file() {
                command.args(["-E", "-s", "-B"]);
            }
            if let Some(checkout) = shared_checkout {
                command.env("DOCVERS_SHARED_CHECKOUT", checkout);
            }
            command
                .current_dir(&root)
                .args(["-m", "desktop.bridge"])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::inherit());
            if std::env::var_os("DOCVERS_PDF_EDITOR").is_none()
                && let Ok(executable) = std::env::current_exe()
            {
                let mut editor = executable.with_file_name("gitdoc-pdf");
                editor.set_extension(std::env::consts::EXE_EXTENSION);
                if editor.is_file() {
                    command.env("DOCVERS_PDF_EDITOR", editor);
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
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                command.creation_flags(0x08000000);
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
            let mut line = String::new();
            let mut renderer = None;
            let mut editor_image: Option<(String, PageImage)> = None;
            for request in input {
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
                    "deck_save" => call(request.op, &request.params).map(|mut value| {
                        if let Some(frame) = value.as_object_mut().and_then(|v| v.remove("committed_frame")) {
                            images.push(decode_canvas_preview(&frame).ok().flatten());
                            value["preview_page"] = frame["page"].clone();
                            // A committed version must still be reported when its preview cannot be read.
                            let _ = call("deck_close", &json!({}));
                        }
                        value
                    }),
                    _ => call(request.op, &request.params),
                };
                let preview_font = (request.op == "deck_font_preview")
                    .then(|| result.as_ref().ok().and_then(crate::editor_fonts::PreviewFont::load))
                    .flatten();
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
            let _ = child.kill();
            let _ = child.wait();
        });
        (
            Self {
                send: requests,
                read: replies,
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
    let pdf_difference = (params["pdf_comparison"] == true
        && !reused
        && compare
        && physical_pages.len() == 2
        && physical_pages.iter().all(Value::is_u64))
    .then(|| {
        let value = call(
            "pdf_changes",
            &json!({"paths": paths, "pages": physical_pages, "footer": params["footer"]}),
        )
        .ok()?;
        let regions =
            serde_json::from_value::<Vec<pages::Region>>(value["regions"].clone()).ok()?;
        Some((regions, value["footer_only"].as_bool()?))
    })
    .flatten();
    if request.op == "changes"
        && let Some((regions, footer_only)) = &pdf_difference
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
                params["substitute_fonts"] == true,
                || {
                    let result =
                        call("font_raster", &json!({"path":path, "number":number})).ok()?;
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
    let (regions, footer_only) = pdf_difference.filter(|_| !failed).unwrap_or_else(|| {
        let regions = match rendered.as_slice() {
            [before, after] if !failed && !reused && compare => {
                pages::regions(before.as_ref(), after.as_ref())
            }
            _ => vec![],
        };
        let footer_only = serde_json::from_value::<pages::Region>(params["footer"].clone())
            .is_ok_and(|footer| pages::only_footer(&regions, footer));
        (regions, footer_only)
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
    Ok(json!({"regions": regions, "notes": notes, "footer_only":footer_only}))
}
