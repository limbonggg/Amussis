"""Summary-line rendering helpers for the status command."""

from __future__ import annotations

from amussis.app.commands.helpers.by_language import reduced_coverage_message
from amussis.app.commands.helpers.score_update import is_score_confidence_reduced
from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.output.terminal import LOC_COMPACT_THRESHOLD, colorize, safe_display
from amussis.base.rounding import display_score
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_total,
    scan_path_of,
)
from amussis.state_ops import open_scope_breakdown
from amussis.state_io import work_items_of
from amussis.state_io import (
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
)


def score_summary_lines(
    *,
    overall_score: float | None,
    objective_score: float | None,
    strict_score: float | None,
    verified_strict_score: float | None,
    target_strict: float | None = None,
    score_confidence_reduced: bool = False,
) -> list[tuple[str, str]]:
    """Return formatted top-line score summary rows."""
    if (
        overall_score is not None
        and objective_score is not None
        and strict_score is not None
        and verified_strict_score is not None
    ):
        overall_shown = display_score(overall_score)
        objective_shown = display_score(objective_score)
        strict_shown = display_score(strict_score)
        verified_shown = display_score(verified_strict_score)
        lines: list[tuple[str, str]] = [
            (
                f"\n  Scores: overall {overall_shown:.1f}/100 · "
                f"objective {objective_shown:.1f}/100 · "
                f"strict {strict_shown:.1f}/100 · "
                f"verified {verified_shown:.1f}/100",
                "bold",
            ),
            (
                "  Score guide: overall (lenient) · objective (mechanical only) · "
                "strict (penalizes wontfix) · verified (credits only scan-confirmed fixes)",
                "dim",
            ),
        ]
        if target_strict is not None:
            gap = round(target_strict - strict_shown, 1)
            if gap > 0:
                lines.append((
                    f"  Strict {strict_shown:.1f} (target: {target_strict:.1f})"
                    " — run `amussis next` to find the next improvement",
                    "dim",
                ))
            elif score_confidence_reduced:
                lines.append((
                    f"  Strict {strict_shown:.1f} (target: {target_strict:.1f})",
                    "dim",
                ))
            else:
                lines.append((
                    f"  Strict {strict_shown:.1f} — target {target_strict:.1f} reached!",
                    "green",
                ))
        else:
            lines.append(("  Focus on strict — it's your north star.", "dim"))
        return lines
    return [
        ("\n  Scores unavailable", "bold"),
        ("  Run a full scan to compute overall/objective/strict scores.", "yellow"),
    ]


def _codebase_metric_total(metrics: dict, field: str) -> int | None:
    """Sum one ``codebase_metrics`` field across languages, or ``None`` if unreadable.

    The mapping is persisted input: one non-numeric field used to raise inside
    ``sum()`` and take the whole ``status`` render down.  Like every other
    persisted count, an unreadable value reads as *unknown* — never as ``0``,
    which would silently under-report the totals beside it — so the aggregate
    degrades to the ``Scans:`` line when any field is missing or corrupt.
    """
    total = 0
    for per_language in metrics.values():
        count = coerce_count(coerce_mapping(per_language).get(field))
        if count is None:
            return None
        total += count
    return total


def _measurement_freshness_line(state: dict) -> str | None:
    """One-line freshness note when a measurement scan is newer than the
    last full scan: mechanical truth is fresh, the lifecycle scan is not."""
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        return None
    measured_at = metadata.get("last_measurement_scan")
    if not isinstance(measured_at, str) or not measured_at:
        return None
    last_full = last_scan_for_lang(state) or None
    if isinstance(last_full, str) and measured_at <= last_full:
        return None
    return (
        f"  * Mechanical findings measured {measured_at} "
        f"(last full scan: {last_full or 'never'}); "
        "lifecycle unchanged."
    )


def print_scan_metrics(state: dict) -> None:
    """Print aggregate codebase metrics from the last scan."""
    # The measurement-freshness note explains exactly the odd states the
    # metrics-availability early returns produce (mechanical truth fresh,
    # lifecycle stale) — it depends only on scan metadata, so it must be
    # printed before any metrics-dependent branch can swallow it.
    freshness = _measurement_freshness_line(state)
    if freshness:
        print(colorize(freshness, "yellow"))

    if not scan_metrics_available(state):
        if scan_source(state) == "plan_reconstruction":
            reconstructed = scan_reconstructed_issue_count(state)
            print(
                colorize(
                    "  Scan metrics unavailable · "
                    f"reconstructed {reconstructed} open review item(s) from saved plan",
                    "dim",
                )
            )
            return
        print(
            colorize(
                f"  Scans: {scan_count_total(state) or 0} | Last: {last_scan_for_lang(state) or 'never'}",
                "dim",
            )
        )
        return

    metrics = coerce_mapping(state.get("codebase_metrics"))
    total_files = _codebase_metric_total(metrics, "total_files")
    total_loc = _codebase_metric_total(metrics, "total_loc")
    total_dirs = _codebase_metric_total(metrics, "total_directories")
    if (
        total_files is not None
        and total_loc is not None
        and total_dirs is not None
        and total_files
    ):
        loc_str = f"{total_loc:,}" if total_loc < LOC_COMPACT_THRESHOLD else f"{total_loc // 1000}K"
        print(
            colorize(
                f"  {total_files} files · {loc_str} LOC · {total_dirs} dirs · "
                f"Last scan: {last_scan_for_lang(state) or 'never'}",
                "dim",
            )
        )
        return
    print(colorize(f"  Scans: {scan_count_total(state) or 0} | Last: {last_scan_for_lang(state) or 'never'}", "dim"))


def print_scan_completeness(state: dict) -> None:
    """Warn when one or more language scans were partial or coverage was reduced."""
    completeness = coerce_mapping(state.get("scan_completeness"))
    incomplete = [lang for lang, status in completeness.items() if status != "full"]
    if incomplete:
        print(
            colorize(
                f"  * Incomplete scan ({', '.join(incomplete)} — slow phases skipped)",
                "yellow",
            )
        )
    reduced_message = reduced_coverage_message(state.get("scan_coverage"))
    if reduced_message:
        print(colorize(f"  * {safe_display(reduced_message, limit=0)}", "yellow"))


def print_open_scope_breakdown(state: dict) -> None:
    """Print open counts with explicit in-scope/out-of-scope semantics."""
    issues: object = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not isinstance(issues, dict):
        return

    counts = open_scope_breakdown(issues, scan_path_of(state))
    print(
        colorize(
            "  "
            f"open (in-scope): {counts['in_scope']} · "
            f"open (out-of-scope carried): {counts['out_of_scope']} · "
            f"open (global): {counts['global']}",
            "dim",
        )
    )


__all__ = [
    "print_open_scope_breakdown",
    "print_scan_completeness",
    "print_scan_metrics",
    "score_summary_lines",
]
