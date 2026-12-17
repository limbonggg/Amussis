"""Subjective scan reporting: common helpers and output."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE, coerce_target_score
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_score
from amussis.state_io import work_items_of
from amussis.intelligence import integrity as subjective_integrity_mod


@dataclass(frozen=True)
class SubjectiveFollowup:
    threshold: float
    threshold_label: str
    low_assessed: list[dict]
    rendered: str
    command: str


def print_subjective_followup(
    followup: SubjectiveFollowup,
    *,
    leading_newline: bool = False,
    objective_backlog: int = 0,
) -> bool:
    """Render common subjective quality guidance lines.

    When *objective_backlog* > 0, quality nudges are suppressed entirely — the
    queue already surfaces subjective work when it becomes actionable.

    Returns True when any line is rendered.
    """
    printed = False
    prefix = "\n" if leading_newline else ""
    if followup.low_assessed and objective_backlog <= 0:
        print(
            colorize(
                f"{prefix}  Subjective quality (<{followup.threshold_label}%): "
                f"{followup.rendered}",
                "cyan",
            )
        )
        print(
            colorize(
                f"  Next command to improve subjective scores: {followup.command}",
                "dim",
            )
        )
        printed = True

    return printed


def flatten_cli_keys(items: list[dict], *, max_items: int = 3) -> str:
    """Flatten CLI keys across up to max_items subjective entries, preserving order.

    Keys can originate from a hand-edited ``state.json``, and the result is
    printed inside a suggested ``--dimensions`` flag. Each key is therefore
    sanitised inline, exactly like an entry name, so it cannot start a line of
    output.
    """
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items[:max_items]:
        for key in item.get("cli_keys", []):
            cleaned = safe_display(key, limit=0)
            if cleaned in seen:
                continue
            ordered.append(cleaned)
            seen.add(cleaned)
    return ",".join(ordered)


def _entry_strict(entry: dict) -> float | None:
    """Read an entry's strict score; ``None`` when it is present but unreadable.

    Absent and corrupt are different questions. An *absent* ``strict`` takes
    the stored convention (the lenient score), exactly as the projection does;
    a present-but-corrupt one projects as ``None`` and must not borrow the
    lenient score (strict is at most lenient, so borrowing raises it) nor
    default to 100.0 (a fabricated perfect score). Callers skip or print "n/a".
    """
    value = entry["strict"] if "strict" in entry else entry.get("score")
    return coerce_percent(value)


def _strict_cell(value: float | None) -> str:
    """Format a strict score for display; an unreadable one prints ``n/a``."""
    return "n/a" if value is None else f"{display_score(value):.1f}%"


def format_subjective_scores(entries: list[dict], *, max_items: int = 3) -> str:
    return ", ".join(
        f"{safe_display(entry.get('name', 'Subjective'), limit=0)} "
        f"{_strict_cell(_entry_strict(entry))}"
        for entry in entries[:max_items]
    )


def format_subjective_names(entries: list[dict], *, max_names: int = 3) -> str:
    count = len(entries)
    names = ", ".join(
        safe_display(entry.get("name", "Subjective"), limit=0)
        for entry in entries[:max_names]
    )
    if count > max_names:
        names = f"{names}, +{count - max_names} more"
    return names


def _may_have_open_review_issues(entry: dict) -> bool:
    """True when an entry has — or may have — open review issues.

    An *absent* count means the caller supplied none, so it is no evidence
    either way and keeps the rerun path. A *present but unreadable* count is
    corrupt data: reading it as zero is the bug this gate exists to prevent, so
    it routes to the inspectable queue.
    """
    if "failing" not in entry:
        return False
    count = coerce_count(entry.get("failing"))
    return count is None or count > 0


def subjective_rerun_command(
    items: list[dict],
    *,
    max_items: int = 5,
    has_prior_review: bool | None = None,
) -> str:
    if any(
        _may_have_open_review_issues(entry)
        for entry in items[:max_items]
        if isinstance(entry, dict)
    ):
        return "`amussis show review --status open`"

    dim_keys = flatten_cli_keys(items, max_items=max_items)

    if has_prior_review is False:
        command_parts = ["amussis", "review", "--prepare"]
        if dim_keys:
            command_parts.extend(["--dimensions", dim_keys])
        cmd = f"`{' '.join(command_parts)}`"
        return cmd

    command_parts = [
        "amussis",
        "review",
        "--prepare",
        "--force-review-rerun",
    ]
    if dim_keys:
        command_parts.extend(["--dimensions", dim_keys])
    return f"`{' '.join(command_parts)}`"


def build_subjective_followup(
    state: dict,
    subjective_entries: list[dict],
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
    max_quality_items: int = 3,
) -> SubjectiveFollowup:
    threshold_value = coerce_target_score(threshold)
    threshold_label = f"{threshold_value:.1f}".rstrip("0").rstrip(".")
    ranked_low = sorted(
        [
            (strict, entry)
            for entry in subjective_entries
            if not entry.get("placeholder")
            and (strict := _entry_strict(entry)) is not None
            and strict < threshold_value
        ],
        key=lambda pair: pair[0],
    )
    low_assessed = [entry for _strict, entry in ranked_low]
    rendered = format_subjective_scores(low_assessed, max_items=max_quality_items)
    command = subjective_rerun_command(
        low_assessed,
        max_items=max_quality_items,
    )
    return SubjectiveFollowup(
        threshold=threshold_value,
        threshold_label=threshold_label,
        low_assessed=low_assessed,
        rendered=rendered,
        command=command,
    )


def _subjective_coverage_global(state: dict) -> int:
    all_issues: object = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not isinstance(all_issues, dict):
        all_issues = {}
    coverage_global, _reason_counts, _holistic_reasons = (
        subjective_integrity_mod.subjective_review_open_breakdown(all_issues)
    )
    return coverage_global


def _subjective_summary_parts(
    *,
    low_assessed: list[dict],
    unassessed: list[dict],
    stale_count: int,
    coverage_global: int,
    threshold_label: str,
) -> list[str]:
    parts: list[str] = []
    if low_assessed:
        parts.append(f"{len(low_assessed)} below target ({threshold_label}%)")
    if unassessed:
        parts.append(f"{len(unassessed)} unassessed")
    if stale_count:
        parts.append(f"{stale_count} stale")
    if coverage_global > 0:
        verb = "needs" if coverage_global == 1 else "need"
        parts.append(f"{pluralize(coverage_global, 'assessment request')} {verb} review")
    return parts


def _should_render_subjective_paths(
    *,
    unassessed: list[dict],
    low_assessed: list[dict],
    stale_count: int,
    coverage_global: int,
) -> bool:
    return bool(
        unassessed
        or low_assessed
        or stale_count
        or coverage_global > 0
    )


def show_subjective_paths(
    state: dict,
    dim_scores: dict,
    *,
    colorize_fn,
    scorecard_subjective_entries_fn,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
) -> None:
    threshold_value = coerce_target_score(threshold)
    subjective_entries = scorecard_subjective_entries_fn(state, dim_scores=dim_scores)
    if not subjective_entries:
        return

    followup = build_subjective_followup(
        state,
        subjective_entries,
        threshold=threshold_value,
        max_quality_items=3,
    )
    unassessed = sorted(
        [entry for entry in subjective_entries if entry["placeholder"]],
        key=lambda item: item["name"].lower(),
    )
    low_assessed = followup.low_assessed
    coverage_global = _subjective_coverage_global(state)
    stale_count = sum(1 for e in subjective_entries if e.get("stale"))
    if not _should_render_subjective_paths(
        unassessed=unassessed,
        low_assessed=low_assessed,
        stale_count=stale_count,
        coverage_global=coverage_global,
    ):
        return

    parts = _subjective_summary_parts(
        low_assessed=low_assessed,
        unassessed=unassessed,
        stale_count=stale_count,
        coverage_global=coverage_global,
        threshold_label=followup.threshold_label,
    )
    if parts:
        print(colorize_fn(f"  Subjective: {', '.join(parts)}.", "cyan"))
        print(colorize_fn("  Run `amussis show subjective` for details.", "dim"))

    print()


__all__ = [
    "SubjectiveFollowup",
    "build_subjective_followup",
    "flatten_cli_keys",
    "print_subjective_followup",
    "format_subjective_names",
    "format_subjective_scores",
    "show_subjective_paths",
    "subjective_rerun_command",
]
