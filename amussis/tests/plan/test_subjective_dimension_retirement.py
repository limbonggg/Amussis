"""Retirement contract for synthetic subjective dimension queue rows.

Dimensions surface as canonical ``subjective_review::.::<dimension>``
assessment requests (status/score health) and complete by re-review
import. Retired ``subjective::<dimension>`` mirrors never re-enter the
queue: sync prunes them, load drops them, no auto-clusters group them,
and resolving one refuses with the re-review door.
"""

from __future__ import annotations

from amussis.engine._plan.operations.cluster.sync import sync_subjective_clusters
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.normalize import ensure_container_types
from amussis.engine._plan.sync.dimensions import sync_subjective_dimensions
from amussis.engine._work_queue.core import QueueBuildOptions, build_work_queue
from amussis.tests._state_fixtures import stale_subjective_state

_SCAN_HISTORY = [{"timestamp": "2025-01-01T00:00:00+00:00"}]


def test_sync_never_injects_subjective_dimension_rows() -> None:
    plan = empty_plan()
    state = stale_subjective_state(
        "naming_quality", "error_consistency", scan_history=_SCAN_HISTORY
    )

    result = sync_subjective_dimensions(plan, state)  # type: ignore[arg-type]

    assert result.injected == []
    assert plan["queue_order"] == []
    assert "subjective_defer_meta" not in plan


def test_sync_prunes_retired_rows_and_skip_residue() -> None:
    plan = empty_plan()
    plan["queue_order"] = [
        "subjective::naming_quality",
        "unused::src/a.py::x",
        "subjective::error_consistency",
    ]
    plan["skipped"] = {
        "subjective::naming_quality": {"kind": "temporary"},
        "unused::src/a.py::x": {"kind": "temporary"},
    }
    plan["promoted_ids"] = ["subjective::error_consistency"]

    sync_subjective_dimensions(
        plan, stale_subjective_state(scan_history=_SCAN_HISTORY)
    )  # type: ignore[arg-type]

    assert plan["queue_order"] == ["unused::src/a.py::x"]
    assert "subjective::naming_quality" not in plan["skipped"]
    assert plan["promoted_ids"] == []


def test_load_drops_retired_subjective_rows_everywhere() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["subjective::naming_quality", "unused::src/a.py::x"]
    plan["skipped"] = {"subjective::logic_clarity": {"kind": "temporary"}}
    plan["promoted_ids"] = ["subjective::type_safety"]
    plan["clusters"] = {
        "auto/initial-review": {"issue_ids": ["subjective::naming_quality"]}
    }

    ensure_container_types(plan)

    assert plan["queue_order"] == ["unused::src/a.py::x"]
    assert plan["skipped"] == {}
    assert plan["promoted_ids"] == []
    assert plan["clusters"]["auto/initial-review"]["issue_ids"] == []


def test_no_subjective_auto_clusters_are_created() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["subjective::naming_quality"]
    state = stale_subjective_state("naming_quality", scan_history=_SCAN_HISTORY)

    changes = sync_subjective_clusters(
        plan,
        state,  # type: ignore[arg-type]
        {},
        {},
        {},
        set(),
        "2026-01-01T00:00:00+00:00",
        target_strict=95.0,
    )

    assert changes == 0
    assert plan["clusters"] == {}


def test_queue_serves_canonical_requests_not_retired_rows() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["subjective::naming_quality"]
    state = stale_subjective_state("naming_quality", scan_history=_SCAN_HISTORY)

    result = build_work_queue(
        state,  # type: ignore[arg-type]
        options=QueueBuildOptions(plan=plan, count=None),
    )
    served_ids = [item["id"] for item in result["items"]]

    assert "subjective::naming_quality" not in served_ids
    assert "subjective_review::.::naming_quality" in served_ids
