"""Structured terminal messages emitted by engine decision cores.

Engine cores own the triage decisions and the wording that explains them, but
terminal rendering — colour, escaping, ordering — belongs to the application
layer.  A core therefore emits :class:`DecisionMessage` values and the app
shell renders them, which keeps the engine free of terminal I/O and of any
import from the application layer while keeping stdout byte-identical.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DecisionMessage:
    """One terminal message a decision core asks the application to render.

    ``text`` is the composed message exactly as the core built it (including
    any ``safe_display`` sanitisation the decision applied), and ``color`` is
    the terminal colour the application should use, or ``None`` for an
    uncoloured line.
    """

    text: str
    color: str | None = None


__all__ = ["DecisionMessage"]
