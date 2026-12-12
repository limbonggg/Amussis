"""One documented precedence for the state-language resolvers.

Both callers used to apply their own order. The shared resolver settles on the
strongest evidence first: the latest scan record, then an unambiguous
capability map, then the majority language among persisted findings.
"""

from __future__ import annotations

import logging
import sys
import types

from amussis.engine.state_lang import resolve_state_lang


def test_latest_scan_history_entry_wins_over_every_other_source() -> None:
    state = {
        "scan_history": [{"lang": "typescript"}, {"lang": " Python "}],
        "lang_capabilities": {"go": {}},
        "work_items": {
            "a": {"lang": "rust"},
            "b": {"lang": "rust"},
        },
    }
    assert resolve_state_lang(state) == "python"


def test_lone_capability_is_used_when_scan_history_is_absent() -> None:
    state = {
        "lang_capabilities": {"go": {}},
        "work_items": {
            "a": {"lang": "rust"},
            "b": {"lang": "rust"},
        },
    }
    assert resolve_state_lang(state) == "go"


def test_ambiguous_capabilities_fall_through_to_the_issue_majority() -> None:
    state = {
        "lang_capabilities": {"go": {}, "rust": {}},
        "work_items": {
            "a": {"lang": "python"},
            "b": {"lang": "rust"},
            "c": {"lang": " Rust "},
        },
    }
    assert resolve_state_lang(state) == "rust"


def test_no_supported_source_returns_none() -> None:
    assert resolve_state_lang({}) is None


def test_scorecard_resolver_delegates_to_the_shared_helper() -> None:
    from amussis.engine.scorecard.dimensions import resolve_scorecard_lang

    cases = [
        {"scan_history": [{"lang": "python"}]},
        {"lang_capabilities": {"go": {}}},
        {"work_items": {"a": {"lang": "rust"}}},
        {"scan_history": [{"lang": "typescript"}, {"lang": "python"}]},
        {},
    ]
    for state in cases:
        assert resolve_scorecard_lang(state) == resolve_state_lang(state)


def test_scorecard_dimensions_import_failure_logs_warning(monkeypatch, caplog) -> None:
    from amussis.engine._scoring.state_integration_denominators import (
        _scorecard_dimensions,
    )

    broken = types.ModuleType("amussis.intelligence.review.dimensions.data")

    def _boom(_lang):
        raise ImportError("synthetic missing dimensions")

    broken.load_dimensions_for_lang = _boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, broken.__name__, broken)
    caplog.set_level(logging.WARNING)

    state = {"work_items": {"a": {"lang": "python"}}}
    assert _scorecard_dimensions(state) is None
    assert "python" in caplog.text
    assert "synthetic missing dimensions" in caplog.text


def test_scoring_dimension_scope_uses_the_shared_fallback() -> None:
    from amussis.engine._scoring.state_integration_denominators import (
        _scorecard_dimensions,
    )

    assert _scorecard_dimensions({}) is None
    with_items = {"work_items": {"a": {"lang": "python"}}}
    assert _scorecard_dimensions(with_items) is not None
