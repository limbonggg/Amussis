"""Internal helpers shared by the detect-command factory modules."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any


def set_module(fn: Callable[..., Any], module_name: str | None) -> Callable[..., Any]:
    """Set ``fn.__module__`` from an explicit module name."""
    if module_name is not None:
        fn.__module__ = module_name
    return fn


def emit_json_envelope(
    args: Any,
    entries: list[Any],
    *,
    map_entry: Callable[[Any], Any] | None = None,
) -> bool:
    """Print the canonical ``detect --json`` envelope when ``--json`` is set.

    Returns ``True`` after printing so callers stop before human output.
    """
    if not getattr(args, "json", False):
        return False
    payload = entries if map_entry is None else [map_entry(entry) for entry in entries]
    print(json.dumps({"count": len(payload), "entries": payload}, indent=2))
    return True
