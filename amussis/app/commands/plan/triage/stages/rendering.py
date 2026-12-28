"""Display helpers for triage stage workflow."""

from __future__ import annotations

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.base.output.terminal import colorize, safe_display

from amussis.engine.plan_triage import manual_clusters_with_issues
from amussis.engine.plan_triage import (
    display_reflect_issue_tokens,
    validate_reflect_accounting,
)
from amussis.base.coercions import coerce_mapping


def _print_observe_report_requirement() -> None:
    print(colorize("  --report is required for --stage observe.", "red"))
    print(colorize("  Verify the queued issues one by one against the code.", "dim"))
    print(colorize("  State whether each issue is genuine, false positive, exaggerated, or not worth fixing.", "dim"))
    print(colorize("  Cite the files you read and the concrete evidence behind each verdict.", "dim"))


def _print_reflect_report_requirement() -> None:
    print(colorize("  --report is required for --stage reflect.", "red"))
    print(colorize("  Compare current issues against completed work and form a holistic strategy:", "dim"))
    print(colorize("  - What clusters were previously completed? Did fixes hold?", "dim"))
    print(colorize("  - Are any dimensions recurring (resolved before, open again)?", "dim"))
    print(colorize("  - What contradictions did you find? Which direction will you take?", "dim"))
    print(colorize("  - Big picture: what to prioritize, what to defer, what to skip?", "dim"))


def validate_and_report_reflect_accounting(
    *,
    report: str,
    valid_ids: set[str],
) -> tuple[bool, set[str], list[str], list[str]]:
    """Validate reflect accounting and render CLI diagnostics on failure.

    Every caller puts this rendering on a refusal, so the printed block is
    plain text by contract. :func:`display_reflect_issue_tokens` is a token
    resolver, not a sanitizer -- it hands back the issue id when the short hash
    is ambiguous, and an issue id is ``review::<file>::<hash>``, so a
    repository filename carrying control sequences would otherwise reach stderr
    verbatim. Each token is therefore :func:`safe_display`-ed before it joins
    the line, the same shape the engine decision cores use.
    """
    result = validate_reflect_accounting(report=report, valid_ids=valid_ids)
    accounting_ok, _cited, missing, duplicates = result
    if accounting_ok:
        return result

    print(
        colorize(
            "  Reflect report must account for every open review issue exactly once.",
            "red",
        )
    )
    if missing:
        missing_tokens = ", ".join(
            safe_display(token, limit=0)
            for token in display_reflect_issue_tokens(missing[:10], valid_ids=valid_ids)
        )
        print(colorize(f"    Missing: {missing_tokens}", "yellow"))
    if duplicates:
        duplicate_tokens = ", ".join(
            safe_display(token, limit=0)
            for token in display_reflect_issue_tokens(duplicates[:10], valid_ids=valid_ids)
        )
        print(colorize(f"    Duplicated: {duplicate_tokens}", "yellow"))
    print(colorize("  Fix the reflect blueprint before running organize.", "dim"))
    if missing:
        print(colorize("  Expected format — include a ## Coverage Ledger section:", "dim"))
        print(colorize('    - <token> -> cluster "cluster-name"', "dim"))
        print(colorize('    - <token> -> skip "reason"', "dim"))
        print(colorize("  Use the exact required ledger token for each issue.", "dim"))
    return result


def _print_observe_summary(stages: dict) -> None:
    observe_stage = coerce_mapping(stages["observe"])
    print(
        colorize(
            f"    Observe: {safe_display(observe_stage.get('issue_count', '?'), limit=0)} issues analysed",
            "dim",
        )
    )


def _print_reflect_summary(stages: dict) -> None:
    reflect_stage = coerce_mapping(stages["reflect"])
    recurring = reflect_stage.get("recurring_dims", [])
    if recurring:
        print(colorize(f"    Reflect: {len(recurring)} recurring dimension(s)", "dim"))
    else:
        print(colorize("    Reflect: no recurring patterns", "dim"))


def _print_organize_summary(plan: dict) -> None:
    manual = manual_clusters_with_issues(plan)
    print(colorize(f"    Organize: {len(manual)} enriched cluster(s)", "dim"))
    clusters = coerce_mapping(plan.get("clusters"))
    for name in manual:
        cluster = clusters.get(name, {})
        steps = cluster.get("action_steps", [])
        print(
            colorize(
                f"      {safe_display(name, limit=0)}: {len(steps)} steps", "dim"
            )
        )


def _print_enrich_summary(stages: dict) -> None:
    shallow = coerce_mapping(stages["enrich"]).get("shallow_count", 0)
    if shallow:
        print(
            colorize(
                f"    Enrich: {safe_display(shallow, limit=0)} step(s) still without detail",
                "dim",
            )
        )
    else:
        print(colorize("    Enrich: all steps detailed", "dim"))


def _print_complete_summary(plan: dict, stages: dict) -> None:
    print(colorize("  Triage summary:", "bold"))
    if "observe" in stages:
        _print_observe_summary(stages)
    if "reflect" in stages:
        _print_reflect_summary(stages)
    if "organize" not in stages:
        return
    _print_organize_summary(plan)
    if "enrich" in stages:
        _print_enrich_summary(stages)
    if "sense-check" in stages:
        print(colorize("    Sense-check: content, structure & value verified", "dim"))


def _print_new_issues_since_last(si) -> None:
    print(colorize(f"  {len(si.new_since_last)} new issue(s) since last triage:", "cyan"))
    review_issues = si.review_issues
    for fid in sorted(si.new_since_last):
        issue = review_issues.get(fid, {})
        short = safe_display(short_issue_id(fid), limit=0)
        print(f"    * [{short}] {safe_display(issue.get('summary', ''), limit=0)}")
    print()


__all__ = [
    "_print_complete_summary",
    "_print_new_issues_since_last",
    "_print_observe_report_requirement",
    "_print_reflect_report_requirement",
    "validate_and_report_reflect_accounting",
]
