"""Prepare one stopped card's synthetic inputs using its pinned GitDoc checkout."""

import argparse
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo

CONTRACT = Path(__file__).with_name("contract.json")


def digest(data):
    return sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fixed_zip(data):
    output = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(output, "w") as archive:
        for part in source.namelist():
            info = ZipInfo(part)
            info.create_system = 3
            archive.writestr(info, source.read(part))
    return output.getvalue()


def doc_sources():
    from lxml import etree
    from desktop.legacy_word import DOCUMENT, SETTINGS, W
    from editing import OPC_REL, OPC_TYPE, open_package, parse_part, rewrite_package
    from test_legacy_word_review import form_document
    from test_legacy_word_text import fixture

    for name in ("plain", "review", "form", "review_form"):
        source = fixture()
        if "form" in name:
            with open_package(source) as package:
                if SETTINGS not in package.namelist():
                    types_name = "[Content_Types].xml"
                    rels_name = "word/_rels/document.xml.rels"
                    types = parse_part(package, types_name)
                    rels = parse_part(package, rels_name)
                    etree.SubElement(types, OPC_TYPE + "Override", PartName="/" + SETTINGS,
                                     ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml")
                    etree.SubElement(rels, OPC_REL + "Relationship", Id="rIdQaSettings", Target="settings.xml",
                                     Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings")
                    source = rewrite_package(package, {types_name: types, rels_name: rels},
                                             additions={SETTINGS: etree.Element(W + "settings")})
            source = form_document(source)
        if "review" in name:
            with open_package(source) as package:
                root = parse_part(package, DOCUMENT)
                body = root.find(W + "body")
                paragraph = etree.Element(W + "p")
                body[-1].addprevious(paragraph)
                insertion = etree.SubElement(paragraph, W + "ins", {
                    W + "id": "1", W + "author": "GitDoc QA", W + "date": "2000-01-01T00:00:00Z",
                })
                etree.SubElement(etree.SubElement(insertion, W + "r"), W + "t").text = "Review anchor"
                source = rewrite_package(package, {DOCUMENT: root})
        yield name, fixed_zip(source)


def tracking_samples():
    from test_docx_rust_layout import W, WORD_PART, fixed_package, members, tracking_fixture

    for name, spacing, width in (
        ("spacing-0", 0, 5300), ("spacing-20", 20, 5300), ("spacing-60", 60, 5300),
        ("negative", -20, 5300), ("over-limit", 61, 5300), ("hangul-boundary", 60, 5500),
        ("ligature", 20, 5300),
    ):
        content = tracking_fixture(spacing, width=width)
        if name == "ligature":
            parts = members(content)
            root = ET.fromstring(parts[WORD_PART])
            run = root.find(W + "body")[1].find(W + "r")
            run.find(W + "t").text = "office 한글"
            properties = run.find(W + "rPr")
            # The system's regular Times New Roman contains the fi/ffi ligatures.
            italic = properties.find(W + "i")
            if italic is not None:
                properties.remove(italic)
            fonts = properties.find(W + "rFonts")
            for attribute in ("ascii", "hAnsi"):
                fonts.set(W + attribute, "Times New Roman")
            parts[WORD_PART] = ET.tostring(root, encoding="utf-8")
            content = fixed_package(parts)
        yield name + ".docx", content


def ppt_sources():
    from blank_documents import blank_builtin_bytes
    from pptx import Presentation
    from pptx.util import Inches

    for name, count in (("fallback-unique", 1), ("fallback-duplicate", 2)):
        presentation = Presentation(BytesIO(blank_builtin_bytes("pptx", editable_slide=True)))
        slide = presentation.slides[0]
        slide.shapes[0].text_frame.text = "Body line A"
        if count == 2:
            slide.shapes.add_textbox(Inches(1), Inches(3), Inches(8), Inches(1)).text_frame.text = "Body line A"
        output = BytesIO()
        presentation.save(output)
        yield name, fixed_zip(output.getvalue())


def verify_doc_control(name, binary):
    from desktop.exporting import convert_format
    from desktop.legacy_word import DOCUMENT, W
    from editing import open_package, parse_part

    with open_package(convert_format("doc", "docx", binary)) as package:
        document = parse_part(package, DOCUMENT)
        text = list(document.itertext())
        if "form" in name:
            instructions = " ".join(document.xpath("//w:instrText/text()", namespaces={"w": W[1:-1]}))
            require("FORMTEXT" in instructions and "Filled" in text, f"Lost populated field: {name}")
        if "review" in name:
            require(any("Review anchor" in "".join(node.itertext()) for node in document.iter(W + "ins")),
                    f"Lost anchored inserted text: {name}")
        if name == "plain":
            require(next(document.iter(W + "b"), None) is not None, "Lost plain control formatting")
            require(next(document.iter(W + "pageBreakBefore"), None) is not None or
                    any(node.get(W + "type") == "page" for node in document.iter(W + "br")),
                    "Lost plain control page break")


def samples(fmt):
    """Yield deterministic seeds separately from conversions requiring Writer or Impress."""
    if fmt == "docx":
        yield from tracking_samples()
    elif fmt == "doc":
        from test_native_doc_body import PARAGRAPHS, synthetic_doc
        yield "single-utf16.doc", synthetic_doc(PARAGRAPHS)
        yield from ((name + "-seed.docx", source) for name, source in doc_sources())
    else:
        from test_legacy_ppt import deck, ppt_bytes
        yield "three-slides.ppt", deck()
        yield "unsupported-vba.ppt", ppt_bytes([{"outline": [("Alpha", True)], "boxes": [0]}], vba=True)
        yield from ((name + "-seed.pptx", seed) for name, seed in ppt_sources())


def convert_inputs(fmt, seeds, soffice, receipt):
    from desktop.exporting import convert_format
    from preview import PreviewError

    converted = {}
    for name, seed in seeds.items():
        if "-seed." not in name:
            continue
        target, source_extension = name.split("-seed.")
        filename = f"{target}.{fmt}"
        if not soffice:
            receipt["blocked_inputs"][filename] = "Supply --soffice for the compatibility seed"
            continue
        try:
            first, second = (convert_format(source_extension, fmt, seed) for _ in range(2))
            require(first == second, f"Converter output changed between separate profiles: {filename}")
            if fmt == "doc":
                verify_doc_control(target, first)
            else:
                from gitdoc.adapters.documents import legacy_ppt
                try:
                    blocks = legacy_ppt.blocks(legacy_ppt.read_deck(first))
                except legacy_ppt.OutOfScope as error:
                    raise ValueError("Fallback input must expose native-positioned edit blocks") from error
                count = sum(block["text"] == "Body line A" for block in blocks)
                require(count == (2 if target == "fallback-duplicate" else 1),
                        "Unexpected number of native-positioned fallback targets")
            inspect(filename, first)
        except (PreviewError, ValueError) as error:
            cause = error.__cause__
            stderr = getattr(cause, "stderr", None)
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            receipt["blocked_inputs"][filename] = {
                "error": str(error), "converter_exit": getattr(cause, "returncode", None),
                "stderr": stderr,
            }
        else:
            converted[filename] = first
    return converted


def inspect(name, data):
    import olefile
    from extract import matches_format

    extension = name.rsplit(".", 1)[1]
    require(matches_format(extension, data), f"Wrong file format: {name}")
    if extension in ("doc", "ppt"):
        with olefile.OleFileIO(BytesIO(data)) as ole:
            if extension == "doc":
                word = ole.openstream("WordDocument").read()
                require(word[:2] == b"\xec\xa5", f"Invalid Word FIB: {name}")
                table = "1Table" if struct.unpack_from("<H", word, 10)[0] & 0x200 else "0Table"
                require(ole.openstream(table).read(), f"Empty DOC table: {name}")
                if name == "single-utf16.doc":
                    require("둘째 ALPHA 문단".encode("utf-16le") in word, "DOC edit target missing")
                return {"streams": ["WordDocument", table]}
            for stream in ("PowerPoint Document", "Current User"):
                require(ole.openstream(stream).read(), f"Empty {stream}: {name}")
            from legacy_slides import read_slides
            if name == "unsupported-vba.ppt":
                from gitdoc.adapters.documents import legacy_ppt
                try:
                    legacy_ppt.read_deck(data)
                except legacy_ppt.OutOfScope:
                    pass
                else:
                    raise ValueError("VBA control unexpectedly eligible for native text editing")
                return {"streams": ["PowerPoint Document", "Current User"], "control": "VBA record"}
            slide_data = [{"id": slide.slide_id, "hidden": slide.hidden, "lines": slide.lines}
                          for slide in read_slides(data)]
            expected = 2 if name == "fallback-duplicate.ppt" else 1
            require(slide_data[0]["lines"].count("Body line A") == expected, f"Unexpected PPT targets: {name}")
            return {"streams": ["PowerPoint Document", "Current User"], "slides": slide_data}
    if name.endswith("-seed.docx"):
        with ZipFile(BytesIO(data)) as archive:
            require("word/document.xml" in archive.namelist(), f"Invalid DOCX authoring seed: {name}")
        return {"role": "Word 97 authoring seed"}
    if extension == "docx":
        from test_docx_rust_layout import W, WORD_PART, members
        body = ET.fromstring(members(data)[WORD_PART]).find(W + "body")
        target = body[1].find(W + "r")
        spacing = int(target.find(W + "rPr/" + W + "spacing").get(W + "val"))
        width = int(body.find(W + "sectPr/" + W + "pgSz").get(W + "w"))
        value = target.findtext(W + "t")
        expected_value = "office 한글" if name == "ligature.docx" else "MMMM AAAA 한글 한글 Wrap"
        expected_spacing = {"negative.docx": -20, "over-limit.docx": 61, "hangul-boundary.docx": 60,
                            "ligature.docx": 20}.get(name)
        if expected_spacing is None:
            expected_spacing = int(name.removeprefix("spacing-").removesuffix(".docx"))
        require((spacing, width, value) == (expected_spacing, 5500 if name == "hangul-boundary.docx" else 5300,
                                            expected_value), f"Unexpected tracking fixture: {name}")
        return {"spacing_twip": spacing, "width_twip": width, "text": value}
    from pptx import Presentation
    presentation = Presentation(BytesIO(data))
    count = 2 if name == "fallback-duplicate-seed.pptx" else 1
    require([s.text for s in presentation.slides[0].shapes] == ["Body line A"] * count, "Wrong PPTX seed")
    return {"slides": 1, "target_count": count}


def prepare(fmt, case, output, soffice, pdf_helper):
    import preview
    import store
    from desktop import bridge

    expected_db = output / "office-vm-qa.sqlite3"
    require(store.DATABASE.resolve() == expected_db, "GitDoc did not select the fresh test database")
    preview.CACHE = output / "cache"
    store.initialize()
    store.set_desktop_review(False)
    first, second = (dict(samples(fmt)) for _ in range(2))
    require(first == second, f"Generation was not byte reproducible: {[n for n in first if first[n] != second.get(n)]}")
    receipt = {"candidate": case["candidate"], "case": fmt, "database": expected_db.name,
               "tools": {"python": sys.version.split()[0],
                         **{package: version(package) for package in ("olefile", "lxml", "office-oxide", "python-pptx")},
                         "gitdoc_pdf_sha256": digest(pdf_helper.read_bytes()) if pdf_helper else None,
                         "soffice": subprocess.check_output([soffice, "--version"], text=True, timeout=15).strip()
                         if soffice else None},
               "blocked_inputs": {}, "inputs": {}, "compatibility_smoke": {}}
    conversions = convert_inputs(fmt, first, soffice, receipt)
    first.update(conversions)
    second.update(conversions)  # convert_inputs already verified both generated byte sequences.
    require(first.keys() | receipt["blocked_inputs"].keys() == set(case["inputs"]),
            "Recipe and contract disagree on input names")
    for name in sorted(first):
        data = first[name]
        details = inspect(name, data)
        source = output / name
        source.write_bytes(data)
        entry = {"sha256": digest(data), "repeated_sha256": digest(second[name]), "bytes": len(data),
                 "format_evidence": details}
        receipt["inputs"][name] = entry
        if "-seed." in name:
            continue
        doc = bridge.register(str(source), source.stem)
        detail = bridge.detail(doc, "main")
        base = detail["branch"]["head_id"]
        history = detail["versions"]
        require([row["id"] for row in history] == [base] and history[0]["base_id"] is None,
                f"Expected one initial version for {name}")
        exported = output / "originals" / name
        exported.parent.mkdir(exist_ok=True)
        bridge.save_file(doc, base, str(exported), source.suffix[1:], overwrite=False)
        require(exported.read_bytes() == source.read_bytes() == data, f"Registration/export changed {name}")
        entry.update(document_id=doc, initial_version_id=base, initial_version_label=history[0]["version_label"],
                     initial_sha256=digest(exported.read_bytes()), branch="main")
        if name == "single-utf16.doc":
            view = bridge.view(doc, [base])
            require(view.get("doc_body_editable") and "둘째 ALPHA 문단" in view["doc_body"], "DOC GUI view input failed")
            entry["entry_point"] = "bridge.view"
        if name.startswith("spacing-") and pdf_helper:
            view = bridge.view(doc, [base])
            require(view.get("layouts") and not any(view.get("faults", [])), f"DOCX version view failed: {name}")
            canvas = bridge.CanvasSession()
            try:
                frame = canvas.open(doc, "main", base, 1)
                require(frame.get("docx_layout_backend") == "rust", f"DOCX Rust layout failed: {name}")
                from test_docx_rust_layout import TRACKING_TARGET, canvas_item, canvas_lines
                lines = canvas_lines(canvas_item(frame, TRACKING_TARGET))
                expected = (["MMMM AAAA 한글", "한글 Wrap"] if name == "spacing-60.docx"
                            else ["MMMM AAAA 한글 한글", "Wrap"])
                require(lines == expected, f"DOCX wrap changed: {name}: {lines}")
                entry.update(entry_point="bridge.view + CanvasSession.open", edit_backend="rust",
                             target_lines=lines)
            finally:
                canvas.close()
        if name == "three-slides.ppt":
            blocks = [block for block in bridge.edit_contents(doc, base) if block["text"] == "Body line A"]
            require(len(blocks) == 1, "PPT editor target is not unique")
            entry.update(entry_point="bridge.edit_contents", edit_block_id=blocks[0]["id"])
        if fmt == "docx" and not name.startswith("spacing-") and soffice:
            from preview import PreviewError
            view = bridge.view(doc, [base])
            view_ok = bool(view.get("paths") and all(view["paths"]) and not any(view["faults"]))
            result = {"view_faults": view["faults"]}
            if view_ok:
                result["preview_pdf"] = Path(view["paths"][0]).relative_to(output).as_posix()
            canvas = bridge.CanvasSession()
            try:
                frame = canvas.open(doc, "main", base, 1)
                backend = frame.get("docx_layout_backend")
                result["editor_backend"] = backend
                if backend == "rust":
                    result["editor_error"] = "This font build did not trigger compatibility layout"
            except (PreviewError, ValueError) as error:
                result["editor_error"] = str(error)
            finally:
                canvas.close()
            result["status"] = "passed" if view_ok and "editor_error" not in result else "blocked"
            receipt["compatibility_smoke"][name] = result
            require(bridge.content(doc, base) == data, f"Compatibility view changed {name}")
    write_json(output / "receipt.json", receipt)
    blocked = receipt["blocked_inputs"] or any(row["status"] == "blocked"
                                               for row in receipt["compatibility_smoke"].values())
    if blocked:
        print(f"Partial receipt: {output / 'receipt.json'}", file=sys.stderr)
    return not blocked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("format", choices=("doc", "docx", "ppt"))
    parser.add_argument("candidate", type=Path, help="read-only checkout of the card candidate")
    parser.add_argument("output", type=Path, help="new synthetic output directory")
    parser.add_argument("--soffice", type=Path, help="explicit QA LibreOffice binary for conversion-derived inputs")
    parser.add_argument("--pdf-helper", type=Path, help="gitdoc-pdf built from the DOCX candidate")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    case = json.loads(CONTRACT.read_text(encoding="utf-8"))["cards"][args.format]
    root = args.candidate.resolve()
    actual = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    require(actual == case["candidate"], f"Expected {case['candidate']}, found {actual}")
    require(not subprocess.check_output(["git", "-C", str(root), "diff", "--name-only", "HEAD"], text=True),
            "Candidate tracked files must be clean")
    output = args.output.resolve()
    output.mkdir()
    sys.path[:0] = [str(root), str(root / "tests")]
    os.chdir(root)
    os.environ.pop("DOCVERS_SOFFICE", None)
    os.environ.pop("DOCVERS_DOCX_LAYOUT", None)
    pdf_helper = args.pdf_helper.resolve(strict=True) if args.pdf_helper else None
    if pdf_helper:
        os.environ["DOCVERS_DOCX_LAYOUT"] = str(pdf_helper)
    soffice = str(args.soffice.resolve(strict=True)) if args.soffice else None
    if soffice:
        os.environ["DOCVERS_SOFFICE"] = soffice
    os.environ.update(DOCVERS_DB=str(output / "office-vm-qa.sqlite3"),
                      DOCVERS_NATIVE_DOC_SAVE_QA="1", DOCVERS_PPT_NATIVE_TEXT="1",
                      GITDOC_RENDER_TRACE=str(output / "render.jsonl"))
    return 0 if prepare(args.format, case, output, soffice, pdf_helper) else 2


if __name__ == "__main__":
    raise SystemExit(main())
