"""Resolve and validate the external Hangul document engine."""

import os
import re
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

from gitdoc.adapters.documents.external_tools import PreviewError, executable, run_converter
from store import DATA, PACKAGED, packaged_tool, user_data

RHWP_CURRENT = (0, 9, 0)


@lru_cache(maxsize=16)
def rhwp_version(command, _fingerprint):
    with tempfile.TemporaryDirectory(prefix="gitdoc-rhwp-version-") as directory:
        output = run_converter([command, "--version"], Path(directory),
                               env=dict(os.environ, RHWP_WEBFONT_OFFLINE="1"))
    match = re.fullmatch(rb"rhwp v(\d+)\.(\d+)\.(\d+)(?:\+[\w.-]+)?", output.strip())
    if not match:
        raise PreviewError("rhwp 버전을 확인할 수 없습니다.")
    return tuple(map(int, match.groups()))


def rhwp_command(*, require_current=False):
    override = os.environ.get("DOCVERS_RHWP")
    if override:
        if not require_current:
            return override
        candidates = [override]
    else:
        # Resolve from the installed engine, independent of the launcher, cwd, and PATH.
        bundled = packaged_tool("rhwp")
        if bundled and not require_current:
            return str(bundled)
        if bundled:
            # Installed apps trust only their own engine; DOCVERS_RHWP stays the explicit escape hatch.
            try:
                stat = bundled.stat()
                version = rhwp_version(str(bundled), (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size))
            except OSError as error:
                raise PreviewError("설치본에 포함된 rhwp를 실행할 수 없습니다.") from error
            if version < RHWP_CURRENT:
                raise PreviewError("설치본에 포함된 rhwp가 지원 버전보다 오래되었습니다.")
            return str(bundled)
        candidates = []
        try:
            candidates.append(executable("rhwp", "DOCVERS_RHWP", DATA / "tools/rhwp/rhwp"))
        except PreviewError:
            pass
        name = "rhwp.exe" if os.name == "nt" else "rhwp"
        roots = [DATA, user_data()]
        if not PACKAGED and (shared := os.environ.get("DOCVERS_SHARED_CHECKOUT")):
            roots.append(Path(shared) / "data")
        for root in roots:
            path = root / "tools" / "rhwp" / name
            if path.is_file():
                candidates.append(str(path))
    candidates = list(dict.fromkeys(candidates))
    if len(candidates) == 1 and not require_current:
        return candidates[0]
    for command in candidates:
        path = Path(shutil.which(command) or command).absolute()
        try:
            stat = path.stat()
        except OSError:
            continue
        stamp = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        try:
            if rhwp_version(str(path), stamp) >= RHWP_CURRENT:
                return str(path)
        except PreviewError:
            continue
    if candidates and not require_current:
        return candidates[0]
    raise PreviewError("지원되는 rhwp를 찾을 수 없습니다.")
