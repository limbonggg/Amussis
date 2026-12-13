"""Centralized score update display for all state-changing commands."""

from __future__ import annotations

from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base import config as config_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize, format_score_delta
from amussis.base.rounding import display_delta, display_score
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot


def is_score_confidence_reduced(state: dict) -> bool:
    """Return True when persisted score confidence is reduced."""
    score_confidence = coerce_mapping(state.get("score_confidence"))
    return (
        isinstance(score_confidence, dict)
        and str(score_confidence.get("status", "full")).lower() == "reduced"
    )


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

    overall_shown = display_score(new.overall)
    objective_shown = display_score(new.objective)
    strict_shown = display_score(new.strict)
    verified_shown = display_score(new.verified)
    print(
        f"\n  {label}: "
        + colorize(f"overall {overall_shown:.1f}/100{overall_s}", overall_c)
        + colorize(f"  objective {objective_shown:.1f}/100{objective_s}", objective_c)
        + colorize(f"  strict {strict_shown:.1f}/100{strict_s}", strict_c)
        + colorize(f"  verified {verified_shown:.1f}/100{verified_s}", verified_c)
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
) -> None:
    """Print a one-liner with strict→target and optional next-command nudge."""
    strict_shown = display_score(strict)
    gap = round(target - strict_shown, 1)
    if gap > 0 or score_confidence_reduced:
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
