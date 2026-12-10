"""Undo states for the desktop canvas editors."""

from dataclasses import dataclass

from editing import valid_text
from desktop.hangul_native import ResidentRevision

MAX_HISTORY = 128 * 1024 * 1024
MAX_STATES = 24


@dataclass(frozen=True)
class TextCheckpoint:
    source: bytes
    target: dict
    value: str
    anchor: str | int | None
    sizes: tuple = ()


def valid_size_runs(ranges, text, minimum=6, maximum=120):
    if not isinstance(ranges, (list, tuple)) or len(ranges) > len(text):
        raise ValueError("글자 크기를 적용할 범위를 확인하세요.")
    end = 0
    result = []
    for item in ranges:
        if (not isinstance(item, (list, tuple)) or len(item) != 3
                or any(type(value) is not int for value in item)):
            raise ValueError("글자 크기를 적용할 범위를 확인하세요.")
        first, last, size = item
        if not end <= first < last <= len(text) or not minimum <= size <= maximum:
            raise ValueError("글자 크기를 적용할 범위를 확인하세요.")
        result.append((first, last, size))
        end = last
    return tuple(result)


def append_edit(states, position, source, output, text_edit=None, *, anchor=None,
                separate_operation=False, operation_base=None):
    checkpoints = []
    if text_edit and isinstance(steps := text_edit.get("undo"), list):
        values = steps[-(MAX_STATES - 2):]
        if separate_operation and operation_base is None:
            values = [*values, text_edit]
        for item in values:
            value = item.get("text") if isinstance(item, dict) else item
            if not isinstance(value, str):
                continue
            try:
                value = valid_text(value.replace("\t", " "), 20000, multiline=True)
                sizes = valid_size_runs(item.get("sizes", ()), value) if isinstance(item, dict) else ()
            except ValueError:
                continue
            if not checkpoints or (value, sizes) != (checkpoints[-1].value, checkpoints[-1].sizes):
                checkpoints.append(TextCheckpoint(source, text_edit["target"], value, anchor, sizes))
    if operation_base is not None and operation_base != source:
        checkpoints.append(operation_base)
    states[position + 1:] = [*checkpoints, output]
    while len(states) > 2 and (len(states) > MAX_STATES or history_size(states) > MAX_HISTORY):
        del states[1]
    return len(states) - 1


def history_size(states):
    sources = {}
    text = 0
    for state in states:
        if isinstance(state, ResidentRevision):
            sources[id(state.source)] = len(state.source)
            for edit in state.edits:
                sources[id(edit)] = len(edit.text.encode("utf-8")) + len(str(edit.value).encode("utf-8"))
        elif isinstance(state, TextCheckpoint):
            sources[id(state.source)] = len(state.source)
            text += len(state.value.encode("utf-8")) + len(state.sizes) * 24
        else:
            sources[id(state)] = len(state)
    return sum(sources.values()) + text
