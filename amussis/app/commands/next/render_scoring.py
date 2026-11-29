"""Score-impact and explain rendering helpers for next terminal output."""

from __future__ import annotations

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.output.terminal import format_count_cell, format_percent_cell
from amussis.engine._state.issue_semantics import is_review_finding


def _normalized_dimension_key(value: str | None) -> str:
    return str(value or "").lower().replace(" ", "_")


def _dimension_for_detector(detector: str, dim_scores: dict, *, get_dimension_for_detector_fn):
    dimension = get_dimension_for_detector_fn(detector)
    if not dimension or dimension.name not in dim_scores:
        return None, None
    return dimension, dim_scores[dimension.name]


def _review_dimension_entry(item: dict, breakdown: dict) -> dict | None:
    dim_key = coerce_mapping(item.get("detail")).get("dimension", "")
    if not dim_key:
        return None
    target_key = _normalized_dimension_key(dim_key)
    for entry in breakdown.get("entries", []):
        if isinstance(entry, dict) and _normalized_dimension_key(entry.get("name", "")) == target_key:
            return entry
    return None


def _review_dimension_score_entry(item: dict, dim_scores: dict) -> tuple[str, dict] | None:
    dim_key = _normalized_dimension_key(coerce_mapping(item.get("detail")).get("dimension", ""))
    if not dim_key:
        return None
    for ds_name, ds_data in dim_scores.items():
        if _normalized_dimension_key(ds_name) == dim_key:
            return ds_name, ds_data
    return None


def render_dimension_context(
    detector: str,
    dim_scores: dict,
    *,
    colorize_fn,
    get_dimension_for_detector_fn,
) -> None:
    if not dim_scores:
        return
    dimension, dimension_score = _dimension_for_detector(
        detector,
        dim_scores,
        get_dimension_for_detector_fn=get_dimension_for_detector_fn,
    )
    if dimension is None or not isinstance(dimension_score, dict) or not dimension_score:
        return
    # ``dimension_scores`` is persisted input: ``f"{score:.1f}"`` raised
    # ``ValueError`` for a string and ``TypeError`` for ``null``, and a
    # ``{"score": 500}`` printed a 500% dimension. Reading through the same
    # helpers as every other table keeps one answer per value; an absent key is
    # simply unknown here rather than a ``KeyError``.
    score_val = coerce_percent(dimension_score.get("score"))
    # Absent ``strict`` takes the stored convention (the health score); a
    # present-but-corrupt one stays unknown instead of borrowing the other
    # channel's number.
    strict_val = coerce_percent(
        dimension_score.get("strict", dimension_score.get("score"))
    )
    failing = format_count_cell(dimension_score.get("failing"))
    checks = format_count_cell(dimension_score.get("checks"))
    # The trailing count is the health channel's, matching the unlabelled
    # percentage in front of it — but it sits right after a *labelled* strict
    # percentage, so when the two channels disagree about how much work is left
    # the count reads as the strict one. Two open plus three wontfixed findings
    # printed "80.0% (strict: 50.0%) (2 of 10 checks failing)": the strict view
    # has five failing checks, so the count understated the work in the channel
    # the user tracks. Name the channel whenever the numbers differ, using the
    # same "health view" wording as ``status``'s focus line.
    lenient_count = coerce_count(dimension_score.get("failing"))
    strict_count = coerce_count(dimension_score.get("strict_failing"))
    view_str = ""
    if (
        lenient_count is not None
        and strict_count is not None
        and strict_count != lenient_count
    ):
        view_str = ", health view"
    print(
        colorize_fn(
            f"\n  Dimension: {dimension.name} — {format_percent_cell(score_val, width=0)} "
            f"(strict: {format_percent_cell(strict_val, width=0)}) "
            f"({failing} of {checks} checks failing{view_str})",
            "dim",
        )
    )


def render_detector_impact_estimate(
    detector: str,
    dim_scores: dict,
    potentials: dict,
    *,
    colorize_fn,
    log_fn,
    compute_score_impact_fn,
    get_dimension_for_detector_fn,
) -> None:
    try:
        impact = compute_score_impact_fn(dim_scores, potentials, detector, issues_to_fix=1)
        if impact > 0:
            print(
                colorize_fn(
                    f"  Impact: fixing this is worth ~+{impact:.1f} pts on overall score",
                    "cyan",
                )
            )
            return

        dimension, dimension_score = _dimension_for_detector(
            detector,
            dim_scores,
            get_dimension_for_detector_fn=get_dimension_for_detector_fn,
        )
        if dimension is None or not isinstance(dimension_score, dict):
            return
        # ``failing`` is persisted input. A stored string raised ``TypeError`` on
        # the comparison and a ``NaN`` passed ``<= 1`` (every comparison with
        # ``NaN`` is false), so the count reached the estimator as
        # ``issues_to_fix`` and ``max(0.0, nan)`` turned it into "fix
        # everything". An unreadable count is not evidence of work.
        issues = coerce_count(dimension_score.get("failing"))
        if issues is None or issues <= 1:
            return
        bulk = compute_score_impact_fn(dim_scores, potentials, detector, issues_to_fix=issues)
        if bulk > 0:
            print(
                colorize_fn(
                    f"  Impact: fixing all {issues} {detector} issues → ~+{bulk:.1f} pts",
                    "cyan",
                )
            )
    except (ImportError, TypeError, ValueError, KeyError) as exc:
        log_fn(f"  score impact estimate skipped: {exc}")


