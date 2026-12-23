"""Terminal-safe result rendering for generic tool runs.

Tool output is repository content, and the messages and entry file/message
fields built from it reach the terminal: a hostile file name can carry OSC 52
(clipboard), title changes or screen clears. Both the structured result and
the preview sanitise here, so no caller can bypass it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from amussis.base.output.terminal import strip_terminal_controls


@dataclass(frozen=True)
class ToolRunResult:
    """Structured execution result for generic-tool detector commands."""

    entries: list[dict]
    status: Literal["ok", "empty", "error"]
    meta: dict | None = None
    error_kind: str | None = None
    message: str | None = None
    returncode: int | None = None

    def __post_init__(self) -> None:
        # The message and the entry file/message fields embed tool output and
        # repository-controlled names and are printed raw by ``emit_error``
        # and detect displays: neutralise terminal controls at the one
        # boundary every construction site passes through, so a hostile file
        # name cannot drive the operator's terminal (OSC 52 clipboard, title
        # changes, screen clears).
        if self.message is not None:
            object.__setattr__(
                self, "message", strip_terminal_controls(self.message)
            )
        entries = self.entries
        entry_view: Sequence[object] = entries
        sanitized: list[dict] | None = None
        for index, entry in enumerate(entry_view):
            # ``run_tool_result`` rejects non-object entries as a parser
            # shape error; direct construction stays safe too instead of
            # crashing on ``entry.get``.
            if not isinstance(entry, dict):
                continue
            cleaned = _sanitized_entry(entry)
            if cleaned is entry:
                continue
            if sanitized is None:
                sanitized = list(entries)
            sanitized[index] = cleaned
        if sanitized is not None:
            object.__setattr__(self, "entries", sanitized)


_ENTRY_TEXT_FIELDS = ("file", "message", "summary")


def _sanitized_entry(entry: dict) -> dict:
    """Strip terminal controls from the entry fields displayed raw."""
    changed: dict | None = None
    for key in _ENTRY_TEXT_FIELDS:
        value = entry.get(key)
        if not isinstance(value, str):
            continue
        cleaned = strip_terminal_controls(value)
        if cleaned != value:
            if changed is None:
                changed = dict(entry)
            changed[key] = cleaned
    return entry if changed is None else changed


def output_preview(output: str, *, limit: int = 160) -> str:
    """Return a compact one-line preview of tool output for diagnostics.

    Tool output is repository content: a file name or parser row can carry
    ESC/CSI/OSC sequences that would otherwise reach the operator's terminal
    verbatim through ``emit_error``. Controls are stripped *before*
    truncation so the visible-text budget is not spent on invisible bytes.
    """
    text = " ".join(strip_terminal_controls(output).split())
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}..."
