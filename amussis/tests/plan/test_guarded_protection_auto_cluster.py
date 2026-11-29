"""Guarded protection reads in auto-clustering plan writes.

``protected_review_issue_ids`` is the lenient accessor: a corrupt persisted
record yields an empty set.  These engine helpers consume protection as an
*exclusion set for a plan write*, so an empty set there clusters, queues or
evicts items the strict gate refuses to touch.  Each site therefore reads
``guarded_protected_ids``, which over-approximates from the ids in play when
the record is unreadable.

``_repair_ghost_cluster_refs`` is the exception: its ``canonical`` set drives a
stale-clear pass, so over-approximation INVERTS there — a smaller canonical set
marks real members stale and nulls their override refs.  On a corrupt record it
must run only the missing-cluster pass.
"""

from __future__ import annotations

import pytest

from amussis.engine._plan.auto_cluster import (
    _evictable_auto_cluster_issue_ids,
    _repair_ghost_cluster_refs,
    _sync_active_auto_cluster_queue_membership,
)
from amussis.engine._plan.auto_cluster_sync_issue import sync_issue_clusters
from amussis.engine._plan.schema import empty_plan

NOW = "2026-03-08T00:00:00Z"
REVIEW_ID = "review::code_quality::dead_code"
REVIEW_PEER_ID = "review::code_quality::long_function"
CONCERN_ID = "concerns::design::duplicate_logic"
CONCERN_PEER_ID = "concerns::design::wide_interface"
PLAIN_IDS = ("unused::alpha", "unused::beta")
PLAIN_ID = PLAIN_IDS[0]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _corrupt_meta_plan() -> dict:
    """Persisted protection record present but unusable (wrong entry type)."""
    plan = empty_plan()
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [123]}
    return plan

def _corrupt_marker_plan() -> dict:
    """Top-level marker: the whole meta section was unrecoverable."""
    plan = empty_plan()
    plan["epic_triage_meta_corrupt"] = "list"
    return plan

CORRUPT_PLAN_FACTORIES = [
    pytest.param(_corrupt_meta_plan, id="meta-shape"),
    pytest.param(_corrupt_marker_plan, id="top-level-marker"),
]

def _auto_cluster(
    name: str,
    issue_ids: list[str],
    *,
    execution_status: str = "review",
) -> dict:
    return {
        "name": name,
        "issue_ids": list(issue_ids),
        "auto": True,
        "cluster_key": f"auto::{name}",
        "action": None,
        "user_modified": False,
        "execution_status": execution_status,
    }

def _manual_cluster(name: str, issue_ids: list[str]) -> dict:
    return {
        "name": name,
        "issue_ids": list(issue_ids),
        "auto": False,
        "cluster_key": "",
        "action": None,
        "user_modified": False,
    }

def _issue(fid: str, detector: str, *, dimension: str = "") -> dict:
    detail = {"dimension": dimension} if dimension else {}
    return {
        "id": fid,
        "status": "open",
        "suppressed": False,
        "detector": detector,
        "file": f"src/{fid.replace('::', '_')}.py",
        "detail": detail,
    }

def _review_pair() -> dict[str, dict]:
    return {
        REVIEW_ID: _issue(REVIEW_ID, "review", dimension="code_quality"),
        REVIEW_PEER_ID: _issue(REVIEW_PEER_ID, "review", dimension="code_quality"),
    }

def _concern_pair() -> dict[str, dict]:
    return {
        CONCERN_ID: _issue(CONCERN_ID, "concerns"),
        CONCERN_PEER_ID: _issue(CONCERN_PEER_ID, "concerns"),
    }

def _plain_pair() -> dict[str, dict]:
    return {fid: _issue(fid, "unused") for fid in PLAIN_IDS}

# ---------------------------------------------------------------------------
# _evictable_auto_cluster_issue_ids
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_keeps_review_ids_out_of_eviction(plan_factory):
    plan = plan_factory()
    plan["clusters"]["auto/review-code_quality"] = _auto_cluster(
        "auto/review-code_quality", [REVIEW_ID, PLAIN_ID]
    )
    plan["queue_order"] = [REVIEW_ID, PLAIN_ID]

    evictable = _evictable_auto_cluster_issue_ids(plan)

    assert evictable == {PLAIN_ID}

# ---------------------------------------------------------------------------
# _sync_active_auto_cluster_queue_membership
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_keeps_review_ids_out_of_active_queue(plan_factory):
    plan = plan_factory()
    plan["clusters"]["auto/review-code_quality"] = _auto_cluster(
        "auto/review-code_quality", [REVIEW_ID, PLAIN_ID], execution_status="active"
    )
    plan["queue_order"] = []

    _sync_active_auto_cluster_queue_membership(plan)

    assert plan["queue_order"] == [PLAIN_ID]

