"""Post-scan narrative and integrity reporting."""

from __future__ import annotations

from typing import Any

from amussis import state as state_mod
from amussis.base.coercions import coerce_confidence, coerce_count, coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE, ConfigView
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_delta
from amussis.state_ops import is_assessment_request
from amussis.state_io import StateModel
from amussis.state_score_snapshot import measured_score_snapshot
from amussis.engine.plan_state import has_living_plan, load_plan
import amussis.intelligence.narrative.core as narrative_mod


def _current_scan_coverage(state: StateModel, lang) -> dict[str, Any]:
    scan_coverage = coerce_mapping(state.get("scan_coverage"))
    lang_name = getattr(lang, "name", None) if lang is not None else None
    if isinstance(lang_name, str) and lang_name:
        entry = scan_coverage.get(lang_name, {})
        return entry if isinstance(entry, dict) else {}
    return {}


def _coverage_reduction_warnings(state: StateModel, lang) -> list[str]:
    coverage = _current_scan_coverage(state, lang)
    detectors = coerce_mapping(coverage.get("detectors"))

    warnings: list[str] = []
    for detector, payload in detectors.items():
        if not isinstance(payload, dict):
            continue
        status = str(payload.get("status", "full")).strip().lower()
        confidence = coerce_confidence(payload.get("confidence"), default=1.0)
        if status != "reduced" and confidence >= 1.0:
            continue

        summary = str(payload.get("summary", "")).strip()
        impact = str(payload.get("impact", "")).strip()
        remediation = str(payload.get("remediation", "")).strip()
        detector_label = str(detector).strip() or "detector"

        line = f"Coverage reduced ({detector_label}): {summary or 'reduced detector confidence.'}"
        if impact:
            line += f" Repercussion: {impact}"
        if remediation:
            line += f" Fix: {remediation}"
        warnings.append(line)
    return warnings


def count_new_assessment_requests(
    current_issues: list[dict[str, Any]], pre_scan_ids: set[str]
) -> int:
    """Count assessment requests the merge had never seen before.

    The ID delta is the only exact answer.  ``make_issue`` stamps
    ``first_seen`` during the detector phase while ``merge_scan`` stamps
    ``last_scan`` later, and both use second precision, so comparing
    timestamps silently subtracts 0 on any scan that crosses a second
    boundary.  An item only counts when its stable ID was absent from the
    pre-merge snapshot, so a regenerated request for an already-tracked
    dimension is not "new" cascade evidence.

    Ignored requests are counted here even though ``diff["new"]`` excludes
    them; an operator who suppresses synthetic review work has already
    declared it noise, so discounting it from the cascade heuristic is the
    semantically correct direction.  The caller clamps at zero.
    """
    return sum(
        1
        for issue in current_issues
        if isinstance(issue, dict)
        and issue.get("id") not in pre_scan_ids
        and is_assessment_request(issue)
    )


def _post_scan_warnings(
    diff: dict[str, Any],
    state: StateModel,
    lang,
    *,
    new_assessment_requests: int = 0,
) -> list[str]:
    """Build post-scan warning list shown above narrative output."""
    warnings: list[str] = []
    if diff["reopened"] > 5:
        warnings.append(
            f"{diff['reopened']} issues reopened — was a previous fix reverted?"
        )
    # A cascade is by definition new issues *following an earlier scan*.  On
    # the first scan every issue is new, so the heuristic below cannot say
    # anything — ``scan_count`` is read after the merge advanced it, so 1
    # means this scan is the project's first.  A corrupt count reads as 0 and
    # degrades the same way: a warning is never better than silence.
    prior_scans = state.get("scan_count", 0)
    new_count = coerce_count(diff.get("new")) or 0
    if prior_scans > 1:
        new_count = max(new_count - (coerce_count(new_assessment_requests) or 0), 0)
        if new_count > 10 and diff["auto_resolved"] < 3:
            warnings.append(
                f"{new_count} new issues with few resolutions — likely cascading."
            )
    chronic = diff.get("chronic_reopeners", [])
    chronic_count = len(chronic) if isinstance(chronic, list) else chronic
    if chronic_count > 0:
        warnings.append(
            f"⟳ {chronic_count} chronic reopener{'s' if chronic_count != 1 else ''} — "
            "run `amussis show --chronic` to see them."
        )
    warnings.extend(_coverage_reduction_warnings(state, lang))
    return warnings


