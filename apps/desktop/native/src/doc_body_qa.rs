use super::*;
use std::time::Duration;

fn paint_text(output: &FullOutput, value: &str) -> (Pos2, std::sync::Arc<Galley>) {
    output
        .shapes
        .iter()
        .find_map(|entry| match &entry.shape {
            Shape::Text(text) if text.galley.text() == value => {
                Some((text.pos, text.galley.clone()))
            }
            _ => None,
        })
        .unwrap_or_else(|| panic!("Missing text {value:?}"))
}

#[test]
#[ignore = "requires bundled Python dependencies and isolated DOCVERS_DB and trace paths"]
fn doc_body_click_type_save_and_reopen() {
    let database = PathBuf::from(std::env::var_os("DOCVERS_DB").expect("isolated DOCVERS_DB"));
    let trace = PathBuf::from(std::env::var_os("GITDOC_RENDER_TRACE").expect("isolated trace"));
    assert!(database.is_absolute() && !database.exists());
    assert!(trace.is_absolute() && !trace.exists());
    assert_eq!(
        std::env::var("DOCVERS_NATIVE_DOC_SAVE_QA").as_deref(),
        Ok("1")
    );

    let root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let python = crate::python(&root, None);
    let fixture = database.with_extension("doc");
    assert!(!fixture.exists());
    assert!(std::process::Command::new(&python).current_dir(&root).args([
        "-B", "-c",
        "import runpy, sys; from pathlib import Path; fixture = runpy.run_path('tests/test_native_doc_body.py'); Path(sys.argv[1]).write_bytes(fixture['synthetic_doc'](fixture['PARAGRAPHS']))",
    ]).arg(&fixture).status().unwrap().success());

    let ctx = Context::default();
    crate::configure(&ctx);
    let (bridge, worker) = Bridge::start_worker(root.clone(), python.clone(), None, ctx.clone());
    let updates = Updates::new(&root, &python, &ctx);
    let icon = ctx.load_texture(
        "DOC QA",
        ColorImage::filled([1, 1], Color32::WHITE),
        TextureOptions::LINEAR,
    );
    let mut app = GitDoc::new(bridge, Ok(Destination::default()), updates, icon);
    let pump = |app: &mut GitDoc| {
        while app.busy > 0 {
            let reply = app
                .bridge
                .read
                .recv_timeout(Duration::from_secs(15))
                .unwrap();
            assert!(reply.result.is_ok(), "{}: {:?}", reply.op, reply.result);
            app.receive(&ctx, None, reply);
        }
        assert!(!app.error, "{}", app.notice);
    };
    let draw = |app: &mut GitDoc, events| {
        ctx.run(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, vec2(1000.0, 800.0))),
                events,
                ..Default::default()
            },
            |ctx| app.central(ctx),
        )
    };
    let click = |app: &mut GitDoc, position| {
        for pressed in [true, false] {
            draw(
                app,
                vec![
                    Event::PointerMoved(position),
                    Event::PointerButton {
                        pos: position,
                        pressed,
                        button: PointerButton::Primary,
                        modifiers: Modifiers::NONE,
                    },
                ],
            );
        }
    };
    let label = |app: &mut GitDoc, text| {
        draw(app, vec![]);
        let (position, galley) = paint_text(&draw(app, vec![]), text);
        position + galley.size() * 0.5
    };

    app.request(
        "register",
        0,
        json!({"file":fixture,"title":"Synthetic DOC"}),
    );
    pump(&mut app);
    let base = app.head();
    let original = "First binary DOC paragraph\n둘째 ALPHA 문단\nFinal binary DOC paragraph";
    let edited = original.replace("ALPHA", "OMEGA");
    let export = database.with_extension("saved.doc");
    let source = std::fs::read(&fixture).unwrap();
    let before = paint_text(&draw(&mut app, vec![]), original);
    let edit_button = label(&mut app, "DOC 본문 바꾸기 (QA)");
    click(&mut app, edit_button);
    let text_field = label(&mut app, original);
    click(&mut app, text_field);
    draw(
        &mut app,
        vec![
            Event::Key {
                key: Key::A,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Modifiers::COMMAND,
            },
            Event::Paste(edited.clone()),
        ],
    );
    assert_eq!(app.pane.doc_body_draft.as_deref(), Some(edited.as_str()));
    let save_button = label(&mut app, "DOC 새 버전 저장");
    click(&mut app, save_button);
    pump(&mut app);
    let saved = app.ids[0];
    assert_ne!(base, saved);
    let after = paint_text(&draw(&mut app, vec![]), &edited);

    let painted_glyphs = |galley: &Galley| {
        galley
            .rows
            .iter()
            .flat_map(|row| {
                row.glyphs
                    .iter()
                    .map(|glyph| (glyph.chr, row.pos + glyph.pos.to_vec2()))
            })
            .collect::<Vec<_>>()
    };
    assert_eq!(before.0, after.0);
    let before_glyphs = painted_glyphs(&before.1);
    let after_glyphs = painted_glyphs(&after.1);
    assert_eq!(before_glyphs.len(), after_glyphs.len());
    let edited_at = original[..original.find("ALPHA").unwrap()]
        .chars()
        .filter(|&ch| ch != '\n')
        .count();
    for (index, ((old, old_pos), (new, new_pos))) in
        before_glyphs.iter().zip(&after_glyphs).enumerate()
    {
        assert_eq!(old_pos, new_pos, "{old:?} → {new:?}");
        if !(edited_at..edited_at + 5).contains(&index) {
            assert_eq!(old, new);
        }
    }

    app.request(
        "save",
        0,
        json!({"doc":app.doc,"version":saved,"path":export,"format":"doc"}),
    );
    pump(&mut app);
    let mut expected = source.clone();
    let offset = (3 * 512) + 1024 + 2 * "First binary DOC paragraph\n둘째 ".chars().count();
    expected[offset..offset + 10].copy_from_slice(b"O\0M\0E\0G\0A\0");
    assert_eq!(std::fs::read(&export).unwrap(), expected);
    assert_eq!(std::fs::read(&fixture).unwrap(), source);
    app.display(base, None);
    pump(&mut app);
    paint_text(&draw(&mut app, vec![]), original);
    app.display(saved, None);
    pump(&mut app);
    paint_text(&draw(&mut app, vec![]), &edited);
    app.bridge.shutdown();
    drop(app);
    worker.join().unwrap();
    let trace = std::fs::read_to_string(trace).unwrap();
    let events: Vec<Value> = trace
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    let mut saves = events.iter().filter(|e| e["name"] == "doc_body_saved");
    let saved_event = saves.next().expect("DOC save trace");
    assert_eq!(saved_event["base_version_id"], base);
    assert_eq!(saved_event["version_id"], saved);
    assert!(saves.next().is_none());
    assert_eq!(
        events
            .iter()
            .filter(|e| e["name"] == "doc_body_opened")
            .count(),
        4
    );
    assert!(
        events
            .iter()
            .all(|e| e["name"] != "office_converter_called")
    );
}
