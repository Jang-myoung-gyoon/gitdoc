use super::*;
use eframe::egui::epaint::Shape;
use image::RgbaImage;
use presentation::pixel_qa::Offscreen;
use std::time::{Duration, Instant};

fn key(key: Key, modifiers: Modifiers) -> Event {
    Event::Key {
        key,
        physical_key: None,
        pressed: true,
        repeat: false,
        modifiers,
    }
}

fn bounds(output: &FullOutput, label: &str) -> Rect {
    output
        .shapes
        .iter()
        .find_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.text() == label => {
                Some(Rect::from_min_size(text.pos, text.galley.size()))
            }
            _ => None,
        })
        .unwrap_or_else(|| panic!("missing {label:?} in editor frame"))
}

fn pixels(image: &RgbaImage, region: Rect) -> Vec<image::Rgba<u8>> {
    (region.min.y.floor() as u32..region.max.y.ceil() as u32)
        .flat_map(|y| {
            (region.min.x.floor() as u32..region.max.x.ceil() as u32)
                .map(move |x| *image.get_pixel(x, y))
        })
        .collect()
}

fn pump(app: &mut GitDoc, ctx: &Context) -> Vec<Value> {
    let mut captured = Vec::new();
    while app.busy > 0 {
        let reply = app
            .bridge
            .read
            .recv_timeout(Duration::from_secs(15))
            .unwrap();
        assert!(reply.result.is_ok(), "{}: {:?}", reply.op, reply.result);
        if reply.op == "sheet_preview" {
            captured.push(reply.result.as_ref().unwrap().clone());
        }
        app.receive(ctx, None, reply);
    }
    captured
}

