"""Tests for scan queue preflight guard (queue-cycle gating)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.scan.preflight import scan_queue_preflight
from amussis.base.config import ConfigView
from amussis.base.exception_sets import (
    CommandError,
    ScanQueueBlockedError,
    UsageError,
)


def _plan_status(plan=None, *, degraded=False, error_kind=None):
    return SimpleNamespace(plan=plan, degraded=degraded, error_kind=error_kind)


def test_ci_profile_always_passes():
    """CI profile bypasses the gate entirely."""
    args = SimpleNamespace(profile="ci", force_rescan=False)
    assert scan_queue_preflight(args) is None


def test_ci_profile_still_requires_force_rescan_attestation():
    """`--profile ci` skips the GATE, never the attestation.

    The force-rescan reconciliation is queue-destructive and runs regardless of
    profile, so a CI invocation is not a licence to skip the operator's
    acknowledgement (README: the attestation is mandatory).
    """
    args = SimpleNamespace(profile="ci", force_rescan=True, attest=None)
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2


def test_ci_profile_force_rescan_with_attest_passes():
    """A valid attestation still bypasses and logs under the CI profile."""
    args = SimpleNamespace(
        profile="ci",
        force_rescan=True,
        attest="I understand this is not the intended workflow",
    )
    with patch(
        "amussis.app.commands.scan.preflight._log_preflight"
    ) as mock_log:
        assert scan_queue_preflight(args) is None
    mock_log.assert_called_once_with(
        None, "bypassed", "force-rescan with attestation", 0
    )


def test_no_plan_file_passes():
    """When no plan exists, scan is allowed."""
    args = SimpleNamespace(profile=None, force_rescan=False)
    with patch(
        "amussis.app.commands.scan.preflight.resolve_plan_load_status",
        return_value=_plan_status(),
    ):
        assert scan_queue_preflight(args) is None


def test_plan_without_start_scores_passes():
    """Plan without plan_start_scores means no active cycle."""
    args = SimpleNamespace(profile=None, force_rescan=False)
    with patch(
        "amussis.app.commands.scan.preflight.resolve_plan_load_status",
        return_value=_plan_status({}),
    ):
        assert scan_queue_preflight(args) is None


def test_queue_clear_allows_scan():
    """When queue has zero remaining items, scan proceeds."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}}
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
        patch(
            "amussis.app.commands.scan.preflight.plan_aware_queue_breakdown",
            return_value=QueueBreakdown(queue_total=0, workflow=0),
        ),
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        assert scan_queue_preflight(args) is None


def test_queue_drained_with_non_scan_lifecycle_allows_scan():
    """When queue is fully drained but lifecycle phase hasn't advanced to scan,
    scan should still be allowed. Regression test for #441."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}}
    breakdown = QueueBreakdown(queue_total=0, workflow=0, lifecycle_phase="review")
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        assert scan_queue_preflight(args) is None


def test_queue_remaining_blocks_scan():
    """When queue has remaining items, scan is blocked with CommandError."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": ["issue-1", "issue-2"]}
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
        patch(
            "amussis.app.commands.scan.preflight.plan_aware_queue_breakdown",
            return_value=QueueBreakdown(queue_total=5, workflow=0),
        ),
        pytest.raises(CommandError) as exc_info,
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        scan_queue_preflight(args)
    assert "remaining in your queue" in str(exc_info.value)


def test_queue_with_only_subjective_items_blocks_scan():
    """Subjective review work is remaining work, not an empty queue.

    The scan-side defects this pin originally guarded (ID regeneration,
    ``plan_start_scores`` loss) were fixed independently by merge
    precedence; what remains protected is cycle churn: a plain rescan
    mid-review restarts the review cycle instead of letting the
    operator finish it. The single exception is the provisional-expiry
    scan — stale-only queues with a pending expiry (see
    ``test_stale_canonical_requests_clear_when_provisional_expiry_pending``).
    Unassessed/initial reviews never clear.
    """
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": ["subjective::dim1", "subjective::dim2"]}
    breakdown = QueueBreakdown(queue_total=20, subjective=20, workflow=0)
    assert breakdown.objective_actionable == 0
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        with pytest.raises(ScanQueueBlockedError) as exc_info:
            scan_queue_preflight(args)
    assert exc_info.value.exit_code == 3


