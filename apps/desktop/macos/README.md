# macOS integration

- `GitDoc.swift`: the `GitDoc` launcher inside `GitDoc.app/Contents/MacOS`. It starts `gitdoc-desktop` and handles Sparkle updates.
- `OCR.swift`: the `gitdoc-ocr` Vision helper that `pdf_ocr.py` calls.
- `Info.plist`: the bundle metadata template. `packaging/macos.sh` and `build.sh` copy it.
- `build.sh`: builds a development `GitDoc.app` from a source checkout. Run it from the repository root: `sh apps/desktop/macos/build.sh`.
