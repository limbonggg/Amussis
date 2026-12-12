"""Invariant pins for the measurement-only scan lane.

Pins 1-2 describe what any scan already guarantees and are written to pass
on the unmodified tree: subjective scores and subjective work items stay
byte-stable across a scan, while the staleness markers on a mapped
dimension move by design. Pins 3-7 describe the ``--measure-only`` lane:
mechanical truth refreshes without lifecycle semantics.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.scan import workflow_reporting
from amussis.app.commands.scan.plan_reconcile import reconcile_plan_post_scan
from amussis.app.commands.scan.preflight import scan_queue_preflight
from amussis.app.commands.scan.workflow import ScanRuntime, merge_scan_results
from amussis.base.config import ConfigView
from amussis.base.exception_sets import UsageError
from amussis.engine._state.merge import merge_scan
from amussis.engine._state.progression import load_progression
from amussis.engine._plan.schema import empty_plan
from amussis.engine.plan_ops import current_lifecycle_phase
from amussis.state import empty_state


def _orphaned_issue(issue_id: str = "orphaned::mod.py::helper") -> dict:
    return {
        "id": issue_id,
        "detector": "orphaned",
        "file": "mod.py",
        "name": "helper",
        "summary": "orphaned helper",
        "status": "open",
        "tier": 3,
        "confidence": "high",
        "zone": "production",
    }


def _assessed_state() -> dict:
    state = empty_state()
    state["scan_count"] = 1
    state["last_scan"] = "2026-01-01T00:00:00Z"
    state["subjective_assessments"] = {
        "design_coherence": {
            "score": 80.0,
            "source": "review",
            "assessed_at": "2026-01-01T00:00:00Z",
        }
    }
    return state


def _subjective_work_item() -> dict:
    return {
        "id": "subjective::design_coherence",
        "detector": "subjective_review",
        "file": ".",
        "summary": "review design_coherence",
        "status": "open",
        "tier": 3,
    }


# --- Pin 1-2: invariants that already hold on any scan ---------------------


def test_normal_scan_keeps_subjective_scores_and_items_byte_stable() -> None:
    """Pin 1: scores + subjective work items byte-stable across a scan.

    The merge normalizes every work item it touches the first time it sees
    it, so the "before" snapshot is taken after one settle-in merge with an
    empty inventory: from there on, an unchanged subjective item must be
    byte-identical across a scan that only adds mechanical findings.
    """
    state = _assessed_state()
    state["work_items"] = {
        "subjective::design_coherence": _subjective_work_item()
    }
    merge_scan(state, [])
    before_assessments = copy.deepcopy(state["subjective_assessments"])
    before_subjective = copy.deepcopy(
        state["work_items"]["subjective::design_coherence"]
    )

    merge_scan(state, [_orphaned_issue()])

    after = state["subjective_assessments"]["design_coherence"]
    assert after["score"] == before_assessments["design_coherence"]["score"] == 80.0
    assert (
        state["work_items"]["subjective::design_coherence"] == before_subjective
    )
    # The mechanical finding itself landed: the scan measured.
    assert "orphaned::mod.py::helper" in state["work_items"]


def test_normal_scan_moves_staleness_markers_by_design() -> None:
    """Pin 2: needs_review_refresh/stale_since/refresh_reason mutate per the
    marks_dims_stale mapping (orphaned -> design_coherence)."""
    state = _assessed_state()
    assert "needs_review_refresh" not in state["subjective_assessments"][
        "design_coherence"
    ]

    merge_scan(state, [_orphaned_issue()])

    payload = state["subjective_assessments"]["design_coherence"]
    assert payload["needs_review_refresh"] is True
    assert payload["refresh_reason"] == "mechanical_issues_changed"
    assert payload["stale_since"]
    # ...and the score itself never moved.
    assert payload["score"] == 80.0


# --- Fixture helpers for the lane ------------------------------------------


class _FakeLang:
    name = "python"
    zone_map = None
    semantic_corrections = {}
    external_test_file_count = 0

    def __init__(self) -> None:
        self.detector_coverage: dict = {}
        self.coverage_warnings: list = []


def _measure_runtime(
    tmp_path: Path, state: dict, *, measure_only: bool | None = True
) -> ScanRuntime:
    """Build a scan runtime; ``measure_only=None`` omits the field entirely
    so the normal-scan control exercises the dataclass default."""
    kwargs: dict = {}
    if measure_only is not None:
        kwargs["measure_only"] = measure_only
    return ScanRuntime(
        args=argparse.Namespace(
            force_resolve=False,
            measure_only=bool(measure_only),
            force_rescan=False,
        ),
        state_path=tmp_path / "state.json",
        state=state,
        path=tmp_path,
        config={},
        settings=ConfigView.from_mapping(),
        lang=_FakeLang(),
        lang_label="python",
        profile="full",
        effective_include_slow=False,
        zone_overrides=None,
        **kwargs,
    )


def _stub_merge_io(monkeypatch, runtime: ScanRuntime) -> None:
    monkeypatch.setattr(
        workflow_reporting,
        "mutate_state",
        lambda fn, path=None, **kwargs: fn(runtime.state),
    )
    monkeypatch.setattr(
        workflow_reporting, "save_state", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(workflow_reporting, "get_exclusions", lambda: ())
    monkeypatch.setattr(
        workflow_reporting, "get_project_root", lambda: tmp_root(runtime)
    )
    monkeypatch.setattr(workflow_reporting, "rel", lambda p: ".")


def tmp_root(runtime: ScanRuntime) -> Path:
    return runtime.path


def _write_plan(tmp_path: Path, plan: dict) -> Path:
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    return plan_path


def _read_plan(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))


def _progression_events(progression_file: Path) -> list[dict]:
    # Progression resolves its path from the project root, not the state
    # path, so the fixture points it at the temp tree explicitly.
    return load_progression(progression_file)


# --- Pin 5: provisional expiry does not run in the lane ---------------------


def test_measure_only_skips_provisional_expiry(tmp_path, monkeypatch) -> None:
    state = _assessed_state()
    state["subjective_assessments"]["design_coherence"] = {
        "score": 90.0,
        "source": "manual_override",
        "assessed_at": "2026-01-01T00:00:00Z",
        "provisional_override": True,
        # scan_count is 1, so this provisional is due on the next scan.
        "provisional_until_scan": 2,
    }
    _write_plan(tmp_path, empty_plan())
    runtime = _measure_runtime(tmp_path, state)
    _stub_merge_io(monkeypatch, runtime)
    monkeypatch.setattr(
        workflow_reporting, "_reconcile_plan_post_scan", lambda rt: None
    )

    merge_scan_results(runtime, [], {}, None)

    payload = runtime.state["subjective_assessments"]["design_coherence"]
    assert payload["score"] == 90.0
    assert payload.get("provisional_until_scan") == 2
    assert runtime.expired_provisional_keys == []


def test_normal_scan_expires_provisional_overrides(tmp_path, monkeypatch) -> None:
    """Control for pin 5: the same fixture expires on a normal scan."""
    state = _assessed_state()
    state["subjective_assessments"]["design_coherence"] = {
        "score": 90.0,
        "source": "manual_override",
        "assessed_at": "2026-01-01T00:00:00Z",
        "provisional_override": True,
        "provisional_until_scan": 2,
    }
    _write_plan(tmp_path, empty_plan())
    runtime = _measure_runtime(tmp_path, state, measure_only=None)
    _stub_merge_io(monkeypatch, runtime)
    monkeypatch.setattr(
        workflow_reporting, "_reconcile_plan_post_scan", lambda rt: None
    )

    merge_scan_results(runtime, [], {}, None)

    payload = runtime.state["subjective_assessments"]["design_coherence"]
    assert payload["score"] == 0.0
    assert runtime.expired_provisional_keys == ["design_coherence"]


# --- Pin 3+7: plan_start_scores survive; lifecycle ticks skipped ------------


def _plan_with_start_scores() -> dict:
    plan = empty_plan()
    plan["plan_start_scores"] = {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }
    plan["queue_order"] = ["orphaned::mod.py::helper"]
    return plan


def test_measure_only_never_consumes_plan_start_scores(
    tmp_path, monkeypatch
) -> None:
    """Pin 3: plan_start_scores byte-identical after a lane scan."""
    plan = _plan_with_start_scores()
    _write_plan(tmp_path, plan)
    state = _assessed_state()
    state["strict_score"] = 85.0
    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        measure_only=True,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert saved["plan_start_scores"] == {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }


def test_normal_scan_seeds_plan_start_scores_when_absent(
    tmp_path, monkeypatch
) -> None:
    """Control for pin 3: a normal reconcile seeds an absent baseline."""
    plan = empty_plan()
    plan["queue_order"] = ["orphaned::mod.py::helper"]
    _write_plan(tmp_path, plan)
    state = _assessed_state()
    state["strict_score"] = 85.0
    state["overall_score"] = 90.0
    state["objective_score"] = 88.0
    state["verified_strict_score"] = 80.0
    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        measure_only=False,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert saved["plan_start_scores"]["strict"] == 85.0


def test_measure_only_reconcile_leaves_baseline_and_logs_alone(
    tmp_path, monkeypatch
) -> None:
    """Pin 7: with an absent baseline the lane does not seed one either —
    seeding is a lifecycle tick, not measurement."""
    plan = empty_plan()
    plan["queue_order"] = ["orphaned::mod.py::helper"]
    _write_plan(tmp_path, plan)
    state = _assessed_state()
    state["strict_score"] = 85.0
    state["overall_score"] = 90.0
    state["objective_score"] = 88.0
    state["verified_strict_score"] = 80.0
    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        measure_only=True,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert saved["plan_start_scores"] == {}
    actions = [e.get("action") for e in saved.get("execution_log", [])]
    assert "seed_start_scores" not in actions
    assert "clear_start_scores" not in actions
    assert "complete_postflight_scan" not in actions


# --- Pin 4: no lifecycle progression ----------------------------------------


def test_measure_only_emits_no_postflight_and_phase_unchanged(
    tmp_path, monkeypatch
) -> None:
    plan = empty_plan()
    plan["plan_start_scores"] = {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }
    plan["queue_order"] = []
    phase_before = current_lifecycle_phase(plan)
    _write_plan(tmp_path, plan)
    state = _assessed_state()
    runtime = _measure_runtime(tmp_path, state)
    _stub_merge_io(monkeypatch, runtime)
    progression_file = tmp_path / "progression.jsonl"
    monkeypatch.setattr(
        "amussis.engine._state.progression_io.progression_path",
        lambda: progression_file,
    )

    merge_scan_results(runtime, [_orphaned_issue()], {"orphaned": 5}, None)

    saved = _read_plan(tmp_path)
    assert current_lifecycle_phase(saved) == phase_before
    assert saved["plan_start_scores"]["strict"] == 70.0
    events = [e.get("event_type") for e in _progression_events(progression_file)]
    assert "postflight_scan_completed" not in events
    assert "plan_checkpoint" not in events
    # Mechanical truth still refreshed.
    assert "orphaned::mod.py::helper" in runtime.state["work_items"]
    # The lane is recorded as a measurement, not a full scan.
    assert events.count("measure_only_scan_completed") == 1
    assert "scan_complete" not in events


# --- Pin 6: structural reconciliation still runs ----------------------------


def test_measure_only_still_runs_structural_reconciliation(
    tmp_path, monkeypatch
) -> None:
    """A mechanical id the queue references but state no longer knows is
    superseded by structural reconciliation in the lane."""
    plan = empty_plan()
    plan["queue_order"] = ["orphaned::mod.py::gone"]
    plan["plan_start_scores"] = {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }
    _write_plan(tmp_path, plan)
    state = _assessed_state()
    # State no longer contains the queued mechanical id.
    state["work_items"] = {}
    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        measure_only=True,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert "orphaned::mod.py::gone" not in saved["queue_order"]
    superseded = saved.get("superseded") or saved.get("queue_order") or []
    assert "orphaned::mod.py::gone" in json.dumps(saved)


# --- Gate + flag contract ----------------------------------------------------


def test_measure_only_preflight_exempts_mid_cycle_queue(
    tmp_path, monkeypatch
) -> None:
    """Preflight: the explicit lane flag passes with a live cycle."""
    plan = _plan_with_start_scores()
    _write_plan(tmp_path, plan)
    args = SimpleNamespace(
        profile=None,
        force_rescan=False,
        measure_only=True,
        state=None,
        lang="python",
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.preflight.resolve_plan_load_status",
        lambda: SimpleNamespace(plan=plan, degraded=False, error_kind=None),
    )
    assert scan_queue_preflight(args) is None


def test_measure_only_conflicts_with_force_rescan(tmp_path) -> None:
    """The two lanes contradict: usage error before anything writes."""
    from amussis.app.commands.scan.cmd import _validate_scan_target

    args = SimpleNamespace(
        measure_only=True,
        force_rescan=True,
        path=str(tmp_path),
        lang=None,
        lang_opt=None,
        by_language=False,
        state=None,
    )
    with pytest.raises(UsageError) as exc_info:
        _validate_scan_target(args)
    assert exc_info.value.exit_code == 2
    assert "--measure-only" in str(exc_info.value)


def test_measure_only_conflicts_with_reset_subjective(tmp_path) -> None:
    """Pin (sentinel): the reset flag would zero subjective scores, which
    the measurement lane promises never to touch — refuse before preflight."""
    from amussis.app.commands.scan.cmd import _validate_scan_target

    args = SimpleNamespace(
        measure_only=True,
        reset_subjective=True,
        force_rescan=False,
        path=str(tmp_path),
        lang=None,
        lang_opt=None,
        by_language=False,
        state=None,
    )
    with pytest.raises(UsageError) as exc_info:
        _validate_scan_target(args)
    assert exc_info.value.exit_code == 2
    assert "--reset-subjective" in str(exc_info.value)


def test_measure_only_without_flag_still_blocks() -> None:
    """No flag, no exemption: the gate verdict is unchanged."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown
    from unittest.mock import patch

    args = SimpleNamespace(
        profile=None, force_rescan=False, measure_only=False, state=None, lang="python"
    )
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": []}
    breakdown = QueueBreakdown(queue_total=3, workflow=0)
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=SimpleNamespace(plan=plan, degraded=False, error_kind=None),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
        patch(
            "amussis.app.commands.scan.preflight.plan_aware_queue_breakdown",
            return_value=breakdown,
        ),
        patch(
            "amussis.app.commands.scan.preflight._only_stale_canonical_requests_remaining",
            return_value=False,
        ),
        patch(
            "amussis.app.commands.scan.preflight.live_planned_queue_empty",
            return_value=False,
        ),
        patch(
            "amussis.app.commands.scan.preflight.queue_context",
            return_value=SimpleNamespace(
                snapshot=SimpleNamespace(execution_items=[1, 2, 3])
            ),
        ),
    ):
        mock_state_mod.load_state.return_value = {"issues": {}, "scan_count": 3}
        with pytest.raises(Exception) as exc_info:
            scan_queue_preflight(args)
    assert "remaining in your queue" in str(exc_info.value)


