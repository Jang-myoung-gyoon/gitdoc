"""Select the required GitDoc checks for a pull request or a main push."""

import fnmatch
import json
import os
import re
import subprocess


SUITES = ("core", "office", "hangul", "pdf")
CHECKS = (*SUITES, "desktop", "native_pdf", "browser", "graph")
OFFICE_GROUPS = ("word", "slides", "spreadsheet", "shared")
WORD_GROUPS = (
    "word-objects-tables-shapes", "word-objects-bridge", "word-docx", "word-formats", "word-pixels",
)
OFFICE_EXCLUSIVE_PATHS = {
    "word": ("tests/test_docx_*.py", "tests/test_office_blocks.py", "tests/test_paged_editor_rendering.py"),
    "slides": ("desktop/presentation.py", "tests/test_presentation_edit.py", "tests/test_legacy_ppt.py"),
    "spreadsheet": ("workbook.py", "delimited.py"),
}
BROWSER_IMAGE_ONLY_FILES = (
    ".github/ci/browser-reader.Dockerfile", ".github/ci/browser-reader.Dockerfile.dockerignore",
    ".github/ci/browser-reader.sh",
)
BROWSER_IMAGE_FILES = (
    *BROWSER_IMAGE_ONLY_FILES, ".github/scripts/install_converter_packages.sh",
    "requirements.txt", "requirements-mcp.txt",
)
SHA = re.compile(r"[0-9a-f]{40}")
RELEASE_ONLY = (
    ".github/workflows/desktop-updates.yml",
    "apps/desktop/native/src/updates.rs", "desktop/update_windows.py", "desktop/windows-update.ps1",
    "packaging/check-windows-update.ps1", "packaging/test-windows-update.ps1",
    "packaging/test-sparkle.sh", "tests/test_desktop_updates.py",
)
AREA_PATHS = {
    "graph": ("dev/langgraph/*",),
    "browser": ("app.py", "browser_viewer.py", "src/gitdoc/entrypoints/web/*", "apps/local-web/*",
                "tests/test_browser_*", "tests/browser_scroll_fixtures.py", "delimited.py", "workbook.py",
                *BROWSER_IMAGE_ONLY_FILES),
    "desktop": ("apps/desktop/*",),
    "native_pdf": ("apps/desktop/native/Cargo.*", "apps/desktop/native/build.rs",
                   "engines/pdf-tools/*", "apps/desktop/native/src/pdf*.rs", "desktop/docx_layout.py",
                   "desktop/sheet_layout.py", "delimited.py", "tests/test_sheet_rust_layout.py",
                   "pdf_*.py", "tests/test_mcp_document_tools.py", "tests/test_docx_rust_layout.py",
                   "tests/test_paged_editor_rendering.py"),
    "pdf": ("pdf_*.py", "tests/test_pdf_*.py", "tests/test_page_*.py",
            "tests/test_recorded_insertions.py", "tests/test_mcp_document_tools.py",
            "tests/test_document_read_boundaries.py"),
    "hangul": ("desktop/document_objects.py", "desktop/exporting.py", "desktop/hangul_*.py",
               "engines/hangul-native/*",
               "tests/test_document_objects.py", "tests/test_hangul_*.py", "tests/test_blank_documents.py"),
    "office": ("desktop/document_objects.py", "desktop/exporting.py",
               "desktop/presentation.py", "delimited.py", "workbook.py",
               "tests/test_document_objects.py", "tests/test_blank_documents.py",
               "tests/test_additional_formats.py", "tests/test_docx_*.py", "tests/test_office_*.py",
               "tests/test_presentation_edit.py", "tests/test_legacy_ppt.py",
               "tests/test_document_read_boundaries.py", "tests/test_paged_editor_rendering.py"),
    "core": ("desktop/agent_setup.py", "desktop/bug_report.py", "tests/test_branch_*.py",
             "tests/test_agent_setup.py", "tests/test_bug_report.py", "tests/test_desktop_review.py",
             "tests/test_font_policy.py", ".agents/skills/*",
             "tests/test_entrypoint_integration.py", "tests/test_layout_*.py",
             "engines/version-reader/*"),
}


def matches(path, patterns):
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def select(paths):
    selected = dict.fromkeys(CHECKS, False)
    if paths is None:
        return dict.fromkeys(CHECKS, True)
    for path in paths:
        if path in RELEASE_ONLY or path.endswith((".md", ".rst")) or path in {"LICENSE", ".gitignore"}:
            continue
        affected = {area for area, patterns in AREA_PATHS.items() if matches(path, patterns)}
        if not affected:
            # New top-level, shared storage/preview/bridge, packaging and dependency paths
            # must retain coverage until their narrower dependencies are established.
            return dict.fromkeys(CHECKS, True)
        for area in affected:
            selected[area] = True
    return selected


def office_groups(paths):
    if paths is None:
        return OFFICE_GROUPS
    groups = set()
    for path in paths:
        if not select([path])["office"]:
            continue
        area = next((name for name, patterns in OFFICE_EXCLUSIVE_PATHS.items() if matches(path, patterns)), None)
        if area is None:
            return OFFICE_GROUPS
        groups.add(area)
        if area == "spreadsheet":
            # Shared fixtures cover round trips through CSV, XLS, XLSX and ODS.
            groups.add("shared")
    return tuple(group for group in OFFICE_GROUPS if group in groups)


def changed_paths(event, payload):
    try:
        if event == "pull_request":
            pull = payload["pull_request"]
            base, head = pull["base"]["sha"], pull["head"]["sha"]
            revisions = [f"{base}...{head}"]
        elif event == "push":
            base, head = payload["before"], payload["after"]
            revisions = [base, head]
        else:
            return None
        if any(not isinstance(sha, str) or not SHA.fullmatch(sha) or sha == "0" * 40
               for sha in (base, head)):
            return None
        paths = subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", "-z", *revisions, "--"],
            stderr=subprocess.PIPE,
        )
    except (KeyError, TypeError, OSError, subprocess.CalledProcessError):
        return None
    return [os.fsdecode(path) for path in paths.split(b"\0") if path]


def document_matrix(suites, groups):
    office_jobs = [job for group in groups for job in (WORD_GROUPS if group == "word" else (group,))]
    return {"include": [
        item for suite in suites for item in (
            [{"suite": "office", "group": group, "cache_writer": index == 0}
             for index, group in enumerate(office_jobs)] if suite == "office" else
            [{"suite": suite, "group": "", "cache_writer": False}]
        )
    ]}


def main():
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as event_file:
        paths = changed_paths(os.environ["GITHUB_EVENT_NAME"], json.load(event_file))
    selected = select(paths)
    groups = office_groups(paths)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        suites = [suite for suite in SUITES if selected[suite]]
        print(f"engine={str(bool(suites)).lower()}", file=output)
        print(f"document_matrix={json.dumps(document_matrix(suites, groups))}", file=output)
        print(f"word={str('word' in groups).lower()}", file=output)
        image_changed = paths is None or any(path in BROWSER_IMAGE_FILES for path in paths)
        print(f"browser_image_changed={str(image_changed).lower()}", file=output)
        for area in CHECKS[len(SUITES):]:
            print(f"{area}={str(selected[area]).lower()}", file=output)
    print(json.dumps({"checks": selected, "fallback": paths is None}, sort_keys=True))


if __name__ == "__main__":
    main()
