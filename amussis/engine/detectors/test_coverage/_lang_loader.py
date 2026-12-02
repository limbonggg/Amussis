"""Shared loader for language-specific test coverage hooks."""

from __future__ import annotations

from amussis.engine.detectors.test_coverage.degradation import (
    note_hook_load_failure,
)
from amussis.engine.hook_registry import resolve_lang_hook


def _load_lang_test_coverage_module(lang_name: str | None) -> object | None:
    """Load language-specific test coverage helpers from ``lang/<name>/test_coverage.py``.

    Returns ``None`` when the language has no such hook or when its module failed
    to load. Both are safe: every caller probes the module with
    ``getattr(mod, name, None)``, so a plain ``None`` behaves exactly like the
    ``object()`` stand-in this used to return — without lying about the type. Load
    failures are reported to the active phase tracker so the scan can say its
    mapping came from generic heuristics.
    """
    resolution = resolve_lang_hook(lang_name, "test_coverage")
    if resolution.degraded:
        note_hook_load_failure(lang_name, resolution.error)
    return resolution.hook