# --- Scan metadata: the lane is recorded, last full scan preserved ----------


def test_measure_only_preserves_last_full_scan_and_records_lane() -> None:
    from amussis.engine._state.merge_history import _record_scan_metadata

    state = _assessed_state()
    state["scan_metadata"] = {"source": "scan"}
    before_full = state["last_scan"]

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )

    assert state["last_scan"] == before_full
    assert state["scan_metadata"]["last_measurement_scan"] == "2026-02-01T00:00:00Z"
    assert state["scan_count"] == 2
    assert state["scan_metadata"]["measure_only_scans_since_baseline"] == 1


def test_full_scan_clears_measurement_freshness() -> None:
    from amussis.engine._state.merge_history import _record_scan_metadata

    state = _assessed_state()
    state["scan_metadata"] = {
        "source": "scan",
        "last_measurement_scan": "2026-02-01T00:00:00Z",
    }

    _record_scan_metadata(
        state,
        "2026-03-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=False,
    )

    assert state["last_scan"] == "2026-03-01T00:00:00Z"
    assert "last_measurement_scan" not in state["scan_metadata"]
    assert "measure_only_scans_since_baseline" not in state["scan_metadata"]


def test_scan_history_marks_measure_only_rows() -> None:
    from amussis.engine._state.merge_history import _append_scan_history

    state = _assessed_state()
    _append_scan_history(
        state,
        now="2026-02-01T00:00:00Z",
        lang="python",
        new_count=1,
        auto_resolved=0,
        ignored_count=0,
        raw_issues=1,
        suppressed_pct=0.0,
        ignore_pattern_count=0,
        measure_only=True,
    )
    entry = state["scan_history"][-1]
    assert entry.get("measure_only") is True


