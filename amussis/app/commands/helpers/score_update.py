"""Centralized score update display for all state-changing commands."""

from __future__ import annotations

from amussis.base.config import target_strict_score_from_config
from amussis.base import config as config_mod
from amussis.base.output.terminal import colorize, format_score_delta
from amussis.base.rounding import display_delta, display_score
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot



def print_score_update(
    state: dict,
    prev: ScoreSnapshot,
    *,
    config: dict | None = None,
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

    # Displayed values, so the printed number is the one the delta was measured
    # against: 99.96 never reads as a perfect 100.0 next to a small delta.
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

    # Score-drop reassurance after structural fixes. The test is on the
    # *displayed* change: two values that both print 99.9 did not drop, and
    # reassuring about an invisible drop reads as a bug in the tool.
    if display_delta(new.strict, prev.strict) < 0:
        print(colorize(
            "  Score dropped — this is normal after structural fixes. "
            "New issues may surface; keep working the queue.",
            "yellow",
        ))

    # Always show strict target + next-command nudge
    if config is None:
        config = config_mod.load_config()

    target = target_strict_score_from_config(config)
    print_strict_target_nudge(new.strict, target)


def print_strict_target_nudge(
    strict: float, target: float, *, show_next: bool = True,
) -> None:
    """Print a one-liner with strict→target and optional next-command nudge."""
    # Gap derived from the displayed strict score, so the three numbers on the
    # line agree: "Strict 99.9 (target: 100.0)" cannot also claim "reached!".
    strict_shown = display_score(strict)
    gap = round(target - strict_shown, 1)
    if gap > 0:
        suffix = " — run `amussis next` to find the next improvement" if show_next else ""
        print(colorize(f"  Strict {strict_shown:.1f} (target: {target:.1f}){suffix}", "dim"))
    else:
        print(colorize(f"  Strict {strict_shown:.1f} — target {target:.1f} reached!", "green"))


__all__ = ["print_score_update", "print_strict_target_nudge"]
