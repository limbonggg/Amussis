"""An explicitly empty triage run must not expand into completed history."""

from copy import deepcopy

import pytest

from amussis.engine._plan.triage.stages.helpers import (
    active_triage_issue_scope,
    scoped_manual_clusters_with_issues,
    unclustered_review_issues,
    unenriched_clusters,
)
from amussis.app.commands.plan.triage.validation.organize_rendering import (
    _clusters_enriched_or_error,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.schema import empty_state


def fixture(scope=()):
    plan = empty_plan()
    state = empty_state()
    if scope is not None:
        plan["epic_triage_meta"]["active_triage_issue_ids"] = list(scope)
    old = make_issue(
        "review",
        "src/past.py",
        "completed",
        tier=4,
        confidence="high",
        summary="Past defect",
        detail={},
    )
    old["status"] = "fixed"
    state["work_items"][old["id"]] = old
    plan["clusters"]["past"] = {
        "name": "past",
        "auto": False,
        "issue_ids": [old["id"]],
        "execution_status": "done",
        "description": "Completed historical work",
        "action_steps": [],
    }
    return plan, state, old


def test_explicit_empty_scope_is_distinct_from_missing_scope():
    plan, state, old = fixture()
    assert active_triage_issue_scope(plan, state) == set()
    assert active_triage_issue_scope(plan) == set()
    plan["epic_triage_meta"].pop("active_triage_issue_ids")
    assert active_triage_issue_scope(plan, state) is None


@pytest.mark.parametrize("value", [None, "bad", {"bad": "scope"}, [None], [""]])
def test_malformed_scope_fails_closed(value):
    # Q7: present-but-corrupt scope raises TriageScopeCorrupt instead of
    # silently falling back to unscoped (whole-live-set) validation.
    from amussis.engine._plan.triage.snapshot import TriageScopeCorrupt

    plan, state, old = fixture()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = value
    with pytest.raises(TriageScopeCorrupt):
        active_triage_issue_scope(plan, state)
    with pytest.raises(TriageScopeCorrupt):
        unenriched_clusters(plan, state)


def test_explicit_empty_scope_does_not_reenrich_completed_history():
    plan, state, old = fixture()
    before = deepcopy(plan["clusters"])
    assert scoped_manual_clusters_with_issues(plan, state) == []
    assert unenriched_clusters(plan, state) == []
    assert _clusters_enriched_or_error(plan, state)
    assert plan["clusters"] == before


def test_active_strategy_workflow_still_requires_enrichment_in_empty_review_scope(
    capsys,
):
    plan, state, old = fixture()
    plan["clusters"]["current"] = {
        "name": "current",
        "auto": False,
        "issue_ids": ["strategy::synthetic-audit"],
        "execution_status": "active",
        "description": "Current workflow",
        "action_steps": [],
    }
    assert scoped_manual_clusters_with_issues(plan, state) == ["current"]
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["current"]
    with pytest.raises(PlanGateBlockedError) as excinfo:
        _clusters_enriched_or_error(plan, state)
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot organize: 1 cluster(s) need enrichment." in message
    assert "current: missing action_steps" in message
    assert message not in capsys.readouterr().out
    plan["clusters"]["current"]["action_steps"] = [{"title": "Verify synthetic audit"}]
    assert _clusters_enriched_or_error(plan, state) is True


def test_missing_scope_keeps_legacy_history_validation():
    plan, state, old = fixture(None)
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["past"]


def test_nonempty_frozen_scope_keeps_open_review_enrichment_requirement():
    plan, state, old = fixture([old_id := "review::src/live.py::defect"])
    live = make_issue(
        "review",
        "src/live.py",
        "defect",
        tier=4,
        confidence="high",
        summary="Live defect",
        detail={},
    )
    assert live["id"] == old_id
    state["work_items"][old_id] = live
    plan["clusters"]["live"] = {
        "name": "live",
        "auto": False,
        "issue_ids": [old_id],
        "execution_status": "active",
        "description": "Live work",
        "action_steps": [],
    }
    assert active_triage_issue_scope(plan, state) == {old_id}
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["live"]


def test_resolved_nonempty_scope_remains_empty_without_expanding_unrelated_work():
    plan, state, old = fixture()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = [old["id"]]
    plan["clusters"]["other"] = {
        "name": "other",
        "auto": False,
        "issue_ids": ["strategy::other"],
        "execution_status": "active",
        "description": "Other work",
        "action_steps": [],
    }
    assert active_triage_issue_scope(plan, state) == set()
    assert unenriched_clusters(plan, state) == []


def test_new_open_review_is_not_bypassed_by_prior_empty_scope():
    plan, state, old = fixture()
    new = make_issue(
        "review",
        "src/new.py",
        "defect",
        tier=4,
        confidence="high",
        summary="New defect",
        detail={},
    )
    state["work_items"][new["id"]] = new
    assert active_triage_issue_scope(plan, state) == {new["id"]}
    assert unclustered_review_issues(plan, state) == [new["id"]]
    plan["clusters"]["new"] = {
        "name": "new",
        "auto": False,
        "issue_ids": [new["id"]],
        "execution_status": "active",
        "description": "New work",
        "action_steps": [],
    }
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["new"]


def test_reopened_review_in_completed_cluster_still_requires_enrichment():
    plan, state, old = fixture()
    old["status"] = "open"
    plan["epic_triage_meta"]["active_triage_issue_ids"] = [old["id"]]
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["past"]


def test_stale_active_zero_open_cluster_never_enters_enrichment_scope():
    """Pin (b): a stale-active completed cluster is excluded by content, not
    by its stale ``execution_status`` (D-enrich: 'server-and-bin' stayed
    active with open=0 and forced bulk re-enrichment)."""
    plan, state, old = fixture()
    plan["clusters"]["stale"] = {
        "name": "stale",
        "auto": False,
        "issue_ids": [old["id"]],
        "execution_status": "active",
        "description": "Completed but never transitioned",
        "action_steps": [],
    }
    assert scoped_manual_clusters_with_issues(plan, state) == []
    assert unenriched_clusters(plan, state) == []


def test_open_member_keeps_stale_active_cluster_in_enrichment_scope():
    """The zero-open filter must not hide a cluster with genuinely open work."""
    plan, state, old = fixture()
    live = make_issue(
        "review",
        "src/live.py",
        "defect",
        tier=4,
        confidence="high",
        summary="Live defect",
        detail={},
    )
    state["work_items"][live["id"]] = live
    plan["clusters"]["stale"] = {
        "name": "stale",
        "auto": False,
        "issue_ids": [old["id"], live["id"]],
        "execution_status": "active",
        "description": "Mixed history and live work",
        "action_steps": [],
    }
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["stale"]


def test_zero_open_cluster_excluded_without_state_or_scope():
    """No-scope calls (display/legacy paths) keep legacy reach; a frozen
    scope filters zero-open clusters even when their status is stale."""
    plan, state, old = fixture(None)
    plan["clusters"]["past"]["execution_status"] = "active"
    assert [name for name, _ in unenriched_clusters(plan)] == ["past"]
    assert unenriched_clusters(plan, state) == [("past", ["action_steps"])]
    plan["epic_triage_meta"]["active_triage_issue_ids"] = []
    assert unenriched_clusters(plan, state) == []


def test_stale_active_fixed_member_cluster_scoping_boundary():
    """C1-residual pin: fixed-member + still-active shape, both scoping modes.

    The D-enrich shape that shipped: every member resolved (``fixed``) but
    ``execution_status`` never transitioned off ``active``.  Two scoping
    modes, pinned separately because they differ by design:

    * **No frozen scope** (legacy whole-plan validation): the zero-open
      stale-active cluster is *included* alongside the ``done`` cluster --
      the legacy path names history clusters by shape and does not
      content-filter.  That inclusion is pinned here deliberately, not
      asserted away: ``test_missing_scope_keeps_legacy_history_validation``
      already pins the same boundary for the ``done`` shape.
    * **Frozen scope** (even an empty one): the zero-open filter excludes
      both clusters by content, whatever their stale ``execution_status``
      says -- this is the line that stops the shipped shape from being
      swept into bulk re-enrichment once a scope exists.

    The resolve-time transition fix stops *new* stale-actives from
    being minted; this pin holds the scoping boundary for shapes already
    on disk in both modes.
    """
    plan, state, old = fixture(None)
    plan["clusters"]["stale"] = {
        "name": "stale",
        "auto": False,
        "issue_ids": [old["id"]],
        "execution_status": "active",
        "description": "Completed but never transitioned",
        "action_steps": [],
    }
    # No-scope legacy mode: both zero-open clusters are named (see docstring).
    assert [name for name, _ in unenriched_clusters(plan, state)] == ["past", "stale"]
    plan["epic_triage_meta"]["active_triage_issue_ids"] = []
    assert unenriched_clusters(plan, state) == []
