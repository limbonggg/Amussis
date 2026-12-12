"""Behavioral hotspot multiplier for work-queue ranking."""

from __future__ import annotations

from collections.abc import Mapping

_DENSITY_SATURATION = 5.0
_MAX_BOOST = 0.5


def _normalize_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def _churn_percentile(
    churn_values: list[int], churn: int
) -> float:
    """Share of files churned at or below ``churn``, remapped to 0..1.

    Tied files share one rank. A distribution with a single file carries
    no relative-hotness signal and maps to 0.
    """
    if len(churn_values) <= 1 or churn <= 0:
        return 0.0
    below_or_equal = sum(1 for value in churn_values if value <= churn)
    return (below_or_equal - 1) / (len(churn_values) - 1)


def behavioral_multiplier(
    file_path: str,
    churn: Mapping[str, int],
    issue_counts: Mapping[str, int],
) -> float:
    """Hot-file boost in ``[1.0, 1.5]``: churn percentile × problem density.

    ``1.0 + 0.5 * churn_percentile * density_factor`` where the density
    factor saturates at five open issues in the file. Pure and
    deterministic: empty churn, an untracked file, or zero issues all
    return the neutral ``1.0``.
    """
    normalized = _normalize_path(file_path)
    if not normalized or not churn:
        return 1.0
    file_churn = churn.get(normalized, 0)
    if file_churn <= 0:
        return 1.0
    normalized_counts = {
        _normalize_path(path): count for path, count in issue_counts.items()
    }
    density_factor = min(
        1.0, max(0, normalized_counts.get(normalized, 0)) / _DENSITY_SATURATION
    )
    if density_factor <= 0.0:
        return 1.0
    churn_values = [value for value in churn.values() if value > 0]
    percentile = _churn_percentile(churn_values, file_churn)
    if percentile <= 0.0:
        return 1.0
    multiplier = 1.0 + _MAX_BOOST * percentile * density_factor
    return min(1.5, max(1.0, multiplier))


__all__ = ["behavioral_multiplier"]
