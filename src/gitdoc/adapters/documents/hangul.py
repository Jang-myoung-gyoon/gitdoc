"""File-based edits through the rhwp converter."""

import json
import os
import tempfile
from pathlib import Path

from gitdoc.adapters.documents.external_tools import PreviewError, run_converter
from gitdoc.adapters.documents.preview import rhwp_command
from gitdoc.domain.editing import MAX_REPLACEMENTS


def hancom_replace(extension, data, find, replacement, max_file):
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        source, destination = (folder / f"{name}.{extension}" for name in ("original", "edited"))
        source.write_bytes(data)
        try:
            command = [rhwp_command(), "edit", "replace-text", str(source),
                       "--find", find, "--replace", replacement]
            env = dict(os.environ, RHWP_WEBFONT_OFFLINE="1")
            result = json.loads(run_converter([*command, "--dry-run", "--json"], folder, env=env))
            count = result["replacedCount"]
            if not count:
                raise ValueError("편집 가능한 텍스트에서 찾을 문구가 없습니다.")
            if count > MAX_REPLACEMENTS:
                raise ValueError("한 번에 바꿀 수 있는 문구 수를 초과했습니다. 찾을 문구를 구체화하세요.")
            run_converter([*command, "-o", str(destination)], folder, env=env)
        except (PreviewError, json.JSONDecodeError, KeyError) as error:
            raise ValueError("한글 문서를 편집하지 못했습니다. rhwp 편집 기능과 문서 형식을 확인하세요.") from error
        if not destination.is_file():
            raise ValueError("편집 가능한 텍스트에서 찾을 문구가 없습니다.")
        if destination.stat().st_size > max_file:
            raise ValueError("편집 결과가 파일 크기 한도를 초과했습니다.")
        return destination.read_bytes()
