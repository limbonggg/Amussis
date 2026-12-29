"""Behavioural tests for render helpers that printed nothing to the suite.

Previously, ``write_status_query``, ``_render_subjective_views_guide``
and ``render_area_workflow`` could each be replaced with ``return None``
and the whole suite stayed green, because the
only references to them were ``assert callable(...)`` sanity checks.

Every test here asserts on *content* — the payload a caller receives, or the
exact lines a user sees — and each pair has a negative case, because the
negative case is precisely what a gutted body stops producing.
"""

from __future__ import annotations

from types import SimpleNamespace

import amussis.app.commands.show.dimension_views as dimension_views
import amussis.app.commands.status.render_io as render_io
import amussis.app.commands.status.render_structural as render_structural


def _request(**overrides) -> render_io.StatusQueryRequest:
    """Build a StatusQueryRequest with every field populated.

    The state deliberately mixes one open and one fixed work item so the
    ``open_scope`` breakdown has a non-trivial value to assert on.
    """
    fields = {
        "state": {
            "scan_count": 3,
            "last_scan": "2026-01-01T00:00:00Z",
            "scan_path": None,
            "scan_coverage": {
                "python": {
                    "status": "reduced",
                    "confidence": 0.5,
                    "detectors": {
                        "smells": {
                            "detector": "smells",
                            "status": "reduced",
                            "confidence": 0.5,
                            "reason": "ruff_unavailable",
                        }
                    },
                    "warnings": [
                        {
                            "detector": "smells",
                            "status": "reduced",
                            "confidence": 0.5,
                            "reason": "ruff_unavailable",
                        }
                    ],
                }
            },
            "score_confidence": {
                "confidence": 0.5,
                "detectors": [{"detector": "smells", "confidence": 0.5}],
            },
            "work_items": {
                "naming::src/a.py::1": {
                    "status": "open",
                    "file": "src/a.py",
                    "tier": 2,
                },
                "naming::src/b.py::2": {
                    "status": "fixed",
                    "file": "src/b.py",
                    "tier": 2,
                },
            },
        },
        "stats": {"open": 1, "fixed": 1},
        "by_tier": {"2": {"open": 1, "fixed": 1}},
        "dim_scores": {},
        "scorecard_dims": [{"name": "naming_quality", "score": 80.0}],
        "subjective_measures": [{"dimension": "naming_quality", "score": 80.0}],
        "suppression": {
            "last_ignored": 2,
            "last_raw_issues": 10,
            "last_suppressed_pct": 20.0,
        },
        "narrative": {"actions": [{"command": "amussis next --count 5"}]},
        "ignores": ["docs/**"],
        "overall_score": 88.5,
        "objective_score": 90.0,
        "strict_score": 70.0,
        "verified_strict_score": 71.5,
        "plan": None,
    }
    fields.update(overrides)
    return render_io.StatusQueryRequest(**fields)


def _capture_query_payloads(monkeypatch) -> list[dict]:
    payloads: list[dict] = []
    monkeypatch.setattr(render_io, "write_query", payloads.append)
    return payloads


def _emit_status_payload(monkeypatch) -> tuple[dict, render_io.StatusQueryRequest]:
    payloads = _capture_query_payloads(monkeypatch)
    request = _request()

    render_io.write_status_query(request)

    assert len(payloads) == 1, "write_status_query must emit exactly one query payload"
    return payloads[0], request


def test_write_status_query_emits_state_specific_payload(monkeypatch) -> None:
    payload, _ = _emit_status_payload(monkeypatch)

    assert payload["command"] == "status"
    assert payload["overall_score"] == 88.5
    assert payload["objective_score"] == 90.0
    assert payload["strict_score"] == 70.0
    assert payload["verified_strict_score"] == 71.5
    assert payload["scan_count"] == 3
    assert payload["last_scan"] == "2026-01-01T00:00:00Z"


