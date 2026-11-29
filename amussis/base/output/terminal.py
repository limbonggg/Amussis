"""Terminal output helpers shared across commands."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from amussis.base.coercions import coerce_count, coerce_percent
from amussis.base.rounding import display_delta, display_score

LOC_COMPACT_THRESHOLD = 10000  # Switch from "1,234" to "1K" format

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
    return os.environ.get("NO_COLOR") is not None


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


def log(msg: str) -> None:
    """Print a dim status message to stderr."""
    print(colorize(msg, "dim", stream=sys.stderr), file=sys.stderr)


SAFE_DISPLAY_LIMIT = 60
SAFE_LIST_LIMIT = 5


def safe_display(value: object, *, limit: int = SAFE_DISPLAY_LIMIT) -> str:
    """Render one externally supplied name inside a terminal line.

    Packet metadata, ``query.json`` and reviewer payloads are repository- or
    agent-controlled, so a dimension name can carry ANSI escapes, cursor
    movement, bidi overrides or newlines. Echoed raw, a single name can clear
    the operator's screen or forge the next line of output. Non-printable
    characters become spaces, whitespace collapses, and the result is capped
    so one name cannot push the rest of the message off the screen.

    Canonical names (``[a-z0-9_]``, enforced at payload load) pass through
    byte-identical, so existing output does not change.
    """
    text = value if isinstance(value, str) else str(value)
    cleaned = " ".join(
        "".join(ch if ch.isprintable() else " " for ch in text).split()
    )
    if limit > 0 and len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def safe_block(text: str) -> str:
    """Sanitise block content, preserving its layout.

    A code excerpt is the one echoed surface where newlines and indentation are
    structure: it must stay aligned under its ``    →    7 │ `` gutter. Every
    character whose ``isprintable()`` is False becomes one space -- ESC/CSI,
    BEL, DEL, C1, bidi overrides, ``\\r`` -- so a hostile source line cannot
    clear the screen or forge a gutter line. ``\\n`` and ``\\t`` pass through
    unchanged; nothing is collapsed, capped or trimmed.

    Use this for block content only (code excerpts). Inline values go through
    :func:`safe_display`, whose whitespace collapsing would destroy a block's
    layout.
    """
    return "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in text)


#: One terminal control, matched so a sequence is consumed as a unit. The
#: alternatives are ordered: ``\x1b[`` and ``\x1b]`` must be claimed by CSI/OSC
#: before the generic ``ESC + final`` arm can eat the introducer, and every
#: sequence arm must precede the bare ESC arm. Deleting only the introducer
#: would leave its printable parameters (``[31m``) behind as debris.
_TERMINAL_CONTROL_RE = re.compile(
    r"""
      \x1b\][^\x07\x1b]*(?:\x07|\x1b\\)       # OSC: BEL- or ST-terminated
    | \x1b[P^_X][^\x1b]*\x1b\\                # DCS/SOS/PM/APC: ST-terminated
    | \x1b\[[0-?]*[ -/]*[@-~]                 # CSI
    | \x9b[0-?]*[ -/]*[@-~]                   # CSI, C1 form
    | \x9d[^\x07\x9c]*(?:\x07|\x9c)           # OSC, C1 form
    | [\x90\x98\x9e\x9f][^\x9c]*\x9c          # DCS/SOS/PM/APC, C1 form
    | \x1b[ -/]*[0-~]                         # ESC + intermediates + final
    | \x1b                                    # lone ESC
    | [\x00-\x08\x0b-\x1f\x7f-\x9f]           # C0/C1 controls, DEL; \n\t kept
    | [\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]  # bidi controls
    """,
    re.VERBOSE,
)


def strip_terminal_controls(text: str) -> str:
    """Delete terminal controls so the text can be PARSED.

    This is the machine-side twin of :func:`safe_block`, and the two are not
    interchangeable: ``safe_block`` *neutralises* a control to one space, which
    is right for text about to be displayed, while this function *removes* it,
    which is right for text about to be pattern-matched -- a neutralised
    ``\\x1b[31m`` leaves the printable debris ``[31m`` inside the token being
    parsed, whereas the escape is zero-width to the terminal that wrote it.

    Removed: CSI (and its C1 form), OSC and the other string sequences (BEL- or
    ST-terminated), the short ``ESC``/intermediates/final forms such as
    ``ESC ( B``, ``ESC M`` and ``ESC 7``, a lone ESC, DEL, the remaining C0/C1
    controls (``\\n`` and ``\\t`` are kept as layout), and bidi controls.
    Text outside a control sequence is returned byte-identical; an unterminated
    string sequence loses only its introducer, so its payload stays visible
    rather than being swallowed.
    """
    return _TERMINAL_CONTROL_RE.sub("", text)


def format_name_list(
    values: Iterable[object],
    *,
    limit: int = SAFE_LIST_LIMIT,
    item_limit: int = SAFE_DISPLAY_LIMIT,
) -> str:
    """Join externally supplied names for one line, capped like ``+N more`` previews.

    Every entry is :func:`safe_display`-ed; at most ``limit`` entries render and
    the remainder collapse into ``+K more`` so an oversized payload cannot flood
    the terminal. ``limit <= 0`` renders every entry (matching
    :func:`safe_display`'s no-cap sentinel) for callers whose own message
    already bounds the count.
    """
    names = [safe_display(value, limit=item_limit) for value in values]
    shown = names if limit <= 0 else names[:limit]
    rest = len(names) - len(shown)
    joined = ", ".join(shown)
    if rest > 0:
        return f"{joined}, +{rest} more" if joined else f"+{rest} more"
    return joined


def format_score_delta(value: float, prev: float | None) -> tuple[str, str]:
    """Return (delta_str, color) for a score change, or ("", "dim") for none.

    The delta comes from :func:`display_delta`, so it always agrees with the
    two values printed either side of it: a stored 99.96 -> 99.94 step shows
    ``99.9`` and ``99.9``, and a ``-0.02`` would send the reader hunting for a
    regression the display does not show.
    """
    delta = display_delta(value, prev)
    delta_str = f" ({'+' if delta > 0 else ''}{delta:.1f})" if delta != 0 else ""
    color = "green" if delta > 0 else ("red" if delta < 0 else "dim")
    return delta_str, color

def format_percent_cell(value: object, *, width: int = 5) -> str:
    """Format a persisted percentage for a table, or ``n/a`` when unreadable.

    A persisted score can be a string, ``null``, or a container; the cell then
    says ``n/a`` instead of raising or printing a number that was never
    measured. A numeric string prints as the number it spells. A value outside
    the documented 0-100 domain is corrupt too, so it degrades the same way
    rather than printing ``500.0%`` next to a headline that clamps to 100.0.

    The rounding goes through :func:`display_score`, so a cell fed a value
    computed at display time -- the tier table's ``resolved / total * 100``, for
    one -- cannot round an incomplete row up to ``100.0%``. 9997 of 10000
    resolved is ``99.9%``, not a perfect tier.
    """
    number = coerce_percent(value)
    if number is None:
        return f"{'n/a':>{width}}"
    return f"{display_score(number):{width}.1f}%"


def format_count_cell(value: object, *, width: int | None = None) -> str:
    """Format a persisted count for a table, or ``n/a`` when unreadable.

    A count that cannot be read must not print as ``0``: "0 checks" and "0
    issues" are claims that the dimension was measured and came back empty,
    which is exactly what an unreadable count does not support. A negative count
    is corrupt input — no dimension has -5 checks — so it degrades the same way
    rather than printing an impossible number.
    """
    count = coerce_count(value)
    text = "n/a" if count is None else f"{count:,}"
    return text if width is None else f"{text:>{width}}"


def print_table(
    headers: list[str], rows: list[list[str]], widths: list[int] | None = None
) -> None:
    if not rows:
        return
    if not widths:
        widths = [
            max(len(str(h)), *(len(str(r[i])) for r in rows))
            for i, h in enumerate(headers)
        ]
    header_line = "  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=False))
    print(colorize(header_line, "bold"))
    print(colorize("─" * (sum(widths) + 2 * (len(widths) - 1)), "dim"))
    for row in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(row, widths, strict=False)))


def display_entries(
    args: object,
    entries: Sequence[Any],
    *,
    label: str,
    empty_msg: str,
    columns: Sequence[str],
    widths: list[int] | None,
    row_fn: Callable[[Any], list[str]],
    json_payload: dict | None = None,
    overflow: bool = True,
) -> bool:
    """Standard JSON/empty/table display for detect commands."""
    if getattr(args, "json", False):
        payload = json_payload or {"count": len(entries), "entries": entries}
        print(json.dumps(payload, indent=2))
        return True
    if not entries:
        print(colorize(empty_msg, "green"))
        return False
    print(colorize(f"\n{label}: {len(entries)}\n", "bold"))
    top = getattr(args, "top", 20)
    rows = [row_fn(e) for e in entries[:top]]
    print_table(list(columns), rows, widths)
    if overflow and len(entries) > top:
        print(f"\n  ... and {len(entries) - top} more")
    return True


__all__ = [
    "LOC_COMPACT_THRESHOLD",
    "COLORS",
    "NO_COLOR",
    "SAFE_DISPLAY_LIMIT",
    "SAFE_LIST_LIMIT",
    "colorize",
    "display_entries",
    "format_count_cell",
    "format_name_list",
    "format_percent_cell",
    "log",
    "no_color_enabled",
    "print_table",
    "safe_block",
    "safe_display",
    "strip_terminal_controls",
]