def _plan_data_for_narrative() -> dict[str, Any] | None:
    """Return plan payload for narrative context when plan data is present."""
    plan = load_plan()
    if plan.get("queue_order") or plan.get("clusters"):
        return plan
    return None


def show_post_scan_analysis(
    diff: dict[str, Any],
    state: StateModel,
    lang,
    *,
    target_strict_score: float = DEFAULT_TARGET_STRICT_SCORE,
    config: ConfigView | None = None,
    new_assessment_requests: int = 0,
) -> tuple[list[str], dict[str, Any]]:
    """Print critical warnings + headline + pointers. Returns (warnings, narrative).

    *config* is forwarded to the narrative so config-driven reminders (review
    staleness in particular) honour the operator's settings instead of the
    built-in defaults.  *new_assessment_requests* is the exact ID delta the
    scan command measured before the merge; the cascade heuristic discounts
    those synthetic review units.
    """
    warnings = _post_scan_warnings(
        diff, state, lang, new_assessment_requests=new_assessment_requests
    )

    for warning in warnings:
        # Coverage warnings embed the detector name plus its summary, impact
        print(colorize(f"  {safe_display(warning, limit=0)}", "yellow"))
    if warnings:
        print()

    plan_data = _plan_data_for_narrative()

    lang_name = lang.name if lang else None
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(
            diff=diff,
            lang=lang_name,
            command="scan",
            config=config,
            plan=plan_data,
        ),
    )
    if narrative.get("headline"):
        print(colorize(f"  → {narrative['headline']}", "cyan"))

    has_plan = plan_data is not None or has_living_plan()
    print(colorize("  Run `amussis next` for the highest-priority item.", "dim"))
    if has_plan:
        print(colorize("  Run `amussis plan` to see the updated living plan.", "dim"))
    print(colorize("  Run `amussis status` for the full dashboard.", "dim"))
    print()

    show_score_integrity(state, diff)

    return warnings, dict(narrative)


def _should_show_score_integrity(
    *,
    wontfix: int,
    ignored: int,
    ignore_patterns: int,
    confidence_reduced: bool,
    scoring_degraded: bool = False,
) -> bool:
    return not (
        wontfix <= 5
        and ignored <= 0
        and ignore_patterns <= 0
        and not confidence_reduced
        and not scoring_degraded
    )


def _print_dimension_gap_summary(state: StateModel) -> None:
    """Print top dimension strict-vs-lenient gaps.

    Both sides are persisted scores, so either can be unreadable. A missing
    ``score`` used to default to 100, which invented a gap out of thin air
    (``−15.0 pts`` for a dimension whose lenient score was never stored), and a
    ``null``/string raised out of the post-scan report -- before ``query.json``
    was written and before the degraded exit code was decided. An unreadable
    gap is simply not a gap to report.
    """
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    gaps: list[tuple[str, float]] = []
    for name, data in dim_scores.items():
        if not isinstance(data, dict):
            continue
        score = coerce_percent(data.get("score"))
        strict_value = coerce_percent(data.get("strict"))
        if score is None or strict_value is None:
            continue
        gap = round(score - strict_value, 1)
        if gap > 0:
            gaps.append((name, gap))
    gaps.sort(key=lambda item: -item[1])
    if not gaps:
        return
    top = gaps[:2]
    gap_str = ", ".join(
        f"{safe_display(name, limit=0)} (−{gap} pts)" for name, gap in top
    )
    print(colorize(f"    Biggest gaps: {gap_str}", "dim"))


