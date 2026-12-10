use crate::bridge::{Bridge, Message};
use eframe::egui;
use serde_json::json;
use std::{path::PathBuf, time::Duration};

#[test]
#[ignore = "requires a native Hangul worker, synthetic fixtures and a new DOCVERS_DB"]
fn native_saved_hangul_pages_match_edit_pixels() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let fixtures = PathBuf::from(std::env::var_os("DOCVERS_NATIVE_HANGUL_QA_FIXTURES").unwrap());
    let database = PathBuf::from(std::env::var_os("DOCVERS_DB").unwrap());
    assert!(database.is_absolute() && !database.exists());
    let (bridge, worker) = Bridge::start_worker(
        root.clone(),
        crate::python(&root, None),
        None,
        egui::Context::default(),
    );
    let call = |op, params| {
        bridge
            .send
            .send(Message {
                op,
                params,
                scope: 1,
            })
            .unwrap();
        let reply = bridge.read.recv_timeout(Duration::from_secs(30)).unwrap();
        assert_eq!(reply.op, op);
        (
            reply.result.unwrap_or_else(|error| panic!("{op}: {error}")),
            reply.images,
        )
    };

    for extension in ["hwp", "hwpx"] {
        let name = format!("multi.{extension}");
        let (doc, _) = call(
            "register",
            json!({"file": fixtures.join(&name), "title":name}),
        );
        let (detail, _) = call("detail", json!({"doc":doc,"branch":"main"}));
        let version = &detail["branch"]["head_id"];
        let (saved, _) = call("view", json!({"doc":doc, "ids":[version]}));
        assert_eq!(saved["native_hangul"], true);
        assert_eq!(saved["pages"], 2);
        for number in 1..=2 {
            let (_, saved_pixels) = call(
                "page",
                json!({
                    "doc":doc, "ids":[version], "number":number, "pages":[number],
                    "paths":saved["paths"], "native_hangul":true,
                    "pdfium_directory":saved["pdfium_directory"],
                }),
            );
            let (_, edit_pixels) = call(
                "deck_open",
                json!({
                    "doc":doc, "branch":"main", "base":version, "number":number,
                }),
            );
            assert!(saved_pixels[0].is_some());
            assert!(
                saved_pixels[0] == edit_pixels[0],
                "{extension} page {number}"
            );
            call("deck_close", json!({}));
        }
    }
    drop(bridge);
    worker.join().unwrap();
}