def test_scan_history_row_without_lane_omits_measure_only() -> None:
    from amussis.engine._state.merge_history import _append_scan_history

    state = _assessed_state()
    _append_scan_history(
        state,
        now="2026-03-01T00:00:00Z",
        lang="python",
        new_count=0,
        auto_resolved=0,
        ignored_count=0,
        raw_issues=0,
        suppressed_pct=0.0,
        ignore_pattern_count=0,
    )
    entry = state["scan_history"][-1]
    assert "measure_only" not in entry


# --- Architect pin: metadata survives the persistence round-trip -------------


def test_measurement_metadata_survives_save_load_round_trip(
    tmp_path, monkeypatch
) -> None:
    """Pin: last_measurement_scan + counter survive ensure/load byte-identical.

    The schema normalizer rebuilds ``scan_metadata`` from scratch on every
    load; a field it does not carry is dropped on the first round-trip.
    """
    from amussis.engine._state.merge_history import _record_scan_metadata
    from amussis.state import ensure_state_defaults

    state = _assessed_state()
    state["scan_metadata"] = {"source": "scan"}
    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    before = dict(state["scan_metadata"])

    # Simulate a save/load round-trip through the normalizer.
    reloaded = json.loads(json.dumps(state))
    ensure_state_defaults(reloaded)

    assert reloaded["scan_metadata"]["last_measurement_scan"] == before[
        "last_measurement_scan"
    ]
    assert (
        reloaded["scan_metadata"]["measure_only_scans_since_baseline"]
        == before["measure_only_scans_since_baseline"]
        == 1
    )
    assert reloaded["scan_metadata"]["source"] == "scan"