def _print_wontfix_integrity(
    *,
    wontfix: int,
    wontfix_pct: int,
    strict_gap: float,
    state: StateModel,
) -> None:
    """Print wontfix-focused integrity warning block."""
    if wontfix <= 5:
        return
    if wontfix_pct > 50:
        style = "red"
        msg = (
            f"  ❌ {wontfix} wontfix ({wontfix_pct}%) — over half of issues swept under rug. "
            f"Strict vs lenient: {strict_gap} pts"
        )
    elif wontfix_pct > 25:
        style = "yellow"
        msg = (
            f"  ⚠ {wontfix} wontfix ({wontfix_pct}%) — review whether past "
            "wontfix decisions still hold"
        )
    elif wontfix_pct > 10:
        style = "yellow"
        msg = (
            f"  ⚠ {wontfix} wontfix issues ({wontfix_pct}%) — strict {strict_gap} "
            "pts below lenient"
        )
    else:
        style = "dim"
        msg = f"  {wontfix} wontfix — strict vs lenient: {strict_gap} pts"
    print(colorize(msg, style))
    _print_dimension_gap_summary(state)


def _print_ignore_integrity(*, ignored: int, ignore_patterns: int) -> None:
    """Print ignore-pattern suppression integrity details."""
    if ignored > 0:
        style = "red" if ignore_patterns > 5 or ignored > 100 else "yellow"
        print(
            colorize(
                f"  ⚠ {ignore_patterns} ignore pattern{'s' if ignore_patterns != 1 else ''} "
                f"suppressed {ignored} issue{'s' if ignored != 1 else ''} this scan",
                style,
            )
        )
        print(
            colorize(
                "    Suppressed issues are excluded from scoring "
                "(strict and verified scores skip them)",
                "dim",
            )
        )
        return
    if ignore_patterns > 0:
        print(
            colorize(
                f"  {ignore_patterns} ignore pattern{'s' if ignore_patterns != 1 else ''} "
                "active (0 issues suppressed this scan)",
                "dim",
            )
        )


def _confidence_dimension_preview(impacted_dimensions: object) -> str:
    if not isinstance(impacted_dimensions, list) or not impacted_dimensions:
        return ""
    preview = ", ".join(
        safe_display(item, limit=0) for item in impacted_dimensions[:3]
    )
    if len(impacted_dimensions) > 3:
        preview += f", +{len(impacted_dimensions) - 3} more"
    return f" (dimensions: {preview})"


def _confidence_percent_text(confidence: float) -> str:
    text = f"{confidence * 100:.0f}"
    if confidence > 0 and float(text) == 0:
        return "<1"
    return text


def _weight_share_percent_text(share_value: float) -> str:
    text = f"{share_value * 100:.1f}"
    if share_value > 0 and float(text) == 0:
        return "<0.1"
    return text


def _confidence_reduction_headline(score_confidence: dict[str, Any]) -> str:
    impacted_dimensions = score_confidence.get("dimensions", [])
    confidence = coerce_confidence(
        score_confidence.get("confidence"),
        default=1.0,
    )
    dim_text = _confidence_dimension_preview(impacted_dimensions)
    confidence_text = _confidence_percent_text(confidence)
    return f"  ⚠ Score confidence reduced to {confidence_text}%{dim_text}"


def _confidence_detector_detail(detector: dict[str, Any]) -> str:
    if "weight_share" not in detector:
        return ""
    share_value = coerce_confidence(detector.get("weight_share"), default=0.0)
    name = str(detector.get("detector", "") or "detector").strip() or "detector"
    detector_confidence = coerce_confidence(
        detector.get("confidence"), default=1.0
    )
    share_text = _weight_share_percent_text(share_value)
    return (
        f"    - {safe_display(name, limit=0)}: "
        f"{detector_confidence * 100:.0f}% detector confidence"
        f" — {share_text}% of measured weight"
    )


def _print_confidence_detector(detector: dict[str, Any]) -> None:
    summary = str(detector.get("summary", "")).strip()
    remediation = str(detector.get("remediation", "")).strip()
    detail = _confidence_detector_detail(detector)
    if detail:
        print(colorize(detail, "dim"))
    if summary:
        prefix = "      " if detail else "    - "
        print(colorize(f"{prefix}{safe_display(summary, limit=0)}", "dim"))
    if remediation:
        print(colorize(f"      Fix: {safe_display(remediation, limit=0)}", "dim"))


