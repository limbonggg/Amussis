"""Summary-line rendering helpers for the status command."""

from __future__ import annotations

from amussis.app.commands.helpers.by_language import reduced_coverage_message
from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.output.terminal import LOC_COMPACT_THRESHOLD, colorize, safe_display
from amussis.base.rounding import display_score, display_score_int
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_total,
    scan_path_of,
)
from amussis.engine.state_api import (
    partial_scope_dimensions,
    partial_scope_qualification,
)
from amussis.state_ops import open_scope_breakdown
from amussis.state_score_snapshot import incomplete_scope_qualification
from amussis.state_io import work_items_of
from amussis.state_io import (
    scan_metrics_available,
    scan_reconstructed_issue_count,
    scan_source,
)


def _strict_target_line(
    strict_shown: float,
    target_strict: float,
    score_confidence_reduced: bool,
    blocking_open: int,
) -> tuple[str, str]:
    gap = round(target_strict - strict_shown, 1)
    if gap > 0:
        return (
            f"  Strict {strict_shown:.1f} (target: {target_strict:.1f})"
            " — run `amussis next` to find the next improvement",
            "dim",
        )
    if score_confidence_reduced or blocking_open > 0:
        return (f"  Strict {strict_shown:.1f} (target: {target_strict:.1f})", "dim")
    return (f"  Strict {strict_shown:.1f} — target {target_strict:.1f} reached!", "green")


def score_summary_lines(
    *,
    overall_score: float | None,
    objective_score: float | None,
    strict_score: float | None,
    verified_strict_score: float | None,
    target_strict: float | None = None,
    score_confidence_reduced: bool = False,
    blocking_open: int = 0,
    evidence_qualifiers: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Return formatted top-line score summary rows."""
    if (
        overall_score is not None
        and objective_score is not None
        and strict_score is not None
        and verified_strict_score is not None
    ):
        strict_shown = display_score(strict_score)
        lines: list[tuple[str, str]] = [
            (
                f"\n  Scores: strict {display_score_int(strict_score)}/100 · "
                f"overall {display_score_int(overall_score)}/100 · "
                f"objective {display_score_int(objective_score)}/100 · "
                f"verified {display_score_int(verified_strict_score)}/100",
                "bold",
            ),
            (
                "  Score guide: overall (lenient) · objective (mechanical only) · "
                "strict (penalizes wontfix) · verified = strict today "
                "(unverified resolutions stay charged)",
                "dim",
            ),
        ]
        if evidence_qualifiers:
            lines.append(
                ("  Evidence: " + " · ".join(evidence_qualifiers), "dim")
            )
        if target_strict is not None:
            lines.append(
                _strict_target_line(
                    strict_shown,
                    target_strict,
                    score_confidence_reduced,
                    blocking_open,
                )
            )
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


def _scan_fallback_line(state: dict) -> str:
    count = scan_count_total(state)
    count_text = "n/a" if count is None else str(count)
    return f"  Scans: {count_text} | Last: {last_scan_for_lang(state) or 'never'}"


def _print_unavailable_scan_metrics(state: dict) -> None:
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
    print(colorize(_scan_fallback_line(state), "dim"))


def _scan_metrics_line(state: dict, metrics: dict) -> str | None:
    total_files = _codebase_metric_total(metrics, "total_files")
    total_loc = _codebase_metric_total(metrics, "total_loc")
    total_dirs = _codebase_metric_total(metrics, "total_directories")
    if total_files is None or total_loc is None or total_dirs is None:
        return None
    if not total_files:
        return None
    loc_str = f"{total_loc:,}" if total_loc < LOC_COMPACT_THRESHOLD else f"{total_loc // 1000}K"
    return (
        f"  {total_files} files · {loc_str} LOC · {total_dirs} dirs · "
        f"Last scan: {last_scan_for_lang(state) or 'never'}"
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
        _print_unavailable_scan_metrics(state)
        return

    metrics = coerce_mapping(state.get("codebase_metrics"))
    line = _scan_metrics_line(state, metrics)
    if line is not None:
        print(colorize(line, "dim"))
        return
    print(colorize(_scan_fallback_line(state), "dim"))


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
    partial = _partial_scope_line(state)
    if partial:
        print(colorize(f"  * {safe_display(partial, limit=0)}", "yellow"))


def _valid_partial_scopes(raw: list | tuple) -> set[str]:
    return {
        scope
        for scope in raw
        if isinstance(scope, str)
        and scope
        and scope not in ("unknown", "project")
    }


def _partial_scope_entries(dimension_scores: object) -> tuple[list[str], set[str]]:
    names: list[str] = []
    scopes: set[str] = set()
    for name, data in coerce_mapping(dimension_scores).items():
        if not isinstance(data, dict) or not data.get("partial_scope"):
            continue
        names.append(str(name))
        raw = data.get("partial_scopes")
        if isinstance(raw, (list, tuple)):
            scopes.update(_valid_partial_scopes(raw))
    return names, scopes


def _extend_partial_scope_dimensions(state: dict, names: list[str]) -> None:
    seen_names = set(names)
    for name in sorted(partial_scope_dimensions(state)):
        if name and name not in seen_names:
            seen_names.add(name)
            names.append(name)


def _partial_scope_line(state: dict) -> str | None:
    """Headline caveat for dimensions fed by incomplete potentials.

    Dimension rows carry their own partial tag; this line qualifies the
    aggregate score lines above them, so a scoped-only measurement cannot
    read as a project-wide headline even where no row happens to be shown.
    A state measured only incompletely gets the snapshot's scope note
    instead: there are no dimension rows to tag.
    """
    qualification = incomplete_scope_qualification(state)
    if qualification:
        return f"Partial scope: {qualification}"
    names, scopes = _partial_scope_entries(state.get("dimension_scores"))
    if not names:
        qualification = partial_scope_qualification(state)
        return f"Partial scope: {qualification}" if qualification else None
    _extend_partial_scope_dimensions(state, names)
    head = f"Partial scope: {', '.join(names)}"
    if scopes:
        head += f" measured on {', '.join(sorted(scopes))} only"
    return head + " (incomplete potentials)"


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
