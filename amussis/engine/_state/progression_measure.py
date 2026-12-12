"""Measurement-only scan progression envelope.

Split from ``progression_events`` by the module-size ratchet: the lane's
builder is self-contained (it reuses the shared envelope/snapshot helpers)
and its event type must stay distinct from ``scan_complete`` so consumers
that count full scans never read a measurement as one.
"""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_number
from amussis.engine._state.progression_events import (
    _dimensions_snapshot,
    _make_envelope,
    _open_issue_count,
)


def build_measure_only_scan_event(
    state: dict[str, Any],
    diff: dict[str, Any],
    *,
    lang: str | None,
    phase_before: str | None,
    phase_after: str | None,
    prev_dimension_scores: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Envelope for a measurement-only scan completion.

    A measurement refreshes mechanical truth without lifecycle semantics,
    so its progression event is distinct from ``scan_complete``. The
    payload carries the same diff and dimension snapshots a full scan
    reports, under the lane's own event type.
    """
    payload: dict[str, Any] = {
        "dimension_scores": _dimensions_snapshot(state),
        "scan_diff": {
            "new": diff.get("new", 0),
            "auto_resolved": diff.get("auto_resolved", 0),
            "reopened": diff.get("reopened", 0),
            "total_current": diff.get("total_current", 0),
        },
        "open_count": _open_issue_count(state),
        "lang": lang,
        "measure_only": True,
    }
    if prev_dimension_scores:
        payload["prev_dimension_scores"] = prev_dimension_scores
        deltas: dict[str, float] = {}
        for dim_key, cur in payload["dimension_scores"].items():
            prev_dim = prev_dimension_scores.get(dim_key, {})
            cur_strict = coerce_number(cur.get("strict"))
            prev_strict = coerce_number(prev_dim.get("strict"))
            if cur_strict is not None and prev_strict is not None:
                deltas[dim_key] = round(cur_strict - prev_strict, 2)
        if deltas:
            payload["dimension_deltas"] = deltas
    return _make_envelope(
        "measure_only_scan_completed",
        state,
        source_command="scan",
        phase_before=phase_before,
        phase_after=phase_after,
        payload=payload,
    )


__all__ = ["build_measure_only_scan_event"]
