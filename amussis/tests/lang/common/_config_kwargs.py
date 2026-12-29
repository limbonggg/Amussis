"""Shared LangConfig keyword payloads for language registry tests."""

from __future__ import annotations

from typing import Any

from amussis.engine.contracts.zones import Zone, ZoneRule
from amussis.languages._framework.base.types import DetectorPhase


def lang_config_kwargs(**overrides: Any) -> dict[str, Any]:
    """Return a valid minimum LangConfig keyword mapping with overrides applied."""
    kwargs: dict[str, Any] = {
        "name": "dummy",
        "extensions": [".dm"],
        "exclusions": [],
        "default_src": ".",
        "build_dep_graph": lambda _p: {},
        "entry_patterns": [],
        "barrel_names": set(),
        "phases": [DetectorPhase("phase", lambda _p, _l: ([], {}))],
        "fixers": {},
        "detect_commands": {"deps": lambda _a: None},
        "extract_functions": lambda _p: [],
        "file_finder": lambda _p: [],
        "detect_markers": ["dummy.toml"],
        "zone_rules": [ZoneRule(Zone.VENDOR, ["/node_modules/"])],
    }
    kwargs.update(overrides)
    return kwargs
