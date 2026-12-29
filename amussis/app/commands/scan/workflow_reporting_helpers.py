"""Helpers for scan workflow reporting and merge preparation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.app.commands.scan.workflow_reporting import ScanRuntime

from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.base.output.terminal import colorize
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot


def scope_narrowing_disclosure(
    prev_scan_path: object,
    new_scan_path: str,
    *,
    carried_open: int,
) -> str | None:
    """Describe a scan-scope narrowing, or ``None`` when the scope did not narrow.

    Narrowing is a prefix change toward a proper subdirectory of the
    previously persisted scope (``.`` -> ``src/sub``, ``src`` -> ``src/sub``).
    A same-scope re-scan, a widening, and a disjoint repoint are not
    narrowings and disclose nothing here; disjoint repoints are already
    surfaced through the non-comparable score snapshot in
    :func:`merge_scan_results`. The message states the carried count so the
    operator sees that the headline still counts those findings.
    """
    if not isinstance(prev_scan_path, str) or not prev_scan_path:
        return None
    prev = prev_scan_path.rstrip("/")
    new = new_scan_path.rstrip("/")
    if prev == new:
        return None
    if prev not in (".", "") and not new.startswith(prev + "/"):
        return None
    noun = "finding" if carried_open == 1 else "findings"
    return (
        f"Scan scope narrowed: {prev_scan_path} -> {new_scan_path}. "
        f"{carried_open} open {noun} outside the new scope are carried and "
        "still counted in the headline scores; exclude them explicitly "
        "(zone/exclude) to stop counting them."
    )


def print_scope_narrowing_disclosure(message: str | None) -> None:
    """Print the narrowing disclosure loudly in the scan output itself."""
    if message:
        print(colorize(f"  ! {message}", "yellow"))


def _attested_excludes(config: ConfigView) -> tuple[str, ...]:
    """Operator-attested exclude patterns from the effective scan config.

    ``exclude`` is an operator-scope key: only ``amussis exclude`` writes
    it, under the same judgment attestation ``suppress`` requires. So the
    persisted config list — not the combined CLI+config discovery scope — is
    what makes a scan-time exclusion verified. A legacy non-list value (a
    bare string, say) carries no usable pattern list: it normalizes to empty,
    which keeps the strict exemption out of reach rather than iterating the
    string character by character or raising mid-scan.
    """
    raw = config.get("exclude")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(p for p in raw if isinstance(p, str) and p)


def _is_slot_map(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(item, dict) for item in value.values()
    )


def _merge_legacy_slots(
    detectors: dict[str, Any], legacy: dict[Any, Any]
) -> None:
    for detector, slots in legacy.items():
        if not isinstance(slots, dict):
            continue
        if not _is_slot_map(slots):
            # A pre-salt flat payload cannot be attributed to a language;
            # hand it over whole and let ``_detector_cache`` purge it.
            detectors.setdefault(detector, slots)
            continue
        current = detectors.get(detector)
        if not isinstance(current, dict) or not _is_slot_map(current):
            detectors[detector] = dict(slots)
            continue
        for lang_name, payload in slots.items():
            current.setdefault(lang_name, payload)


def _has_provisional_expiry(payload: dict[Any, Any]) -> bool:
    return "provisional_until_scan" in payload or bool(
        payload.get("provisional_override")
    )


def _provisional_stamp_is_future(
    expires_at: object, current_scan_index: int
) -> bool:
    return (
        isinstance(expires_at, int)
        and not isinstance(expires_at, bool)
        and expires_at > current_scan_index
    )


def _previous_merge_snapshot(
    runtime: ScanRuntime, path_changed: bool
) -> tuple[ScoreSnapshot, dict[str, Any]]:
    if not path_changed:
        prev = measured_score_snapshot(runtime.state)
        prev_dim_scores = coerce_mapping(runtime.state.get("dimension_scores"))
    else:
        prev = ScoreSnapshot(None, None, None, None)
        prev_dim_scores = {}
    return prev, prev_dim_scores


def _update_zone_distribution(runtime: ScanRuntime, deleted_only: bool) -> None:
    if runtime.lang and runtime.lang.zone_map is not None and not deleted_only:
        runtime.state["zone_distribution"] = runtime.lang.zone_map.counts()


def _semantic_corrections(runtime: ScanRuntime, scan_path_rel: str) -> Any:
    if (
        runtime.lang is not None
        and scan_path_rel == "."
        and runtime.scoped_files is None
    ):
        return getattr(runtime.lang, "semantic_corrections", None)
    return None


def _partial_scope_label(runtime: ScanRuntime) -> str | None:
    return (
        f"changed-since:{runtime.changed_since_ref}"
        if runtime.changed_since_ref
        else None
    )
