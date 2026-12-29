"""Equivalence and complexity pins for work-queue cluster enrichment.

``enrich_plan_metadata`` used to rebuild a cluster's unique member list once
per member item, so a large duplicate cluster paid an O(K) walk for every one
of its K members on every queue build. The optimized pass resolves each
referenced cluster name once; these tests freeze the pre-optimization output
as an oracle and pin the per-cluster call count.
"""

from __future__ import annotations

import time


import amussis.engine._work_queue.plan_order as plan_order_mod
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._work_queue.plan_order import enrich_plan_metadata
from amussis.engine.plan_ops import (
    get_issue_description,
    get_issue_note,
    get_issue_override,
)


def _reference_dependency_metadata(cluster_data: dict) -> dict:
    dependency_metadata = {}
    if "depends_on_clusters" in cluster_data:
        dependency_metadata["depends_on_clusters"] = list(
            coerce_sequence(cluster_data.get("depends_on_clusters"))
        )
    for key in ("dependency_order", "priority", "execution_status"):
        if cluster_data.get(key) is not None:
            dependency_metadata[key] = cluster_data[key]
    return dependency_metadata


def _reference_plan_cluster(cluster_name: str, clusters: dict) -> dict:
    cluster_data = coerce_mapping(clusters.get(cluster_name))
    return {
        "name": cluster_name,
        "description": cluster_data.get("description"),
        "total_items": len(cluster_issue_ids(cluster_data)),
        "action_steps": coerce_sequence(cluster_data.get("action_steps")),
        **_reference_dependency_metadata(cluster_data),
    }


def _reference_enrich(items: list[dict], plan: dict) -> None:
    """The pre-optimization implementation, kept as the equivalence oracle."""
    clusters: dict = coerce_mapping(plan.get("clusters"))

    for item in items:
        issue_id = item["id"]
        description = get_issue_description(plan, issue_id)
        note = get_issue_note(plan, issue_id)
        override = get_issue_override(plan, issue_id)
        if description:
            item["plan_description"] = description
        if note:
            item["plan_note"] = note
        if override.get("cluster"):
            item["plan_cluster"] = _reference_plan_cluster(
                override["cluster"], clusters
            )