# ---------------------------------------------------------------------------
# auto_cluster_sync_issue.sync_issue_clusters
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_keeps_review_ids_out_of_new_clusters(plan_factory):
    plan = plan_factory()
    issues = {**_review_pair(), **_concern_pair(), **_plain_pair()}
    clusters: dict[str, dict] = {}
    existing_by_key: dict[str, str] = {}
    active_auto_keys: set[str] = set()

    sync_issue_clusters(
        plan, issues, clusters, existing_by_key, active_auto_keys, NOW
    )

    # Both review-shaped groups would have reached the minimum cluster size
    # pre-fix; only the mechanical pair may still cluster.
    assert set(clusters) == {"auto/unused"}
    assert set(clusters["auto/unused"]["issue_ids"]) == set(PLAIN_IDS)
    assert active_auto_keys == {"auto::unused"}
    assert set(plan["overrides"]) == set(PLAIN_IDS)

# ---------------------------------------------------------------------------
# _repair_ghost_cluster_refs — over-approximation would INVERT here
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_preserves_override_ref_to_existing_cluster(plan_factory):
    """The inverted case, and the reason a drop-in guarded read is wrong here.

    The cluster is real but the issue is NOT one of its members, so the
    stale-clear is exactly the pass that would null this ref.  A lenient read
    (pre-fix) empties ``canonical`` and nulls it; a naive guarded read
    over-approximates protection, shrinks ``canonical``, and nulls it too.
    Only skipping the canonical pass preserves it.
    """
    plan = plan_factory()
    plan["clusters"]["user-cluster"] = _manual_cluster("user-cluster", ["unused::other"])
    plan["overrides"][REVIEW_ID] = {
        "issue_id": REVIEW_ID,
        "cluster": "user-cluster",
        "created_at": NOW,
    }

    repaired = _repair_ghost_cluster_refs(plan, NOW)

    assert plan["overrides"][REVIEW_ID]["cluster"] == "user-cluster"
    assert repaired == 0

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_skips_canonical_override_sync(plan_factory):
    """The canonical sync is skipped too: untrusted membership must not
    manufacture overrides for other cluster members."""
    plan = plan_factory()
    plan["clusters"]["user-cluster"] = _manual_cluster(
        "user-cluster", [REVIEW_ID, "unused::other"]
    )
    plan["overrides"][REVIEW_ID] = {
        "issue_id": REVIEW_ID,
        "cluster": "user-cluster",
        "created_at": NOW,
    }

    repaired = _repair_ghost_cluster_refs(plan, NOW)

    assert set(plan["overrides"]) == {REVIEW_ID}
    assert plan["overrides"][REVIEW_ID]["cluster"] == "user-cluster"
    assert repaired == 0

@pytest.mark.parametrize("plan_factory", CORRUPT_PLAN_FACTORIES)
def test_corrupt_record_still_clears_refs_to_missing_clusters(plan_factory):
    plan = plan_factory()
    plan["overrides"][REVIEW_ID] = {
        "issue_id": REVIEW_ID,
        "cluster": "deleted-cluster",
        "created_at": NOW,
    }

    repaired = _repair_ghost_cluster_refs(plan, NOW)

    assert repaired == 1
    assert plan["overrides"][REVIEW_ID]["cluster"] is None

# ---------------------------------------------------------------------------
# Readable record: behaviour is unchanged
# ---------------------------------------------------------------------------

def _readable_plan(protected: list[str]) -> dict:
    plan = empty_plan()
    plan["epic_triage_meta"] = {"protected_review_issue_ids": protected}
    return plan

def test_readable_record_still_syncs_canonical_cluster_membership():
    plan = _readable_plan([REVIEW_ID])
    plan["clusters"]["user-cluster"] = _manual_cluster(
        "user-cluster", ["unused::member"]
    )
    plan["overrides"]["unused::member"] = {
        "issue_id": "unused::member",
        "cluster": None,
        "created_at": NOW,
    }

    repaired = _repair_ghost_cluster_refs(plan, NOW)

    assert plan["overrides"]["unused::member"]["cluster"] == "user-cluster"
    assert repaired == 1

def test_readable_record_excludes_only_named_protected_ids():
    plan = _readable_plan([REVIEW_ID])
    plan["clusters"]["auto/review-code_quality"] = _auto_cluster(
        "auto/review-code_quality", [REVIEW_ID, PLAIN_ID]
    )
    plan["queue_order"] = [REVIEW_ID, PLAIN_ID]

    evictable = _evictable_auto_cluster_issue_ids(plan)

    assert evictable == {PLAIN_ID}

def test_readable_record_still_appends_unprotected_active_members():
    plan = _readable_plan([REVIEW_ID])
    plan["clusters"]["auto/review-code_quality"] = _auto_cluster(
        "auto/review-code_quality", [REVIEW_ID, PLAIN_ID], execution_status="active"
    )
    plan["queue_order"] = []

    _sync_active_auto_cluster_queue_membership(plan)

    assert plan["queue_order"] == [PLAIN_ID]

def test_readable_record_still_repairs_ghost_refs_for_plain_ids():
    plan = _readable_plan([REVIEW_ID])
    plan["overrides"][PLAIN_ID] = {
        "issue_id": PLAIN_ID,
        "cluster": "deleted-cluster",
        "created_at": NOW,
    }

    repaired = _repair_ghost_cluster_refs(plan, NOW)

    assert repaired == 1
    assert plan["overrides"][PLAIN_ID]["cluster"] is None
