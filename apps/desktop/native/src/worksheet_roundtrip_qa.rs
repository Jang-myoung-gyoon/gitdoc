use super::*;
use eframe::egui::epaint::Shape;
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

fn label_positions<'a>(output: &'a FullOutput, label: &'a str) -> impl Iterator<Item = Pos2> + 'a {
    output
        .shapes
        .iter()
        .filter_map(move |item| match &item.shape {
            Shape::Text(text) if text.galley.text() == label => Some(text.pos),
            _ => None,
        })
}

#[test]
#[ignore = "requires synthetic XLSX and XLSM fixtures, a new DOCVERS_DB and macOS offscreen OpenGL"]
fn worksheet_preservation_edit_history_save_and_reopen() {
    let database = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
    assert!(database.is_absolute() && !database.exists());
    let folder = database.parent().unwrap();
    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let python = crate::python(&root, None);
    let ctx = Context::default();
    crate::configure(&ctx);
    Offscreen::hide_caret(&ctx);
    let mut raster = Offscreen::new([1280, 860]);
    eprintln!("worksheet renderer: {}", raster.renderer());
    let (bridge, worker) = Bridge::start_worker(root.clone(), python.clone(), None, ctx.clone());
    let updates = Updates::new(&root, &python, &ctx);
    let icon = ctx.load_texture(
        "worksheet QA",
        ColorImage::filled([8, 8], Color32::WHITE),
        TextureOptions::LINEAR,
    );
    let mut app = GitDoc::new(bridge, Ok(Destination::default()), updates, icon);
    let pump = |app: &mut GitDoc| {
        assert!(app.busy > 0);
        while app.busy > 0 {
            let reply = app
                .bridge
                .read
                .recv_timeout(Duration::from_secs(15))
                .unwrap();
            assert!(reply.result.is_ok(), "{}: {:?}", reply.op, reply.result);
            app.receive(&ctx, None, reply);
        }
    };
    let register = |app: &mut GitDoc, source: &Path| {
        assert!(app.request(
            "register",
            0,
            json!({"file":source,"title":"Synthetic worksheet"})
        ));
        let reply = app
            .bridge
            .read
            .recv_timeout(Duration::from_secs(15))
            .unwrap();
        assert_eq!(reply.op, "register");
        let doc = id(reply.result.as_ref().unwrap());
        app.receive(&ctx, None, reply);
        if app.busy > 0 {
            pump(app);
        }
        app.open_doc(
            doc,
            Destination {
                sheet: Some("Inputs".into()),
                cell: Some("A1".into()),
                ..Default::default()
            },
        );
        pump(app);
        app.edit_form(false);
        pump(app);
    };
    let mut draw = |app: &mut GitDoc, events, expected: Option<&str>| {
        let output = ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1280.0, 860.0))),
                events,
                ..Default::default()
            },
            |ctx| app.central(ctx),
        );
        if let Some(expected) = expected {
            let first_row_header = label_positions(&output, "1").next().unwrap();
            assert!(
                label_positions(&output, expected).any(|position| {
                    position.x > first_row_header.x && (position.y - first_row_header.y).abs() < 8.0
                }),
                "missing cell value {expected} in the first row"
            );
            assert!(label_positions(&output, "Protected").next().is_some());
            assert!(label_positions(&output, "Hidden").next().is_none());
            assert!(label_positions(&output, "VeryHidden").next().is_none());
        }
        raster.render(&ctx, output)
    };

    pump(&mut app);
    for extension in ["xlsx", "xlsm"] {
        let source = folder.join(format!("source.{extension}"));
        let exported = folder.join(format!("saved.{extension}"));
        for sample in 0..6 {
            register(&mut app, &source);
            draw(&mut app, vec![], None);
            draw(&mut app, vec![], Some("3"));
            let started = Instant::now();
            draw(&mut app, vec![Event::Text("7".into())], Some("7"));
            let draft = started.elapsed().as_secs_f64() * 1000.0;
            draw(&mut app, vec![key(Key::Enter, Modifiers::NONE)], None);
            draw(&mut app, vec![], Some("7"));
            let confirmed = started.elapsed().as_secs_f64() * 1000.0;
            draw(&mut app, vec![key(Key::Z, Modifiers::COMMAND)], Some("3"));
            draw(
                &mut app,
                vec![key(Key::Z, Modifiers::COMMAND | Modifiers::SHIFT)],
                Some("7"),
            );

            let started = Instant::now();
            draw(&mut app, vec![key(Key::S, Modifiers::COMMAND)], None);
            pump(&mut app);
            assert!(app.worksheet.is_none());
            assert!(app.request(
                "save",
                app.epoch,
                json!({
                    "doc":app.doc,"version":app.head(),"path":exported,"format":extension
                })
            ));
            pump(&mut app);
            register(&mut app, &exported);
            draw(&mut app, vec![], None);
            let reopened = draw(&mut app, vec![], Some("7"));
            let persisted = started.elapsed().as_secs_f64() * 1000.0;
            if sample == 0 {
                reopened
                    .save(folder.join(format!("reopened-{extension}.png")))
                    .unwrap();
            }
            eprintln!(
                "WORKSHEET_QA {}",
                json!({
                    "format":extension,"sample":sample,"draft_ms":draft,"confirmed_ms":confirmed,
                    "persist_reopen_ms":persisted
                })
            );
        }
    }
    drop(app);
    worker.join().unwrap();
}
