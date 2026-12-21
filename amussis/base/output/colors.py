"""ANSI colour policy shared by terminal and machine-output emitters.

This is a leaf module: ``emit.py`` and ``terminal.py`` both need
:func:`colorize`, and ``terminal.py`` writes machine payloads through
``emit.py``. Keeping the colour policy here lets both import it without
``emit`` importing ``terminal`` (which formed a two-module import cycle).
"""

from __future__ import annotations

import os
import sys

COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "cyan": "\033[36m",
}


class _NoColorFlag:
    """Compatibility export that reads the current environment on demand."""

    def __bool__(self) -> bool:
        return no_color_enabled()


def no_color_enabled() -> bool:
    """Whether the environment asks for plain text.

    ``NO_COLOR`` (any value, per the no-color.org convention) always wins.
    ``TERM=dumb`` names a terminal with no colour or cursor capability, and
    ``CLICOLOR=0`` is the explicit opt-out of the older convention; honouring
    only ``NO_COLOR`` painted escapes into dumb terminals and into output a
    user had already asked to keep plain.
    """
    if os.environ.get("NO_COLOR") is not None:
        return True
    if os.environ.get("TERM") == "dumb":
        return True
    return os.environ.get("CLICOLOR") == "0"


NO_COLOR = _NoColorFlag()


def colorize(text: str, color: str, *, stream=None) -> str:
    """Colour ``text`` when the stream it will be written to is a TTY.

    ``stream`` defaults to ``sys.stdout`` because that is where nearly every
    call site prints. Emitters that write to ``sys.stderr`` (``log``,
    ``emit_error``) MUST pass it: gating on stdout meant ``cmd 2>log`` wrote
    ANSI escapes into the log, while ``cmd >out`` dropped colour the TTY user
    should have seen. ``NO_COLOR`` always wins.
    """
    if stream is None:
        stream = sys.stdout
    if no_color_enabled() or not stream.isatty():
        return str(text)
    return f"{COLORS.get(color, '')}{text}{COLORS['reset']}"


__all__ = [
    "COLORS",
    "NO_COLOR",
    "colorize",
    "no_color_enabled",
]