def _preflight_with_canonical_queue(items, assessments, scan_count=5):
    """Run preflight against a canonical-only queue shape."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": []}
    breakdown = QueueBreakdown(queue_total=len(items), subjective=len(items), workflow=0)
    state = {
        "issues": {},
        "scan_count": scan_count,
        "subjective_assessments": assessments,
    }
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
            "amussis.app.commands.scan.preflight.build_execution_queue",
            return_value={"items": items},
        ),
        patch("amussis.app.commands.scan.preflight._log_preflight"),
    ):
        mock_state_mod.load_state.return_value = state
        return scan_queue_preflight(args)


def test_stale_canonical_requests_clear_when_provisional_expiry_pending() -> None:
    """The expiry scan must pass: stale-only queue + pending provisional."""
    stale_item = {
        "id": "subjective_review::.::naming_quality",
        "detector": "subjective_review",
        "kind": "issue",
        "detail": {"dimension": "naming_quality", "reason": "stale"},
    }
    pending = {
        "naming_quality": {"provisional_override": True, "provisional_until_scan": 6}
    }
    assert _preflight_with_canonical_queue([stale_item], pending) is None


def test_unassessed_canonical_requests_block_even_with_expiry_pending() -> None:
    """Initial reviews never clear the gate, expiry pending or not."""
    initial_item = {
        "id": "subjective_review::.::naming_quality",
        "detector": "subjective_review",
        "kind": "issue",
        "initial_review": True,
        "detail": {"dimension": "naming_quality", "reason": "unassessed"},
    }
    pending = {
        "naming_quality": {"provisional_override": True, "provisional_until_scan": 6}
    }
    with pytest.raises(ScanQueueBlockedError):
        _preflight_with_canonical_queue([initial_item], pending)

    stale_item = {
        "id": "subjective_review::.::naming_quality",
        "detector": "subjective_review",
        "kind": "issue",
        "detail": {"dimension": "naming_quality", "reason": "stale"},
    }
    future = {
        "naming_quality": {"provisional_override": True, "provisional_until_scan": 9}
    }
    with pytest.raises(ScanQueueBlockedError):
        _preflight_with_canonical_queue([stale_item], future)


def test_queue_with_only_workflow_items_blocks_scan():
    """A pending workflow step is a cycle step the user has not done.

    ``workflow::communicate-score`` is synthetic, so the live-planned-queue
    hatch used to allow the scan even though the cycle explicitly ordered the
    step first.  The user drains it through ``amussis next``; bypassing it
    with a scan is what ``--force-rescan --attest`` exists for.
    """
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": ["workflow::communicate-score"]}
    breakdown = QueueBreakdown(queue_total=1, workflow=1)
    assert breakdown.objective_actionable == 0
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
            "amussis.app.commands.scan.preflight._only_run_scan_workflow_remaining",
            return_value=False,
        ),
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        with pytest.raises(ScanQueueBlockedError) as exc_info:
            scan_queue_preflight(args)
    assert exc_info.value.exit_code == 3


def test_queue_with_only_run_scan_workflow_allows_scan():
    """The synthetic workflow::run-scan item must not block scan execution."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}}
    breakdown = QueueBreakdown(queue_total=1, workflow=1)
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
            "amussis.app.commands.scan.preflight._only_run_scan_workflow_remaining",
            return_value=True,
        ),
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        assert scan_queue_preflight(args) is None


def test_scan_preflight_uses_configured_target_for_queue_context():
    """Scan evaluates assessments at the same configured target as ``next``.

    Using the library default of 95 instead of a project's target of 85 creates
    artificial assessment work for dimensions scoring 88-94, so ``next`` says
    to scan while scan preflight refuses.
    """
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {
        "plan_start_scores": {"strict": 85.0},
        "queue_order": [
            "strategy::test-health-recovery",
            "stale_wontfix::src/example.py::old-finding",
            "subjective::contract_coherence",
        ],
    }
    default_target_breakdown = QueueBreakdown(
        queue_total=4,
        subjective=4,
        workflow=0,
        lifecycle_phase="assessment",
    )
    configured_target_breakdown = QueueBreakdown(queue_total=0, lifecycle_phase="scan")
    configured_context = SimpleNamespace(
        target_strict=85.0,
        snapshot=SimpleNamespace(execution_items=()),
    )
    config = {"target_strict_score": 85.0}

    def breakdown_for_context(_state, _plan, *, context=None):
        return configured_target_breakdown if context is configured_context else default_target_breakdown

    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
        patch(
            "amussis.app.commands.scan.preflight.plan_aware_queue_breakdown",
            side_effect=breakdown_for_context,
        ),
        patch(
            "amussis.app.commands.scan.preflight.load_config",
            return_value=config,
        ),
        patch(
            "amussis.app.commands.scan.preflight.queue_context",
            return_value=configured_context,
        ) as mock_context,
    ):
        state = {"issues": {}}
        mock_state_mod.load_state.return_value = state
        assert scan_queue_preflight(args) is None
    mock_context.assert_called_once_with(
        state, config=ConfigView.from_mapping(config), plan=plan
    )


def test_force_rescan_without_attest_exits():
    """--force-rescan without proper attestation is rejected as bad input."""
    args = SimpleNamespace(profile=None, force_rescan=True, attest=None)
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2


def test_force_rescan_with_wrong_attest_exits():
    """--force-rescan with wrong attestation text is rejected as bad input."""
    args = SimpleNamespace(profile=None, force_rescan=True, attest="wrong text")
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2


def test_force_rescan_with_valid_attest_passes(capsys):
    """--force-rescan with correct attestation bypasses the gate without modifying plan."""
    args = SimpleNamespace(
        profile=None,
        force_rescan=True,
        attest="I understand this is not the intended workflow",
    )
    assert scan_queue_preflight(args) is None
    out = capsys.readouterr().out
    assert "Queue reconciliation still runs." in out
    assert "will be skipped" not in out


