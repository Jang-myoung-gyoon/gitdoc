"""Check both installed-editor QA reports against the release candidate files."""

import argparse
import hashlib
import json
from pathlib import Path
import re


REQUIRED_CASES = {
    "hwp": ("body-enter", "body-size", "body-color", "table-cell-replace"),
    "hwpx": ("body-enter", "body-size", "body-color", "table-cell-replace"),
    "doc": ("body-enter", "body-size", "table-enter", "table-size"),
    "docx": ("body-enter", "body-size", "table-enter", "table-size", "block-replace"),
    "docm": ("block-replace",),
    "odt": ("block-replace",),
    "pptx": ("centered-enter", "frame-size", "frame-color", "group-edit", "table-edit", "block-replace"),
    "ppt": ("block-replace",),
    "pptm": ("block-replace",),
    # native-text-replace: empty-cache open, phrase replace, new ODP version, cache reset and reopen
    # with no converter call, compared with the original outside the edited text.
    "odp": ("block-replace", "native-text-replace"),
    "xls": ("cell-newline",),
    "xlsx": ("cell-newline",),
    "xlsm": ("cell-newline",),
    "ods": ("cell-newline",),
    "csv": ("field-newline",),
    "tsv": ("field-newline",),
    "pdf": ("body-replace", "range-color", "textbox-insert"),
}


def check_report(platform, package, report_path, commit, version):
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not isinstance(report.get("cases"), dict):
        raise ValueError(f"{platform}: report must contain a cases object")
    with package.open("rb") as installed_from:
        digest = hashlib.file_digest(installed_from, "sha256").hexdigest()
    identity = {"platform": platform, "commit": commit, "version": version, "package_sha256": digest}
    for name, expected in identity.items():
        if report.get(name) != expected:
            raise ValueError(f"{platform}: {name} does not match the release candidate")
    results = report["cases"]
    for extension, cases in REQUIRED_CASES.items():
        for case in cases:
            name = f"{extension}/{case}"
            if results.get(name) != "pass":
                raise ValueError(f"{platform}: missing passing installed-editor result for {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--version", required=True)
    for platform in ("macos", "windows"):
        parser.add_argument(f"--{platform}-package", required=True, type=Path)
        parser.add_argument(f"--{platform}-report", required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        parser.error("--commit must be the full candidate SHA")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("--version must be the installed app version in X.Y.Z form")
    try:
        check_report("macos", args.macos_package, args.macos_report, args.commit, args.version)
        check_report("windows", args.windows_package, args.windows_report, args.commit, args.version)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Installed editor QA reports match {args.version} at {args.commit} on macOS and Windows.")


if __name__ == "__main__":
    main()
