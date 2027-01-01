"""Pure coercion helpers for CLI/config input parsing and persisted state."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any, overload


def coerce_mapping(value: object) -> dict[str, Any]:
    """Read a persisted mapping; anything that is not a dict reads as empty.

    A ``data.get(key, {})`` default only covers an *absent* key: a JSON
    ``null`` (or a list, or a number) passes straight through and the next
    ``in``/``.get``/``.items`` raises. Persisted payloads are input, so every
    read of one goes through here and a malformed value degrades to "absent".
    """
    return value if isinstance(value, dict) else {}


def coerce_sequence(value: object) -> list[Any]:
    """Read a persisted sequence; anything that is not a list reads as empty."""
    return value if isinstance(value, list) else []


def coerce_line_number(value: object) -> int | None:
    """Read one persisted line coordinate as a positive ``int``, or ``None``.

    ``detail.line``/``detail.lines`` are untrusted persisted coordinates. A
    ``bool`` is an ``int`` subclass, but a persisted ``true`` is a corrupt
    field, not a line; a numeric string or float is not a line number either.
    All of those read as *absent* so they never reach sequence indexing or a
    ``line < 1`` comparison.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def coerce_line_numbers(value: object) -> list[int]:
    """Read persisted line coordinates as a list of positive ints.

    A scalar positive integer is one line. A list keeps only its positive
    ``int`` entries -- booleans, numeric strings, floats, zero, negatives,
    nulls, and nested containers are dropped. Anything else reads as empty.

    The input is never mutated: a list yields a fresh list, so a caller can
    assign the result over a persisted payload's field without touching the
    stored object.
    """
    scalar = coerce_line_number(value)
    if scalar is not None:
        return [scalar]
    if not isinstance(value, list):
        return []
    lines: list[int] = []
    for item in value:
        line = coerce_line_number(item)
        if line is not None:
            lines.append(line)
    return lines


@overload
def coerce_number(value: object, *, default: float) -> float: ...

@overload
def coerce_number(value: object, *, default: None = None) -> float | None: ...

def coerce_number(value: object, *, default: float | None = None) -> float | None:
    """Read a persisted number, tolerating a numeric string.

    Persisted state is input: a legacy or hand-edited file can hold ``"85"``
    where the schema says ``float``. That value is a measurement and reads as
    85.0 — rejecting it would be a tolerance regression, not a fix. What is
    rejected is a value that is *not a number at all*: ``None``, a container,
    ``""``/``"abc"``, and ``bool`` (an ``int`` subclass, but a persisted
    ``true`` is a corrupt field, not a measurement).

    Non-finite floats are rejected too. ``nan`` compares false against every
    threshold and poisons any aggregate it reaches, and ``inf`` makes a
    percentage meaningless; both read as *default* so the caller reports
    "unknown" rather than a number that is silently wrong.
    """
    if isinstance(value, bool):
        return default
    if not isinstance(value, int | float | str):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def coerce_percent(value: object) -> float | None:
    """Read a persisted score as a percentage inside the documented domain.

    ``docs/scoring.md`` defines a health score as "from 0 to 100", so a
    persisted ``500`` or ``-5`` is corrupt input rather than a measurement, and
    a display that printed it would contradict the headline the aggregate
    derives from the same file. ``None`` means "not a percentage"; callers that
    must produce a number clamp instead (``results.health._bounded_score``),
    because arithmetic cannot say ``n/a``.
    """
    number = coerce_number(value)
    if number is None or not 0.0 <= number <= 100.0:
        return None
    return number


def json_default(obj: Any) -> Any:
    """JSON serializer fallback for known non-JSON-native values.

    Lives in ``base`` because it is a generic value coercion (set, Path,
    ``isoformat`` objects, dataclasses), not state knowledge: the state
    layer re-exports it for its persistence callers.
    """
    if isinstance(obj, set):
        return sorted(obj)
    if isinstance(obj, Path):
        return str(obj).replace("\\", "/")
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(
        f"Object of type {type(obj).__name__} is not JSON serializable: {obj!r}"
    )


