"""Shape validators for persisted detector-cache entries.

Loaders treat any malformed entry as a whole-slot cache miss so a
fingerprint-preserving corruption recomputes and heals instead of crashing
every later scan on a missing subscript.
"""

from __future__ import annotations


def _valid_cached_smell_entry(entry: object) -> bool:
    """Validate the fields ``make_smell_issues`` consumes from one entry."""
    if not isinstance(entry, dict):
        return False
    if not all(
        isinstance(entry.get(key), str) for key in ("id", "label", "severity")
    ):
        return False
    matches = entry.get("matches")
    if not isinstance(matches, list):
        return False
    return all(
        isinstance(match, dict)
        and isinstance(match.get("file"), str)
        and isinstance(match.get("line"), int)
        and not isinstance(match.get("line"), bool)
        for match in matches
    )


def _valid_cached_boilerplate_entry(entry: object) -> bool:
    """Validate the fields the boilerplate phase consumes from one entry.

    The phase subscripts ``id``/``distinct_files``/``window_size``/
    ``locations``/``sample`` and each location's ``file``/``line``; a
    fingerprint-preserving corruption of any of them must read as a cache
    miss (recompute and heal) instead of crashing every later scan.
    ``sample`` is only copied into the issue detail, so presence is its
    whole contract.
    """
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("id"), str):
        return False
    distinct_files = entry.get("distinct_files")
    if (
        not isinstance(distinct_files, int)
        or isinstance(distinct_files, bool)
        or distinct_files <= 0
    ):
        return False
    if "window_size" in entry:
        window_size = entry["window_size"]
        if (
            not isinstance(window_size, int)
            or isinstance(window_size, bool)
            or window_size <= 0
        ):
            return False
    if "sample" not in entry:
        return False
    locations = entry.get("locations")
    if not isinstance(locations, list) or not locations:
        return False
    return all(
        isinstance(location, dict)
        and isinstance(location.get("file"), str)
        and isinstance(location.get("line"), int)
        and not isinstance(location.get("line"), bool)
        for location in locations
    )


def _valid_cached_security_entry(entry: object) -> bool:
    """Validate the fields the security phase consumes from one entry.

    The zone filter subscripts ``file`` and issue construction subscripts
    ``file``/``tier``/``confidence``/``summary``, reading ``name``,
    ``detail`` and ``line`` when present; a fingerprint-preserving
    corruption of any of them must read as a cache miss (recompute and
    heal) instead of crashing every later scan.
    """
    if not isinstance(entry, dict):
        return False
    if not isinstance(entry.get("file"), str):
        return False
    if not isinstance(entry.get("summary"), str):
        return False
    if not isinstance(entry.get("confidence"), str):
        return False
    tier = entry.get("tier")
    if not isinstance(tier, int) or isinstance(tier, bool):
        return False
    if "name" in entry and not isinstance(entry["name"], str):
        return False
    if "line" in entry:
        line = entry["line"]
        if not isinstance(line, int) or isinstance(line, bool):
            return False
    if "detail" in entry and not isinstance(entry["detail"], dict):
        return False
    return True
