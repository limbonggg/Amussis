"""Helpers for post-scan warning and score-integrity reporting."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_count
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_delta
from amussis.state_scoring import ScoreSnapshot


def _append_optional(warnings: list[str], warning: str | None) -> None:
    if warning is not None:
        warnings.append(warning)


def _reopened_warning(diff: dict[str, Any]) -> str | None:
    if diff["reopened"] > 5:
        return f"{diff['reopened']} issues reopened — was a previous fix reverted?"
    return None


def _cascade_warning(
    diff: dict[str, Any],
    prior_scans: Any,
    new_assessment_requests: int,
) -> str | None:
    # A cascade is by definition new issues *following an earlier scan*.  On
    # the first scan every issue is new, so the heuristic below cannot say
    # anything — ``scan_count`` is read after the merge advanced it, so 1
    # means this scan is the project's first.  A corrupt count reads as 0 and
    # degrades the same way: a warning is never better than silence.
    if prior_scans <= 1:
        return None
    new_count = coerce_count(diff.get("new")) or 0
    new_count = max(new_count - (coerce_count(new_assessment_requests) or 0), 0)
    if new_count > 10 and diff["auto_resolved"] < 3:
        return f"{new_count} new issues with few resolutions — likely cascading."
    return None


def _chronic_reopener_warning(diff: dict[str, Any]) -> str | None:
    chronic = diff.get("chronic_reopeners", [])
    chronic_count = len(chronic) if isinstance(chronic, list) else chronic
    if chronic_count > 0:
        return (
            f"⟳ {chronic_count} chronic reopener"
            f"{'s' if chronic_count != 1 else ''} — "
            "run `amussis show --chronic` to see them."
        )
    return None


def _score_integrity_confidence_reduced(score_confidence: object) -> bool:
    if not isinstance(score_confidence, dict):
        return False
    return str(score_confidence.get("status", "full")).lower() == "reduced"


def _score_integrity_degraded(scoring_integrity: object) -> bool:
    if not isinstance(scoring_integrity, dict):
        return False
    return bool(scoring_integrity.get("degraded"))


def _score_strict_gap(scores: ScoreSnapshot) -> float:
    overall = scores.overall
    strict = scores.strict
    if overall is None or strict is None:
        return 0.0
    return display_delta(overall, strict)


def _wontfix_percentage(stats: Mapping[str, Any], wontfix: int) -> int:
    actionable = (
        stats.get("open", 0)
        + wontfix
        + stats.get("fixed", 0)
        + stats.get("auto_resolved", 0)
        + stats.get("false_positive", 0)
    )
    if not actionable:
        return 0
    return round(wontfix / actionable * 100)


def _name_preview(names: list[str]) -> str:
    preview = ", ".join(names[:3])
    if len(names) > 3:
        preview += f", +{len(names) - 3} more"
    return preview


def _scoring_integrity_reason(scoring_integrity: dict) -> str:
    raw_reason = scoring_integrity.get("reason") or ""
    return str(raw_reason).strip()


def _print_scoring_integrity_banner(
    names: list[str], preview: str, reason: str
) -> None:
    plural = "s" if len(names) != 1 else ""
    if reason:
        print(
            colorize(
                f"  ⚠ {len(names)} detector{plural} ({preview}): "
                f"{safe_display(reason, limit=0)}",
                "yellow",
            )
        )
        return
    print(
        colorize(
            f"  ⚠ {len(names)} detector{plural} reported findings without a scan "
            f"denominator ({preview})",
            "yellow",
        )
    )


def _scoring_integrity_advice(reason: str) -> tuple[bool, bool]:
    clauses = [part.strip() for part in reason.split(";") if part.strip()]
    fresh = not clauses or any(
        "without a scan denominator" in part for part in clauses
    )
    kept = any("without a scan denominator" not in part for part in clauses)
    return fresh, kept


def _print_scoring_integrity_advice(fresh: bool, kept: bool) -> None:
    if fresh:
        print(
            colorize(
                "    Their scores use a synthesized denominator — treat them as a lower bound.",
                "dim",
            )
        )
    if kept:
        print(
            colorize(
                "    The recorded denominator is kept as-is — scores sharing it "
                "rest on incomplete evidence.",
                "dim",
            )
        )
