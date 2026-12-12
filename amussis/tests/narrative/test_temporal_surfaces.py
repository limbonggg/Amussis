"""Temporal provenance on queue, narrative, and status surfaces.

A reopened item must read distinguishably from one that was never
resolved, in text and in JSON, and the score narrative must state what
the live estimate covers without claiming resolves leave it frozen.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.next.output import serialize_item
from amussis.app.commands.next.render_support import render_compact_item
from amussis.app.commands.plan.queue_render import _build_rows, _render_queue_rows
from amussis.app.commands.status.cmd import _status_envelope, _status_json_payload
from amussis.state_io import empty_state


def _temporal():
    from amussis.engine._work_queue.temporal import item_temporal, temporal_label

    return item_temporal, temporal_label


def _temporality():
    from amussis.intelligence.narrative.signals import compute_score_temporality

    return compute_score_temporality


def _narrative():
    from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative

    return NarrativeContext, compute_narrative


def _item(**overrides):
    item = {
        "id": "unused::src/a.py::thing",
        "kind": "issue",
        "detector": "unused",
        "file": "src/a.py",
        "summary": "Unused",
        "status": "open",
        "first_seen": "2026-01-01T00:00:00+00:00",
        "last_seen": "2026-01-02T00:00:00+00:00",
        "reopen_count": 0,
    }
    item.update(overrides)
    return item


def test_reopened_item_serializes_temporal_provenance_distinctly():
    _item_temporal, temporal_label = _temporal()
    reopened = serialize_item(
        _item(reopen_count=2, last_reopened_at="2026-02-01T00:00:00+00:00")
    )
    never = serialize_item(_item())

    assert reopened["temporal"] == {
        "provenance": "reopened",
        "first_seen": "2026-01-01T00:00:00+00:00",
        "last_seen": "2026-01-02T00:00:00+00:00",
        "last_reopened_at": "2026-02-01T00:00:00+00:00",
        "reopen_count": 2,
    }
    assert never["temporal"]["provenance"] == "never_resolved"
    assert never["temporal"]["last_reopened_at"] is None
    assert temporal_label(reopened["temporal"]) != temporal_label(never["temporal"])
    assert "Reopened ×2" in temporal_label(reopened["temporal"])
    assert "never resolved" in temporal_label(never["temporal"])


def test_legacy_reopen_without_stamp_reports_unknown_moment():
    item_temporal, _label = _temporal()
    temporal = item_temporal(_item(reopen_count=1))

    assert temporal["provenance"] == "reopened"
    assert temporal["last_reopened_at"] is None


def test_compact_and_plan_rows_carry_temporal_label(capsys):
    reopened = _item(reopen_count=1, last_reopened_at="2026-02-01T00:00:00+00:00")
    never = _item(id="unused::src/b.py::other")

    render_compact_item(reopened, 1, 3)
    plan_rows = _build_rows([reopened, never])
    _render_queue_rows([reopened, never], set())
    out = capsys.readouterr().out

    assert "Temporal: Reopened ×1" in out
    assert "[reopened ×1]" in plan_rows[0][3]
    assert "[reopened" not in plan_rows[1][3]
    # The compact table stays compact: exactly one Temporal line (the
    # drill-in item), none detached after the plan-queue table.
    assert out.count("Temporal:") == 1


def test_score_temporality_counts_only_fixes_after_scan():
    state = empty_state()
    state["last_scan"] = "2026-01-10T12:00:00+00:00"
    state["scan_count"] = 3
    issues = {
        "fixed::a": {"status": "fixed", "resolved_at": "2026-01-11T00:00:00+00:00"},
        "auto::b": {"status": "auto_resolved", "resolved_at": "2026-01-11T00:00:00+00:00"},
        "wont::c": {"status": "wontfix", "resolved_at": "2026-01-11T00:00:00+00:00"},
        "false::d": {
            "status": "false_positive",
            "resolved_at": "2026-01-11T00:00:00+00:00",
        },
        "old::e": {"status": "fixed", "resolved_at": "2026-01-01T00:00:00+00:00"},
    }
    plan = {
        "execution_log": [
            {
                "timestamp": "2026-01-12T00:00:00+00:00",
                "action": "resolve",
                "issue_ids": ["log::f"],
                "detail": {"status": "fixed"},
            },
            {
                "timestamp": "2026-01-12T00:00:00+00:00",
                "action": "resolve",
                "issue_ids": ["skip::g"],
                "detail": {"status": "wontfix"},
            },
        ]
    }

    temporality = _temporality()(state, issues, plan)

    assert temporality["resolved_since_scan"] == 3
    assert temporality["rescan_recommended"] is True
    assert "Live estimate reflects 3 fixes" in (temporality["message"] or "")


def test_score_temporality_without_scan_boundary_counts_nothing():
    state = empty_state()
    state["last_scan"] = None
    issues = {
        "fixed::a": {"status": "fixed", "resolved_at": "2026-01-11T00:00:00+00:00"}
    }

    temporality = _temporality()(state, issues, None)

    assert temporality["measured_at"] is None
    assert temporality["resolved_since_scan"] == 0
    assert temporality["rescan_recommended"] is False
    assert temporality["message"] is None


def test_narrative_and_status_json_expose_score_temporality():
    state = empty_state()
    state["last_scan"] = "2026-01-10T12:00:00+00:00"
    state["scan_count"] = 1
    state["strict_score"] = 80.0
    state["overall_score"] = 80.0
    state["objective_score"] = 80.0
    state["verified_strict_score"] = 80.0
    state["work_items"] = {
        "fixed::a": {
            "id": "fixed::a",
            "status": "fixed",
            "resolved_at": "2026-01-11T00:00:00+00:00",
            "detector": "unused",
            "tier": 2,
        }
    }
    state["issues"] = state["work_items"]

    NarrativeContext, compute_narrative = _narrative()
    narrative = compute_narrative(state, NarrativeContext(command="status"))
    payload = _status_json_payload(state, {}, {}, [], [], {}, plan=None)

    assert narrative["score_temporality"]["resolved_since_scan"] == 1
    assert payload["score_temporality"]["resolved_since_scan"] == 1
    assert _status_envelope()["score_temporality"] is None


def test_status_temporality_agrees_with_narrative_under_scan_path_scope():
    NarrativeContext, compute_narrative = _narrative()
    state = empty_state()
    state["last_scan"] = "2026-01-10T12:00:00+00:00"
    state["scan_count"] = 1
    state["strict_score"] = 80.0
    state["overall_score"] = 80.0
    state["objective_score"] = 80.0
    state["verified_strict_score"] = 80.0
    state["scan_path"] = "src"
    state["work_items"] = {
        "fixed::in": {
            "id": "fixed::in",
            "status": "fixed",
            "resolved_at": "2026-01-11T00:00:00+00:00",
            "detector": "unused",
            "file": "src/a.py",
            "tier": 2,
        },
        "fixed::out": {
            "id": "fixed::out",
            "status": "fixed",
            "resolved_at": "2026-01-11T00:00:00+00:00",
            "detector": "unused",
            "file": "other/b.py",
            "tier": 2,
        },
    }
    state["issues"] = state["work_items"]

    narrative = compute_narrative(state, NarrativeContext(command="status"))
    payload = _status_json_payload(state, {}, {}, [], [], {}, plan=None)

    scoped = narrative["score_temporality"]["resolved_since_scan"]
    assert scoped == 1
    assert payload["score_temporality"]["resolved_since_scan"] == scoped


def test_scan_reopen_stamps_last_reopened_at():
    item_temporal, temporal_label = _temporal()
    from amussis.state import upsert_issues

    existing = {
        "det::a.py::fn": {
            "id": "det::a.py::fn",
            "detector": "det",
            "file": "a.py",
            "tier": 3,
            "confidence": "medium",
            "summary": "s",
            "detail": {},
            "status": "fixed",
            "note": None,
            "first_seen": "2025-01-01T00:00:00+00:00",
            "last_seen": "2025-01-01T00:00:00+00:00",
            "resolved_at": "2025-03-01T00:00:00+00:00",
            "reopen_count": 0,
        }
    }
    current = dict(existing["det::a.py::fn"], status="open", resolved_at=None)

    upsert_issues(existing, [current], [], "2025-06-01T00:00:00+00:00", lang="python")

    reopened = existing["det::a.py::fn"]
    assert reopened["last_reopened_at"] == "2025-06-01T00:00:00+00:00"
    assert temporal_label(item_temporal(reopened)).startswith("Reopened ×1")


def test_manual_reopen_stamps_last_reopened_at(monkeypatch):
    item_temporal, _label = _temporal()
    from amussis import state as state_mod
    from amussis.engine._state import resolution

    monkeypatch.setattr(resolution, "utc_now", lambda: "2026-03-01T12:00:00+00:00")
    state = state_mod.empty_state()
    issue = state_mod.make_issue(
        "unused", "src/example.py", "thing", tier=2, confidence="high", summary="thing"
    )
    issue["status"] = "fixed"
    state["work_items"][issue["id"]] = issue

    state_mod.resolve_issue_ids(state, [issue["id"]], "open")

    assert issue["last_reopened_at"] == "2026-03-01T12:00:00+00:00"
    assert item_temporal(issue)["provenance"] == "reopened"


@pytest.mark.parametrize("reopen_count", [0, 1, 2])
def test_temporal_label_never_claims_reopen_for_never_resolved(reopen_count):
    item_temporal, temporal_label = _temporal()
    label = temporal_label(item_temporal(_item(reopen_count=reopen_count)))
    if reopen_count:
        assert label.startswith("Reopened")
    else:
        assert "never resolved" in label