# --- Architect pin: measurement never unblocks the scan gate -----------------


def test_measurement_scan_does_not_unblock_scan_gate() -> None:
    """Pin: scan_gate_status is identical before/after a measurement scan.

    ``scan_count`` advances on every scan (cadence consumers key off it),
    so the gate folds measurement scans back out via the recorded counter.
    """
    from amussis.engine._plan.operations.workflow_resolution import (
        scan_gate_status,
    )
    from amussis.engine._state.merge_history import _record_scan_metadata

    plan: dict = {"scan_count_at_plan_start": 1}
    state = _assessed_state()
    state["scan_count"] = 1
    state["scan_metadata"] = {"source": "scan"}

    from amussis.engine._plan.operations.workflow_resolution import (
        lifecycle_scan_count,
    )

    before = scan_gate_status(plan, lifecycle_scan_count(state))
    assert before == (False, 1, 1)

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    assert state["scan_count"] == 2

    after = scan_gate_status(plan, lifecycle_scan_count(state))
    assert after == before


def test_full_scan_after_measurements_unblocks_gate_once() -> None:
    """Control: the next full scan is the cycle's post-plan scan, exactly once."""
    from amussis.engine._plan.operations.workflow_resolution import (
        scan_gate_status,
    )
    from amussis.engine._plan.operations.workflow_resolution import (
        lifecycle_scan_count,
    )
    from amussis.engine._state.merge_history import _record_scan_metadata

    plan: dict = {"scan_count_at_plan_start": 1}
    state = _assessed_state()
    state["scan_count"] = 1
    state["scan_metadata"] = {"source": "scan"}

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    _record_scan_metadata(
        state,
        "2026-03-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=False,
    )

    status = scan_gate_status(plan, lifecycle_scan_count(state))
    # Raw count is 3 (baseline 1 + measurement + full). The full scan
    # cleared the measurement counter, so the folded current is the raw
    # 3 against the raw baseline 1: exactly one full scan past the
    # baseline, reported in raw-count terms.
    assert status == (True, 1, 3)