def _fixture(k: int) -> tuple[list[dict], dict]:
    """Plan with a K-member duplicate cluster plus edge-case overrides."""
    member_ids = [f"ISS-{i:05d}" for i in range(k)]
    clusters = {
        "dup": {
            "issue_ids": [
                *member_ids,
                *member_ids[: max(1, k // 4)],
                " ISS-00003 ",
                "   ",
                "",
                7,
                None,
            ],
            "description": "large duplicate cluster",
            "action_steps": [{"step": 1}, {"step": 2}],
            "depends_on_clusters": ["small"],
            "dependency_order": 0,
            "priority": 0,
            "execution_status": "active",
        },
        "small": {
            "issue_ids": ["ISS-00000", "ISS-00001", None],
            "description": "small cluster",
            "action_steps": [],
            "depends_on_clusters": [],
        },
        "empty": {},
    }
    overrides = {f"ISS-{i:05d}": {"cluster": "dup"} for i in range(k)}
    overrides["ISS-00000"].update({"description": "described", "note": "noted"})
    overrides["ISS-SMALL"] = {"cluster": "small"}
    overrides["ISS-UNKNOWN"] = {"cluster": "missing"}
    overrides["ISS-PLAIN"] = {"description": "plain description", "note": "plain note"}
    overrides["ISS-BLANK"] = {"cluster": ""}

    items = [{"id": issue_id} for issue_id in member_ids]
    items.extend(
        {"id": issue_id}
        for issue_id in ("ISS-SMALL", "ISS-UNKNOWN", "ISS-PLAIN", "ISS-BLANK")
    )
    return items, {"clusters": clusters, "overrides": overrides}


def test_enrich_matches_per_item_reference_output():
    items, plan = _fixture(300)
    expected_items, expected_plan = _fixture(300)
    _reference_enrich(expected_items, expected_plan)

    enrich_plan_metadata(items, plan)

    assert items == expected_items


def test_large_duplicate_cluster_counts_unique_members_once():
    k = 300
    items, plan = _fixture(k)

    enrich_plan_metadata(items, plan)

    dup_items = [
        item for item in items if item.get("plan_cluster", {}).get("name") == "dup"
    ]
    assert len(dup_items) == k
    assert {item["plan_cluster"]["total_items"] for item in dup_items} == {k}
    assert dup_items[0]["plan_cluster"]["description"] == "large duplicate cluster"
    assert dup_items[0]["plan_cluster"]["action_steps"] == [{"step": 1}, {"step": 2}]


def test_edge_case_overrides_match_reference():
    items, plan = _fixture(5)
    expected_items, expected_plan = _fixture(5)
    _reference_enrich(expected_items, expected_plan)

    enrich_plan_metadata(items, plan)

    assert items == expected_items
    unknown = next(item for item in items if item["id"] == "ISS-UNKNOWN")
    assert unknown["plan_cluster"] == {
        "name": "missing",
        "description": None,
        "total_items": 0,
        "action_steps": [],
    }
    blank = next(item for item in items if item["id"] == "ISS-BLANK")
    assert "plan_cluster" not in blank
    plain = next(item for item in items if item["id"] == "ISS-PLAIN")
    assert plain["plan_description"] == "plain description"
    assert plain["plan_note"] == "plain note"


def test_cluster_issue_ids_runs_once_per_referenced_cluster(monkeypatch):
    calls: list[dict] = []
    real_cluster_issue_ids = cluster_issue_ids

    def counting_cluster_issue_ids(cluster):
        calls.append(cluster)
        return real_cluster_issue_ids(cluster)

    monkeypatch.setattr(
        plan_order_mod, "cluster_issue_ids", counting_cluster_issue_ids
    )
    items, plan = _fixture(200)

    enrich_plan_metadata(items, plan)

    assert len(calls) == 3, (
        "dup, small, and missing must each resolve once; "
        f"got {len(calls)} calls for 202 cluster overrides"
    )


def _best_seconds(operation, repeats: int = 3) -> float:
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        operation()
        samples.append(time.perf_counter() - start)
    return min(samples)


def test_large_cluster_enrichment_is_far_cheaper_than_per_item_rebuild():
    """The measured win: one membership walk per cluster, not per member.

    On the pre-optimization body both timings execute the same per-item walk,
    so the ratio is ~1 and this fails; the optimized pass keeps the reference
    work quadratic and the library work linear.
    """
    k = 1000

    def run_reference() -> None:
        items, plan = _fixture(k)
        _reference_enrich(items, plan)

    def run_optimized() -> None:
        items, plan = _fixture(k)
        enrich_plan_metadata(items, plan)

    run_reference()
    run_optimized()
    reference_time = _best_seconds(run_reference)
    optimized_time = _best_seconds(run_optimized)

    ratio = reference_time / max(optimized_time, 1e-9)
    assert ratio >= 3.0, (
        f"optimized enrichment only {ratio:.2f}x faster than per-item rebuild "
        f"({reference_time * 1000:.1f}ms vs {optimized_time * 1000:.1f}ms at K={k})"
    )


def test_enrich_omits_malformed_dependency_metadata_and_deduplicates_dependencies():
    items: list[dict] = [{"id": "ISS-1"}]
    plan = {
        "clusters": {
            "bad": {
                "issue_ids": ["ISS-1"],
                "description": "bad cluster",
                "action_steps": [],
                "depends_on_clusters": ["missing", 123, "missing", True, ["x"], {"y": 1}, None, "bad", ""],
                "dependency_order": True,
                "priority": "high",
                "execution_status": 123,
            }
        },
        "overrides": {"ISS-1": {"cluster": "bad"}},
    }

    enrich_plan_metadata(items, plan)  # type: ignore[arg-type]

    assert items[0]["plan_cluster"] == {
        "name": "bad",
        "description": "bad cluster",
        "total_items": 1,
        "action_steps": [],
        "depends_on_clusters": ["missing", "bad", ""],
    }
