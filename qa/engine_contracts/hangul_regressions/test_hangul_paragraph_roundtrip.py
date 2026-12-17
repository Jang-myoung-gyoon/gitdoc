from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lxml import etree

from desktop.hangul_format import HANGUL, format_paragraph, set_text_with_breaks
from desktop.hangul_paragraphs import section_structure, sections
from qa.engine_contracts.document_repository import document_repository
from test_hangul_paragraph_break import SECTION


class DesktopParagraphBreakTests(unittest.TestCase):
    def test_enter_saves_and_reopens_two_paragraphs_in_hwp_and_hwpx(self):
        from blank_documents import blank_hangul
        from desktop.bridge import CanvasSession, content, detail, register, save_file, versions
        from desktop.exporting import convert_format
        from desktop.paged_editor import hangul_xml, hwp_id, hwp_paragraphs
        from editing import open_package, parse_part, rewrite_package
        from preview import PreviewError, rhwp_command
        import store

        try:
            rhwp_command(require_current=True)
        except PreviewError as error:
            self.skipTest(str(error))
        body = "앞문단 A12 굵은글 뒤문단 B34"
        caret = body.index("뒤문단")
        with open_package(blank_hangul("hwpx")) as archive:
            root = parse_part(archive, SECTION)
            guard = root.find(HANGUL + "p")
            if (segments := guard.find(HANGUL + "linesegarray")) is not None:
                guard.remove(segments)
            for index, value in enumerate(("보호 R78", body, "후속 S90")):
                paragraph = guard if not index else etree.SubElement(root, HANGUL + "p", **dict(guard.attrib))
                paragraph.set("id", str(index))
                run = etree.SubElement(paragraph, HANGUL + "run", charPrIDRef="0")
                set_text_with_breaks(etree.SubElement(run, HANGUL + "t"), value)
            hwpx = rewrite_package(archive, {SECTION: root})
        bold = body.index("굵은글")
        hwpx = format_paragraph(hwpx, 0, 1, "bold", True, selection=(bold, bold + 3), original=body)

        def structure(path):
            xml = hangul_xml(path)
            header, roots = sections(xml)
            chars, _, _ = section_structure(header, roots[0])
            with open_package(xml) as archive:
                section = parse_part(archive, SECTION)
            texts = [text for _, text in sorted(hwp_paragraphs(xml))]
            return texts, len(section.findall(HANGUL + "p")), len(list(section.iter(HANGUL + "lineBreak"))), chars

        for extension in ("hwp", "hwpx"):
            with self.subTest(format=extension), TemporaryDirectory() as directory, patch.object(
                store, "DATABASE", Path(directory) / "synthetic.sqlite3"
            ), closing(CanvasSession()) as canvas, document_repository():
                store.set_desktop_review(False)
                folder = Path(directory)
                original = hwpx if extension == "hwpx" else convert_format("hwpx", "hwp", hwpx)
                source = folder / f"paragraphs.{extension}"
                source.write_bytes(original)
                _, _, _, before_chars = structure(source)

                def current(stage):
                    path = folder / f"{stage}.{extension}"
                    path.write_bytes(canvas.working.final_data())
                    return structure(path)

                doc = register(str(source), f"Synthetic paragraph break {extension}")
                base = detail(doc, "main")["branch"]["head_id"]
                opened = canvas.open(doc, "main", base, 1)
                item = next(item for item in opened["objects"] if item["text"] == body)
                self.assertEqual(item["id"], hwp_id(0, 1))

                request = dict(number=1, operation="hangul_text_break", target={"id": item["id"]},
                               value={"digest": opened["edit_digest"]}, selection=[caret, caret])
                state = canvas.working.data, list(canvas.working.states), canvas.working.current_key
                with patch.object(canvas.working, "hwp_shapes_allowed", False), self.assertRaisesRegex(
                        ValueError, "보호된 한글 문서"):
                    canvas.page(**request, text_edit={"target": {"id": item["id"]}, "text": "보호 확인"})
                self.assertEqual((canvas.working.data, canvas.working.states, canvas.working.current_key), state)
                self.assertEqual(detail(doc, "main")["branch"]["head_id"], base)

                split = canvas.page(**request)
                expected = ["보호 R78", body[:caret], body[caret:], "후속 S90"]
                texts, count, breaks, chars = current("split")
                self.assertEqual((texts, count, breaks), (expected, 4, 0))
                self.assertEqual(chars, before_chars)
                if extension == "hwpx":
                    with open_package(original) as old, open_package(canvas.working.data) as new:
                        self.assertEqual(old.namelist(), new.namelist())
                        for part in old.namelist():
                            if part != SECTION:
                                self.assertEqual(old.read(part), new.read(part), part)
                        old_paragraphs = parse_part(old, SECTION).findall(HANGUL + "p")
                        new_paragraphs = parse_part(new, SECTION).findall(HANGUL + "p")
                        for index, updated in ((0, 0), (2, 3)):
                            self.assertEqual(etree.tostring(old_paragraphs[index]),
                                             etree.tostring(new_paragraphs[updated]))
                self.assertEqual(split["selected"], {"id": hwp_id(0, 2)})
                self.assertEqual(split["hangul_selection"], [0, 0])
                visible = {obj["id"]: obj for obj in split["objects"]}
                self.assertEqual(visible[hwp_id(0, 1)]["text"], body[:caret])
                self.assertEqual(visible[hwp_id(0, 2)]["text"], body[caret:])
                self.assertGreater(visible[hwp_id(0, 2)]["box"][1], visible[hwp_id(0, 1)]["box"][1])

                typed = canvas.page(number=1, text_edit={"target": {"id": hwp_id(0, 2)},
                                                         "text": "새 " + body[caret:], "hangul_caret": 2})
                self.assertEqual(typed["hangul_selection"], [2, 2])
                self.assertEqual(current("typed")[0], ["보호 R78", body[:caret], "새 " + body[caret:], "후속 S90"])
                canvas.page(number=1, operation="undo")
                undone = canvas.page(number=1, operation="undo")
                self.assertEqual(current("undo")[:3], (["보호 R78", body, "후속 S90"], 3, 0))
                with self.subTest(stage="undo caret"):
                    self.assertEqual(
                        (undone.get("selected"), undone.get("hangul_selection")),
                        ({"id": hwp_id(0, 1)}, [caret, caret]),
                    )
                redone = canvas.page(number=1, operation="redo")
                self.assertEqual(current("redo")[:3], (expected, 4, 0))
                with self.subTest(stage="redo caret"):
                    self.assertEqual(
                        (redone.get("selected"), redone.get("hangul_selection")),
                        ({"id": hwp_id(0, 2)}, [0, 0]),
                    )
                canvas.page(number=1, operation="redo")

                # Enter at a paragraph end leaves the caret in an empty paragraph.
                tail = next(obj for obj in canvas.page(number=1)["objects"] if obj["text"] == "후속 S90")
                ended = canvas.page(number=1, operation="hangul_text_break", target={"id": tail["id"]},
                                    value={"digest": canvas.working.current_key}, selection=[6, 6])
                blank = next(obj for obj in ended["objects"] if obj["id"] == ended["selected"]["id"])
                self.assertEqual((blank["text"], blank.get("blank_caret")), ("", True))
                final = ["보호 R78", body[:caret], "새 " + body[caret:], "후속 S90", ""]
                self.assertEqual(current("blank")[:3], (final, 5, 0))

                # The native Shift+Enter path submits an in-paragraph text edit.
                soft = body[:4] + "\n" + body[4:caret]
                canvas.page(number=1, text_edit={"target": {"id": hwp_id(0, 1)},
                                                 "text": soft, "hangul_caret": len(soft)})
                final[1] = soft
                self.assertEqual(current("soft-break")[:3], (final, 5, 1))

                version = canvas.save(f"Synthetic paragraph break {extension}", 1)
                saved = versions(doc, [version["id"]], text=True)[0]
                expected_text = "\n".join(line.strip() for line in "\n".join(final).splitlines() if line.strip())
                self.assertEqual(saved["extracted"], expected_text)
                self.assertEqual(content(doc, base), original)
                exported = folder / f"saved.{extension}"
                save_file(doc, version["id"], str(exported), extension, overwrite=False)
                self.assertEqual(structure(exported)[:3], (final, 5, 1))
                imported = register(str(exported), f"Reopened paragraph break {extension}")
                head = detail(imported, "main")["branch"]["head_id"]
                self.assertEqual(versions(imported, [head], text=True)[0]["extracted"], expected_text)
                reopened = canvas.open(imported, "main", head, 1)
                self.assertEqual(canvas.extension, extension)
                ids = {obj["text"]: obj["id"] for obj in reopened["objects"]}
                self.assertEqual((ids[soft], ids["새 " + body[caret:]]), (hwp_id(0, 1), hwp_id(0, 2)))
                self.assertEqual(source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
