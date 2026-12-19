"""CLI command handler for historical trend and regression analytics."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.state import state_path
from amussis.base.output.emit import emit_document
from amussis.engine.trend import TrendReport, compute_trend
from amussis.state_io import load_state


def _format_signed_float(value: float) -> str:
    return f"{value:+.2f}"


def _format_signed_int(value: int) -> str:
    return f"{value:+d}"


def _is_json_output(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False)) or getattr(args, "format", None) == "json"


def _render_trend_table(report: TrendReport) -> str:
    lines: list[str] = [f"Historical Trend (window={report.window}, scans={len(report.points)})"]
    if not report.points:
        lines.append("No scan history available.")
        return "\n".join(lines)

    header = (
        f"{'Scan':>4}  {'Timestamp':<20}  {'Strict':>7}  "
        f"{'Objective':>9}  {'Overall':>7}  {'Open':>5}"
    )
    divider = "-" * len(header)
    lines.extend([header, divider])

    for point in report.points:
        ts = (point.timestamp or "-")[:20]
        lines.append(
            f"{point.scan_number:>4}  {ts:<20}  "
            f"{point.strict_score:>7.2f}  {point.objective_score:>9.2f}  "
            f"{point.overall_score:>7.2f}  {point.open_count:>5d}"
        )

    status = "REGRESSION DETECTED" if report.regressed else "OK"
    lines.extend([
        divider,
        (
            f"Strict delta: {_format_signed_float(report.strict_delta)}  |  "
            f"Objective delta: {_format_signed_float(report.objective_delta)}  |  "
            f"Open delta: {_format_signed_int(report.open_delta)}"
        ),
        f"Velocity: {_format_signed_float(report.velocity_per_scan)} strict/scan  |  Status: {status}",
    ])
    return "\n".join(lines)


def cmd_trend(args: argparse.Namespace) -> None:
    """Display historical score trends, velocity, and regression status."""
    state_file = state_path(args)
    state = load_state(state_file)
    raw_window = getattr(args, "window", None)
    window = max(1, int(10 if raw_window is None else raw_window))
    report = compute_trend(state, window=window)

    if _is_json_output(args):
        emit_document(report.to_dict())
        return

    print(_render_trend_table(report))


__all__ = ["cmd_trend"]