def test_postflight_marker_stays_current_across_measurement(
    tmp_path, monkeypatch
) -> None:
    """Pin (sentinel leak 2): a measurement increment must not make the
    postflight marker read as stale in ``_subjective_review_current_for_cycle``."""
    from amussis.engine._plan.sync.workflow import (
        _subjective_review_current_for_cycle,
    )
    from amussis.engine._state.merge_history import _record_scan_metadata

    state = _assessed_state()
    state["scan_count"] = 5
    state["scan_metadata"] = {"source": "scan"}
    plan = empty_plan()
    plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "subjective_review_completed_at_scan_count": 999,
    }

    before = _subjective_review_current_for_cycle(plan, state, policy=None)

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    assert state["scan_count"] == 6

    after = _subjective_review_current_for_cycle(plan, state, policy=None)
    assert after == before


def test_marker_stamped_after_measurement_reads_current() -> None:
    """Pin (review a): a marker stamped folded after a measurement must
    read current at every folded reader — writers and readers agree."""
    from amussis.engine._plan.sync.workflow import (
        _subjective_review_current_for_cycle,
    )
    from amussis.engine._state.merge_history import _record_scan_metadata
    from amussis.engine.plan_ops import (
        lifecycle_scan_count,
        mark_postflight_scan_completed,
        subjective_review_completed_for_scan,
    )

    state = _assessed_state()
    state["scan_count"] = 5
    state["scan_metadata"] = {"source": "scan"}
    plan = empty_plan()
    plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "subjective_review_completed_at_scan_count": 999,
    }

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    assert state["scan_count"] == 6

    # Writer stamps the folded count (lifecycle_scan_count), as the
    # completion/import/scan writers now do. The marker already holds 5
    # (the folded count), so the stamp is a no-op returning False — the
    # point is the value it holds, which the folded reader accepts.
    assert lifecycle_scan_count(state) == 5
    mark_postflight_scan_completed(plan, scan_count=lifecycle_scan_count(state))
    assert plan["refresh_state"]["postflight_scan_completed_at_scan_count"] == 5
    assert subjective_review_completed_for_scan(plan, scan_count=lifecycle_scan_count(state)) is False
    # The folded reader still sees the postflight marker as current.
    assert _subjective_review_current_for_cycle(plan, state, policy=None) is True