def render_review_dimension_drag(
    item: dict,
    dim_scores: dict,
    *,
    colorize_fn,
    log_fn,
    compute_health_breakdown_fn,
) -> None:
    try:
        breakdown = compute_health_breakdown_fn(dim_scores)
        entry = _review_dimension_entry(item, breakdown)
        if not entry:
            return
        drag = float(entry.get("overall_drag", 0) or 0)
        if drag > 0.01:
            print(
                colorize_fn(
                    f"  Dimension drag: {entry['name']} costs -{drag:.2f} pts on overall score",
                    "cyan",
                )
            )
    except (ImportError, TypeError, ValueError, KeyError) as exc:
        log_fn(f"  dimension drag estimate skipped: {exc}")


def render_score_impact(
    item: dict,
    dim_scores: dict,
    potentials: dict | None,
    *,
    colorize_fn,
    log_fn,
    compute_health_breakdown_fn,
    compute_score_impact_fn,
    get_dimension_for_detector_fn,
) -> None:
    detector = item.get("detector", "")
    has_detector_context = bool(detector and dim_scores)
    if has_detector_context:
        render_dimension_context(
            detector,
            dim_scores,
            colorize_fn=colorize_fn,
            get_dimension_for_detector_fn=get_dimension_for_detector_fn,
        )
    if has_detector_context and potentials:
        render_detector_impact_estimate(
            detector,
            dim_scores,
            potentials,
            colorize_fn=colorize_fn,
            log_fn=log_fn,
            compute_score_impact_fn=compute_score_impact_fn,
            get_dimension_for_detector_fn=get_dimension_for_detector_fn,
        )
        return
    if is_review_finding(item) and dim_scores:
        render_review_dimension_drag(
            item,
            dim_scores,
            colorize_fn=colorize_fn,
            log_fn=log_fn,
            compute_health_breakdown_fn=compute_health_breakdown_fn,
        )


def render_item_explain(
    item: dict,
    detail: dict,
    confidence: str,
    dim_scores: dict,
    *,
    colorize_fn,
    get_dimension_for_detector_fn,
) -> None:
    explanation = coerce_mapping(item.get("explain"))
    count_weight = explanation.get("count", coerce_count(detail.get("count")))
    detector = item.get("detector", "")
    count_text = "n/a" if count_weight is None else str(count_weight)
    parts = [
        f"ranked by confidence={confidence}, "
        f"count={count_text}, id={item.get('id', '')}"
    ]
    if dim_scores and detector:
        dimension, ds = _dimension_for_detector(
            detector,
            dim_scores,
            get_dimension_for_detector_fn=get_dimension_for_detector_fn,
        )
        if dimension is not None and isinstance(ds, dict):
            # ``ds`` is persisted input. ``ds["score"]`` raised ``KeyError`` when
            # the field was absent and ``f"{None:.1f}"`` raised ``TypeError``
            # when it was null — inside ``--explain``, the command a user runs
            # *because* something looked wrong. A carried dimension drops an
            # unreadable count, and ``ds.get("failing", 0)`` turned that
            # absence into a confident "0 open issues".
            ds_score = format_percent_cell(ds.get("score"), width=0)
            ds_failing = format_count_cell(ds.get("failing"))
            parts.append(
                f"Dimension: {dimension.name} at {ds_score} "
                f"({ds_failing} open issues)"
            )
    if is_review_finding(item) and dim_scores:
        entry = _review_dimension_score_entry(item, dim_scores)
        if entry is not None:
            ds_name, ds_data = entry
            score_source = ds_data if isinstance(ds_data, dict) else {}
            parts.append(
                f"Subjective dimension: {ds_name} at "
                f"{format_percent_cell(score_source.get('score'), width=0)}"
            )
    policy = explanation.get("policy")
    if policy:
        parts.append(str(policy))
    print(colorize_fn(f"  explain: {'. '.join(parts)}", "dim"))


__all__ = ["render_item_explain", "render_score_impact"]
