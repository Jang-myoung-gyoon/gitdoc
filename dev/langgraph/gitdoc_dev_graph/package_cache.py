"""Reuse local macOS dependencies while binding GitDoc binaries to the verified SHA."""

import hashlib
import os
import platform
import subprocess
from pathlib import Path

from gitdoc_dev_graph.worktree import desktop_manifest, git, rev, run_check


TARGET = "aarch64-apple-darwin"
BINARIES = ("gitdoc-desktop", "gitdoc-pdf")


def cache_key(path):
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    toolchain = subprocess.check_output(["rustc", "-vV"], text=True, timeout=15, cwd=path)
    return hashlib.sha256(
        (common + "\n" + platform.machine() + "\n" + toolchain).encode()
        + (path / desktop_manifest(path)).with_name("Cargo.lock").read_bytes()
    ).hexdigest()[:24]


def native_build(path, cache_root=None):
    """Build the candidate in a private cache; an older app binary is never a cache hit."""
    import fcntl

    name = "Build verified Rust release binaries"
    root = cache_root or (Path.home() / "Library/Caches/GitDoc/LangGraph")
    try:
        cache = root / cache_key(path)
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        sha = rev(path)
        with (cache / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Copy under the lock so later builds cannot change the packaged inputs.
            return build_and_copy(path, cache, sha, name)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"name": name, "passed": False, "failure_kind": "environment",
                "detail": "Could not access the local Rust toolchain or build cache."}


def build_and_copy(path, cache, sha, name):
    import shutil

    native = cache / TARGET / "release"
    stamp = cache / ".verified-sha"
    hit = (stamp.is_file() and stamp.read_text() == sha
           and all((native / binary).is_file() for binary in BINARIES))
    env = {"CARGO_TARGET_DIR": str(cache)}
    options = ["--release", "--target", TARGET, "--manifest-path", desktop_manifest(path)]
    if not hit:
        stamp.unlink(missing_ok=True)
        # Linked worktrees share cached dependencies. Rebuild the application crate
        # whenever the candidate changes, then record the SHA only after success.
        result = run_check(path, name, ["cargo", "clean", "-p", "gitdoc-desktop", *options], extra_env=env)
        if not result["passed"]:
            return result
        result = run_check(path, name, ["cargo", "build", "--locked", *options],
                           extra_env=env, package_network=True)
        if not result["passed"]:
            return result
        if not all((native / binary).is_file() for binary in BINARIES):
            return {"name": name, "passed": False, "detail": "Cargo did not produce the required binaries."}
        stamp.write_text(sha)
    destination = path / "dist" / "native-inputs"
    destination.mkdir(parents=True, exist_ok=True)
    for binary in BINARIES:
        shutil.copy2(native / binary, destination / binary)
    return {"name": name, "passed": True,
            "detail": "Exact candidate cache hit." if hit else "Built from verified candidate source.",
            "cache_hit": hit, "native": str(destination)}
