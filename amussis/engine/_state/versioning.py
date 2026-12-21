"""One canonical reader for a persisted state/plan version field."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["coerce_declared_version", "declared_or_legacy_version"]


def coerce_declared_version(raw: Any) -> int | None:
    """Return *raw* as a version int, or ``None`` when it cannot be read.

    A persisted version may be written by hand or by an older build: an int,
    an integral float and a numeric string all name the same version. A
    boolean is not a version (``True`` is not v1), a non-integral float is
    not one either, and everything else is unreadable rather than legacy.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return None
    return None


def declared_or_legacy_version(data: Mapping[str, Any]) -> int:
    """Read a document's version, treating a missing field as legacy v1.

    An unreadable version is also read as v1 here, matching the persistence
    gate, which only compares against the supported ceiling. The load path
    separately refuses to fold a legacy plan over a document whose version it
    cannot read, so "unreadable" never silently becomes "replay every
    migration".
    """
    if "version" not in data:
        return 1
    coerced = coerce_declared_version(data.get("version"))
    return 1 if coerced is None else coerced
