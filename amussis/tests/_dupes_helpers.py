"""Shared helper for tests that count dupes SequenceMatcher constructions."""

from __future__ import annotations

import pytest

import amussis.engine.detectors.dupes as dupes_mod


def counting_sequence_matcher(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Patch the dupes ``SequenceMatcher`` and return its construction counter."""
    calls = {"count": 0}
    real = dupes_mod.difflib.SequenceMatcher

    def _counting(*args, **kwargs):
        calls["count"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(dupes_mod.difflib, "SequenceMatcher", _counting)
    return calls
