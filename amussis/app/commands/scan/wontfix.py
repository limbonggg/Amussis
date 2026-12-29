"""Stale-wontfix scan augmentation helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis import state as state_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import resolve_path
from amussis.base.enums import Status
from amussis.state_io import work_items_of
from amussis.engine.contracts.state_reads import scan_count_for_lang

_STRUCTURAL_COMPLEXITY_GROWTH_THRESHOLD = 10
_STRUCTURAL_LOC_GROWTH_THRESHOLD = 50


def _in_scan_scope(filepath: str, scan_path: Path, *, project_root: Path) -> bool:
    if scan_path.resolve() == project_root.resolve():
        return True
    full = Path(resolve_path(filepath))
    root = scan_path.resolve()
    return full == root or root in full.parents


def _to_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _growth_pair(
    old: float | None, new: float | None, threshold: float
) -> dict[str, float] | None:
    if old is None or new is None or not (new >= old + threshold):
        return None
    return {"from": old, "to": new}


def _structural_growth_details(
    snapshot: dict[str, Any],
    current: dict[str, Any],
) -> dict[str, dict[str, float]]:
    """Return structural drift details for wontfix issues."""
    snapshot_detail = (
        coerce_mapping(snapshot.get("detail")) if isinstance(snapshot.get("detail"), dict) else {}
    )
    current_detail = (
        coerce_mapping(current.get("detail")) if isinstance(current.get("detail"), dict) else {}
    )
    drift: dict[str, dict[str, float]] = {}

    complexity = _growth_pair(
        _to_float(snapshot_detail.get("complexity_score")),
        _to_float(current_detail.get("complexity_score")),
        _STRUCTURAL_COMPLEXITY_GROWTH_THRESHOLD,
    )
    if complexity is not None:
        drift["complexity_score"] = complexity

    loc = _growth_pair(
        _to_float(snapshot_detail.get("loc")),
        _to_float(current_detail.get("loc")),
        _STRUCTURAL_LOC_GROWTH_THRESHOLD,
    )
    if loc is not None:
        drift["loc"] = loc

    return drift


def _wontfix_staleness_reasons(
    previous: dict[str, Any],
    current: dict[str, Any],
    *,
    since_scan: int,
    decay_scans: int,
) -> tuple[list[str], dict[str, dict[str, float]]]:
    """Determine why a wontfix issue is stale and compute structural drift."""
    reasons: list[str] = []
    if decay_scans > 0 and since_scan >= decay_scans:
        reasons.append("scan_decay")

    drift: dict[str, dict[str, float]] = {}
    if previous.get("detector") == "structural":
        snapshot = previous.get("wontfix_snapshot")
        if isinstance(snapshot, dict):
            drift = _structural_growth_details(snapshot, current)
            if drift:
                reasons.append("severity_drift")

    return reasons, drift


def _format_drift_summary(drift: dict[str, dict[str, float]]) -> str:
    """Format structural drift metrics into a human-readable suffix."""
    parts = []
    if "complexity_score" in drift:
        comp = drift["complexity_score"]
        parts.append(f"complexity {comp['from']:.0f}->{comp['to']:.0f}")
    if "loc" in drift:
        loc = drift["loc"]
        parts.append(f"loc {loc['from']:.0f}->{loc['to']:.0f}")
    return f"; drift: {', '.join(parts)}" if parts else ""


def _build_stale_wontfix_issue(
    issue_id: str,
    previous: dict[str, Any],
    *,
    reasons: list[str],
    drift: dict[str, dict[str, float]],
    since_scan: int,
) -> dict[str, Any]:
    """Construct a stale_wontfix issue from staleness metadata."""
    tier = 4 if "severity_drift" in reasons else 3
    confidence = "high" if "severity_drift" in reasons else "medium"
    reason_text = " + ".join(reasons)
    summary = (
        f"Stale wontfix ({reason_text}): re-triage `{issue_id}` "
        f"(last reviewed {since_scan} scans ago)"
    )
    summary += _format_drift_summary(drift)

    return state_mod.make_issue(
        "stale_wontfix",
        previous.get("file", ""),
        issue_id,
        tier=tier,
        confidence=confidence,
        summary=summary,
        detail={
            "subtype": "stale_wontfix",
            "original_issue_id": issue_id,
            "original_detector": previous.get("detector"),
            "reasons": reasons,
            "scans_since_wontfix": since_scan,
            "drift": drift,
        },
    )


def _monitored_wontfix(
    issue_id: str,
    previous: object,
    current_by_id: dict[Any, dict[str, Any]],
    *,
    scan_path: Path,
    project_root: Path,
) -> dict[str, Any] | None:
    if not isinstance(previous, dict):
        return None
    if previous.get("status") != Status.WONTFIX:
        return None
    if issue_id not in current_by_id:
        return None
    if not _in_scan_scope(
        str(previous.get("file", "")),
        scan_path,
        project_root=project_root,
    ):
        return None
    return previous


def _stale_wontfix_for_item(
    issue_id: str,
    previous: dict[str, Any],
    current: dict[str, Any],
    *,
    state: state_mod.StateModel,
    decay_scans: int,
) -> dict[str, Any] | None:
    issue_lang = current.get("lang")
    scan_count = scan_count_for_lang(
        state, issue_lang if isinstance(issue_lang, str) else None
    )
    since_scan = scan_count - int(previous.get("wontfix_scan_count", scan_count) or 0)
    since_scan = max(since_scan, 0)
    reasons, drift = _wontfix_staleness_reasons(
        previous,
        current,
        since_scan=since_scan,
        decay_scans=decay_scans,
    )
    if not reasons:
        return None
    return _build_stale_wontfix_issue(
        issue_id,
        previous,
        reasons=reasons,
        drift=drift,
        since_scan=since_scan,
    )


def augment_with_stale_wontfix_issues(
    issues: list[dict[str, Any]],
    *,
    state: state_mod.StateModel,
    scan_path: Path,
    project_root: Path,
    decay_scans: int,
) -> tuple[list[dict[str, Any]], int]:
    """Append re-triage issues for stale or worsening wontfix debt."""
    existing: object = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not isinstance(existing, dict):
        return issues, 0

    current_by_id = {
        issue.get("id"): issue
        for issue in issues
        if issue.get("id")
    }
    augmented = list(issues)
    monitored = 0

    for issue_id, previous in existing.items():
        eligible = _monitored_wontfix(
            issue_id,
            previous,
            current_by_id,
            scan_path=scan_path,
            project_root=project_root,
        )
        if eligible is None:
            continue
        monitored += 1
        stale = _stale_wontfix_for_item(
            issue_id,
            eligible,
            current_by_id[issue_id],
            state=state,
            decay_scans=decay_scans,
        )
        if stale is not None:
            augmented.append(stale)

    return augmented, monitored


__all__ = ["augment_with_stale_wontfix_issues"]
