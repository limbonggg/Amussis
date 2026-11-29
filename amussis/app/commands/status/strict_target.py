"""Shared strict-target progress rendering helpers."""

from __future__ import annotations

from amussis.base.rounding import display_score


def format_strict_target_progress(
    strict_target: dict | None,
) -> tuple[list[tuple[str, str]], float | None, float | None]:
    """Return display lines and numeric values for strict target progress."""
    lines: list[tuple[str, str]] = []
    if not isinstance(strict_target, dict):
        return lines, None, None

    warning = strict_target.get("warning")
    if isinstance(warning, str) and warning.strip():
        lines.append((f"  * {warning.strip()}", "yellow"))

    target = strict_target.get("target")
    current = strict_target.get("current")
    if not isinstance(target, int | float) or isinstance(target, bool):
        return lines, None, None
    target_f = float(target)

    if not isinstance(current, int | float) or isinstance(current, bool):
        lines.append(
            (
                f"  Strict target: {target_f:.1f}/100 · current strict score unavailable",
                "dim",
            )
        )
        return lines, target_f, None

    # `current` is a persisted measurement, so it displays through the shared
    # rounding; `target` is an operator setting and is shown as written. The
    # gap -- and with it the below/above/on-target verdict -- is derived from
    # the displayed value, not taken from the payload: a stored
    # ``gap=0.0, state="below"`` would otherwise print
    # "currently 99.9 (0.0 below target)", and a stored `gap` for a score that
    # has since been rewritten is stale by definition.
    current_f = display_score(float(current))
    gap_f = round(target_f - current_f, 1)
    if gap_f > 0:
        lines.append((
            f"  Strict target: {target_f:.1f}/100 · currently {current_f:.1f}/100 ({gap_f:.1f} below target)",
            "yellow",
        ))
    elif gap_f < 0:
        lines.append((
            f"  Strict target: {target_f:.1f}/100 · currently {current_f:.1f}/100 ({abs(gap_f):.1f} above target)",
            "green",
        ))
    else:
        lines.append((f"  Strict target: {target_f:.1f}/100 · on target", "green"))

    return lines, target_f, gap_f
