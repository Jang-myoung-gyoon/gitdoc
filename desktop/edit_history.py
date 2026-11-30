"""Undo states for the desktop canvas editors."""

from dataclasses import dataclass

from editing import valid_text

MAX_HISTORY = 128 * 1024 * 1024
MAX_STATES = 24


@dataclass(frozen=True)
class TextCheckpoint:
    source: bytes
    target: dict
    value: str
    anchor: str | int | None


def append_edit(states, position, source, output, text_edit=None, *, anchor=None, separate_operation=False):
    checkpoints = []
    if text_edit and isinstance(steps := text_edit.get("undo"), list):
        values = steps[-(MAX_STATES - 2):]
        if separate_operation:
            values = [*values, text_edit["text"]]
        for value in values:
            if not isinstance(value, str):
                continue
            try:
                value = valid_text(value.replace("\t", " "), 20000, multiline=True)
            except ValueError:
                continue
            if not checkpoints or value != checkpoints[-1].value:
                checkpoints.append(TextCheckpoint(source, text_edit["target"], value, anchor))
    states[position + 1:] = [*checkpoints, output]
    while len(states) > 2 and (len(states) > MAX_STATES or history_size(states) > MAX_HISTORY):
        del states[1]
    return len(states) - 1


def history_size(states):
    sources = {}
    text = 0
    for state in states:
        if isinstance(state, TextCheckpoint):
            sources[id(state.source)] = len(state.source)
            text += len(state.value.encode("utf-8"))
        else:
            sources[id(state)] = len(state)
    return sum(sources.values()) + text
