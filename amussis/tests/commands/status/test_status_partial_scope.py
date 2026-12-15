"""Partial-scope disclosure on the status surfaces.

A dirty narrowed-first scan stores a partial number, but the published
headline must abstain and say why at the top level -- in both JSON forms
and in the terminal by-language view -- while the partial number stays
available in the dimension drill-down.
"""

from __future__ import annotations

from types import SimpleNamespace

import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.app.commands.helpers.by_language import (
    language_score_rows,
    whole_document_aggregate,
)
from amussis.app.commands.status.cmd import (
    _by_language_json_payload,
    _status_envelope,
    _status_json_payload,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.state_io import empty_state


def _issue(idx: int) -> dict:
    return {
        "id": f"unused-{idx}",
        "detector": "unused",
        "file": f"src/dirty/{idx}.py",
        "status": "open",
        "confidence": "high",
        "tier": 3,
        "summary": "x",
        "zone": "production",
    }


def _dirty_partial_state() -> dict:
    state = empty_state()
    merge_scan(
        state,
        [_issue(0)],
        MergeScanOptions(
            lang="python", scan_path="src/dirty", potentials={"unused": 10}
        ),
    )
    return state


def _clean_complete_state() -> dict:
    state = empty_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(lang="python", scan_path=".", potentials={"unused": 10}),
    )
    return state


def test_status_json_dirty_partial_has_top_level_qualifier() -> None:
    state = _dirty_partial_state()
    payload = _status_json_payload(
        state, state.get("stats", {}), state.get("dimension_scores", {}), [], [], {},
        plan=None,
    )

    assert payload["strict_score"] is None
    assert payload["overall_score"] is None
    assert payload["partial_scope"] is True
    assert "src/dirty" in str(payload["scope_qualification"])
    # The partial number survives in the drill-down, not the headline.
    assert state["strict_score"] == 90.0
    assert payload["dimension_scores"]["Code quality"]["score"] == 90.0
    assert payload["score_breakdown"]["overall_score"] == 90.0


def test_status_json_clean_state_has_no_partial_qualifier() -> None:
    state = _clean_complete_state()
    payload = _status_json_payload(
        state, state.get("stats", {}), state.get("dimension_scores", {}), [], [], {},
        plan=None,
    )

    assert payload["strict_score"] == 100.0
    assert payload["partial_scope"] is False
    assert payload["scope_qualification"] is None
    assert _status_envelope()["partial_scope"] is False
    assert _status_envelope()["scope_qualification"] is None


def test_both_status_json_forms_share_the_partial_qualifier() -> None:
    state = _dirty_partial_state()
    plain = _status_json_payload(
        state, state.get("stats", {}), state.get("dimension_scores", {}), [], [], {},
        plan=None,
    )
    rows = language_score_rows(state)
    aggregate = whole_document_aggregate(state, rows)
    by_language = _by_language_json_payload(rows, aggregate)

    assert set(by_language) == set(plain)
    assert by_language["partial_scope"] is True
    assert by_language["scope_qualification"] == plain["scope_qualification"]
    assert by_language["strict_score"] is None
    assert by_language["overall_score"] is None


def test_by_language_json_without_aggregate_uses_partial_row_qualifier() -> None:
    state = empty_state()
    state["potentials"] = {
        "python": {
            "unused": {
                "value": 10,
                "unit": "check",
                "scope": "src/dirty",
                "scan": "2026-01-01T00:00:00+00:00",
                "complete": False,
                "scoped": None,
            }
        }
    }
    rows = language_score_rows(state)
    assert rows and rows[0]["partial_scope"] is True
    aggregate = whole_document_aggregate(state, rows)
    assert aggregate is None

    payload = _by_language_json_payload(rows, aggregate)
    assert payload["partial_scope"] is True
    assert payload["scope_qualification"] == rows[0]["scope_qualification"]


def test_status_score_guide_verified_line_charges_unverified_resolutions() -> None:
    """Strict also requires scan-established relief for a resolution.

    The status guide must not imply strict credits unverified
    resolutions while only verified withholds that credit.
    """
    from amussis.app.commands.status.summary import score_summary_lines

    lines = score_summary_lines(
        overall_score=90.0,
        objective_score=90.0,
        strict_score=90.0,
        verified_strict_score=90.0,
    )
    joined = "\n".join(text for text, _style in lines)
    assert "credits only scan-confirmed fixes" not in joined
    assert "verified = strict today" in joined
    assert "unverified resolutions stay charged" in joined


def test_status_json_carried_partial_dimension_qualifies_headline() -> None:
    """A carried partial row still feeds the headline, so it qualifies it.

    The fresh potentials are complete (no incomplete-only note), but a
    carried-forward dimension keeps the partial mark from its origin
    scan and contributes at its recorded weight, so the top level names
    it instead of presenting a clean headline.
    """
    from amussis.state_score_snapshot import incomplete_scope_qualification

    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["potentials"] = {
        "python": {
            "unused": {
                "value": 10,
                "unit": "check",
                "scope": "project",
                "scan": "2026-01-01T00:00:00+00:00",
                "complete": True,
                "scoped": None,
            }
        }
    }
    state["overall_score"] = 90.0
    state["objective_score"] = 90.0
    state["strict_score"] = 90.0
    state["verified_strict_score"] = 90.0
    state["dimension_scores"] = {
        "Code quality": {
            "score": 90.0,
            "checks": 10,
            "carried_forward": True,
            "status": "carried_forward",
            "partial_scope": True,
            "partial_detectors": ["unused"],
            "partial_scopes": ["src/sub"],
            "detectors": {"unused": {"potential": 10}},
        }
    }
    assert incomplete_scope_qualification(state) is None

    payload = _status_json_payload(
        state, state.get("stats", {}), state["dimension_scores"], [], [], {},
        plan=None,
    )

    assert payload["strict_score"] == 90.0
    assert payload["partial_scope"] is True
    assert "Code quality" in str(payload["scope_qualification"])


def test_status_by_language_terminal_names_partial_scope(monkeypatch, capsys) -> None:
    dirty = _dirty_partial_state()
    monkeypatch.setattr(status_cmd_mod, "load_state", lambda _path: dirty)
    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "partial scope" in out
    assert "src/dirty" in out

    clean = _clean_complete_state()
    monkeypatch.setattr(status_cmd_mod, "load_state", lambda _path: clean)
    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    clean_out = capsys.readouterr().out
    assert "partial scope" not in clean_out
    # The clean terminal form stays parseable JSON-adjacent prose: the
    # aggregate row must not claim a partial basis it does not have.
    assert "Overall 100.0" in clean_out
