"""Shared Bandit denominator and zone-exclusion contract.

Findings and scanned-file coverage must use the same population: a file
Bandit measured in an excluded zone (test/config/generated/vendor) is not a
security check for the score. Keeping the predicate here prevents the
finding filter and the metrics denominator from drifting apart.
"""

from __future__ import annotations

from amussis.base.discovery.file_paths import rel_to_project
from amussis.engine.contracts.zones import EXCLUDED_ZONES, FileZoneMap, Zone


def normalize_bandit_path(filepath: str) -> str:
    """Anchor a Bandit-reported path at the project root, absolute or relative."""
    return rel_to_project(filepath)


def is_excluded_security_zone(zone: Zone) -> bool:
    """Return True when a zone's findings are outside security coverage."""
    return zone in EXCLUDED_ZONES


def count_scanned_files(
    metrics: dict[str, object],
    zone_map: FileZoneMap | None,
) -> int:
    """Count Bandit metric files inside the scored security population."""
    files_scanned = 0
    for key in metrics:
        if not isinstance(key, str):
            continue
        if key == "_totals" or key.endswith("_totals"):
            continue
        if zone_map is not None and is_excluded_security_zone(
            zone_map.get(normalize_bandit_path(key))
        ):
            continue
        files_scanned += 1
    return files_scanned


__all__ = [
    "count_scanned_files",
    "is_excluded_security_zone",
    "normalize_bandit_path",
]
