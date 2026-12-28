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
from amussis.app.commands.helpers.state import refuse_existing_output
from amussis.app.commands.helpers.subjective import print_subjective_followup
from amussis.app.output import dimensions as reporting_dimensions_mod
from amussis.base.coercions import coerce_line_numbers, coerce_mapping
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.discovery.paths import read_contained_code_snippet
from amussis.base.enums import canonical_issue_status
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.engine.planning import CONFIDENCE_ORDER
from amussis.engine.contracts.zones import Zone

from .formatting import format_detail


def write_show_output_file(output_file: str, payload: dict, surfaced_count: int) -> bool:
    """Write serialized show payload to file.

    The confirmation goes to **stderr**, mirroring ``next --output``: with
    ``--output`` the payload is the file, so stdout has nothing left to
    carry. Printing it there made ``amussis show ... --output F | jq``
    fail on prose. An existing target is refused before writing so its bytes
    stay untouched.
    """
    refuse_existing_output(output_file)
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
        raise CommandError(
            f"Could not write show output to {output_file}: {exc}"
        ) from exc
    return True


def group_matches_by_file(matches: list[dict]) -> list[tuple[str, list]]:
    """Group issues by file and sort by descending count."""
    by_file: dict[str, list] = defaultdict(list)
    for issue in matches:
        by_file[issue["file"]].append(issue)
    return sorted(by_file.items(), key=lambda item: -len(item[1]))


_STATUS_ICONS = {
    "open": "○",
    "fixed": "✓",
    "wontfix": "—",
    "false_positive": "✗",
    "auto_resolved": "◌",
    "deferred": "⏸",
    "triaged_out": "△",
}


def _status_icon(status: object) -> str:
    normalized_status = canonical_issue_status(status)
    return _STATUS_ICONS.get(normalized_status, "?")


def _zone_tag(issue: dict) -> str:
    zone = issue.get("zone", Zone.PRODUCTION.value)
    if zone == Zone.PRODUCTION.value:
        return ""
    return colorize(f" [{safe_display(zone, limit=0)}]", "dim")


def _issue_target_line(detail: dict) -> object:
    return (
        detail.get("line")
        or (coerce_line_numbers(detail.get("lines")) or [None])[0]
    )


def _print_issue_code(issue: dict) -> None:
    detail_raw = coerce_mapping(issue.get("detail"))
    detail = detail_raw if isinstance(detail_raw, dict) else {}
    target_line = _issue_target_line(detail)
    if not target_line or issue["file"] in (".", ""):
        return
    snippet = read_contained_code_snippet(issue["file"], target_line)
    if snippet:
        print(safe_block(snippet))


def _print_single_issue(issue: dict, *, show_code: bool) -> None:
    """Render a single issue to terminal."""
    status_icon = _status_icon(issue.get("status"))
    zone_tag = _zone_tag(issue)
    print(
        f"    {status_icon} T{safe_display(issue['tier'], limit=0)} "
        f"[{safe_display(issue['confidence'], limit=0)}] "
        f"{safe_display(issue['summary'], limit=0)}{zone_tag}"
    )

    detail_parts = format_detail(coerce_mapping(issue.get("detail")))
    if detail_parts:
        print(colorize(f"      {' · '.join(detail_parts)}", "dim"))
    if show_code:
        _print_issue_code(issue)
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


def _display_total(
    total_matches: int | None, matches: list[dict], hidden_total: int
) -> int:
    if isinstance(total_matches, int) and total_matches >= len(matches):
        return total_matches
    return len(matches) + hidden_total


def _print_noise_budget(
    hidden_by_detector: dict[str, int],
    hidden_total: int,
    noise_budget: int,
    global_noise_budget: int,
) -> None:
    global_label = (
        f", {global_noise_budget} global" if global_noise_budget > 0 else ""
    )
    hidden_parts = ", ".join(
        f"{safe_display(det, limit=0)}: +{count}"
        for det, count in hidden_by_detector.items()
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


def _print_issues_header(
    matches: list[dict],
    *,
    display_total: int,
    pattern: str,
    status_filter: str,
    hidden_by_detector: dict[str, int],
    hidden_total: int,
    noise_budget: int,
    global_noise_budget: int,
    budget_warning: str | None,
) -> None:
    count_part = (
        f"{len(matches)} of {display_total}" if hidden_total else f"{len(matches)}"
    )
    pattern_part = f" matching '{pattern}'" if pattern else ""
    hidden_note = f" ({hidden_total} hidden by noise budget)" if hidden_total else ""
    header = f"\n  {count_part} {status_filter} issues{pattern_part}{hidden_note}\n"
    print(colorize(header, "bold"))
    if budget_warning:
        print(colorize(f"  {budget_warning}\n", "yellow"))
    if hidden_total:
        _print_noise_budget(
            hidden_by_detector,
            hidden_total,
            noise_budget,
            global_noise_budget,
        )


def _print_file_group(filepath: str, issues: list[dict], *, show_code: bool) -> None:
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


def _print_remaining_files(
    remaining_files: list[tuple[str, list]], remaining_issues: int, top: int
) -> None:
    if not remaining_issues:
        return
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


def _counts_by(matches: list[dict], field: str) -> dict:
    counts: dict = defaultdict(int)
    for issue in matches:
        counts[issue[field]] += 1
    return counts


def _print_issue_summary(
    matches: list[dict],
    hidden_by_detector: dict[str, int],
    hidden_total: int,
) -> None:
    by_detector = _counts_by(matches, "detector")
    by_tier = _counts_by(matches, "tier")
    print(colorize("  Summary:", "bold"))
    print(
        colorize(
            (
                "    By tier:     "
                + ", ".join(
                    f"T{safe_display(tier, limit=0)}:{count}"
                    for tier, count in sorted(by_tier.items())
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
    display_total = _display_total(total_matches, matches, hidden_total)
    _print_issues_header(
        matches,
        display_total=display_total,
        pattern=pattern,
        status_filter=status_filter,
        hidden_by_detector=hidden_by_detector,
        hidden_total=hidden_total,
        noise_budget=noise_budget,
        global_noise_budget=global_noise_budget,
        budget_warning=budget_warning,
    )

    shown_files = sorted_files[:top]
    remaining_files = sorted_files[top:]
    remaining_issues = sum(len(files) for _, files in remaining_files)
    for filepath, issues in shown_files:
        _print_file_group(filepath, issues, show_code=show_code)
    _print_remaining_files(remaining_files, remaining_issues, top)
    _print_issue_summary(matches, hidden_by_detector, hidden_total)


def _has_living_plan(plan: dict | None) -> bool:
    return bool(plan and (plan.get("queue_order") or plan.get("clusters")))


def _print_agent_focus(actions: list[dict], matches: list[dict]) -> None:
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


def show_agent_plan(
    narrative: dict, matches: list[dict], *, plan: dict | None = None
) -> None:
    """Render a compact plan from current issues and narrative actions.

    When a living *plan* is active, renders plan focus/progress instead.
    """
    if _has_living_plan(plan):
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
    _print_agent_focus(actions, matches)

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
