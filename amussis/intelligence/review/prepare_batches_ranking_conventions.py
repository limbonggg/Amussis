"""Naming and convention-outlier scorers for review evidence ranking.

Split from ``prepare_batches_ranking`` for the module-size ratchet; the
facade remains ``prepare_batches_ranking``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .prepare_batches_ranking_helpers import _items

if TYPE_CHECKING:
    from amussis.intelligence.review._context.models import HolisticContext


def _sibling_outlier_award(outlier: object, path: str) -> float:
    if not isinstance(outlier, Mapping) or outlier.get("file") != path:
        return 0.0
    return 10.0 + len(outlier.get("missing", []) or [])


def _add_sibling_outlier_scores(
    score: float, ctx: HolisticContext, path: str
) -> float:
    sibling = ctx.conventions.get("sibling_behavior", {})
    if not isinstance(sibling, Mapping):
        return score
    for dim_info in sibling.values():
        if not isinstance(dim_info, Mapping):
            continue
        for outlier in dim_info.get("outliers", []) or []:
            score += _sibling_outlier_award(outlier, path)
    return score


def _naming_drift_profile_names(
    ctx: HolisticContext, directory: str
) -> list[Any] | None:
    profiles = ctx.structure.get("directory_profiles", {})
    if not isinstance(profiles, Mapping):
        return None
    profile = profiles.get(directory)
    if not isinstance(profile, Mapping):
        return None
    names = profile.get("files", [])
    return names if isinstance(names, list) else None


def _add_naming_drift_entry_scores(
    score: float, ctx: HolisticContext, entry: object, path: str
) -> float:
    if not isinstance(entry, Mapping):
        return score
    directory = str(entry.get("directory", ""))
    names = _naming_drift_profile_names(ctx, directory)
    if names is None:
        return score
    base = directory.rstrip("/")
    for fname in names:
        if isinstance(fname, str) and (
            f"{base}/{fname}" == path or fname == path.rsplit("/", 1)[-1]
        ):
            score += 8.0
    return score


def _add_naming_drift_scores(
    score: float, ctx: HolisticContext, path: str
) -> float:
    files = ctx.conventions.get("naming_drift", [])
    if isinstance(files, list):
        for entry in files:
            score = _add_naming_drift_entry_scores(score, ctx, entry, path)
    return score


def _score_naming_quality(path: str, ctx: HolisticContext) -> float:
    """Rubric: vocabulary divergence from codebase norms, name/behaviour
    mismatch. Naming-drift directories and sibling outliers are the signal;
    a drift-directory representative outranks a duplicate-cluster file."""
    score = _add_sibling_outlier_scores(0.0, ctx, path)
    return _add_naming_drift_scores(score, ctx, path)


def _score_convention_outlier(path: str, ctx: HolisticContext) -> float:
    """Rubric: style islands, sibling protocol drift, mixed export patterns.
    Sibling outliers first (behavioural drift), then duplicate-cluster
    representatives (copy-paste islands)."""
    score = _score_naming_quality(path, ctx)
    for entry in _items(ctx.conventions, "duplicate_clusters"):
        files = entry.get("files", [])
        if isinstance(files, list) and path in files:
            score += 6.0
    return score
