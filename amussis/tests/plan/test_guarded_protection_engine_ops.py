"""Engine mutation sites fail closed on a corrupt protection record.

Every helper here consumes protection as an *exclusion set for a write*: an id
in the set is left alone. The lenient accessor empties that set on a corrupt
record, so the write the strict command path refuses would proceed silently.
``guarded_protected_ids`` over-approximates from the ids the call could write
instead. For a readable record the gate returns exactly the ids the lenient
accessor returned, so behaviour is unchanged. Two sites (``backlog_items``,
``resurface_stale_skips``) also run the artifact cleanup that already strips a
readable record's protected skips before their loop, so there the protected
id's absence is cleanup's doing, not the gate's — their readable cases pair it
with an unrelated id to prove the readable gate does not over-block, and the
corrupt case is what actually proves the gate. ``backlog_items`` is the one
site that had no protection read at all before this change.
The over-approximation must never freeze ids that are not review-shaped.
"""

from __future__ import annotations

import pytest

from amussis.engine._plan.operations.cluster import (
    _upsert_cluster_override,
    add_to_cluster,
    create_cluster,
)
from amussis.engine._plan.operations.queue import move_items
from amussis.engine._plan.operations.skip import (
    backlog_items,
    resurface_stale_skips,
    skip_items,
    unskip_items,
)
from amussis.engine._plan.promoted_ids import add_promoted_ids
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.triage.protection import protected_review_issue_ids

PROTECTED = "review::a"
OTHER = "obj::x"

def _plan(**overrides: object) -> dict:
    plan = empty_plan()
    plan.update(overrides)
    return plan

def _readable_plan() -> dict:
    """A well-formed record declaring exactly ``PROTECTED``."""
    return _plan(epic_triage_meta={"protected_review_issue_ids": [PROTECTED]})

def _corrupt_plan() -> dict:
    """A record whose ``protected_review_issue_ids`` has the wrong shape."""
    return _plan(epic_triage_meta={"protected_review_issue_ids": 5})

def _skip_entry(issue_id: str) -> dict:
    """A temporary skip already past its ``review_after`` threshold."""
    return {
        "issue_id": issue_id,
        "kind": "temporary",
        "review_after": 1,
        "skipped_at_scan": 0,
    }

# ---------------------------------------------------------------------------
# skip_items
# ---------------------------------------------------------------------------

def test_skip_items_readable_record_leaves_protected_id_alone() -> None:
    plan = _readable_plan()
    plan["queue_order"] = [PROTECTED]

    assert skip_items(plan, [PROTECTED], kind="temporary") == 0
    assert PROTECTED not in plan["skipped"]

def test_skip_items_corrupt_record_leaves_protected_id_alone() -> None:
    plan = _corrupt_plan()
    plan["queue_order"] = [PROTECTED]

    assert skip_items(plan, [PROTECTED], kind="temporary") == 0
    assert PROTECTED not in plan["skipped"]
    # Nothing was touched at all: the id is still queued.
    assert PROTECTED in plan["queue_order"]

# ---------------------------------------------------------------------------
# unskip_items
# ---------------------------------------------------------------------------

def test_unskip_items_readable_record_keeps_protected_id_skipped() -> None:
    plan = _readable_plan()
    plan["skipped"] = {PROTECTED: _skip_entry(PROTECTED)}

    count, _need_reopen, protected_kept = unskip_items(plan, [PROTECTED])

    assert count == 0
    assert PROTECTED in protected_kept
    assert PROTECTED not in plan["queue_order"]

def test_unskip_items_corrupt_record_keeps_protected_id_skipped() -> None:
    plan = _corrupt_plan()
    plan["skipped"] = {PROTECTED: _skip_entry(PROTECTED)}

    count, _need_reopen, protected_kept = unskip_items(plan, [PROTECTED])

    assert count == 0
    assert PROTECTED in protected_kept
    assert PROTECTED in plan["skipped"]
    assert PROTECTED not in plan["queue_order"]

