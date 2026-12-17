"""Run Cargo product tests after checking their native linkage."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from qa.engine_contracts.native_link_guard import inspect, inspect_link_map
from qa.engine_contracts.product_tests import ENGINE_COMMANDS, guarded_environment


def build_tests(manifest, binary, link_map=None):
    if link_map is None:
        command = ["cargo", "test", "--no-run"]
        extra = []
    else:
        command = ["cargo", "rustc", "--profile", "test"]
        extra = ["--", "-C", f"link-arg=/MAP:{link_map}"]
    command += ["--locked", "--manifest-path", str(manifest), "--message-format=json"]
    if binary:
        command += ["--bin", binary]
    build = subprocess.run([*command, *extra], capture_output=True, text=True)
    if build.stderr:
        print(build.stderr, file=sys.stderr, end="")
    if build.returncode:
        raise SystemExit(build.returncode)
    executables = []
    for line in build.stdout.splitlines():
        event = json.loads(line)
        if event.get("reason") == "compiler-message":
            print(event["message"]["rendered"] or "", file=sys.stderr, end="")
        if event.get("reason") == "compiler-artifact" and event.get("profile", {}).get("test") and event.get("executable"):
            executables.append(Path(event["executable"]))
    if not executables:
        raise RuntimeError("Cargo produced no inspectable product test executables")
    return executables


def binary_targets(manifest):
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version=1", "--manifest-path", str(manifest)],
        text=True,
    ))
    package, = [entry for entry in metadata["packages"] if Path(entry["manifest_path"]).resolve() == manifest]
    names = [target["name"] for target in package["targets"] if "bin" in target["kind"] and target["test"]]
    if not names:
        raise RuntimeError("Cargo manifest has no native binary test targets")
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest-path", required=True)
    parser.add_argument("--bin")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("test_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    manifest = Path(args.manifest_path).resolve()
    with tempfile.TemporaryDirectory(prefix="gitdoc-native-test-audit-") as tmp:
        workspace = Path(tmp)
        if sys.platform == "win32":
            executables = []
            for index, target in enumerate([args.bin] if args.bin else binary_targets(manifest)):
                link_map = workspace / f"test-{index}.map"
                binary, = build_tests(manifest, target, link_map)
                inspect_link_map(binary, link_map)
                executables.append(binary)
        else:
            executables = build_tests(manifest, args.bin)
            for binary in executables:
                inspect(binary)
        env, log = guarded_environment(workspace)
        tests = args.test_args[1:] if args.test_args[:1] == ["--"] else args.test_args
        exit_code = 0
        for binary in executables:
            result = subprocess.run([str(binary), *tests], cwd=manifest.parent, env=env)
            exit_code |= int(result.returncode != 0)
        events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        blocked = [event for event in events if event["event"] == "blocked"]
        evidence = {
            "native_linkage_checked": [binary.name for binary in executables],
            "native_path_guards": list(ENGINE_COMMANDS),
            "native_exit": exit_code,
            "blocked_attempts": len(blocked),
            "events": events,
        }
        if args.evidence:
            args.evidence.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(evidence), file=sys.stderr)
    return exit_code or int(bool(blocked))


if __name__ == "__main__":
    sys.exit(main())