def test_force_rescan_tolerates_missing_plan():
    """--force-rescan with valid attestation works even if no plan file exists."""
    args = SimpleNamespace(
        profile=None,
        force_rescan=True,
        attest="I understand this is not the intended workflow",
    )
    with patch(
        "amussis.app.commands.scan.preflight.resolve_plan_load_status",
        return_value=_plan_status(),
    ):
        assert scan_queue_preflight(args) is None


_PREFLIGHT_MATRIX = [
    ("run-scan-only", ["workflow::run-scan"], False),
    ("run-scan-plus-stale", ["workflow::run-scan", "unused::src/gone.py::Y"], False),
    ("checkpoint-only", ["workflow::score-checkpoint"], True),
    ("checkpoint-plus-stale", ["workflow::score-checkpoint", "unused::src/gone.py::Y"], True),
    ("import-scores-only", ["workflow::import-scores"], True),
    ("empty-order", [], True),
]

@pytest.mark.parametrize(
    ("shape", "queue_order", "blocked"),
    _PREFLIGHT_MATRIX,
    ids=[row[0] for row in _PREFLIGHT_MATRIX],
)
def test_scan_gate_verdict_per_plan_shape(shape, queue_order, blocked):
    """The scan gate must not move when the mode table does."""
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["scan_path"] = "."
    for i in range(3):
        issue_id = f"unused::src/m{i}.py::X"
        state["work_items"][issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "unused",
            "file": f"src/m{i}.py",
            "summary": "unused symbol",
        }
    plan = {
        "plan_start_scores": {"strict": 75.0},
        "skipped": {},
        "refresh_state": {"lifecycle_phase": "plan"},
        "queue_order": queue_order,
    }
    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
        patch(
            "amussis.app.commands.scan.preflight.build_execution_queue",
            return_value={"items": []},
        ),
    ):
        mock_state_mod.load_state.return_value = state
        if blocked:
            with pytest.raises(CommandError) as exc_info:
                scan_queue_preflight(args)
            assert "remaining in your queue" in str(exc_info.value)
        else:
            assert scan_queue_preflight(args) is None


def test_initial_review_with_open_work_blocks_scan():
    """``review_initial`` is a live cycle with the largest queue, not a free pass.

    ``score_display_mode`` is shared with the gate, so returning LIVE for this
    phase (meaning "queue clear, scan allowed") let a second scan run right
    after the first: it regenerates issue IDs, re-clusters the queue, clears
    ``plan_start_scores`` and prints "Queue cycle complete!" while the whole
    backlog is still open.  Measured: BLOCKED where LIVE had been allowed.
    """
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["scan_path"] = "."
    for i in range(11):
        issue_id = f"unused::src/t{i}.py::X"
        state["work_items"][issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "unused",
            "file": f"src/t{i}.py",
            "summary": "unused symbol",
        }
    state["dimension_scores"] = {
        name: {
            "score": 0.0,
            "strict": 0.0,
            "failing": 0,
            "tier": 4,
            "detectors": {"subjective_assessment": {"placeholder": True}},
        }
        for name in ("design_coherence", "error_handling")
    }
    plan = {
        "plan_start_scores": {"strict": 75.0},
        "skipped": {},
        "queue_order": ["unused::src/t0.py::X", "subjective::design_coherence"],
    }
    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
        ),
        patch("amussis.app.commands.scan.preflight.state_mod") as mock_state_mod,
    ):
        mock_state_mod.load_state.return_value = state
        with pytest.raises(CommandError) as exc_info:
            scan_queue_preflight(args)
    assert "remaining in your queue" in str(exc_info.value)


def test_snapshot_probe_failure_blocks_instead_of_allowing(caplog):
    """A snapshot that cannot be probed is reduced coverage, not an allow.

    The pre-B110-fix ``except Exception: pass`` produced the same verdict
    silently; the fix must keep the conservative blocked outcome while
    recording the degradation.
    """
    import logging

    from amussis.app.commands.helpers.queue_progress import (
        QueueBreakdown,
        ScoreDisplayMode,
    )

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}}
    breakdown = QueueBreakdown(queue_total=3, objective_backlog=3)

    class BrokenSnapshot:
        @property
        def execution_items(self):
            raise RuntimeError("snapshot unavailable")

    with (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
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
            "amussis.app.commands.scan.preflight.score_display_mode",
            return_value=ScoreDisplayMode.PHASE_TRANSITION,
        ),
        patch(
            "amussis.app.commands.scan.preflight.live_planned_queue_empty",
            return_value=False,
        ),
        patch(
            "amussis.app.commands.scan.preflight.queue_context",
            return_value=SimpleNamespace(snapshot=BrokenSnapshot()),
        ),
        patch("amussis.app.commands.scan.preflight.load_config", return_value={}),
        caplog.at_level(logging.DEBUG, logger="amussis.app.commands.scan.preflight"),
    ):
        mock_state_mod.load_state.return_value = {"issues": {}}
        with pytest.raises(ScanQueueBlockedError):
            scan_queue_preflight(args)
    assert "snapshot queue probe degraded" in caplog.text
