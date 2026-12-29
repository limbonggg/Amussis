"""Render the persisted score-attribution payload after the score quartet.

The quartet says *that* the objective score moved; this block says *why*, in
the payload's own words. Two honesty rules shape everything below:

- the render consumes the persisted payload as-is. Detector effects, reasons
  and transition buckets are the engine's; nothing here re-derives scoring.
- a scope departure is never progress. Movers whose ``kind`` is ``scope`` or
  ``denominator`` are painted as scope effects, not work, and when they
  account for a meaningful share of a rise a distinct line says the score
  moved because scan scope shrank, not because findings were fixed.

Silence is the default: no payload, no movement, or a movement too small to
display all render nothing.
"""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.base.output.terminal import colorize, safe_display
from amussis.state_io import StateModel

MAX_MOVER_LINES = 4

MAX_REASON_DISPLAY = 140

_CHANNEL_LABELS = {
    "lenient": "objective",
    "strict": "strict",
    "verified_strict": "verified",
}


def _latest_attribution(state: StateModel) -> dict[str, Any]:
    """Read the newest scan entry's payload; anything unreadable is absent."""
    history = state.get("scan_history")
    if not isinstance(history, list) or not history:
        return {}
    latest: object = history[-1]
    if not isinstance(latest, dict):
        return {}
    return coerce_mapping(latest.get("score_attribution"))


def _movers(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Coerce the payload's mover rows, dropping anything unreadable.

    A mover that cannot be read is skipped rather than guessed: printing a
    half-row would invent an explanation the payload does not carry.
    """
    rows = []
    for raw in coerce_sequence(payload.get("top_movers")):
        row = coerce_mapping(raw)
        detector = row.get("detector")
        effect = coerce_number(row.get("effect"))
        if not isinstance(detector, str) or not detector or effect is None:
            continue
        points = int(effect)
        if points == 0:
            continue
        rows.append(
            {
                "detector": detector,
                "points": points,
                "reason": row.get("reason") if isinstance(row.get("reason"), str) else "",
                "kind": row.get("kind") if isinstance(row.get("kind"), str) else "",
            }
        )
    return rows


def _scope_up_share(
    movers: list[dict[str, Any]], payload: dict[str, Any]
) -> tuple[int, int]:
    """Return ``(scope_points, total_up_points)`` over the upward movers.

    ``scope`` movers always count: a finding that left the measured population
    is shrinkage by construction. ``denominator`` movers count only when the
    payload's own denominator map shows the detector's denominator shrank —
    growth is more code measured, a different story the line must not tell.
    """
    denominators = coerce_mapping(payload.get("denominator_movement"))
    total_up = 0
    scope_up = 0
    for mover in movers:
        points = mover["points"]
        if points <= 0:
            continue
        total_up += points
        if mover["kind"] == "scope":
            scope_up += points
        elif mover["kind"] == "denominator":
            row = coerce_mapping(denominators.get(mover["detector"]))
            delta = coerce_number(row.get("delta"))
            if delta is not None and delta < 0:
                scope_up += points
    return scope_up, total_up


def _scope_line(scope_up: int, total_up: int) -> str | None:
    """The scope-shrink caution, worded by how much of the rise it explains."""
    if scope_up <= 0 or total_up <= 0:
        return None
    if scope_up >= total_up:
        return (
            "⚠ the score rose because scan scope shrank, "
            "not because findings were fixed"
        )
    if scope_up / total_up > 0.5:
        return (
            "⚠ the score rose mostly because scan scope shrank, "
            "not because findings were fixed"
        )
    return "⚠ part of this rise is scan scope shrinking, not fixed findings"


def _channel_label(payload: dict[str, Any]) -> str:
    mode = payload.get("mode")
    return _CHANNEL_LABELS.get(mode if isinstance(mode, str) else "", "objective")


def _print_mover(mover: dict[str, Any]) -> None:
    points = mover["points"]
    color = "green" if points > 0 else "red"
    if mover["kind"] != "computed":
        color = "yellow"
    effect = colorize(f"{points:+d}", color)
    line = f"    {safe_display(mover['detector'])} {effect}"
    reason = safe_display(mover["reason"], limit=MAX_REASON_DISPLAY)
    if reason:
        line += colorize(f" — {reason}", "dim")
    print(line)


def _print_movers(movers: list[dict[str, Any]]) -> None:
    for mover in movers[:MAX_MOVER_LINES]:
        _print_mover(mover)
    if not movers:
        print(
            colorize(
                "    spread thin across detectors — no single one moved a full point",
                "dim",
            )
        )


def show_score_attribution(state: StateModel) -> None:
    """Print the compact why-the-score-moved block, or nothing.

    Prints only when the latest scan carries an attribution payload whose net
    movement displays as non-zero — the same materiality the quartet shows,
    so the block never explains a movement the reader cannot see.
    """
    payload = _latest_attribution(state)
    if not payload:
        return
    net = coerce_number(payload.get("net_delta"))
    if net is None:
        return
    if round(net, 1) == 0:
        return

    label = _channel_label(payload)
    movers = _movers(payload)

    print(colorize(f"  Why {label} moved:", "dim"))
    _print_movers(movers)
    if net > 0:
        scope_line = _scope_line(*_scope_up_share(movers, payload))
        if scope_line is not None:
            print(colorize(f"    {scope_line}", "yellow"))


__all__ = ["show_score_attribution"]