# ---------------------------------------------------------------------------
# resurface_stale_skips
# ---------------------------------------------------------------------------

def test_resurface_stale_skips_readable_record_leaves_protected_id_alone() -> None:
    # Cleanup already strips a readable record's protected skips before the
    # loop, so the protected id's absence alone proves nothing. The unrelated
    # stale skip makes this case meaningful: the readable gate must not
    # over-block ids the record never named.
    plan = _readable_plan()
    plan["skipped"] = {
        PROTECTED: _skip_entry(PROTECTED),
        OTHER: _skip_entry(OTHER),
    }

    assert resurface_stale_skips(plan, current_scan_count=5) == [OTHER]
    assert PROTECTED not in plan["queue_order"]
    assert OTHER in plan["queue_order"]

def test_resurface_stale_skips_corrupt_record_leaves_protected_id_alone() -> None:
    plan = _corrupt_plan()
    plan["skipped"] = {PROTECTED: _skip_entry(PROTECTED)}

    assert resurface_stale_skips(plan, current_scan_count=5) == []
    assert PROTECTED in plan["skipped"]
    assert PROTECTED not in plan["queue_order"]

# ---------------------------------------------------------------------------
# backlog_items
# ---------------------------------------------------------------------------

def test_backlog_items_readable_record_leaves_protected_id_alone() -> None:
    # Cleanup strips the readable record's protected skip first, so its
    # absence is cleanup's doing, not the gate's. The unrelated id makes this
    # meaningful: the readable gate must not over-block it.
    plan = _readable_plan()
    plan["skipped"] = {
        PROTECTED: _skip_entry(PROTECTED),
        OTHER: _skip_entry(OTHER),
    }

    assert backlog_items(plan, [PROTECTED, OTHER]) == [OTHER]
    assert PROTECTED not in plan["skipped"]
    assert OTHER not in plan["skipped"]

def test_backlog_items_corrupt_record_leaves_protected_id_alone() -> None:
    plan = _corrupt_plan()
    plan["skipped"] = {PROTECTED: _skip_entry(PROTECTED)}

    assert backlog_items(plan, [PROTECTED]) == []
    assert PROTECTED in plan["skipped"]

# ---------------------------------------------------------------------------
# queue.move_items
# ---------------------------------------------------------------------------

def test_move_items_readable_record_does_not_move_protected_id() -> None:
    plan = _readable_plan()
    plan["queue_order"] = ["z"]

    assert move_items(plan, [PROTECTED], "top") == 0
    assert plan["queue_order"] == ["z"]

def test_move_items_corrupt_record_does_not_move_protected_id() -> None:
    plan = _corrupt_plan()
    plan["queue_order"] = ["z"]

    assert move_items(plan, [PROTECTED], "top") == 0
    assert plan["queue_order"] == ["z"]
    assert plan["promoted_ids"] == []

# ---------------------------------------------------------------------------
# cluster.add_to_cluster — only the queue_order append is gated
# ---------------------------------------------------------------------------

def test_add_to_cluster_readable_record_skips_queue_append_for_protected_id() -> None:
    plan = _readable_plan()
    create_cluster(plan, "manual/cleanup")

    add_to_cluster(plan, "manual/cleanup", [PROTECTED])

    # Membership is the user's explicit request and stays unconditional; the
    # derived queue entry and override ref are what protection holds back.
    assert PROTECTED in plan["clusters"]["manual/cleanup"]["issue_ids"]
    assert PROTECTED not in plan["queue_order"]
    assert PROTECTED not in plan["overrides"]

def test_add_to_cluster_corrupt_record_skips_queue_append_for_protected_id() -> None:
    plan = _corrupt_plan()
    create_cluster(plan, "manual/cleanup")

    add_to_cluster(plan, "manual/cleanup", [PROTECTED])

    assert PROTECTED in plan["clusters"]["manual/cleanup"]["issue_ids"]
    assert PROTECTED not in plan["queue_order"]
    assert PROTECTED not in plan["overrides"]

