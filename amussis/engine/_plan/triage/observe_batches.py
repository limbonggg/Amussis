"""Observe-stage batching helpers for triage planning."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import cast

from amussis.engine.contracts.issues import Issue
from amussis.engine._plan.triage.prompt import TriageInput
from amussis.base.coercions import coerce_mapping


def _issue_dimension(issue: dict) -> str:
    detail = issue.get("detail")
    if isinstance(detail, dict):
        return coerce_mapping(detail).get("dimension", "unknown")
    return "unknown"


def observe_dimension_breakdown(si: TriageInput) -> tuple[dict[str, int], list[str]]:
    """Count open triage issues by review dimension."""
    review_issues = si.review_issues
    by_dim: dict[str, int] = defaultdict(int)
    for issue in review_issues.values():
        by_dim[_issue_dimension(issue)] += 1
    dim_names = sorted(by_dim, key=lambda dim: (-by_dim[dim], dim))
    return dict(by_dim), dim_names


def _balanced_batch_dims(
    by_dim: dict[str, int], dim_names: list[str], max_batches: int
) -> list[list[str]]:
    num_batches = min(max_batches, len(dim_names))
    batch_dims: list[list[str]] = [[] for _ in range(num_batches)]
    batch_counts = [0] * num_batches
    for dim in dim_names:
        lightest = min(range(num_batches), key=lambda idx: batch_counts[idx])
        batch_dims[lightest].append(dim)
        batch_counts[lightest] += by_dim[dim]
    return batch_dims


def _dimension_to_issues(
    review_issues: dict[str, dict],
) -> dict[str, dict[str, Issue]]:
    dim_to_issues: dict[str, dict[str, Issue]] = defaultdict(dict)
    for fid, issue in review_issues.items():
        dim_to_issues[_issue_dimension(issue)][fid] = cast(Issue, issue)
    return dim_to_issues


def _batched_observe_issues(
    batch_dims: list[list[str]],
    dim_to_issues: dict[str, dict[str, Issue]],
) -> list[tuple[list[str], dict[str, Issue]]]:
    result: list[tuple[list[str], dict[str, Issue]]] = []
    for dims in batch_dims:
        if not dims:
            continue
        subset: dict[str, Issue] = {}
        for dim in dims:
            subset.update(dim_to_issues.get(dim, {}))
        if subset:
            result.append((dims, subset))
    return result


def group_issues_into_observe_batches(
    si: TriageInput,
    max_batches: int = 5,
) -> list[tuple[list[str], dict[str, Issue]]]:
    """Group observe issues into dimension-balanced batches."""
    review_issues = si.review_issues
    by_dim, dim_names = observe_dimension_breakdown(si)
    if len(dim_names) <= 1:
        return [(dim_names, cast(dict[str, Issue], dict(review_issues)))]

    batch_dims = _balanced_batch_dims(by_dim, dim_names, max_batches)
    dim_to_issues = _dimension_to_issues(review_issues)
    return _batched_observe_issues(batch_dims, dim_to_issues)


@dataclass
class AutoClusterSample:
    """A sampled auto-cluster for observe-stage verification."""

    cluster_name: str
    total_count: int
    sample_ids: list[str]
    sample_issues: dict[str, Issue]


__all__ = [
    "AutoClusterSample",
    "group_issues_into_observe_batches",
    "observe_dimension_breakdown",
]
