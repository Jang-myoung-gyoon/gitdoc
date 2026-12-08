# GitDoc applications

Each folder here owns a user-facing runtime or the resources used to assemble it. User requests
reach the document application through `src/gitdoc/entrypoints/`.

| Folder | Owns | Talks to |
| --- | --- | --- |
| `desktop/macos/` | macOS launcher and OS integration: `GitDoc.swift` (app launcher, Sparkle updates), `OCR.swift` (Vision OCR helper `gitdoc-ocr`), `Info.plist`, and `build.sh`, which builds the development `.app` | `desktop/native` executable, `engines/` workers |
| `desktop/native/` | Rust desktop window (eframe): screens, input, editor canvases, printing, updates, agent setup, bug reports and app assembly | `python -m desktop.bridge` → `src/gitdoc/entrypoints/desktop_bridge/` (JSON lines) |
| `desktop/icons/` | The icons for the Rust window, macOS bundle and Windows installer | — |
| `local-web/` | Optional Rust Axum loopback front end (`gitdoc-local-web`) | Flask app in `src/gitdoc/entrypoints/web/` through `local_web.run_axum` |

Document-processing workers and version tools live in `engines/`.