def test_measurement_does_not_resurface_skips() -> None:
    """Pin: a skip one scan short of its threshold stays skipped across a
    measurement scan; the next full scan resurfaces it."""
    from amussis.engine._plan.operations.skip import resurface_stale_skips
    from amussis.engine._plan.schema import empty_plan as _empty_plan
    from amussis.engine._state.merge_history import _record_scan_metadata

    plan = _empty_plan()
    plan["skipped"] = {
        "orphaned::mod.py::helper": {
            "issue_id": "orphaned::mod.py::helper",
            "kind": "temporary",
            "skipped_at_scan": 4,
            "review_after": 2,
        }
    }
    state = _assessed_state()
    state["scan_count"] = 5
    state["scan_metadata"] = {"source": "scan"}

    _record_scan_metadata(
        state,
        "2026-02-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=True,
    )
    metadata = state["scan_metadata"]
    folded = max(
        0,
        int(state["scan_count"] or 0)
        - int(metadata.get("measure_only_scans_since_baseline") or 0),
    )
    assert resurface_stale_skips(plan, folded) == []
    assert "orphaned::mod.py::helper" in plan["skipped"]

    _record_scan_metadata(
        state,
        "2026-03-01T00:00:00Z",
        lang="python",
        include_slow=True,
        scan_path=".",
        measure_only=False,
    )
    assert resurface_stale_skips(plan, int(state["scan_count"] or 0)) == [
        "orphaned::mod.py::helper"
    ]


