"""v4 -> v5 per-language scan-metadata migration helpers.

Split out of :mod:`amussis.engine._state.id_migration` so both modules stay
under the 500-line convention; ``id_migration`` keeps the public names.
"""

from typing import Any

from amussis.base.coercions import coerce_number
from amussis.engine.contracts.state_types import SCAN_METADATA_RESERVED_KEYS
from amussis.engine.state_lang import resolve_state_lang


_SCAN_ENTRY_FIELDS = (
    "scan_path",
    "last_scan",
    "scan_count",
    "deferred_scans_since_boundary",
    "last_deferred_scan",
    "scan_profile",
    "profile",
    "declared_detectors",
)

_SCAN_PROFILE_VALUES = frozenset({"objective", "full", "ci"})


def _entry_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _entry_count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    number = coerce_number(value)
    return max(0, int(number)) if number is not None else 0


def _normalized_scan_profile(source: dict[str, Any]) -> tuple[str, str] | None:
    scan_profile = _entry_text(source.get("scan_profile")) or _entry_text(
        source.get("profile")
    )
    if scan_profile is None:
        return None
    normalized = scan_profile.strip().lower()
    if normalized not in _SCAN_PROFILE_VALUES:
        return None
    key = "scan_profile" if "scan_profile" in source else "profile"
    return key, normalized


def _normalized_declared_detectors(source: dict[str, Any]) -> list[str] | None:
    raw_declared = source.get("declared_detectors")
    if not isinstance(raw_declared, (list, tuple, set, frozenset)):
        return None
    return sorted(
        {
            item.strip()
            for item in raw_declared
            if isinstance(item, str) and item.strip()
        }
    )


def normalize_lang_scan_entry(raw: object) -> dict[str, Any]:
    """Coerce one per-language scan-metadata mapping to the v5 entry shape."""
    source = raw if isinstance(raw, dict) else {}
    entry: dict[str, Any] = {
        "scan_path": _entry_text(source.get("scan_path")),
        "last_scan": _entry_text(source.get("last_scan")),
        "scan_count": _entry_count(source.get("scan_count")),
        "deferred_scans_since_boundary": _entry_count(
            source.get("deferred_scans_since_boundary")
        ),
        "last_deferred_scan": _entry_text(source.get("last_deferred_scan")),
    }
    # The scan profile is presentation state recorded by boundary scans.
    # Preserve a readable value under either spelling; absent or unreadable
    # stays absent so legacy entries keep their exact shape.
    profile = _normalized_scan_profile(source)
    if profile is not None:
        entry[profile[0]] = profile[1]
    # Declared detectors: present lists normalize sorted-unique; an absent
    # key stays absent (no coverage denominator may be fabricated).
    declared = _normalized_declared_detectors(source)
    if declared is not None:
        entry["declared_detectors"] = declared
    return entry


def _entry_is_default(entry: dict[str, Any]) -> bool:
    return entry == {
        "scan_path": None,
        "last_scan": None,
        "scan_count": 0,
        "deferred_scans_since_boundary": 0,
        "last_deferred_scan": None,
    }


def _has_v4_scan_scalars(state: dict[str, Any], metadata: object) -> bool:
    if any(key in state for key in ("last_scan", "scan_count", "scan_path")):
        return True
    return isinstance(metadata, dict) and (
        "last_deferred_scan" in metadata
        or "deferred_scans_since_boundary" in metadata
    )


def _pop_scan_scalars(
    state: dict[str, Any], working: dict[str, Any]
) -> tuple[dict[str, Any], set[str]]:
    missing = object()
    raw_scalars = {
        "scan_path": state.pop("scan_path", missing),
        "last_scan": state.pop("last_scan", missing),
        "scan_count": state.pop("scan_count", missing),
        "deferred_scans_since_boundary": working.pop(
            "deferred_scans_since_boundary", missing
        ),
        "last_deferred_scan": working.pop("last_deferred_scan", missing),
    }
    # A present top-level key is the old writer's latest word for that field
    # (even when it carries the default); an absent key only fills gaps.
    present_fields = {
        name for name, value in raw_scalars.items() if value is not missing
    }
    scalars = {
        name: (None if value is missing else value)
        for name, value in raw_scalars.items()
    }
    return scalars, present_fields


def _scan_entry_lang(state: dict[str, Any]) -> str:
    stamped = state.get("lang")
    lang = (
        resolve_state_lang(state)
        or (
            stamped.strip().lower()
            if isinstance(stamped, str) and stamped.strip()
            else None
        )
        or "unknown"
    )
    if lang in SCAN_METADATA_RESERVED_KEYS:
        return "unknown"
    return lang


