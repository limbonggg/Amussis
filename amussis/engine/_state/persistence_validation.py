"""Side-effect-light validation of persisted state document bytes."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS


def parses_as_state_document(
    data: bytes, normalizer: Callable[[object], object]
) -> bool:
    """Return whether bytes normalize and validate as a whole state document.

    ``normalizer`` is the load path's own normalize-repair-and-validate
    operation. It receives a deep copy: validation must not mutate the parsed
    candidate and never adds the caller's source-file path, so this predicate
    cannot quarantine the candidate. Invalid state JSON and schemas without a
    migration path are not acceptable substitutes for a known-good backup.
    """
    try:
        payload: Any = json.loads(data.decode("utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return False
    if not isinstance(payload, dict):
        return False
    try:
        normalizer(copy.deepcopy(payload))
    except (JSON_PARSE_EXCEPTIONS + (TypeError, AttributeError, KeyError)):
        return False
    return True

def declared_version(data: dict[str, Any]) -> int:
    """Read the on-disk version as an int; unversioned payloads are v1."""
    raw = data.get("version")
    if isinstance(raw, bool):
        return 1
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else 1
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return 1
    return 1