#[test]
#[ignore = "requires a synthetic XLSX fixture, a fresh DOCVERS_DB and macOS offscreen OpenGL"]
fn worksheet_pilot_edit_history_save_and_reopen() {
    let database = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
    assert!(database.is_absolute() && !database.exists());
    let folder = database.parent().unwrap();
    let source = folder.join("source.xlsx");
    assert!(source.is_file());
    let expected = std::env::var("GITDOC_QA_XLSX_BACKEND").unwrap();
    let samples: usize = std::env::var("GITDOC_QA_XLSX_SAMPLES")
        .unwrap_or_else(|_| "1".into())
        .parse()
        .unwrap();
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let python = crate::python(&root, None);
    let ctx = Context::default();
    crate::configure(&ctx);
    Offscreen::hide_caret(&ctx);
    let size = [1280, 860];
    let mut raster = Offscreen::new(size);
    eprintln!("worksheet renderer: {}", raster.renderer());
    let (bridge, worker) = Bridge::start_worker(root.clone(), python.clone(), None, ctx.clone());
    let updates = Updates::new(&root, &python, &ctx);
    let icon = ctx.load_texture(
        "worksheet QA",
        ColorImage::filled([8, 8], Color32::WHITE),
        TextureOptions::LINEAR,
    );
    let mut app = GitDoc::new(bridge, Ok(Destination::default()), updates, icon);
    pump(&mut app, &ctx);

    let mut draw = |app: &mut GitDoc, events| {
        let started = Instant::now();
        let output = ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(
                    Pos2::ZERO,
                    vec2(size[0] as f32, size[1] as f32),
                )),
                events,
                ..Default::default()
            },
            |ctx| app.central(ctx),
        );
        let layout = started.elapsed().as_secs_f64() * 1000.0;
        let (image, submission) = raster.render_with_submission(&ctx, output.clone());
        let cpu_mesh =
            submission.tessellated.duration_since(started).as_secs_f64() * 1000.0 - layout;
        let submit = submission
            .flushed
            .duration_since(submission.tessellated)
            .as_secs_f64()
            * 1000.0;
        let readback = submission.flushed.elapsed().as_secs_f64() * 1000.0;
        (
            output,
            image,
            json!({"layout_ms":layout, "mesh_ms":cpu_mesh, "submit_ms":submit, "readback_ms":readback}),
        )
    };

    let register = |app: &mut GitDoc, source: &Path, title: &str| {
        assert!(app.request("register", 0, json!({"file":source, "title":title})));
        let reply = app
            .bridge
            .read
            .recv_timeout(Duration::from_secs(15))
            .unwrap();
        assert_eq!(reply.op, "register");
        let doc = id(reply.result.as_ref().unwrap());
        app.receive(&ctx, None, reply);
        pump(app, &ctx);
        app.open_doc(
            doc,
            Destination {
                sheet: Some("Inputs".into()),
                cell: Some("B1".into()),
                ..Default::default()
            },
        );
        pump(app, &ctx);
        app.edit_form(false);
        pump(app, &ctx);
    };

    for sample in 0..samples {
        register(&mut app, &source, "Synthetic worksheet pilot");
        draw(&mut app, vec![]);
        let (opened, baseline, _) = draw(&mut app, vec![]);
        let protector = bounds(&opened, "keep").expand(4.0);
        let baseline_pixels = pixels(&baseline, protector);
        if sample == 0 {
            baseline.save(folder.join("opened.png")).unwrap();
        }
        let started = Instant::now();
        let (draft, draft_image, draft_paint) = draw(&mut app, vec![Event::Text("changed".into())]);
        let draft_ms = started.elapsed().as_secs_f64() * 1000.0;
        bounds(&draft, "changed");
        draw(&mut app, vec![key(Key::Enter, Modifiers::NONE)]);
        let replies = pump(&mut app, &ctx);
        assert_eq!(replies.len(), usize::from(expected == "office_oxide"));
        let preview = replies.first();
        if let Some(preview) = preview {
            assert_eq!(preview["backend"], expected);
            assert_eq!(preview["values"]["B1"], "changed");
        }
        let (confirmed, confirmed_image, paint) = draw(&mut app, vec![]);
        let confirmed_ms = started.elapsed().as_secs_f64() * 1000.0;
        assert!(confirmed_ms.is_finite());
        let changed = bounds(&confirmed, "changed");
        assert_eq!(bounds(&confirmed, "keep").expand(4.0), protector);
        assert_eq!(pixels(&confirmed_image, protector), baseline_pixels);
        assert_ne!(
            pixels(&confirmed_image, changed),
            pixels(&baseline, changed)
        );
        if sample == 0 {
            draft_image.save(folder.join("draft.png")).unwrap();
            confirmed_image.save(folder.join("confirmed.png")).unwrap();
        }

        let (undone, undo_image, _) = draw(&mut app, vec![key(Key::Z, Modifiers::COMMAND)]);
        bounds(&undone, "old");
        assert_eq!(pixels(&undo_image, protector), baseline_pixels);
        draw(
            &mut app,
            vec![key(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)],
        );
        pump(&mut app, &ctx);
        let (redone, redo_image, _) = draw(&mut app, vec![]);
        assert_eq!(bounds(&redone, "changed"), changed);
        assert_eq!(pixels(&redo_image, protector), baseline_pixels);
        assert_eq!(
            pixels(&redo_image, changed),
            pixels(&confirmed_image, changed)
        );

        let started = Instant::now();
        draw(&mut app, vec![key(Key::S, Modifiers::COMMAND)]);
        pump(&mut app, &ctx);
        assert!(app.worksheet.is_none());
        let exported = folder.join("saved.xlsx");
        assert!(app.request(
            "save",
            app.epoch,
            json!({"doc":app.doc,"version":app.head(),"path":exported,"format":"xlsx"})
        ));
        pump(&mut app, &ctx);
        register(&mut app, &exported, "Reopened worksheet pilot");
        draw(&mut app, vec![]);
        let (reopened, reopened_image, _) = draw(&mut app, vec![key(Key::Enter, Modifiers::NONE)]);
        let persist_ms = started.elapsed().as_secs_f64() * 1000.0;
        let reopened_cell = bounds(&reopened, "changed");
        assert_eq!(reopened_cell, changed);
        assert_eq!(bounds(&reopened, "keep").expand(4.0), protector);
        assert_eq!(pixels(&reopened_image, protector), baseline_pixels);
        assert_ne!(
            pixels(&reopened_image, reopened_cell),
            pixels(&baseline, changed)
        );
        if sample == 0 {
            reopened_image.save(folder.join("reopened.png")).unwrap();
        }
        eprintln!(
            "WORKSHEET_QA {}",
            json!({
                "sample":sample, "backend":expected, "preview_calls":replies.len(), "draft_ms":draft_ms,
                "confirmed_ms":confirmed_ms, "persist_reopen_ms":persist_ms,
                "bridge":preview, "draft_paint":draft_paint, "confirmed_paint":paint
            })
        );
    }
    drop(app);
    worker.join().unwrap();
}