def _merge_scan_entry(
    existing: dict[str, Any],
    folded: dict[str, Any],
    present_fields: set[str],
) -> dict[str, Any]:
    entry = normalize_lang_scan_entry(existing)
    for field_name in _SCAN_ENTRY_FIELDS:
        if field_name in present_fields:
            if field_name in folded:
                entry[field_name] = folded[field_name]
            else:
                entry.pop(field_name, None)
        elif field_name not in existing and field_name in folded:
            entry[field_name] = folded[field_name]
    return entry


def fold_v4_scan_scalars(state: dict[str, Any]) -> None:
    """Fold v4 scalar scan fields into ``scan_metadata[lang]`` in place.

    The v4 document carried the scan fields at the top level; v5 keys them
    per language (the document's own language, then ``"unknown"``).
    Idempotent: a v5 document passes through unchanged and an all-default
    fold creates no entry.
    """
    metadata = state.get("scan_metadata")
    if not _has_v4_scan_scalars(state, metadata):
        return
    working: dict[str, Any] = metadata if isinstance(metadata, dict) else {}
    scalars, present_fields = _pop_scan_scalars(state, working)
    lang = _scan_entry_lang(state)
    folded = normalize_lang_scan_entry(scalars)
    existing = working.get(lang)
    if isinstance(existing, dict):
        entry = _merge_scan_entry(existing, folded, present_fields)
    else:
        entry = folded
        if _entry_is_default(entry):
            state["scan_metadata"] = working
            return
    working[lang] = entry
    state["scan_metadata"] = working


def _validate_lang_scan_key(key: object) -> None:
    if not isinstance(key, str) or not key.strip() or key != key.strip().lower():
        raise ValueError(f"state.scan_metadata language key {key!r} is not normalized")


def _validate_non_negative_int_field(
    key: str,
    entry: dict[str, Any],
    field_name: str,
) -> None:
    if field_name not in entry:
        return
    value = entry[field_name]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(
            f"state.scan_metadata[{key}].{field_name} must be a non-negative int"
        )


def _validate_optional_str_field(
    key: str,
    entry: dict[str, Any],
    field_name: str,
) -> None:
    if field_name not in entry:
        return
    value = entry[field_name]
    if value is not None and not isinstance(value, str):
        raise ValueError(
            f"state.scan_metadata[{key}].{field_name} must be a string or null"
        )


def _validate_lang_scan_entry_fields(key: str, entry: dict[str, Any]) -> None:
    for field_name in ("scan_count", "deferred_scans_since_boundary"):
        _validate_non_negative_int_field(key, entry, field_name)
    for field_name in (
        "scan_path",
        "last_scan",
        "last_deferred_scan",
        "scan_profile",
        "profile",
    ):
        _validate_optional_str_field(key, entry, field_name)


def _validate_declared_detectors(key: str, entry: dict[str, Any]) -> None:
    if "declared_detectors" not in entry:
        return
    declared = entry["declared_detectors"]
    if not isinstance(declared, list) or not all(
        isinstance(item, str) for item in declared
    ):
        raise ValueError(
            f"state.scan_metadata[{key}].declared_detectors must be a list of strings"
        )


def validate_lang_scan_entries(metadata: object) -> None:
    """Refuse malformed per-language scan entries (post-normalize shape).

    Loaders normalize before validating, but ``save_state`` validates a
    mutator's in-memory document directly — a negative count or a
    non-normalized language key set there must fail the write, not drift
    into the file. Reserved (project-level) keys are not entries.
    """
    if not isinstance(metadata, dict):
        return
    for key, entry in metadata.items():
        if key in SCAN_METADATA_RESERVED_KEYS or not isinstance(entry, dict):
            continue
        _validate_lang_scan_key(key)
        _validate_lang_scan_entry_fields(key, entry)
        _validate_declared_detectors(key, entry)


def normalize_v5_scan_metadata(state: dict[str, Any]) -> None:
    """Fold v4 scalars, then normalize every per-language entry in place."""
    fold_v4_scan_scalars(state)
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        return
    for key in list(metadata):
        if key not in SCAN_METADATA_RESERVED_KEYS and isinstance(metadata[key], dict):
            metadata[key] = normalize_lang_scan_entry(metadata[key])


def migrate_v4_to_v5(state: dict[str, Any]) -> None:
    """Reshape a v4 document to v5: scalar scan fields become per-language.

    Records, history rows, and scores are untouched — only the scan ledger
    moves. The version stamp itself is the ladder's job.
    """
    fold_v4_scan_scalars(state)


__all__ = [
    "fold_v4_scan_scalars",
    "migrate_v4_to_v5",
    "normalize_lang_scan_entry",
    "normalize_v5_scan_metadata",
    "validate_lang_scan_entries",
]