def test_write_status_query_emits_summary_sections(monkeypatch) -> None:
    payload, _ = _emit_status_payload(monkeypatch)

    assert payload["by_tier"] == {"2": {"open": 1, "fixed": 1}}
    assert payload["ignores"] == ["docs/**"]
    assert payload["suppression"]["last_ignored"] == 2
    assert payload["next_command"] == "amussis next --count 5"
    assert payload["scorecard_dimensions"] == [{"name": "naming_quality", "score": 80.0}]
    assert payload["subjective_measures"] == [{"dimension": "naming_quality", "score": 80.0}]
    assert "plan" not in payload


def test_write_status_query_emits_coverage_and_open_scope(monkeypatch) -> None:
    payload, request = _emit_status_payload(monkeypatch)

    assert payload["scan_coverage"] == request.state["scan_coverage"]
    assert payload["score_confidence"] == request.state["score_confidence"]
    assert payload["scan_coverage"]["python"]["status"] == "reduced"
    assert payload["score_confidence"]["confidence"] == 0.5
    assert payload["open_scope"] == {"in_scope": 1, "out_of_scope": 0, "global": 1}


def test_write_status_query_reflects_a_second_state(monkeypatch) -> None:
    """A hardcoded payload would pass the first test; this one closes that door."""
    payloads = _capture_query_payloads(monkeypatch)

    render_io.write_status_query(
        _request(
            state={"scan_count": 11, "last_scan": None, "work_items": {}},
            overall_score=42.0,
            narrative={},
            plan={
                "queue_order": ["naming::src/a.py::1", "naming::src/b.py::2"],
                "clusters": {},
                "skipped": {"naming::src/c.py::3": {"reason": "later"}},
                "active_cluster": "naming_cleanup",
            },
        )
    )

    payload = payloads[0]
    assert payload["scan_count"] == 11
    assert payload["overall_score"] == 42.0
    assert payload["last_scan"] is None
    assert payload["scan_coverage"] is None
    assert payload["score_confidence"] is None
    assert payload["open_scope"] == {"in_scope": 0, "out_of_scope": 0, "global": 0}
    assert payload["next_command"] == "amussis next --count 20"
    assert payload["plan"] == {
        "active": True,
        "focus": "naming_cleanup",
        "total_ordered": 2,
        "total_skipped": 1,
        "plan_overrides_narrative": True,
    }


def _areas(count: int) -> list[tuple[str, list]]:
    return [(f"area{i}", [{"tier": 3}]) for i in range(count)]


def test_render_area_workflow_reports_overflow_and_workflow(capsys) -> None:
    render_structural.render_area_workflow(_areas(18), max_areas=15)

    out = capsys.readouterr().out
    assert "... and 3 more areas" in out
    assert "Workflow:" in out
    assert "1. amussis show <area> --status all --top 50" in out
    assert "2. Create tasks/<date>-<area-name>.md with decomposition plan" in out
    assert "3. Farm each task doc to a sub-agent for implementation" in out


def test_render_area_workflow_omits_overflow_at_limit(capsys) -> None:
    """The negative case: no overflow line when the list fits."""
    render_structural.render_area_workflow(_areas(15), max_areas=15)

    out = capsys.readouterr().out
    assert "more areas" not in out
    assert "Workflow:" in out
    assert "3. Farm each task doc to a sub-agent for implementation" in out


def test_subjective_views_guide_prints_related_views(capsys) -> None:
    dimension_views._render_subjective_views_guide(
        SimpleNamespace(kind="special_view", pattern=" Subjective ")
    )

    out = capsys.readouterr().out
    assert "Related views:" in out
    assert "`show review --status open`" in out
    assert "`show subjective_review --status open`" in out


def test_subjective_views_guide_is_silent_for_other_views(capsys) -> None:
    """The binding case: a gutted body would also print nothing here, so the
    positive test above is what separates the two; this one pins the guard."""
    dimension_views._render_subjective_views_guide(
        SimpleNamespace(kind="dimension", pattern="subjective")
    )

    assert capsys.readouterr().out == ""


def test_subjective_views_guide_is_silent_for_unrelated_pattern(capsys) -> None:
    dimension_views._render_subjective_views_guide(
        SimpleNamespace(kind="special_view", pattern="review")
    )

    assert capsys.readouterr().out == ""
