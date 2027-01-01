"""Engine-free format routing and document edit contracts."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from office_oxide import XlsxWriter

from editing import modify_document, open_package
from formats import EXTENSIONS
from uploads import MAX_FILE

BEFORE, AFTER, KEEP = "수정전", "수정후", "유지"
CONVERTED = {
    "doc": ("docx", "odt"), "docx": ("odt", "doc"), "odt": ("docx",),
    "hwp": ("hwpx",), "hwpx": ("hwp",), "ppt": ("pptx", "odp"), "pptx": ("ppt", "odp"),
    "odp": ("pptx",), "xls": ("xlsx", "ods"), "xlsx": ("xls", "ods"), "ods": ("xlsx",), "pdf": ("txt",),
}


class FormatMigrationTests(unittest.TestCase):
    def test_saved_preview_routes_keep_native_readers_and_fallbacks(self):
        from gitdoc.entrypoints import formats

        native_pdf = Path("native.pdf")
        fallback_pdf = Path("fallback.pdf")
        load = Mock()
        for extension in ("docx", "docm", "doc", "odt", "pptx", "xlsx", "pdf", "hwp", "hwpx"):
            for native_available in (True, False):
                with self.subTest(extension=extension, native_available=native_available):
                    word = extension in ("docx", "docm")
                    hangul = extension in ("hwp", "hwpx")
                    native = native_pdf if native_available else None
                    layout = object() if hangul else None
                    with patch.object(formats, "docx_reader_preview", return_value=native) as word_preview, \
                            patch("gitdoc.bootstrap.saved_hangul_preview_pdf",
                                  return_value=(native, layout)) as hangul_preview, \
                            patch.object(formats, "preview_path", return_value=fallback_pdf) as fallback:
                        args = (extension, "synthetic-digest", load)
                        use_native = native_available and (word or hangul)
                        expected = native_pdf if use_native else fallback_pdf
                        self.assertEqual(formats.preview_version_with_layout(*args), (expected, layout))
                        self.assertEqual(formats.preview_version(*args), expected)

                    for preview, used in ((word_preview, word), (hangul_preview, hangul),
                                          (fallback, not use_native)):
                        self.assertEqual([call.args for call in preview.call_args_list], [args, args] if used else [])
        load.assert_not_called()

    def test_mock_route(self):
        from gitdoc.application.use_cases.formats import edit, render_preview
        from gitdoc.domain.formats import FORMAT_FAMILY

        for extension, family in FORMAT_FAMILY.items():
            editors = {key: Mock(return_value=(b"edited", None)) for key in set(FORMAT_FAMILY.values())}
            renderers = {key: Mock() for key in editors}
            assert edit(editors, extension, b"before", {}, MAX_FILE,
                        worksheet_pilot=True, metrics=None) == (b"edited", None)
            editors[family].assert_called_once_with(extension, b"before", {}, MAX_FILE,
                                                    worksheet_pilot=True, metrics=None, source=None)
            destination = Path("preview.pdf")
            render_preview(renderers, extension, b"edited", destination, hangul_editor=False, writer=None)
            renderers[family].assert_called_once_with(extension, b"edited", destination,
                                                     hangul_editor=False, writer=None)

    def test_export_route(self):
        from gitdoc.application.use_cases.formats import edit, export
        from gitdoc.domain.formats import export_formats

        def route(source, target, suffix=None):
            calls = {name: Mock(return_value=f"{name}".encode())
                     for name in ("load", "render", "text", "convert", "write")}
            result = export(source, target, suffix or f".{target}", calls["load"], calls["render"],
                            calls["text"], calls["convert"], calls["write"])
            return result, calls

        for source in EXTENSIONS:
            for target in export_formats(source):
                with self.subTest(source=source, target=target):
                    result, calls = route(source, target)
                    assert result == target
                    if target == source:
                        expected, used = b"load", {"load"}
                    elif target == "pdf":
                        expected, used = b"render", {"render"}
                    elif target == "txt":
                        expected, used = b"text", {"load", "text"}
                        calls["text"].assert_called_once_with(b"load")
                    else:
                        expected, used = b"convert", {"load", "convert"}
                        calls["convert"].assert_called_once_with(source, target, b"load")
                    calls["write"].assert_called_once_with(expected)
                    assert {name for name, call in calls.items() if call.called} == used | {"write"}

        for source, target, suffix in (("docx", "hwp", ".hwp"), ("docx", "pdf", ".docx"), ("pdf", "docx", ".docx")):
            with self.subTest(source=source, target=target, suffix=suffix):
                with self.assertRaisesRegex(ValueError, "저장 형식"):
                    route(source, target, suffix)
        with self.assertRaisesRegex(ValueError, "내장 편집"):
            edit({}, "txt", b"before", {}, MAX_FILE, worksheet_pilot=False, metrics=None)

    def test_compatible_exports_use_the_format_engine(self):
        from gitdoc.adapters.documents.conversion import CONVERSION_ENGINES
        from gitdoc.domain.formats import FORMAT_FAMILY
        from gitdoc.entrypoints.formats import export_version

        def write_converted(source, target, *, recalculate_xlsx):
            assert source.read_bytes() == b"before"
            assert not recalculate_xlsx
            target.write_bytes(b"converted")

        with TemporaryDirectory() as directory:
            for source, targets in CONVERTED.items():
                for target in targets:
                    if target == "txt":
                        continue
                    with self.subTest(source=source, target=target):
                        family = FORMAT_FAMILY[source]
                        converter = Mock(side_effect=write_converted)
                        output = Path(directory) / f"converted.{target}"
                        with patch.dict(CONVERSION_ENGINES, {family: converter}), \
                                patch("gitdoc.adapters.documents.conversion.matches_format", return_value=True):
                            assert export_version(source, target, output, lambda: b"before", Mock(),
                                                  overwrite=True) == target
                        converter.assert_called_once()
                        assert [path.suffix for path in converter.call_args.args] == [f".{source}", f".{target}"]
                        assert output.read_bytes() == b"converted"

    def test_special_edits_use_format_ports(self):
        from gitdoc.adapters.documents.editing import FORMAT_EDITORS, LEGACY_WORD_OPERATION

        cases = (
            ("word", "doc", LEGACY_WORD_OPERATION),
            ("word", "docm", "resolve_docx_tracked_change"),
            ("spreadsheet", "xlsx", "add_sheet"),
        )
        for family, extension, operation in cases:
            with self.subTest(extension=extension, operation=operation):
                editor = Mock(return_value=(b"edited", None))
                fields = {"operation": operation}
                with patch.dict(FORMAT_EDITORS, {family: editor}):
                    assert modify_document(extension, b"before", fields, MAX_FILE) == b"edited"
                editor.assert_called_once_with(extension, b"before", fields, MAX_FILE,
                                               worksheet_pilot=False, metrics=None, source=None)

    def test_revision_pdf_edit_uses_format_port_with_source_and_page_metadata(self):
        from gitdoc.adapters.documents.editing import FORMAT_EDITORS
        from gitdoc.adapters.documents.editor import EditingAdapter

        result = b"edited", (1, 2, 1, None)
        editor = Mock(return_value=result)
        fields = {"operation": "insert", "page": 2}
        with patch.dict(FORMAT_EDITORS, {"pdf": editor}):
            assert EditingAdapter().edit("pdf", b"before", fields, b"incoming", worksheet_pilot=False) == result
        editor.assert_called_once_with("pdf", b"before", fields, MAX_FILE, worksheet_pilot=False, metrics=None,
                                       source=b"incoming")

    def test_worker_contract(self):
        book = XlsxWriter()
        sheet = book.add_sheet("Sheet1")
        book.set_cell(sheet, 0, 0, BEFORE)
        book.set_cell(sheet, 0, 1, KEEP)
        data = book.to_bytes()
        fields = {"operation": "edit_cell", "sheet": "Sheet1", "cell": "A1", "value_kind": "text", "value": AFTER}
        metrics = {}
        with patch.dict(os.environ, {"DOCVERS_XLSX_RUST_CELLS": "1"}):
            native = modify_document("xlsx", data, fields, MAX_FILE, worksheet_pilot=True, metrics=metrics)
        fallback_metrics = {}
        with patch.dict(os.environ, {"DOCVERS_XLSX_RUST_CELLS": "0"}):
            fallback = modify_document("xlsx", data, fields, MAX_FILE,
                                       worksheet_pilot=True, metrics=fallback_metrics)
        assert metrics["backend"] == "office_oxide"
        assert fallback_metrics["fallback"] == "out-of-scope"
        with open_package(native) as left, open_package(fallback) as right:
            assert set(left.namelist()) == set(right.namelist())
            assert all(left.read(name) == right.read(name) for name in left.namelist())
        for pilot in (False, True):
            with self.assertRaisesRegex(ValueError, "셀 주소"):
                modify_document("xlsx", data, dict(fields, cell="invalid"), MAX_FILE, worksheet_pilot=pilot)