# ---------------------------------------------------------------------------
# cluster._upsert_cluster_override
# ---------------------------------------------------------------------------

def test_upsert_cluster_override_readable_record_skips_protected_id() -> None:
    plan = _readable_plan()

    _upsert_cluster_override(
        plan, PROTECTED, cluster_name="manual/cleanup", timestamp="t0"
    )

    assert PROTECTED not in plan["overrides"]

def test_upsert_cluster_override_corrupt_record_skips_protected_id() -> None:
    plan = _corrupt_plan()

    _upsert_cluster_override(
        plan, PROTECTED, cluster_name="manual/cleanup", timestamp="t0"
    )

    assert PROTECTED not in plan["overrides"]

# ---------------------------------------------------------------------------
# promoted_ids.add_promoted_ids
# ---------------------------------------------------------------------------

def test_add_promoted_ids_readable_record_skips_protected_id() -> None:
    plan = _readable_plan()

    add_promoted_ids(plan, [PROTECTED])

    assert plan["promoted_ids"] == []

def test_add_promoted_ids_corrupt_record_skips_protected_id() -> None:
    plan = _corrupt_plan()

    add_promoted_ids(plan, [PROTECTED])

    assert plan["promoted_ids"] == []

# ---------------------------------------------------------------------------
# Over-approximation must not freeze unrelated work
# ---------------------------------------------------------------------------

def test_corrupt_record_still_writes_non_review_ids() -> None:
    plan = _corrupt_plan()
    plan["queue_order"] = [OTHER]
    assert skip_items(plan, [OTHER], kind="temporary") == 1
    assert OTHER in plan["skipped"]

    plan = _corrupt_plan()
    plan["queue_order"] = [OTHER]
    assert move_items(plan, [OTHER], "top") == 1
    assert plan["queue_order"] == [OTHER]
    assert plan["promoted_ids"] == [OTHER]

    plan = _corrupt_plan()
    plan["skipped"] = {OTHER: _skip_entry(OTHER)}
    assert backlog_items(plan, [OTHER]) == [OTHER]
    assert OTHER not in plan["skipped"]

    plan = _corrupt_plan()
    plan["skipped"] = {OTHER: _skip_entry(OTHER)}
    assert unskip_items(plan, [OTHER])[0] == 1
    assert OTHER in plan["queue_order"]

    plan = _corrupt_plan()
    plan["skipped"] = {OTHER: _skip_entry(OTHER)}
    assert resurface_stale_skips(plan, current_scan_count=5) == [OTHER]

    plan = _corrupt_plan()
    add_promoted_ids(plan, [OTHER])
    assert plan["promoted_ids"] == [OTHER]

    plan = _corrupt_plan()
    create_cluster(plan, "manual/cleanup")
    add_to_cluster(plan, "manual/cleanup", [OTHER])
    assert OTHER in plan["queue_order"]
    assert plan["overrides"][OTHER]["cluster"] == "manual/cleanup"

# ---------------------------------------------------------------------------
# The top-level marker is only visible through the strict state
# ---------------------------------------------------------------------------

def test_top_level_corruption_marker_also_gates_engine_writes() -> None:
    # The loader writes this marker when ``epic_triage_meta`` was not an
    # object. The lenient accessor cannot see it, so a site reading it would
    # get an empty exclusion set and act on protected items.
    plan = _plan(epic_triage_meta_corrupt="list")
    assert protected_review_issue_ids(plan) == set()

    plan["queue_order"] = [PROTECTED]
    assert skip_items(plan, [PROTECTED], kind="temporary") == 0
    assert PROTECTED not in plan["skipped"]
    assert PROTECTED in plan["queue_order"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