def test_prepare_scan_runtime_refuses_measure_only_force_rescan_for_library_callers() -> None:
    """Belt-and-brace pin: the runtime refuses the contradiction, not only the CLI.

    A library caller bypassing cmd_scan must not combine --measure-only with
    --force-rescan: the measurement lane exists precisely so the cycle reset
    cannot fire, and an unguarded runtime would reach it.
    """
    import argparse

    import pytest

    from amussis.app.commands.scan.workflow import prepare_scan_runtime

    args = argparse.Namespace(
        path=".",
        measure_only=True,
        force_rescan=True,
        reset_subjective=False,
    )
    from amussis.base.exception_sets import UsageError

    with pytest.raises(UsageError):
        prepare_scan_runtime(args)


def test_engine_reconcile_never_resets_cycle_under_measure_only(
    tmp_path, monkeypatch
) -> None:
    """Engine-level guard: both flags in, no synthetic reset out.

    Defense in depth below the runtime refusal — the reconciliation body
    itself treats force_rescan as inert while measure_only is set. A
    synthetic queue item must survive the contradictory scan.
    """
    plan = empty_plan()
    plan["queue_order"] = ["workflow::run-scan", "orphaned::mod.py::helper"]
    _write_plan(tmp_path, plan)
    runtime = SimpleNamespace(
        state=_assessed_state(),
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=True,
        measure_only=True,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert "workflow::run-scan" in saved["queue_order"], (
        "synthetic items must survive a contradictory measurement scan — "
        "the force-rescan cycle reset is inert in the lane"
    )


def test_force_rescan_without_measure_only_resets_synthetic_items(
    tmp_path, monkeypatch
) -> None:
    """Control: the same contradiction absent measure_only resets as designed."""
    plan = empty_plan()
    plan["queue_order"] = ["workflow::run-scan", "orphaned::mod.py::helper"]
    _write_plan(tmp_path, plan)
    runtime = SimpleNamespace(
        state=_assessed_state(),
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=True,
        measure_only=False,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.plan_reconcile.append_progression_event",
        lambda *a, **k: None,
    )

    reconcile_plan_post_scan(runtime)

    saved = _read_plan(tmp_path)
    assert "workflow::run-scan" not in saved["queue_order"]


def test_measurement_history_row_refreshes_after_reconciliation() -> None:
    """F2 pin: post-reconciliation refresh must reach measurement rows.

    Measurement rows carry the measurement timestamp while ``last_scan``
    stays frozen at the previous full scan; a matcher keyed only on
    ``last_scan`` silently no-ops and the row keeps pre-reconciliation
    snapshots.
    """
    from amussis.engine._state.merge_history import refresh_scan_history_scores

    state: dict = {
        "last_scan": "2026-01-01T00:00:00Z",
        "scan_metadata": {
            "source": "scan",
            "last_measurement_scan": "2026-02-01T00:00:00Z",
        },
        "scan_history": [
            {
                "timestamp": "2026-02-01T00:00:00Z",
                "lang": "python",
                "overall_score": 50.0,
                "objective_score": 60.0,
                "measure_only": True,
            }
        ],
        "overall_score": 75.0,
        "objective_score": 80.0,
        "dimension_scores": {},
        "scan_count": 3,
    }
    refresh_scan_history_scores(state)
    row = state["scan_history"][-1]
    assert row["objective_score"] == 80.0, (
        "measurement row must refresh post-reconciliation, "
        f"got stale {row['objective_score']}"
    )


def test_first_scan_measure_only_still_refreshes_history() -> None:
    """Edge pin: no full scan has ever run — ``last_scan`` is absent.

    The refresh must still reach the measurement row, or the very first
    measurement scan of a project can never update its snapshot.
    """
    from amussis.engine._state.merge_history import refresh_scan_history_scores

    state: dict = {
        "scan_metadata": {
            "source": "scan",
            "last_measurement_scan": "2026-02-01T00:00:00Z",
        },
        "scan_history": [
            {
                "timestamp": "2026-02-01T00:00:00Z",
                "lang": "python",
                "objective_score": 60.0,
                "measure_only": True,
            }
        ],
        "objective_score": 81.0,
        "overall_score": 76.0,
        "dimension_scores": {},
        "scan_count": 1,
    }
    refresh_scan_history_scores(state)
    assert state["scan_history"][-1]["objective_score"] == 81.0
