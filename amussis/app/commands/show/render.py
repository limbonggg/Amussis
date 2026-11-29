"""Rendering and output helpers for show command."""

from __future__ import annotations

import json
import sys
from collections import defaultdict

from amussis.app.commands.helpers.rendering import (
    print_agent_plan as render_plan_with_living_plan,
)
from amussis.app.commands.helpers.rendering import (
    print_ranked_actions,
)
from amussis.app.commands.helpers.subjective import print_subjective_followup
from amussis.app.commands.scan.reporting import (
    dimensions as reporting_dimensions_mod,
)
from amussis.base.coercions import coerce_line_numbers, coerce_mapping
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.discovery.paths import read_contained_code_snippet
from amussis.base.enums import canonical_issue_status
from amussis.base.output.fallbacks import print_write_error
from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.engine.planning import CONFIDENCE_ORDER

from .formatting import format_detail


def write_show_output_file(output_file: str, payload: dict, surfaced_count: int) -> bool:
    """Write serialized show payload to file.

    The confirmation goes to **stderr**, mirroring ``next --output``: with
    ``--output`` the payload is the file, so stdout has nothing left to
    carry. Printing it there made ``amussis show ... --output F | jq``
    fail on prose.
    """
    try:
        safe_write_text(output_file, json.dumps(payload, indent=2) + "\n")
        print(
            colorize(
                f"Wrote {surfaced_count} issues to {output_file}",
                "green",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    except OSError as exc:
        payload["output_error"] = str(exc)
        print_write_error(output_file, exc, label="show output")
        return False
    return True


def group_matches_by_file(matches: list[dict]) -> list[tuple[str, list]]:
    """Group issues by file and sort by descending count."""
    by_file: dict[str, list] = defaultdict(list)
    for issue in matches:
        by_file[issue["file"]].append(issue)
    return sorted(by_file.items(), key=lambda item: -len(item[1]))


def _print_single_issue(issue: dict, *, show_code: bool) -> None:
    """Render a single issue to terminal."""
    normalized_status = canonical_issue_status(issue.get("status"))
    status_icon = {
        "open": "○",
        "fixed": "✓",
        "wontfix": "—",
        "false_positive": "✗",
        "auto_resolved": "◌",
        "deferred": "⏸",
        "triaged_out": "△",
    }.get(normalized_status, "?")
    zone = issue.get("zone", "production")
    zone_tag = (
        colorize(f" [{safe_display(zone, limit=0)}]", "dim")
        if zone != "production"
        else ""
    )
    print(
        f"    {status_icon} T{safe_display(issue['tier'], limit=0)} "
        f"[{safe_display(issue['confidence'], limit=0)}] "
        f"{safe_display(issue['summary'], limit=0)}{zone_tag}"
    )

    detail_parts = format_detail(coerce_mapping(issue.get("detail")))
    if detail_parts:
        print(colorize(f"      {' · '.join(detail_parts)}", "dim"))
    if show_code:
        detail_raw = coerce_mapping(issue.get("detail"))
        detail = detail_raw if isinstance(detail_raw, dict) else {}
        target_line = (
            detail.get("line")
            or (coerce_line_numbers(detail.get("lines")) or [None])[0]
        )
        if target_line and issue["file"] not in (".", ""):
            snippet = read_contained_code_snippet(issue["file"], target_line)
            if snippet:
                print(safe_block(snippet))
    if issue.get("reopen_count", 0) >= 2:
        print(
            colorize(
                f"      ⟳ reopened {issue['reopen_count']} times — fix properly or wontfix",
                "red",
            )
        )
    if issue.get("note"):
        print(colorize(f"      note: {safe_display(issue['note'], limit=0)}", "dim"))
    print(colorize(f"      {safe_display(issue['id'], limit=0)}", "dim"))


def render_issues(
    matches: list[dict],
    *,
    pattern: str,
    status_filter: str,
    show_code: bool,
    top: int,
    hidden_by_detector: dict[str, int],
    hidden_total: int,
    noise_budget: int,
    global_noise_budget: int,
    budget_warning: str | None,
    total_matches: int | None = None,
) -> None:
    """Render grouped issues and rollup summary to terminal."""
    sorted_files = group_matches_by_file(matches)
    # The header names the population, not just the rendered slice: with a
    # noise budget hiding matches, "1 open issues matching 'x'" beside
    # "2 hidden" understates what matched. ``total_matches`` is the
    # pre-budget match count; callers that already know it pass it, others
    # reconstruct surfaced + hidden.
    display_total = (
        total_matches
        if isinstance(total_matches, int) and total_matches >= len(matches)
        else len(matches) + hidden_total
    )
    count_part = (
        f"{len(matches)} of {display_total}" if hidden_total else f"{len(matches)}"
    )
    # A chronic view without a pattern selects by reopen count, not text: the
    # header must not echo an empty pattern as "matching ''".
    pattern_part = f" matching '{pattern}'" if pattern else ""
    hidden_note = f" ({hidden_total} hidden by noise budget)" if hidden_total else ""
    header = f"\n  {count_part} {status_filter} issues{pattern_part}{hidden_note}\n"
    print(colorize(header, "bold"))
    if budget_warning:
        print(colorize(f"  {budget_warning}\n", "yellow"))
    if hidden_total:
        global_label = (
            f", {global_noise_budget} global" if global_noise_budget > 0 else ""
        )
        hidden_parts = ", ".join(
            f"{safe_display(det, limit=0)}: +{count}" for det, count in hidden_by_detector.items()
        )
        print(
            colorize(
                (
                    "  Noise budget: "
                    f"{noise_budget}/detector{global_label} "
                    f"({hidden_total} hidden: {hidden_parts})\n"
                ),
                "dim",
            )
        )

    shown_files = sorted_files[:top]
    remaining_files = sorted_files[top:]
    remaining_issues = sum(len(files) for _, files in remaining_files)

    for filepath, issues in shown_files:
        issues.sort(
            key=lambda issue: (
                issue["tier"],
                CONFIDENCE_ORDER.get(issue["confidence"], 9),
            )
        )
        display_path = (
            "Codebase-wide" if filepath == "." else safe_display(filepath, limit=0)
        )
        print(
            colorize(f"  {display_path}", "cyan")
            + colorize(f"  ({len(issues)} issues)", "dim")
        )

        for issue in issues:
            _print_single_issue(issue, show_code=show_code)
        print()

    if remaining_issues:
        print(
            colorize(
                (
                    f"  ... and {len(remaining_files)} more files "
                    f"({remaining_issues} issues). "
                    f"Use --top {top + 20} to see more.\n"
                ),
                "dim",
            )
        )

    by_detector: dict[str, int] = defaultdict(int)
    by_tier: dict[int, int] = defaultdict(int)
    for issue in matches:
        by_detector[issue["detector"]] += 1
        by_tier[issue["tier"]] += 1

    print(colorize("  Summary:", "bold"))
    print(
        colorize(
            (
                "    By tier:     "
                + ", ".join(
                    f"T{safe_display(tier, limit=0)}:{count}" for tier, count in sorted(by_tier.items())
                )
            ),
            "dim",
        )
    )
    print(
        colorize(
            (
                "    By detector: "
                + ", ".join(
                    f"{safe_display(detector, limit=0)}:{count}"
                    for detector, count in sorted(
                        by_detector.items(), key=lambda item: -item[1]
                    )
                )
            ),
            "dim",
        )
    )
    if hidden_total:
        print(
            colorize(
                (
                    "    Hidden:      "
                    + ", ".join(
                        f"{safe_display(detector, limit=0)}:+{count}"
                        for detector, count in hidden_by_detector.items()
                    )
                ),
                "dim",
            )
        )
    print()


def show_agent_plan(
    narrative: dict, matches: list[dict], *, plan: dict | None = None
) -> None:
    """Render a compact plan from current issues and narrative actions.

    When a living *plan* is active, renders plan focus/progress instead.
    """
    if plan and (plan.get("queue_order") or plan.get("clusters")):
        render_plan_with_living_plan(
            [],
            plan=plan,
            header="  AGENT PLAN (use `amussis next` to see your next task):",
        )
        return

    actions = narrative.get("actions", [])
    if not actions and not matches:
        return

    print(
        colorize(
            "  AGENT PLAN (use `amussis next --count 20` to inspect more items):",
            "yellow",
        )
    )
    if actions:
        top = actions[0]
        print(
            colorize(
                f"  Agent focus: `{top['command']}` — {top['description']}",
                "cyan",
            )
        )
    elif matches:
        first = matches[0]
        issue_id = safe_display(first.get("id", ""), limit=0)
        print(
            colorize(
                "  Agent focus: `amussis next --count 20` — "
                f"inspect and resolve `{issue_id}`",
                "cyan",
            )
        )

    if print_ranked_actions(actions):
        print()


def show_subjective_followup(
    state: dict, target_strict_score: float, *, objective_backlog: int = 0,
) -> None:
    """Show subjective follow-up guidance for the current state."""
    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not dim_scores:
        return

    subjective = reporting_dimensions_mod.scorecard_subjective_entries(
        state,
        dim_scores=dim_scores,
    )
    if not subjective:
        return

    followup = reporting_dimensions_mod.build_subjective_followup(
        state,
        subjective,
        threshold=target_strict_score,
        max_quality_items=3,
        max_integrity_items=5,
    )
    if print_subjective_followup(followup, objective_backlog=objective_backlog):
        print()


__all__ = [
    "group_matches_by_file",
    "render_issues",
    "show_agent_plan",
    "show_subjective_followup",
    "write_show_output_file",
]