def coerce_count(value: object) -> int | None:
    """Read a persisted count as a non-negative ``int``, or ``None`` if unreadable.

    The one rule every count reader in the codebase shares. A count that is
    ``null``, a container, ``""``/``"abc"``, ``NaN``, ``Infinity`` or negative
    is corrupt input — no dimension has -5 checks — so it reads as *unknown*,
    never as ``0``. Display cells turn that into ``n/a``; arithmetic treats it
    as absent. A numeric string is a measurement (``"7"`` -> 7), matching
    :func:`coerce_number`.

    An ``int`` is returned exactly rather than through :func:`coerce_number`'s
    ``float`` path: ``int(float(2**53 + 1))`` is ``2**53``, so a large count
    would silently change on the way to the screen.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value if value >= 0 else None
    number = coerce_number(value)
    if number is None or number < 0:
        return None
    return int(number)

def coerce_positive_int(value: object, *, default: int, minimum: int = 1) -> int:
    """Parse positive integer CLI/config inputs with a safe default."""
    if value is None:
        return default
    if not isinstance(value, int | float | str):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def coerce_strict_positive_int(value: object) -> int | None:
    """Read a persisted positive integer without coercing other value types.

    Only a positive ``int`` is accepted; booleans, floats, strings, zero,
    negatives, and containers read as absent.
    """
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def coerce_positive_float(value: object, *, default: float, minimum: float = 0.1) -> float:
    """Parse positive float CLI/config inputs with a safe default."""
    if value is None:
        return default
    if not isinstance(value, int | float | str):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= minimum else default


def coerce_non_negative_float(value: object, *, default: float) -> float:
    """Parse non-negative float CLI/config inputs with a safe default."""
    if value is None:
        return default
    if not isinstance(value, int | float | str):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0.0 else default


def coerce_non_negative_int(value: object, *, default: int) -> int:
    """Parse non-negative integer CLI/config inputs with a safe default."""
    if value is None:
        return default
    if not isinstance(value, int | float | str):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0 else default


def coerce_confidence(value: object, *, default: float = 1.0) -> float:
    """Coerce a value to a confidence float clamped to [0.0, 1.0].

    Persisted/CLI input: a ``null``, container or non-numeric string reads as
    *default* rather than reaching ``float`` and raising (the same guard its
    siblings ``coerce_positive_float``/``coerce_non_negative_float`` carry).
    ``bool`` stays accepted, being an ``int`` subclass, so a persisted
    ``true``/``false`` keeps its 1.0/0.0 reading.
    """
    if not isinstance(value, int | float | str):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, parsed))


def coerce_optional_mapping(value: object) -> dict[str, Any] | None:
    """Read a persisted mapping where *absence* is itself a meaningful state.

    ``coerce_mapping`` folds ``None`` and a corrupt value into the same empty
    dict, which is right when "absent" and "malformed" both mean "no data".
    Some persisted fields distinguish them: a ``null`` ``dimension_scores``
    records "not captured", while ``{}`` would assert "captured, and empty".
    This keeps ``None`` as ``None`` and degrades only a *corrupt* value (a
    list, a number, a string) to ``{}``.
    """
    if value is None:
        return None
    return value if isinstance(value, dict) else {}

def coerce_optional_str(value: object) -> str | None:
    """Coerce a value to *str* or *None* if empty/None."""
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None

def coerce_text(value: object) -> str:
    """Read a persisted string; anything that is not text reads as empty.

    Distinct from :func:`coerce_optional_str`, which *stringifies* whatever it
    is given. This one refuses to invent text: a field the schema declares as a
    string (``first_seen``, ``last_seen``, ``file``, ``summary``) that persisted
    as ``null``, a number, or a container is corrupt input, and rendering it as
    ``"None"``/``"123"`` would silently enter comparisons and output. It reads as
    the empty string instead, so an ordering key stays a string and an equality
    check simply fails.

    Use this where the value feeds an ordering or a lexicographic comparison
    (timestamps sort correctly as ISO-8601 text); use ``coerce_optional_str``
    where a human-readable rendering of a number is wanted.
    """
    return value if isinstance(value, str) else ""


def rename_key(d: dict, old: str, new: str, *, promote_falsy: bool = False) -> bool:
    """Rename ``old`` to ``new``, keeping whichever side holds real content.

    Persisted payloads are input, so a schema rename cannot trust either side
    blindly. The default treats any present canonical value as real —
    including a ``0`` count or ``False`` flag, which must not be overwritten
    by a stale value kept under the old key — and promotes the legacy value
    only into an absent or ``None`` slot, so ``{"new": None, "old": {...}}``
    keeps its payload.

    ``promote_falsy=True`` additionally promotes into an empty slot
    (``{}``/``[]``/``""``), for renames whose canonical value is a collection
    or string where emptiness carries no data.
    """
    if old not in d:
        return False
    current = d.get(new)
    if current is not None and (current or not promote_falsy):
        d.pop(old)
    else:
        d[new] = d.pop(old)
    return True


__all__ = [
    "coerce_confidence",
    "coerce_count",
    "coerce_line_number",
    "coerce_line_numbers",
    "coerce_mapping",
    "coerce_non_negative_float",
    "coerce_non_negative_int",
    "coerce_number",
    "coerce_optional_mapping",
    "coerce_percent",
    "coerce_optional_str",
    "coerce_positive_float",
    "coerce_positive_int",
    "coerce_sequence",
    "coerce_strict_positive_int",
    "coerce_text",
    "json_default",
    "rename_key",
]
