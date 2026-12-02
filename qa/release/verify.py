"""Validate installed QA evidence against independently identified build artifacts."""

import argparse
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

CATALOG = Path(__file__).with_name("catalog.json")
PACKAGES = {
    "macos": ("macos-arm64.dmg", "developer-id-notarized"),
    "windows": ("windows-x64-setup.exe", "unsigned"),
}
IDENTITY_FIELDS = {
    "repository", "workflow_ref", "workflow_sha", "run_id", "run_attempt",
    "artifact_id", "commit", "version", "package_name", "package_sha256",
    "target", "signing", "mode",
}
MAX_AGE = timedelta(hours=24)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON member: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def workflow_identity():
    import os

    return {
        "repository": os.environ["GITHUB_REPOSITORY"],
        "workflow_ref": os.environ["GITHUB_WORKFLOW_REF"],
        "workflow_sha": os.environ["GITHUB_WORKFLOW_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "commit": os.environ["GITHUB_SHA"],
    }


def expected_build(target, mode, version, package, artifact_id, workflow=None):
    suffix, signing = PACKAGES[target]
    require(mode in {"candidate", "rehearsal"}, "invalid QA mode")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), "invalid build version")
    package_name = f"GitDoc-{version}-{suffix}"
    require(package.name == package_name and package.is_file() and package.stat().st_size > 0,
            f"{target}: expected exactly {package_name}")
    workflow = workflow if workflow is not None else workflow_identity()
    if mode == "candidate":
        ref = f"{workflow['repository']}/.github/workflows/release.yml@refs/tags/v{version}"
        require(workflow["workflow_ref"] == ref, "candidate workflow ref must match the version tag")
    if target == "macos" and mode == "rehearsal":
        signing = "ad-hoc"
    return {
        **workflow, "mode": mode, "target": target, "version": version, "signing": signing,
        "artifact_id": artifact_id, "package_name": package_name, "package_sha256": sha256(package),
    }


def required_cases(catalog, target):
    return {case["id"] for case in catalog["cases"] if target in case["required_targets"]}


def parse_time(value):
    require(isinstance(value, str) and value.endswith("Z"), "timestamp must be UTC")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def verify_evidence(parent, records, label):
    require(isinstance(records, list) and records, f"{label}: evidence is missing")
    seen = set()
    for item in records:
        require(isinstance(item, dict) and set(item) == {"path", "sha256"}, f"{label}: invalid evidence")
        name = item["path"]
        require(isinstance(name, str) and "\\" not in name and ":" not in name,
                f"{label}: invalid evidence path")
        relative = PurePosixPath(name)
        require(relative.parts and not relative.is_absolute() and ".." not in relative.parts
                and relative.as_posix() == name and name not in seen, f"{label}: unsafe or duplicate evidence {name}")
        seen.add(name)
        path = parent.joinpath(*relative.parts)
        require(path.resolve().is_relative_to(parent.resolve()) and path.is_file()
                and path.stat().st_size > 0, f"{label}: unreadable or empty evidence {name}")
        require(sha256(path) == item["sha256"], f"{label}: evidence digest differs for {name}")
    return {PurePosixPath(name).suffix.lower() for name in seen}


def verify_report(build, report_path, catalog, *, now=None):
    """Accept only a complete passing report for this exact package and run attempt."""
    require(set(build) == IDENTITY_FIELDS, "invalid trusted build identity")
    for field in ("commit", "workflow_sha"):
        require(re.fullmatch(r"[0-9a-f]{40}", build[field]), f"invalid build {field}")
    for field in ("run_id", "run_attempt", "artifact_id"):
        require(re.fullmatch(r"[1-9][0-9]*", build[field]), f"invalid build {field}")
    report = read_json(report_path)
    require(isinstance(report, dict) and set(report) == {"schema_version", "build", "cases"}
            and type(report["schema_version"]) is int and report["schema_version"] == 1,
            "invalid report schema")
    require(report["build"] == build, "report build identity differs from the expected package")
    now = now if now is not None else datetime.now(UTC)
    needed = {case["id"]: case for case in catalog["cases"] if build["target"] in case["required_targets"]}
    require(needed, "no required cases for target")
    require(isinstance(report["cases"], list), "cases must be a list")
    seen = set()
    failures = []
    for case in report["cases"]:
        require(isinstance(case, dict) and set(case) == {
            "case_id", "target", "commit", "version", "package_sha256", "status",
            "failure_kind", "observed", "recorded_at", "evidence",
        }, "invalid case schema")
        label = case["case_id"]
        require(isinstance(label, str) and label in needed and label not in seen,
                f"unknown or duplicate required case: {label}")
        seen.add(label)
        for field in ("target", "commit", "version", "package_sha256"):
            require(case[field] == build[field], f"{label}: {field} differs from build")
        age = now - parse_time(case["recorded_at"])
        require(-timedelta(minutes=2) <= age <= MAX_AGE, f"{label}: stale or future timestamp")
        require(isinstance(case["observed"], str) and case["observed"].strip(),
                f"{label}: observation is missing")
        suffixes = verify_evidence(report_path.parent, case["evidence"], label)
        status, kind = case["status"], case["failure_kind"]
        require((status == "pass" and kind is None) or (status == "fail" and kind == "product")
                or (status == "blocked" and kind == "environment"),
                f"{label}: invalid status/failure_kind combination")
        if status == "pass":
            for acceptable in needed[label]["pass_evidence_suffixes"]:
                require(suffixes.intersection(acceptable), f"{label}: missing evidence type ({', '.join(acceptable)})")
        else:
            failures.append(f"{label}: {status} ({kind}): {case['observed']}")
    missing = sorted(needed.keys() - seen)
    if missing:
        failures.append(f"missing required cases: {', '.join(missing)}")
    require(not failures, "\n".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("candidate", "rehearsal"))
    parser.add_argument("--version", required=True)
    for target in PACKAGES:
        parser.add_argument(f"--{target}-package", required=True, type=Path)
        parser.add_argument(f"--{target}-artifact-id", required=True)
        parser.add_argument(f"--{target}-build", required=True, type=Path)
        parser.add_argument(f"--{target}-report", required=True, type=Path)
    args = parser.parse_args()
    catalog = read_json(CATALOG)
    errors = []
    for target in PACKAGES:
        options = vars(args)
        try:
            build = expected_build(target, args.mode, args.version, options[f"{target}_package"],
                                   options[f"{target}_artifact_id"])
            require(read_json(options[f"{target}_build"]) == build,
                    "build provenance differs from the current workflow attempt or downloaded package")
            verify_report(build, options[f"{target}_report"], catalog)
        except (OSError, ValueError, TypeError, KeyError) as error:
            errors.append(f"{target}: {error}")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print(f"Installed GitDoc QA passed for both {args.mode} packages.")


if __name__ == "__main__":
    main()
