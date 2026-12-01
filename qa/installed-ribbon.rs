#[test]
fn installed_v018_editor_uses_packaged_engine() {
    let Some(root) = std::env::var_os("GITDOC_QA_ENGINE").map(std::path::PathBuf::from) else {
        return;
    };
    let python = std::env::var_os("GITDOC_QA_PYTHON").expect("bundled Python");
    let db = std::path::PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
    assert!(db.is_absolute() && !db.exists());
    assert_eq!(std::fs::read_to_string(root.join("PACKAGED")).unwrap().trim(), "0.1.8");

    let ctx = Context::default();
    crate::configure(&ctx);
    let bridge = crate::bridge::Bridge::start(root.clone(), python.clone(), None, ctx.clone());
    let send = |op, params| bridge.send.send(crate::bridge::Message { op, scope: 0, params }).unwrap();
    let read = |op| {
        let reply = bridge.read.recv_timeout(std::time::Duration::from_secs(90)).unwrap();
        assert_eq!(reply.op, op);
        reply
    };
    let call = |op, params| {
        send(op, params);
        read(op).result.unwrap_or_else(|error| panic!("{op}: {error}"))
    };
    let area = vec2(1280.0, 960.0);
    let mut failed = Vec::new();
    for (extension, format) in [
        ("hwp", Format::Hangul), ("hwpx", Format::Hangul),
        ("doc", Format::Word), ("docx", Format::Word), ("pptx", Format::Slides),
    ] {
        eprintln!("{extension}: starting");
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let content = if format == Format::Hangul { "가나다라마바사" } else { "ABCDEFG" };
            let version = if extension == "doc" {
                let fixture = db.with_file_name("synthetic-release-check.doc");
                let generated = std::process::Command::new(&python).current_dir(&root)
                    .args(["-E", "-s", "-B", "-c", concat!(
                        "from pathlib import Path\n",
                        "from office_oxide import create_from_markdown\n",
                        "from desktop.exporting import convert_format\n",
                        "import sys\n",
                        "target = Path(sys.argv[1])\n",
                        "source = target.with_suffix('.docx')\n",
                        "create_from_markdown('ABCDEFG', 'docx', str(source))\n",
                        "target.write_bytes(convert_format('docx', 'doc', source.read_bytes()))\n",
                    )]).arg(&fixture).output().unwrap();
                assert!(generated.status.success(), "{}", String::from_utf8_lossy(&generated.stderr));
                let doc = call("register", json!({"file":fixture,"title":"Packaged QA doc"}));
                let detail = call("detail", json!({"doc":doc,"branch":"main"}));
                json!({"document_id":doc, "version_id":detail["branch"]["head_id"]})
            } else {
                call("create_blank", json!({"title":format!("Packaged QA {extension}"), "extension":extension}))
            };
            let opener = |base| call("deck_open", json!({"doc":version["document_id"], "number":1, "branch":"main","base":base}));
            let initial = opener(version["version_id"].clone());
            let body = if extension == "doc" {
                initial
            } else {
                let obj = initial["objects"].as_array().unwrap().iter().find(|item| item["text"] == "").unwrap();
                let target = Target::read(obj).unwrap();
                call("deck_page", json!({"number":1,"text_edit":{"target":target.json(),"text":content}}))
            };
            let family = if format == Format::Hangul {
                let candidate = if cfg!(windows) { "Malgun Gothic" } else { "Apple SD Gothic Neo" };
                if body["font_families"].as_array().unwrap().iter().any(|name| name == candidate) {
                    candidate
                } else {
                    "NanumMyeongjo"
                }
            } else { "Courier New" };
            let mut editor = Editor::new(1, Id::new(extension), format, extension.to_uppercase());
            editor.update(&ctx, &body).unwrap();
            let item = editor.objects.iter().find(|item| item.text.as_deref() == Some(content)).unwrap();
            let target = item.target;
            editor.start_text(target, Some(2));
            frame(&ctx, &mut editor, area, vec![]);
            let (rendered, _) = frame(&ctx, &mut editor, area, vec![]);
            let pixel_texture = editor.image.as_ref().unwrap().id();
            let bounds = rendered.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Mesh(mesh) if mesh.texture_id == pixel_texture => Some(mesh.calc_bounds()),
                _ => None,
            }).unwrap();
            let point = |offset, ratio| {
                let (_, [left, top, right, bottom]) = editor.objects.iter()
                    .find(|item| item.target == target)?.glyph_boxes.iter()
                    .find(|(index, _)| *index == offset)?;
                Some(bounds.min + bounds.size() * vec2(left + (right-left)*ratio, (top+bottom)/2.0))
            };
            if let (Some(start), Some(end)) = (point(2, 0.15), point(3, 0.85)) {
                let pointer = |pos, pressed| Event::PointerButton {
                    pos, pressed, button:PointerButton::Primary, modifiers:Modifiers::NONE,
                };
                frame(&ctx, &mut editor, area, vec![Event::PointerMoved(start), pointer(start, true)]);
                frame(&ctx, &mut editor, area, vec![Event::PointerMoved(end)]);
                frame(&ctx, &mut editor, area, vec![pointer(end, false)]);
                eprintln!("{extension}: used rendered pointer selection");
            } else {
                eprintln!("{extension}: exact PDF glyph hit boxes unavailable; testing selection with the keyboard");
                for _ in 0..2 {
                    let right = |pressed| Event::Key {
                        key:Key::ArrowRight, physical_key:None, modifiers:Modifiers::SHIFT, pressed, repeat:false,
                    };
                    frame(&ctx, &mut editor, area, vec![right(true)]);
                    frame(&ctx, &mut editor, area, vec![right(false)]);
                }
            }
            assert_eq!(editor.selection(&ctx), Some([2,4]), "{extension}");

            press_control(&ctx, &mut editor, area, "보기");
            press_control(&ctx, &mut editor, area, "쪽 윤곽");
            assert!(!editor.show_page_outline);
            press_control(&ctx, &mut editor, area, "도구 접기");
            assert!(editor.toolbar_collapsed);
            press_control(&ctx, &mut editor, area, "도구 펼치기");
            press_control(&ctx, &mut editor, area, "편집");
            assert_eq!(editor.selection(&ctx), Some([2,4]));

            press_control(&ctx, &mut editor, area, "글꼴");
            frame(&ctx, &mut editor, area, vec![Event::Text(family[..5].into())]);
            let Some(Command::Page(params)) = press_control(&ctx, &mut editor, area, family) else {
                panic!("{extension}: font picker failed for {family}");
            };
            assert_eq!(params["selection"], json!([2,4]));
            send("deck_font_preview", json!({"family":family}));
            send("deck_page", params);
            editor.show_font_preview(&ctx, read("deck_font_preview").preview_font.expect("installed font"));
            assert!(editor.waiting);
            assert!(editor.pending_input.as_ref().unwrap().font.as_ref().unwrap().spans.is_some());
            let reply = read("deck_page");
            editor.update_background(&ctx, &reply.result.unwrap(), reply.images.into_iter().next().flatten()).unwrap();
            assert_eq!(editor.selection(&ctx), Some([2,4]));

            choose_size(&ctx, &mut editor, area, 72);
            let (display, _) = frame(&ctx, &mut editor, area, vec![]);
            let (ink, clip) = display.shapes.iter().find_map(|entry| match &entry.shape {
                Shape::Text(text) if text.galley.job.text == content => {
                    Some((text.galley.mesh_bounds.translate(text.pos.to_vec2()), entry.clip_rect))
                }
                _ => None
            }).expect("resized text in the native canvas");
            assert!(clip.contains_rect(ink), "{extension} clips resized text before Enter: {ink:?} vs {clip:?}");
            let saved = call("deck_save", json!({"number":1,"reason":"Packaged QA","text_edit":editor.text_edit()}));
            let reopened = opener(saved["id"].clone());
            let changes = reopened["objects"].as_array().unwrap();
            let item = changes.iter().find(|obj| obj["text"] == content).unwrap();
            let actual;
            let spans = if let Some(spans) = item["fonts"].as_array().filter(|spans| spans.len() >= 3) {
                spans
            } else {
                // Large runs can overflow the original slide object box. Sample the exported PDF
                // directly so evidence does not depend on editor font metadata for that box.
                assert_eq!(extension, "pptx", "{item}");
                let view = call("view", json!({"doc":version["document_id"],"ids":[saved["id"]]}));
                let path = view["paths"][0].as_str().unwrap();
                let output = std::process::Command::new(&python)
                    .current_dir(&root)
                    .args(["-E", "-s", "-B", "-c", concat!(
                        "from page_text import embedded_text\n",
                        "import json, sys\n",
                        "glyphs = [(ch, style) for line in embedded_text(sys.argv[1], 1, styled=True) ",
                        "for ch, box, style, origin in line if ch.strip()]\n",
                        "assert ''.join(ch for ch, _ in glyphs) == 'ABCDEFG', glyphs\n",
                        "print(json.dumps([[i, *style] for i, (ch, style) in enumerate(glyphs)]))\n",
                    ), path])
                    .output().unwrap();
                assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
                actual = serde_json::from_slice::<Vec<Value>>(&output.stdout).unwrap();
                &actual
            };
            let span_at = |selection| spans.iter().rev().find(|span| span[0].as_u64().unwrap() <= selection).unwrap();
            assert!((span_at(2)[2].as_f64().unwrap() - 72.0).abs() < 0.3, "{extension} lost point size");
            assert_ne!(span_at(1)[2], span_at(2)[2]);
            assert_ne!(span_at(4)[2], span_at(2)[2]);
            let face = span_at(2)[1].as_str().unwrap();
            assert!(face.to_lowercase().replace(' ', "").contains(&family.to_lowercase().replace(' ', "")),
                    "{extension}: expected {family}, got {face}");
            eprintln!("{extension}: font picker, early preview, ribbon focus/selection, 72pt before Enter and saved styles PASS");
            }));
        if result.is_err() {
            bridge.send.send(crate::bridge::Message { op: "deck_close", scope: 0, params: json!({}) }).unwrap();
            if let Ok(reply) = bridge.read.recv_timeout(std::time::Duration::from_secs(30)) {
                assert_eq!(reply.op, "deck_close");
            }
            failed.push(extension);
        }
    }

    let status = call("bug_report_status", json!({}));
    assert!(status["configured"].is_boolean() && status["login"].is_null());
    send("bug_report_submit", json!({"title":"Synthetic installed QA", "body":"Only a local fixture.", "confirmed":false}));
    assert!(read("bug_report_submit").result.unwrap_err().contains("먼저 확인"));
    eprintln!("Packaged bug reporter status and unconfirmed submission guard PASS");
    assert!(failed.is_empty(), "Installed editor checks failed for: {failed:?}");
}
