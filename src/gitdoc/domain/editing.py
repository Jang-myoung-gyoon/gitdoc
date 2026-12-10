"""Shared limits and validation for document text edits."""

import re

MAX_REPLACEMENTS = 10000


def valid_text(value, limit, *, multiline=False):
    value = value.replace("\r\n", "\n")
    forbidden = r"[\x00-\x08\x0b-\x1f\ufffe\uffff]" if multiline else r"[\x00-\x1f\ufffe\uffff]"
    if len(value) > limit or re.search(forbidden, value):
        raise ValueError("입력 길이 또는 사용할 수 없는 문자를 확인하세요.")
    return value


def replacement_fields(fields):
    find = valid_text(fields.get("find", ""), 300)
    replacement = valid_text(fields.get("replacement", ""), 2000)
    if not find or find == replacement:
        raise ValueError("찾을 문구와 바꿀 문구를 확인하세요.")
    return find, replacement
