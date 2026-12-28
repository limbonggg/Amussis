"""Unassessed subjective dimension callout for scan score output."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize
from amussis.state_io import StateModel


def _unscored_subjective_callout(state: StateModel) -> None:
    """Print a callout when subjective dimensions are unassessed, clarifying score composition."""
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    if not dim_scores:
        return

    total_subj, unscored_subj = _subjective_unscored_counts(dim_scores)
    if unscored_subj == 0 or total_subj == 0:
        return

    print(colorize(_unscored_subjective_message(dim_scores, total_subj, unscored_subj), "yellow"))


def _subjective_unscored_counts(dim_scores: dict[str, Any]) -> tuple[int, int]:
    total_subj = 0
    unscored_subj = 0
    for data in dim_scores.values():
        if not isinstance(data, dict):
            continue
        detectors = coerce_mapping(data.get("detectors"))
        if "subjective_assessment" not in detectors:
            continue
        total_subj += 1
        meta = coerce_mapping(detectors.get("subjective_assessment"))
        if meta.get("placeholder"):
            unscored_subj += 1
    return total_subj, unscored_subj


def _unassessed_dimension_names(dim_scores: dict[str, Any]) -> set[str]:
    unassessed: set[str] = set()
    for name, data in dim_scores.items():
        if not isinstance(data, dict):
            continue
        meta = coerce_mapping(
            coerce_mapping(data.get("detectors")).get("subjective_assessment")
        )
        if meta.get("placeholder"):
            unassessed.add(str(name))
    return unassessed


def _subjective_fraction_percent(breakdown: Mapping[str, Any]) -> int | None:
    try:
        return round(float(breakdown.get("subjective_fraction", 0.0) or 0.0) * 100)
    except (TypeError, ValueError):
        return None


def _effective_weights(breakdown: Mapping[str, Any]) -> dict[str, float]:
    weights: dict[str, float] = {}
    for entry in breakdown.get("entries", ()):
        try:
            weights[str(entry.get("name"))] = float(
                entry.get("effective_weight") or 0.0
            )
        except (TypeError, ValueError):
            continue
    return weights


def _breakdown_weights(
    dim_scores: dict[str, Any],
) -> tuple[int | None, dict[str, float]]:
    try:
        import amussis.state_scoring as scoring_mod

        breakdown = scoring_mod.compute_health_breakdown(dim_scores)
    except (ImportError, TypeError, ValueError, AttributeError):
        return None, {}
    subj_pct = _subjective_fraction_percent(breakdown)
    if subj_pct is None:
        return None, {}
    return subj_pct, _effective_weights(breakdown)


def _subjective_score_composition(
    dim_scores: dict[str, Any],
) -> tuple[int | None, int, int]:
    """Return ``(subjective_fraction_percent, carrying, excluded)``.

    ``carrying`` counts unassessed dimensions that still hold weight in the
    blend, so they really do contribute a zero.  ``excluded`` counts the rest:
    the scanner stores ``configured_weight = 0`` on a placeholder, so the
    scoring engine leaves that dimension out of its pool entirely.

    Both counts come from the engine's own breakdown rather than from a rule
    restated here, so the callout cannot describe a score different from the
    one printed beside it.

    The first element is ``None`` when the breakdown cannot be computed.  The
    caller must then stay neutral: defaulting to ``0`` would turn a failed read
    into an assertion that these dimensions are excluded, which is a claim
    about a number nobody managed to read.
    """
    unassessed = _unassessed_dimension_names(dim_scores)
    if not unassessed:
        return 0, 0, 0

    subj_pct, weights = _breakdown_weights(dim_scores)
    if subj_pct is None:
        return None, 0, 0

    carrying = sum(1 for name in unassessed if weights.get(name, 0.0) > 0.0)
    return subj_pct, carrying, len(unassessed) - carrying


def _unscored_head(total_subj: int, unscored_subj: int) -> str:
    subject_word = "dimensions" if unscored_subj != 1 else "dimension"
    verb = "are" if unscored_subj != 1 else "is"
    if unscored_subj != total_subj:
        assessed = total_subj - unscored_subj
        return (
            f"  ⚠ {unscored_subj} of {total_subj} subjective {subject_word} {verb} "
            f"unassessed ({assessed} assessed)"
        )
    return f"  ⚠ {unscored_subj} subjective {subject_word} {verb} unassessed"


def _pool_detail(excluded: int, carrying: int) -> str | None:
    detail: list[str] = []
    if excluded:
        detail.append(f"{excluded} excluded from the subjective pool")
    if carrying:
        detail.append(
            f"{carrying} {'carries' if carrying == 1 else 'carry'} weight and "
            f"{'counts' if carrying == 1 else 'count'} as 0 in the blend"
        )
    if not detail:
        return None
    return "; ".join(detail)


def _unscored_subjective_message(
    dim_scores: dict[str, Any],
    total_subj: int,
    unscored_subj: int,
) -> str:
    """Describe unassessed dimensions the way the score actually treats them.

    The scanner stores ``configured_weight = 0`` on a placeholder, so the
    scoring engine *excludes* an unassessed dimension from its pool instead of
    blending in a zero.  Calling these dimensions "scored as 0" therefore
    describes a score the engine never computed, and contradicts the recipe
    printed on the same screen.
    """
    subj_pct, carrying, excluded = _subjective_score_composition(dim_scores)
    head = _unscored_head(total_subj, unscored_subj)

    if subj_pct is None:
        return f"{head}. Run `amussis review --prepare` to assess."

    if excluded == unscored_subj and not carrying:
        msg = f"{head} and excluded from the subjective pool. "
    else:
        detail = _pool_detail(excluded, carrying)
        msg = f"{head}; {detail}. " if detail is not None else f"{head}. "

    if subj_pct:
        msg += f"Subjective weight in the score: {subj_pct}%. "
    else:
        msg += "The score reflects mechanical detectors only. "
    return msg + "Run `amussis review --prepare` to assess."

