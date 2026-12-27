"""Synthetic HWP/HWPX originals and guest actions for the Hangul Enter cases."""

from hashlib import sha256
import json
from pathlib import Path
from shlex import join
import sys
from tempfile import TemporaryDirectory

PREFIX = "editor.hangul.paragraph-break.vm-"
INPUT = PREFIX + "input"
SOFT_BREAK = PREFIX + "soft-break-wrap"
NEIGHBORS = PREFIX + "neighbors"
FRAMES = PREFIX + "frame-fidelity"
CONVERTER = PREFIX + "cold-warm-converter-save"
CASE_IDS = {INPUT, SOFT_BREAK, NEIGHBORS, FRAMES, CONVERTER}
RESUME_CASES = {SOFT_BREAK, FRAMES, CONVERTER}
PRESENTATION_TRACE = {
    "status": "unavailable",
    "blocker": "frame_trace_coverage",
    "failed_step": "capture-presentations",
    "existing_source": "GITDOC_RENDER_TRACE selected shell/bridge events and saved VNC samples",
    "existing_producers": {
        "desktop/paged_editor.py::hangul_enter_revision": "Records the edit result before the desktop draws it.",
        "apps/desktop/native/src/presentation.rs::HangulEnterFrame::mark_painted":
            "Marks the egui frame number when the new caret is drawable within the canvas clip.",
        "apps/desktop/native/src/presentation.rs::trace_drawn_frames":
            "Emits a queued Return event on a later egui frame. It does not observe surface presentation.",
        "apps/desktop/native/src/bridge.rs::trace_frame":
            "Writes a request sequence, a wall-clock timestamp and a 12-character edit revision.",
    },
    "missing": "A native desktop renderer/compositor producer that emits an event on every completed surface "
               "presentation during Return, including repeated frames and frames between VNC samples.",
    "required_fields": {
        "trial_id": "Edit transition ID shared by the Return acceptance and presentation events.",
        "surface_id": "Stable editor surface identity, scoped to one app process and viewport.",
        "presentation_sequence": "Consecutive sequence assigned to actual presentations of that surface, including unchanged repeats.",
        "presented_monotonic_ns": "Presentation completion timestamp from one guest monotonic clock.",
        "body_revision": "Full document revision of the pixels actually composited for that frame, including reused textures.",
        "caret_revision": "Full revision that supplied the caret geometry actually drawn in the same frame.",
        "body_page": "Visible page or pages whose composited revision is recorded.",
        "caret_page": "Actual caret page in that frame.",
        "caret_position": "Actual paragraph identity, Unicode scalar offset, drawn position and caret visibility.",
        "transition_bounds": "Last presentation before Return, accepted edit/request ID, old and resulting "
                             "revision digests, and first confirmed presentation of the resulting revision.",
        "dropped_events": "An explicit dropped-event counter or gap marker for each traced transition.",
    },
    "acceptance": "Require contiguous coverage from the last pre-Return presentation through the first "
                  "confirmed post-Return presentation. Each frame uses the old body/caret pair or the new "
                  "body/caret pair, as drawn. A missing frame or a dropped event leaves coverage unavailable.",
    "retained_evidence": [
        "The prior same-candidate review.json records the telemetry limitation and the completed restart checks.",
        "Keep the prior protected-pages.json raster, render-tree and revision evidence for pages 1–3, "
        "and any VNC and decoded/confirmed revision evidence as partial coverage.",
    ],
}
SECTION = "Contents/section0.xml"
GUARD = "보호 R78"
TAIL = "후속 S90"
BODY = "가A12 굵은글 뒤문단 B34"
SPLIT = BODY.index("뒤문단")
WRAP = "자동 줄바꿈 " + "한글 Ab12 가나다 345 " * 11 + "끝 Z90"
SOFT = "줄바꿈 AB12 다음 CD34"
FALLBACK = "변환기 AB12\n다음 줄 CD34"
TABLE_TARGET = "표 다음 문단 T12"
SHAPE_TARGET = "도형 다음 문단 S34"
FIXTURES = {
    INPUT: ("single",),
    SOFT_BREAK: ("wrap",),
    NEIGHBORS: ("objects", "overflow"),
    FRAMES: ("single", "six-pages"),
    CONVERTER: ("converter",),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def body_package(template, rows, *, short=False, styled=None):
    from lxml import etree

    from desktop.hangul_format import HANGUL, format_paragraph, set_text_with_breaks
    from editing import open_package, parse_part, rewrite_package

    with open_package(template) as archive:
        root = parse_part(archive, SECTION)
        first, = root.findall(HANGUL + "p")
        for stale in first.findall(HANGUL + "linesegarray") + first.findall(f"{HANGUL}run/{HANGUL}t"):
            stale.getparent().remove(stale)
        if short:
            page = first.find(f".//{HANGUL}pagePr")
            margin = page.find(HANGUL + "margin")
            reserved = sum(int(margin.get(edge, "0")) for edge in ("top", "bottom", "header", "footer"))
            page.set("height", str(reserved + 5_000))
        for index, (value, new_page) in enumerate(rows):
            item = first if index == 0 else etree.SubElement(root, HANGUL + "p", **dict(first.attrib))
            item.attrib.update({"id": str(index), "pageBreak": str(int(new_page)), "columnBreak": "0"})
            run = etree.SubElement(item, HANGUL + "run", charPrIDRef="0")
            set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
        data = rewrite_package(archive, {SECTION: root})

    if styled is not None:
        emphasis = BODY.index("굵은글"), SPLIT - 1
        for effect, value, span in (
            ("bold", True, emphasis),
            ("italic", True, emphasis),
            ("underline", True, (BODY.index("굵은글"), len(BODY))),
            ("size", 18, emphasis),
            ("color", "3145A6", (SPLIT, len(BODY))),
        ):
            data = format_paragraph(data, 0, styled, effect, value, selection=span, original=BODY)
    return data


def object_package(template, folder):
    from desktop.hangul_format import HANGUL
    from desktop.paged_editor import rhwp
    from editing import open_package, parse_part, rewrite_package

    source = folder / "objects-seed.hwpx"
    source.write_bytes(body_package(template, [(GUARD, False), ("표", False), (TABLE_TARGET, False),
                                               ("도형 자리", True), (SHAPE_TARGET, False), (TAIL, False)]))
    table = folder / "table.hwpx"
    rhwp(["edit", "insert-table", str(source), "--para", "1", "--rows", "2", "--cols", "2",
          "-o", str(table)], folder)
    with open_package(table.read_bytes()) as archive:
        root = parse_part(archive, SECTION)
        grid, = root.iter(HANGUL + "tbl")
        grid.find(HANGUL + "pos").set("treatAsChar", "1")
        for index, cell in enumerate(grid.iter(HANGUL + "tc"), 1):
            cell.find(HANGUL + "cellSz").set("height", "1800")
            cell.find(f".//{HANGUL}t").text = f"보호 셀 {index}"
        paragraphs = root.findall(HANGUL + "p")
        host, = (i for i, p in enumerate(paragraphs)
                 if any(t.text == "도형 자리" for t in p.iter(HANGUL + "t")))
        source.write_bytes(rewrite_package(archive, {SECTION: root}))
    shape = folder / "shape.hwpx"
    rhwp(["edit", "insert-shape", str(source), "--para", str(host), "--offset", "2",
          "--width", "3000", "--height", "1800", "--treat-as-char", "-o", str(shape)], folder)
    return shape.read_bytes()


def six_page_rows(padding=0):
    return [("첫 쪽", False), ("둘째 쪽", True), ("셋째 쪽", True), (GUARD, True),
            *[("채움", False)] * padding, (BODY, False), ("다섯째 쪽", True), ("여섯째 쪽", True)]


def page_count(path):
    from desktop.paged_editor import rhwp

    return json.loads(rhwp(["info", str(path), "--json"], path.parent))["pageCount"]


def source_bytes(kind, template, folder):
    if kind == "objects":
        return object_package(template, folder)
    if kind == "six-pages":
        return body_package(template, six_page_rows(), styled=4)
    if kind == "overflow":
        probe = folder / "page-capacity.hwpx"
        # As in the paragraph-break regression, fill page 4 one short paragraph
        # at a time. Keep the last six-page form so Return pushes the caret to page 5.
        previous = None
        for padding in range(9):
            source = body_package(template, six_page_rows(padding), short=True)
            probe.write_bytes(source)
            pages = page_count(probe)
            if pages == 7 and previous is not None:
                return previous
            require(pages == 6, f"Unexpected short-page fixture layout: {pages} pages")
            previous = source
        raise ValueError("The short-page Hangul fixture did not reach the page boundary")
    paragraphs = {
        "single": (GUARD, BODY, "", TAIL),
        "wrap": (GUARD, WRAP, SOFT, TAIL),
        "converter": (GUARD, BODY, FALLBACK, TAIL),
    }[kind]
    return body_package(template, [(value, False) for value in paragraphs], styled=1 if kind == "single" else None)


def generate_pair(kind, template, folder):
    from desktop.paged_editor import rhwp

    seed = folder / "source.hwpx"
    seed.write_bytes(source_bytes(kind, template, folder))
    hwp, hwpx = (folder / f"fixture.{extension}" for extension in ("hwp", "hwpx"))
    rhwp(["convert", str(seed), str(hwp), "--verify", "--verify-pages"], folder)
    # Use the same serialization as the packaged worker uses for HWPX checkpoints.
    rhwp(["export-hwpx", str(hwp), str(hwpx)], folder)
    return hwp, hwpx


def structure(data):
    from desktop.hangul_format import HANGUL
    from desktop.paged_editor import hwp_paragraphs
    from editing import open_package, parse_part

    with open_package(data) as package:
        root = parse_part(package, SECTION)
    return {
        "paragraphs": [text for _, text in hwp_paragraphs(data)],
        "line_break_count": sum(1 for _ in root.iter(HANGUL + "lineBreak")),
        "table_count": sum(1 for _ in root.iter(HANGUL + "tbl")),
        "rectangle_count": sum(1 for _ in root.iter(HANGUL + "rect")),
    }


def prepare_fixture_pair(job, fixtures, kind, template):
    from desktop.paged_editor import rhwp

    paths = [fixtures / f"{kind}.{extension}" for extension in ("hwp", "hwpx")]
    require(all(path.resolve().parent == fixtures for path in paths), "Fixture paths must stay inside the QA job")
    with TemporaryDirectory(prefix=f"{kind}-", dir=fixtures) as temporary:
        folder = Path(temporary)
        if not all(path.is_file() for path in paths):
            for path, generated in zip(paths, generate_pair(kind, template, folder), strict=True):
                if not path.exists():
                    generated.replace(path)
        inspect = folder / "hwp-structure.hwpx"
        rhwp(["export-hwpx", str(paths[0]), str(inspect)], folder)
        baseline = structure(paths[1].read_bytes())
        require(baseline == structure(inspect.read_bytes()), f"HWP/HWPX structure differs: {kind}")
    expected_pages = {"objects": 2, "six-pages": 6, "overflow": 6}.get(kind, 1)
    expected_markers = {"objects": (TABLE_TARGET, SHAPE_TARGET), "wrap": (WRAP, SOFT),
                        "converter": (BODY, FALLBACK)}.get(kind, (BODY,))
    require(all(baseline["paragraphs"].count(marker) == 1 for marker in expected_markers),
            f"Expected one copy of each input marker: {kind}")
    require(baseline["line_break_count"] == (1 if kind == "converter" else 0),
            f"Unexpected explicit line breaks in the base: {kind}")
    if kind == "objects":
        require(baseline["table_count"] == baseline["rectangle_count"] == 1,
                "Expected one table and one rectangle in the neighbor fixture")
    records = []
    for path in paths:
        require(page_count(path) == expected_pages, f"Unexpected base page count: {path.name}")
        data = path.read_bytes()
        records.append({
            "path": path.relative_to(job).as_posix(), "format": path.suffix[1:], "variant": kind,
            "sha256": sha256(data).hexdigest(), "size": len(data), "page_count": expected_pages,
            "paragraph_count": len(baseline["paragraphs"]), **baseline,
        })
    return records


def seed(job, source, case):
    from desktop import bridge

    path = job / source["path"]
    extension = source["format"]
    title = f"VM Hangul {case.removeprefix(PREFIX)} {source['variant']} {extension.upper()}"
    matches = [item["id"] for item in bridge.library(title) if item["title"] == title]
    require(len(matches) <= 1, f"Duplicate scratch document: {title}")
    doc = matches[0] if matches else bridge.register(str(path), title)
    history = bridge.detail(doc, "main")
    version, = history["versions"]
    base = version["id"]
    require(history["branch"]["head_id"] == base and version["status"] == "approved"
            and version["base_id"] is None and version["extension"] == extension
            and version["sha256"] == source["sha256"] == sha256(bridge.content(doc, base)).hexdigest(),
            f"Unexpected scratch original: {title}")
    return dict(source, title=title, branch="main", document_id=doc, version_id=base,
                base_version_id=base, base_version_label=version["version_label"])


OPEN = ("In the guest candidate, match the 문서함 label to workspace.desktop_label and open each exact "
        "fixture title. Confirm the recorded base version, then click 본문 편집. For independent trials "
        "discard the unsaved edit and open that same base again.")
SAVE = ("Save a revision and approve it if workspace review is enabled. Close the editor, reopen "
        "the saved version, then export via 저장 → 원본 in the fixture format to a new job-local file. "
        "Count top-level paragraphs and hp:lineBreak in HWPX or in the rhwp HWP→HWPX export. "
        "Record both version IDs, the revised file hash and the unchanged SHA-256 of the base version.")

CASE_DETAILS = {
    INPUT: {
        "expected": {"paragraph_delta_per_return": 1, "line_break_delta": 0, "new_paragraph_caret": 0},
        "actions": [
            f"At page 1, click the start, then the end of «{BODY}» in independent trials. "
            "Press Return and immediately type NEW. Repeat from the empty paragraph before the tail marker.",
            f"Drag-select A12 in «{BODY}», press Return and type NEW. Confirm the resulting text is "
            "«가» followed by «NEW 굵은글 뒤문단 B34» in the next paragraph.",
            f"Click before 뒤문단 in «{BODY}», press Left then Right, and verify the original caret boundary. "
            "With the guest Korean input source compose 한, commit it, press Return immediately, then type 글. "
            "Confirm 한 ends the first paragraph and 글 begins the next, ahead of 뒤문단.",
            "From a fresh base, start before 뒤문단, press Return and type A, then press Return and "
            "type B in quick succession. Check the first and second new paragraphs begin with A and B. "
            "Record the input source and the caret and text after each Return in the guest capture.",
        ],
    },
    SOFT_BREAK: {
        "expected": {"paragraph_delta": 0, "line_break_delta": 1,
                     "soft_break_paragraph": SOFT.replace("다음", "\n다음"), "automatic_wrap": WRAP},
        "actions": [
            "On page 1 confirm the paragraph starting 자동 줄바꿈 spans visual rows. Move across its "
            "automatic wrap with the arrow keys and confirm the paragraph remains a single object.",
            f"In «{SOFT}» put the caret before 다음. Press Shift+Return once and verify 다음 moves to "
            "the next visual row of the same paragraph. Verify the saved and reopened document has exactly "
            "one explicit line break at this location and no explicit line break in the wrapped paragraph.",
        ],
    },
    NEIGHBORS: {
        "expected": {"paragraph_delta_per_return": 1, "line_break_delta": 0, "new_paragraph_caret": 0,
                     "overflow_destination_page": 5, "overflow_page_count": 7},
        "actions": [
            f"In the objects fixture, capture the table box on page 1 and rectangle box on page 2 in "
            f"page coordinates. Split «{TABLE_TARGET}» before T12 on page 1 and «{SHAPE_TARGET}» "
            "before S34 on page 2. Verify the boxes, object sizes and four cell texts are unchanged.",
            f"In the overflow fixture, go to page 4 and place the caret after «{BODY}». Press Return "
            "and verify the viewport follows the start of the new paragraph onto page 5. Type NEXT. "
            "Confirm subsequent page markers advance one page, and capture page numbers and caret coordinates.",
        ],
    },
    FRAMES: {
        "expected": {"single_edit_page": 1, "six_pages_edit_page": 4, "six_pages_count": 6,
                     "six_pages_reused_prefix": 3, "new_paragraph_caret": 0, "sibling_line_breaks": 0},
        "actions": [
            f"On page 1 in single and page 4 in six-pages, split «{BODY}» before 뒤문단, then repeat "
            "at the end in a separate trial. Keep the mixed Korean/Latin/digit and styled text visible. "
            "Capture before and after at unchanged zoom and viewport, and capture the reopened frame "
            "after saving the last trial.",
            "Correlate hangul_native_break, hangul_break_render, shell_decode, hangul_enter_revision "
            "and hangul_enter_next_frame for the same request. Record the guest render latency and "
            "check the captured caret and body against the resulting revision. Metal presentation "
            "timestamps are measured by the separate release check.",
            f"Compare the pixels and positions of «{GUARD}» above the edit, and glyph positions relative "
            "to their line origins, including font fallback, bold, italic, underline, size and color. "
            "For six-pages capture pages 1–3 before and after and verify their rasters and glyph coordinates "
            "are unchanged and render tree builds and raster pixels are zero for the revisions that reuse them.",
        ],
    },
    CONVERTER: {
        "expected": {"plain_edit_backend": "native-rhwp", "converter_edit_backend": {
                         "hwp": "rhwp-cli", "hwpx": "hwpx-xml"},
                     "paragraph_delta": 1, "line_break_delta": 0},
        "actions": [
            "Start with a fresh guest app process. In 한 버전 보기 record the fixture SHA-256, "
            "visible preview and actual render backend before opening 본문 편집. Record the first worker "
            "connection and warm reopen of the same version. Match both preview records to the same base "
            "SHA-256 and record the actual edit and render paths from hangul_enter_revision.",
            f"Split the plain paragraph «{BODY}» before 뒤문단 and capture the resident worker path. "
            "Discard this edit and reopen the same original.",
            "In the converter fixture, place the caret before CD34 on the second visual row of "
            "변환기 AB12 / 다음 줄 CD34. Press Return. The existing explicit soft break exercises "
            "the compatibility edit route while rendering may still use the worker. Record both backends.",
            "Undo and verify the original text and caret. Redo and verify the split leaves CD34 at "
            "the next paragraph start and preserves exactly one explicit soft break in the preceding "
            "paragraph. Save the redo result in the original format and reopen it.",
        ],
    },
}


def prepare_cases(job, fixtures, selected):
    from blank_documents import blank_hangul

    template = blank_hangul("hwpx")
    variants = {}
    cases = {}
    for case in sorted(selected):
        sources = []
        for kind in FIXTURES[case]:
            if kind not in variants:
                variants[kind] = prepare_fixture_pair(job, fixtures, kind, template)
            sources.extend(seed(job, item, case) for item in variants[kind])
        details = CASE_DETAILS[case]
        cases[case] = {"fixtures": sources, "expected": details["expected"],
                       "actions": [OPEN, *details["actions"], SAVE]}
    return cases


def add_resume_actions(job, cases, selected):
    tool = Path(__file__).with_name("hangul_evidence.py")
    command = [sys.executable, "-B", str(tool), str(job)]
    changed = False
    for case in sorted(selected & RESUME_CASES):
        entry = cases[case]
        if entry.get("status") == "passed" or not entry.get("fixtures"):
            continue
        updates = {}
        inspect = join([*command, "saved", case])
        if case == FRAMES:
            if "presentation_trace" in entry:
                del entry["presentation_trace"]
                changed = True
            if "actions" in entry:
                updates["actions"] = [OPEN, *CASE_DETAILS[FRAMES]["actions"], SAVE]
            actions = [
                "Reuse the same candidate's passed protected-pages.json and review.json when available. "
                f"For missing protected-page evidence, run {join([*command, 'protected-pages'])} "
                "in the leased guest and retain its JSON output. Collect missing guest render latency "
                "from the Return trace for each format and fixture.",
            ]
        else:
            actions = [
                f"Run {inspect} FORMAT VERSION_ID for each saved HWP and HWPX revision in this "
                "lease. If the previous same-candidate saved bytes were retained, run with FORMAT "
                "--file JOB_RELATIVE_PATH --sha256 RECORDED_SHA256 instead. Preserve previous UI "
                "evidence and repeat only the minimum save needed if neither source is available.",
            ]
            if case == CONVERTER:
                actions.insert(0, (
                    "Close the leased QA window normally to end any earlier worker session. "
                    f"Run {join([*command, 'converter-restart'])} from the leased desktop login, "
                    "with the graph's staged candidate.txt available under evidence/ or passed "
                    "as --candidate-manifest JOB_RELATIVE_PATH. The verified candidate app opens "
                    "HWP and HWPX cold, then restarts with the native worker and the same scratch DB. "
                    "For each launch capture the saved preview and quit normally with Command-Q "
                    "when the command prints the PID. Keep the earlier Enter, undo/redo and round-trip evidence."
                ))
        updates["resume_actions"] = actions
        if any(entry.get(key) != value for key, value in updates.items()):
            entry.update(updates)
            changed = True
    return changed
