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


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _has_type(value: object, expected: type) -> bool:
    """True when *value* has *expected* type, rejecting ``bool`` as ``int``."""
    return isinstance(value, expected) and (
        expected is not int or not isinstance(value, bool)
    )


def _optional_type_field(entry: dict, key: str, expected: type) -> bool:
    return key not in entry or _has_type(entry[key], expected)


def _optional_positive_int(entry: dict, key: str) -> bool:
    return key not in entry or _is_positive_int(entry[key])


def _is_file_line_record(record: object) -> bool:
    return (
        isinstance(record, dict)
        and isinstance(record.get("file"), str)
        and _has_type(record.get("line"), int)
    )


def _boilerplate_entry_fields_valid(entry: dict) -> bool:
    if not isinstance(entry.get("id"), str):
        return False
    if not _is_positive_int(entry.get("distinct_files")):
        return False
    if not _optional_positive_int(entry, "window_size"):
        return False
    return "sample" in entry


def _valid_boilerplate_locations(entry: dict) -> bool:
    locations = entry.get("locations")
    return (
        isinstance(locations, list)
        and bool(locations)
        and all(_is_file_line_record(location) for location in locations)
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
    return _boilerplate_entry_fields_valid(
        entry
    ) and _valid_boilerplate_locations(entry)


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
    if not all(
        isinstance(entry.get(key), str) for key in ("file", "summary", "confidence")
    ):
        return False
    if not _has_type(entry.get("tier"), int):
        return False
    return (
        _optional_type_field(entry, "name", str)
        and _optional_type_field(entry, "line", int)
        and _optional_type_field(entry, "detail", dict)
    )
