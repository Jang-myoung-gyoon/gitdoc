"""Verify saved HWP/HWPX character properties with the v0.1.8 installed engine."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

engine = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(engine))
from desktop.hangul_format import HEADER, HH, HANGUL, declared_font_names, text_with_breaks
from desktop.paged_editor import hangul_xml
from editing import open_package, parse_part
from page_text import embedded_text
from preview import preview_path
from store import database, find_version


def inspect(doc, version, item, extension, folder):
    with database(readonly=True) as db:
        record = find_version(db, doc, version, "content, sha256")
    data = record["content"]
    target = folder / f"case.{extension}"
    target.write_bytes(data)
    xml = hangul_xml(target)
    ident = item["id"]
    section, index = ident >> 32, (ident & 0xffffffff) - 1
    with open_package(xml) as package:
        head = parse_part(package, HEADER)
        heights = {node.get("id"): int(node.get("height")) / 100
                   for node in head.findall(f"{HH}refList/{HH}charProperties/{HH}charPr")}
        paragraph = parse_part(package, f"Contents/section{section}.xml").findall(HANGUL + "p")[index]
        runs = []
        for run in paragraph.findall(HANGUL + "run"):
            text = "".join(text_with_breaks(node) for node in run.findall(HANGUL + "t"))
            if text:
                runs.extend((char, heights[run.get("charPrIDRef")]) for char in text)
    assert "".join(char for char, _ in runs) == item["text"]
    names = declared_font_names(xml, ident, item["text"])
    assert len(names) == len(runs)
    pdf = preview_path(extension, record["sha256"], lambda: data, hangul_editor=True)
    recovered = [ch for line in embedded_text(pdf, 1, styled=True)
                 for ch, box, style, origin in line if ch.strip()]
    return [size for _, size in runs], names, "".join(recovered)


with subprocess.Popen([sys.executable, "-E", "-s", "-B", "-m", "desktop.bridge"],
                      cwd=engine, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                      encoding="utf-8") as bridge:
    def call(op, **params):
        bridge.stdin.write(json.dumps({"op": op, "params": params}) + "\n")
        bridge.stdin.flush()
        reply = json.loads(bridge.stdout.readline())
        assert "result" in reply, (op, reply)
        return reply["result"]

    text = "가나다라마바사"
    for extension in ("hwp", "hwpx"):
        version = call("create_blank", title=f"Installed Hangul properties QA {extension}", extension=extension)
        doc, base = version["document_id"], version["version_id"]
        opened = call("deck_open", doc=doc, branch="main", base=base, number=1)
        target = {"id": next(item["id"] for item in opened["objects"] if item["text"] == "")}
        initial = call("deck_page", number=1, text_edit={"target": target, "text": text})
        item = next(item for item in initial["objects"] if item["text"] == text)
        target = {"id": item["id"]}
        family = "Malgun Gothic" if "Malgun Gothic" in initial["font_families"] else "NanumMyeongjo"
        first = call("deck_save", number=1, reason="Verify the installed Hangul baseline")["id"]
        call("deck_open", doc=doc, branch="main", base=first, number=1)
        call("deck_page", number=1, operation="font", target=target, selection=[2, 4], value=family)
        last = call("deck_save", number=1, reason="Verify mixed font and size",
                    text_edit={"target": target, "text": text, "sizes": [[2, 4, 72]]})["id"]
        reopened = call("deck_open", doc=doc, branch="main", base=last, number=1)
        result = next(obj for obj in reopened["objects"] if obj["text"] == text)
        with tempfile.TemporaryDirectory() as scratch:
            before = inspect(doc, first, item, extension, Path(scratch))
        with tempfile.TemporaryDirectory() as scratch:
            sizes, names, recovered = inspect(doc, last, result, extension, Path(scratch))
        original_sizes, original_names, _ = before
        assert sizes == original_sizes[:2] + [72, 72] + original_sizes[4:], (extension, sizes)
        assert names == original_names[:2] + [family, family] + original_names[4:], (extension, names)
        print(f"{extension}: exact saved FONT/SIZE ranges PASS; glyph hit boxes={len(result.get('glyph_boxes', []))}; "
              f"PDF extracted full source text={recovered == text}", flush=True)
    bridge.stdin.close()
