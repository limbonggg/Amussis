"""Helper printers for terminal score presentation."""

from __future__ import annotations

from typing import Any

from amussis.base.output.terminal import safe_display
from amussis.base.rounding import display_score


def _score_breakdown_fractions(breakdown: dict[str, Any]) -> tuple[float, float]:
    mech_frac = float(breakdown.get("mechanical_fraction", 1.0) or 0.0)
    subj_frac = float(breakdown.get("subjective_fraction", 0.0) or 0.0)
    return mech_frac, subj_frac


def _score_breakdown_entries(breakdown: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        entry for entry in breakdown.get("entries", []) if isinstance(entry, dict)
    ]


def _print_weighted_drags(drags: list[dict[str, Any]], colorize_fn) -> None:
    print(colorize_fn("    Biggest weighted drags:", "dim"))
    for entry in drags[:5]:
        name = str(entry.get("name", "unknown"))
        score = display_score(float(entry.get("score", 0.0) or 0.0))
        drag = float(entry.get("overall_drag", 0.0) or 0.0)
        pool = str(entry.get("pool", "unknown"))
        pool_share = float(entry.get("pool_share", 0.0) or 0.0) * 100
        print(
            colorize_fn(
                f"      - {safe_display(name, limit=0)}: -{drag:.2f} pts "
                f"(score {score:.1f}%, {pool_share:.1f}% of {pool} pool)",
                "dim",
            )
        )


__all__ = [
    "_print_weighted_drags",
    "_score_breakdown_entries",
    "_score_breakdown_fractions",
]
