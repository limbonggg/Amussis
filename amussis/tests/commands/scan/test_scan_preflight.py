"""Tests for the scan preflight: attestation only, no queue gate."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.scan.preflight import scan_queue_preflight
from amussis.base.exception_sets import UsageError


def _plan_status(plan=None, *, degraded=False, error_kind=None):
    return SimpleNamespace(plan=plan, degraded=degraded, error_kind=error_kind)


def _blocked_shape_patches(plan, breakdown):
    """Patches describing a live mid-cycle queue to the old gate.

    ``create=True`` keeps the pins valid now that the gate machinery the
    patches describe no longer exists to be consulted.
    """
    return (
        patch(
            "amussis.app.commands.scan.preflight.resolve_plan_load_status",
            return_value=_plan_status(plan),
            create=True,
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_path",
            return_value="/tmp/test-state.json",
            create=True,
        ),
        patch(
            "amussis.app.commands.scan.preflight.state_mod", create=True
        ),
        patch(
            "amussis.app.commands.scan.preflight.plan_aware_queue_breakdown",
            return_value=breakdown,
            create=True,
        ),
    )


def test_plain_scan_is_not_gated_by_remaining_queue():
    """A plain scan with unfinished queue items proceeds (no exit 3)."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {"plan_start_scores": {"strict": 80.0}, "queue_order": ["issue-1", "issue-2"]}
    patches = _blocked_shape_patches(plan, QueueBreakdown(queue_total=5, workflow=0))
    for patcher in patches:
        patcher.start()
    try:
        from amussis.app.commands.scan import preflight as preflight_mod

        preflight_mod.state_mod.load_state.return_value = {"issues": {}}
        assert scan_queue_preflight(args) is None
    finally:
        for patcher in reversed(patches):
            patcher.stop()


def test_plain_scan_with_only_subjective_work_is_not_gated():
    """Subjective review debt does not refuse a plain scan either."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    args = SimpleNamespace(profile=None, force_rescan=False, state=None, lang="python")
    plan = {
        "plan_start_scores": {"strict": 80.0},
        "queue_order": ["subjective::dim1", "subjective::dim2"],
    }
    patches = _blocked_shape_patches(plan, QueueBreakdown(queue_total=20, subjective=20, workflow=0))
    for patcher in patches:
        patcher.start()
    try:
        from amussis.app.commands.scan import preflight as preflight_mod

        preflight_mod.state_mod.load_state.return_value = {"issues": {}}
        assert scan_queue_preflight(args) is None
    finally:
        for patcher in reversed(patches):
            patcher.stop()


def test_ci_profile_plain_scan_passes():
    """CI profile scans pass, attestation aside."""
    args = SimpleNamespace(profile="ci", force_rescan=False)
    assert scan_queue_preflight(args) is None


def test_ci_profile_still_requires_force_rescan_attestation():
    """`--profile ci` never waives the force-rescan attestation.

    The force-rescan reconciliation is queue-destructive and runs regardless of
    profile, so a CI invocation is not a licence to skip the operator's
    acknowledgement (README: the attestation is mandatory).
    """
    args = SimpleNamespace(profile="ci", force_rescan=True, attest=None)
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2


def test_ci_profile_force_rescan_with_attest_passes_and_logs():
    """A valid attestation still passes and logs under the CI profile."""
    args = SimpleNamespace(
        profile="ci",
        force_rescan=True,
        attest="I understand this ends the current cycle early",
    )
    with patch(
        "amussis.app.commands.scan.preflight._log_preflight"
    ) as mock_log:
        assert scan_queue_preflight(args) is None
    mock_log.assert_called_once_with(
        None, "bypassed", "force-rescan with attestation", 0
    )


def test_force_rescan_without_attest_exits():
    """--force-rescan without proper attestation is rejected as bad input."""
    args = SimpleNamespace(profile=None, force_rescan=True, attest=None)
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2
    assert "ends the current cycle early" in str(exc_info.value)


def test_force_rescan_with_wrong_attest_exits():
    """Presence-only: a blank attestation is rejected; any statement passes.

    The old "i understand" magic-phrase requirement is gone -- the
    operator's own words are recorded, echoing a phrase proved nothing.
    """
    args = SimpleNamespace(profile=None, force_rescan=True, attest="   ")
    with pytest.raises(UsageError) as exc_info:
        scan_queue_preflight(args)
    assert exc_info.value.exit_code == 2
    args = SimpleNamespace(profile=None, force_rescan=True, attest="wrong text")
    assert scan_queue_preflight(args) is None


def test_force_rescan_with_valid_attest_passes(capsys):
    """--force-rescan with correct attestation passes and announces the reset."""
    args = SimpleNamespace(
        profile=None,
        force_rescan=True,
        attest="I understand this ends the current cycle early",
    )
    assert scan_queue_preflight(args) is None
    out = capsys.readouterr().out
    assert "ending the current cycle early" in out
    assert "Queue reconciliation still runs." in out
    assert "will be skipped" not in out


def test_force_rescan_tolerates_missing_plan():
    """--force-rescan with valid attestation needs no plan file."""
    args = SimpleNamespace(
        profile=None,
        force_rescan=True,
        attest="I understand this ends the current cycle early",
    )
    assert scan_queue_preflight(args) is None


_PREFLIGHT_MATRIX = [
    ("run-scan-only", ["workflow::run-scan"]),
    ("run-scan-plus-stale", ["workflow::run-scan", "unused::src/gone.py::Y"]),
    ("checkpoint-only", ["workflow::score-checkpoint"]),
    ("checkpoint-plus-stale", ["workflow::score-checkpoint", "unused::src/gone.py::Y"]),
    ("import-scores-only", ["workflow::import-scores"]),
    ("empty-order", []),
    ("ordinary-backlog", ["unused::src/live.py::X"]),
]


@pytest.mark.parametrize(
    ("shape", "queue_order"),
    _PREFLIGHT_MATRIX,
    ids=[row[0] for row in _PREFLIGHT_MATRIX],
)
def test_plain_scan_allowed_for_every_plan_shape(shape, queue_order):
    """No queue shape refuses a plain scan any more."""
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown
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
    patches = _blocked_shape_patches(
        plan,
        QueueBreakdown(
            queue_total=max(len(queue_order), 1),
            objective_backlog=3,
            subjective=0,
            workflow=0,
        ),
    )
    patches += (
        patch(
            "amussis.app.commands.scan.preflight.build_execution_queue",
            return_value={"items": []},
            create=True,
        ),
    )
    for patcher in patches:
        patcher.start()
    try:
        from amussis.app.commands.scan import preflight as preflight_mod

        preflight_mod.state_mod.load_state.return_value = state
        assert scan_queue_preflight(args) is None
    finally:
        for patcher in reversed(patches):
            patcher.stop()


def test_measure_only_flag_is_not_accepted():
    """The deleted measurement lane has no parser flag."""
    from amussis.app.cli_support.parser import create_parser

    parser = create_parser(langs=["python"], detector_names=[])
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["scan", "--measure-only"])
    assert exc_info.value.code == 2
