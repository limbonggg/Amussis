"""Centralized score update display for all state-changing commands."""

from __future__ import annotations

import logging
from typing import cast

from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base import config as config_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.fallbacks import warn_best_effort
from amussis.base.output.terminal import colorize, format_score_delta
from amussis.base.rounding import display_delta, display_score, display_score_int
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot

logger = logging.getLogger(__name__)


def is_score_confidence_reduced(state: dict) -> bool:
    """Return True when persisted score confidence is reduced."""
    score_confidence = coerce_mapping(state.get("score_confidence"))
    return (
        isinstance(score_confidence, dict)
        and str(score_confidence.get("status", "full")).lower() == "reduced"
    )


def score_evidence_qualifiers(state: dict) -> list[str]:
    """Return the qualifiers that bound what the headline score can mean.

    The strict score is a normalized detector pass rate: it can stay high
    while debt accumulates, and it can never exceed what was actually
    measured. Detector coverage and review freshness are the two ways it can
    be optimistic, so they belong beside the number, not in a separate
    section. Absent evidence yields no qualifier - never a fabricated 100%.
    """
    qualifiers: list[str] = []
    evidence = coerce_mapping(state.get("score_evidence"))
    coverage = evidence.get("coverage")
    if isinstance(coverage, (int, float)) and not isinstance(coverage, bool):
        qualifiers.append(f"detector coverage {round(float(coverage) * 100)}%")
    try:
        # Lazy: most score displays never touch the review package.
        from amussis.intelligence.review.importing.assessments import (
            stale_weighted_share,
        )

        stale = stale_weighted_share(state.get("subjective_assessments"), {})
    except (ImportError, TypeError, ValueError):
        stale = None
    if stale is not None and stale > 0:
        qualifiers.append(f"subjective {round(stale * 100)}% stale")
    carried = [
        row
        for row in coerce_mapping(state.get("dimension_scores")).values()
        if isinstance(row, dict) and row.get("carried_forward") is True
    ]
    if carried:
        word = "dimension" if len(carried) == 1 else "dimensions"
        qualifiers.append(f"{len(carried)} {word} carried from a prior scan")
    return qualifiers


def _blocking_open_count(state: dict) -> int | None:
    """Count open tier-4/security blockers, or None when unavailable.

    ``None`` means the inventory could not be computed; callers must not
    read that as zero blockers and claim the target is reached.
    """
    try:
        # Lazy: most score displays never touch the narrative package.
        from amussis.engine.contracts.state_types import StateModel
        from amussis.intelligence.narrative.signals import (
            count_blocking_open,
            scoped_issues,
        )

        return count_blocking_open(scoped_issues(cast(StateModel, state)))
    except (ImportError, TypeError, ValueError) as exc:
        log_best_effort_failure(logger, "count open blockers for score update", exc)
        return None


def print_score_update(
    state: dict,
    prev: ScoreSnapshot,
    *,
    config: ConfigView | None = None,
    label: str = "Scores",
) -> None:
    """Print score quartet with deltas and strict target progress."""
    new = measured_score_snapshot(state)
    if (
        new.overall is None
        or new.objective is None
        or new.strict is None
        or new.verified is None
    ):
        print(colorize(f"\n  {label} unavailable — run `amussis scan`.", "yellow"))
        return

    overall_s, overall_c = format_score_delta(new.overall, prev.overall)
    objective_s, objective_c = format_score_delta(new.objective, prev.objective)
    strict_s, strict_c = format_score_delta(new.strict, prev.strict)
    verified_s, verified_c = format_score_delta(new.verified, prev.verified)

    print(
        f"\n  {label}: "
        + colorize(f"strict {display_score_int(new.strict)}/100{strict_s}", strict_c)
        + colorize(f"  overall {display_score_int(new.overall)}/100{overall_s}", overall_c)
        + colorize(f"  objective {display_score_int(new.objective)}/100{objective_s}", objective_c)
        + colorize(f"  verified {display_score_int(new.verified)}/100{verified_s}", verified_c)
    )

    if display_delta(new.strict, prev.strict) < 0:
        print(colorize(
            "  Score dropped — this is normal after structural fixes. "
            "New issues may surface; keep working the queue.",
            "yellow",
        ))

    if config is None:
        config = ConfigView.from_mapping(config_mod.load_config())

    target = target_strict_score_from_config(config)
    blocking_open = _blocking_open_count(state)
    if blocking_open is None:
        warn_best_effort(
            "Could not determine open blockers; not claiming the target is reached"
        )
        print_strict_target_nudge(
            new.strict,
            target,
            score_confidence_reduced=is_score_confidence_reduced(state),
            blockers_unknown=True,
        )
    elif blocking_open:
        # Lazy: most score displays never touch the narrative package.
        from amussis.app.commands.helpers.rendering import (
            format_strict_target_progress,
        )

        # The documented stop rule is target AND no open blockers: never
        # print the green "target reached" line while a tier-4 or security
        # finding is open.
        if is_score_confidence_reduced(state):
            lines, _target, _gap = format_strict_target_progress(
                {"blocking_open": blocking_open}
            )
            for message, style in lines:
                print(colorize(message, style))
            print_strict_target_nudge(
                new.strict,
                target,
                score_confidence_reduced=True,
            )
        else:
            lines, _target, _gap = format_strict_target_progress(
                {
                    "target": target,
                    "current": new.strict,
                    "blocking_open": blocking_open,
                }
            )
            for message, style in lines:
                print(colorize(message, style))
    else:
        print_strict_target_nudge(
            new.strict,
            target,
            score_confidence_reduced=is_score_confidence_reduced(state),
        )


def print_strict_target_nudge(
    strict: float,
    target: float,
    *,
    show_next: bool = True,
    score_confidence_reduced: bool = False,
    blockers_unknown: bool = False,
) -> None:
    """Print a one-liner with strict→target and optional next-command nudge.

    ``blockers_unknown`` suppresses the green reached line just like reduced
    confidence: an unknown blocker inventory is not a clear one.
    """
    strict_shown = display_score(strict)
    gap = round(target - strict_shown, 1)
    if gap > 0 or score_confidence_reduced or blockers_unknown:
        suffix = (
            " — run `amussis next` to find the next improvement"
            if show_next and gap > 0
            else ""
        )
        print(colorize(f"  Strict {strict_shown:.1f} (target: {target:.1f}){suffix}", "dim"))
    else:
        print(colorize(f"  Strict {strict_shown:.1f} — target {target:.1f} reached!", "green"))


__all__ = [
    "is_score_confidence_reduced",
    "print_score_update",
    "print_strict_target_nudge",
]
