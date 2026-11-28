"""Formatting helpers for show command rendering."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import islice
from typing import Any

from amussis.base.coercions import coerce_line_numbers
from amussis.base.output.terminal import safe_display

DetailFormatter = Callable[[Any], str]


def _safe_join(values: Iterable[object], *, cap: int | None = None) -> str:
    """Join external values on one line, sanitising each before the separator."""
    items = values if cap is None else islice(values, cap)
    return ", ".join(safe_display(item, limit=0) for item in items)


def _render_evidence(value: object) -> str:
    """Render evidence one item per line, cleaning each item before the join."""
    if isinstance(value, list):
        return "\n      ".join(safe_display(item, limit=0) for item in value[:5])
    return safe_display(value, limit=0)[:200]


#: ``(detail key, label, renderer)``.  A renderer receives one payload value
#: and must return a single line; ``None`` renders the scalar value itself.
#: Payload prose is repository-controlled, so every branch sanitises through
#: ``safe_display`` before any formatter-authored join.  Deliberate per-site
#: caps (suggestion 200, review 80, previews) are applied after cleaning so a
#: truncated payload can never leave half an escape sequence behind.
DETAIL_DISPLAY: list[tuple[str, str, DetailFormatter | None]] = [
    ("line", "line", None),
    ("lines", "lines", lambda v: _safe_join(v, cap=5)),
    ("category", "category", None),
    ("importers", "importers", None),
    ("count", "count", None),
    ("kind", "kind", None),
    ("signals", "signals", lambda v: _safe_join(v, cap=3)),
    ("concerns", "concerns", lambda v: _safe_join(v, cap=3)),
    ("hook_total", "hooks", None),
    ("prop_count", "props", None),
    ("smell_id", "smell", None),
    ("target", "target", None),
    ("sole_tool", "sole tool", None),
    ("direction", "direction", None),
    ("family", "family", None),
    ("patterns_used", "patterns", _safe_join),
    (
        "related_files",
        "related files",
        lambda v: _safe_join(v, cap=5)
        + (f" +{len(v) - 5}" if len(v) > 5 else ""),
    ),
    ("suggestion", "suggestion", lambda v: safe_display(v, limit=0)[:200]),
    ("evidence", "evidence", _render_evidence),
    ("review", "review", lambda v: safe_display(v, limit=0)[:80]),
    ("majority", "majority", None),
    ("minority", "minority", None),
    ("outliers", "outliers", lambda v: _safe_join(v, cap=5)),
]


def _append_fn_pair_detail(parts: list[str], detail: dict) -> None:
    if not detail.get("fn_a"):
        return
    a, b = detail["fn_a"], detail["fn_b"]
    a_name = safe_display(a["name"], limit=0)
    b_name = safe_display(b["name"], limit=0)
    a_line = safe_display(a.get("line", ""), limit=0)
    b_line = safe_display(b.get("line", ""), limit=0)
    parts.append(f"{a_name}:{a_line} ↔ {b_name}:{b_line}")


def _append_pattern_evidence(parts: list[str], detail: dict) -> None:
    pattern_evidence = detail.get("pattern_evidence")
    if not isinstance(pattern_evidence, dict) or not pattern_evidence:
        return
    summary_parts = []
    for pattern_name, hits in pattern_evidence.items():
        if isinstance(hits, list):
            summary_parts.append(
                f"{safe_display(pattern_name, limit=0)}:{len(hits)} file(s)"
            )
    if summary_parts:
        parts.append(f"evidence: {', '.join(summary_parts)}")


def format_detail(detail: object) -> list[str]:
    """Build display parts from a finding's detail payload.

    Each part is one terminal line except the evidence list, whose
    ``"\\n      "`` separators are authored here: items are cleaned before the
    join, so a hostile item cannot break the layout or inject a line.
    """
    if isinstance(detail, str):
        return [f"detail: {safe_display(detail, limit=0)}"] if detail else []
    if not isinstance(detail, dict):
        return []

    parts: list[str] = []
    for key, label, formatter in DETAIL_DISPLAY:
        value = detail.get(key)
        if key == "lines":
            # Persisted coordinates are input: a scalar, dict, or bool must
            # read as a list here, never reach ``_safe_join``'s ``islice``.
            value = coerce_line_numbers(value) or None
        if value is None or value == 0:
            if key == "importers" and value is not None:
                parts.append(f"{label}: {safe_display(value, limit=0)}")
            continue
        rendered = formatter(value) if formatter else safe_display(value, limit=0)
        parts.append(f"{label}: {rendered}")

    _append_fn_pair_detail(parts, detail)
    _append_pattern_evidence(parts, detail)

    return parts


def suppressed_match_estimate(pattern: object, hidden_by_detector: object) -> int:
    """Estimate hidden-match count for a show pattern using detector-level noise totals."""
    if not isinstance(pattern, str) or not isinstance(hidden_by_detector, dict):
        return 0
    detector = pattern.split("::", 1)[0]
    return int(hidden_by_detector.get(detector, 0))


__all__ = ["DETAIL_DISPLAY", "format_detail", "suppressed_match_estimate"]