def _print_confidence_integrity(score_confidence: dict[str, Any]) -> None:
    """Print reduced score-confidence integrity details."""
    detectors = score_confidence.get("detectors", [])
    print(colorize(_confidence_reduction_headline(score_confidence), "yellow"))
    if not isinstance(detectors, list):
        return
    for detector in detectors[:3]:
        if isinstance(detector, dict):
            _print_confidence_detector(detector)


def _print_scoring_integrity(scoring_integrity: object) -> None:
    """Print the stored reason each degraded detector was marked.

    Scoring classifies the degradation when it writes
    ``scoring_integrity.reason``: a fresh detector with no denominator
    got a synthesized one (``_synthesize_denominators`` -- a lower
    bound, never a perfect 100), while a kept incomplete, migrated or
    legacy denominator was recorded as-is. Render that stored reason
    verbatim and advise the synthesized denominator only for the fresh
    case it names; otherwise the banner would claim a scan reported
    nothing when it reported an incomplete basis.
    """
    if not isinstance(scoring_integrity, dict):
        return
    detectors = coerce_mapping(scoring_integrity.get("unscored_detectors"))
    if not isinstance(detectors, dict) or not detectors:
        return
    names = [str(name) for name in detectors]
    preview = ", ".join(names[:3])
    if len(names) > 3:
        preview += f", +{len(names) - 3} more"
    plural = "s" if len(names) != 1 else ""
    reason = str(scoring_integrity.get("reason") or "").strip()
    if reason:
        print(
            colorize(
                f"  ⚠ {len(names)} detector{plural} ({preview}): "
                f"{safe_display(reason, limit=0)}",
                "yellow",
            )
        )
    else:
        print(
            colorize(
                f"  ⚠ {len(names)} detector{plural} reported findings without a scan "
                f"denominator ({preview})",
                "yellow",
            )
        )
    clauses = [part.strip() for part in reason.split(";") if part.strip()]
    fresh = not clauses or any(
        "without a scan denominator" in part for part in clauses
    )
    kept = any("without a scan denominator" not in part for part in clauses)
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


def show_score_integrity(state: StateModel, diff: dict[str, Any]) -> None:
    """Show Score Integrity section — surfaces wontfix debt and ignored issues."""
    stats = coerce_mapping(state.get("stats"))
    wontfix = stats.get("wontfix", 0)
    ignored = diff.get("ignored", 0)
    ignore_patterns = diff.get("ignore_patterns", 0)
    score_confidence = coerce_mapping(state.get("score_confidence"))
    confidence_reduced = (
        isinstance(score_confidence, dict)
        and str(score_confidence.get("status", "full")).lower() == "reduced"
    )
    scoring_integrity = coerce_mapping(state.get("scoring_integrity"))
    scoring_degraded = (
        isinstance(scoring_integrity, dict)
        and bool(scoring_integrity.get("degraded"))
    )
    if not _should_show_score_integrity(
        wontfix=wontfix,
        ignored=ignored,
        ignore_patterns=ignore_patterns,
        confidence_reduced=confidence_reduced,
        scoring_degraded=scoring_degraded,
    ):
        return

    scores = measured_score_snapshot(state)
    overall = scores.overall
    strict = scores.strict
    strict_gap = (
        display_delta(overall, strict)
        if overall is not None and strict is not None
        else 0.0
    )

    actionable = (
        stats.get("open", 0)
        + wontfix
        + stats.get("fixed", 0)
        + stats.get("auto_resolved", 0)
        + stats.get("false_positive", 0)
    )
    wontfix_pct = round(wontfix / actionable * 100) if actionable else 0

    print(colorize("  " + "┄" * 2 + " Score Integrity " + "┄" * 37, "dim"))
    _print_wontfix_integrity(
        wontfix=wontfix,
        wontfix_pct=wontfix_pct,
        strict_gap=strict_gap,
        state=state,
    )
    _print_ignore_integrity(ignored=ignored, ignore_patterns=ignore_patterns)
    if scoring_degraded:
        _print_scoring_integrity(scoring_integrity)
    if confidence_reduced and isinstance(score_confidence, dict):
        _print_confidence_integrity(score_confidence)

    print(colorize("  " + "┄" * 55, "dim"))
    print()


__all__ = ["show_post_scan_analysis", "show_score_integrity"]
