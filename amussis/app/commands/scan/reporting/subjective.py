"""Subjective scan reporting: common helpers, integrity checks, and output."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE, coerce_target_score
from amussis.base.output.terminal import safe_display
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._state.schema import work_items_of
from amussis.intelligence import integrity as subjective_integrity_mod

# The blind packet's path is run-scoped and published, not fixed:
# ``amussis review --prepare`` writes it and prints ``Blind packet: <path>``.
# Every scan message that offers a blind review points at that publication, so
# none of them can name a file a later run no longer writes.
BLIND_PACKET_POINTER = (
    "Use a blind, isolated reviewer on the packet `amussis review --prepare`"
    " prints (`Blind packet: <path>`) to avoid score anchoring."
)

# ---------------------------------------------------------------------------
# Common helpers (formerly scan_reporting_subjective_common)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SubjectiveFollowup:
    threshold: float
    threshold_label: str
    low_assessed: list[dict]
    rendered: str
    command: str
    integrity_notice: dict[str, object] | None
    integrity_lines: list[tuple[str, str]]


def flatten_cli_keys(items: list[dict], *, max_items: int = 3) -> str:
    """Flatten CLI keys across up to max_items subjective entries, preserving order.

    Keys can originate from a hand-edited ``state.json`` (for example
    ``subjective_integrity.matched_dimensions``), and the result is printed
    inside a suggested ``--dimensions`` flag. Each key is therefore sanitised
    inline, exactly like an entry name, so it cannot start a line of output.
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
    return "n/a" if value is None else f"{value:.1f}%"


def render_subjective_scores(entries: list[dict], *, max_items: int = 3) -> str:
    return ", ".join(
        f"{safe_display(entry.get('name', 'Subjective'), limit=0)} "
        f"{_strict_cell(_entry_strict(entry))}"
        for entry in entries[:max_items]
    )


def render_subjective_names(entries: list[dict], *, max_names: int = 3) -> str:
    count = len(entries)
    names = ", ".join(
        safe_display(entry.get("name", "Subjective"), limit=0)
        for entry in entries[:max_names]
    )
    if count > max_names:
        names = f"{names}, +{count - max_names} more"
    return names


def coerce_notice_count(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return 0
    return 0


def coerce_str_keys(value: object) -> list[str]:
    if not isinstance(value, list | tuple | set):
        return []
    return [key for key in value if isinstance(key, str) and key]


def _may_have_open_review_issues(entry: dict) -> bool:
    """True when an entry has — or may have — open review issues.

    An *absent* count means the caller supplied none (``subjective_at_target``
    builds such rows), so it is no evidence either way and keeps the rerun path.
    A *present but unreadable* count is corrupt data: reading it as zero is the
    bug this gate exists to prevent, so it routes to the inspectable queue.
    """
    if "failing" not in entry:
        return False
    count = coerce_count(entry.get("failing"))
    return count is None or count > 0


def subjective_rerun_command(
    items: list[dict],
    *,
    max_items: int = 5,
    refresh: bool = True,
    has_prior_review: bool | None = None,
) -> str:
    _ = refresh
    # If dimensions already have open review issues, route to the review queue
    # instead of prompting a blocked rerun. An unreadable count is *not*
    # evidence of zero: it routes the same way, because the queue the user can
    # inspect is the honest answer and a rerun may be blocked.
    if any(
        _may_have_open_review_issues(entry)
        for entry in items[:max_items]
        if isinstance(entry, dict)
    ):
        return "`amussis show review --status open`"

    dim_keys = flatten_cli_keys(items, max_items=max_items)

    # If no evidence of prior runner usage, suggest --prepare first
    if has_prior_review is False:
        command_parts = ["amussis", "review", "--prepare"]
        if dim_keys:
            command_parts.extend(["--dimensions", dim_keys])
        cmd = f"`{' '.join(command_parts)}`"
        return f"{cmd} (set up `--runner codex`, `--runner opencode`, or `--runner rovodev` for automated reviews)"

    command_parts = [
        "amussis",
        "review",
        "--prepare",
        "--force-review-rerun",
    ]
    if dim_keys:
        command_parts.extend(["--dimensions", dim_keys])
    return f"`{' '.join(command_parts)}`"


# ---------------------------------------------------------------------------
# Integrity and dimension-mapping helpers (formerly scan_reporting_subjective_integrity)
# ---------------------------------------------------------------------------


def _subjective_display_name_from_key(dimension_key: str) -> str:
    return DISPLAY_NAMES.get(
        dimension_key, dimension_key.replace("_", " ").title()
    )


def subjective_entries_for_dimension_keys(
    dimension_keys: list[str], entries: list[dict]
) -> list[dict]:
    by_key: dict[str, dict] = {}
    for entry in entries:
        for key in entry.get("cli_keys", []):
            by_key.setdefault(str(key), entry)

    mapped: list[dict] = []
    for key in dimension_keys:
        if key in by_key:
            mapped.append(by_key[key])
            continue
        mapped.append(
            {
                "name": _subjective_display_name_from_key(key),
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "placeholder": False,
                "cli_keys": [key],
            }
        )
    return mapped


def _integrity_notice_for_explicit_status(
    *,
    status: str,
    matched_keys: list[str],
    reset_keys: list[str],
    target_display: float,
    subjective_entries: list[dict],
    max_items: int,
) -> dict[str, object] | None:
    if status == "penalized" and reset_keys:
        reset_entries = subjective_entries_for_dimension_keys(
            reset_keys,
            subjective_entries,
        )
        return {
            "status": "penalized",
            "count": len(reset_keys),
            "target": target_display,
            "entries": reset_entries,
            "rendered": render_subjective_names(reset_entries),
            "command": subjective_rerun_command(reset_entries, max_items=max_items),
        }
    if status == "warn" and matched_keys:
        matched_entries = subjective_entries_for_dimension_keys(
            matched_keys,
            subjective_entries,
        )
        return {
            "status": "warn",
            "count": len(matched_keys),
            "target": target_display,
            "entries": matched_entries,
            "rendered": render_subjective_names(matched_entries),
            "command": subjective_rerun_command(matched_entries, max_items=max_items),
        }
    return None


def _at_target_entries(
    subjective_entries: list[dict],
    *,
    threshold_value: float,
) -> list[dict]:
    ranked = [
        (strict, entry)
        for entry in subjective_entries
        if not entry.get("placeholder")
        and (strict := _entry_strict(entry)) is not None
    ]
    return sorted(
        [
            entry
            for strict, entry in ranked
            if subjective_integrity_mod.matches_target_score(strict, threshold_value)
        ],
        key=lambda entry: str(entry.get("name", "")).lower(),
    )


def subjective_integrity_followup(
    state: dict,
    subjective_entries: list[dict],
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
    max_items: int = 5,
) -> dict[str, object] | None:
    threshold_value = coerce_target_score(threshold)
    raw_integrity_state = state.get("subjective_integrity")
    integrity_state: dict[str, object] = (
        raw_integrity_state if isinstance(raw_integrity_state, dict) else {}
    )
    status = str(integrity_state.get("status", "")).strip().lower()
    raw_target = integrity_state.get("target_score")
    target_display = coerce_target_score(raw_target, fallback=threshold_value)
    matched_keys = coerce_str_keys(integrity_state.get("matched_dimensions", []))
    reset_keys = coerce_str_keys(integrity_state.get("reset_dimensions", []))

    explicit_notice = _integrity_notice_for_explicit_status(
        status=status,
        matched_keys=matched_keys,
        reset_keys=reset_keys,
        target_display=target_display,
        subjective_entries=subjective_entries,
        max_items=max_items,
    )
    if explicit_notice is not None:
        return explicit_notice

    at_target = _at_target_entries(
        subjective_entries,
        threshold_value=threshold_value,
    )
    if not at_target:
        return None

    return {
        "status": "at_target",
        "count": len(at_target),
        "target": threshold_value,
        "entries": at_target,
        "rendered": render_subjective_names(at_target),
        "command": subjective_rerun_command(at_target, max_items=max_items),
    }


def _coerce_integrity_notice_fields(
    integrity_notice: dict[str, object],
    *,
    fallback_target: float,
) -> tuple[str, int, float, str, str]:
    return (
        str(integrity_notice.get("status", "")).strip().lower(),
        coerce_notice_count(integrity_notice.get("count", 0)),
        coerce_target_score(
            integrity_notice.get("target"),
            fallback=fallback_target,
        ),
        str(integrity_notice.get("rendered", "subjective dimensions")),
        str(integrity_notice.get("command", "")),
    )


def _penalized_integrity_notice_lines(
    *,
    count: int,
    target_display: float,
    rendered: str,
    command: str,
) -> list[tuple[str, str]]:
    return [
        (
            "red",
            "WARNING: "
            f"{count} subjective dimensions clustered on the scoring target "
            f"and were reset to 0.0 this scan: {rendered}.",
        ),
        (
            "yellow",
            "Anti-gaming safeguard applied. Launch a fresh, context-isolated agent to re-review. Do not re-review in this session.",
        ),
        ("dim", BLIND_PACKET_POINTER),
        (
            "dim",
            "See docs/CLAUDE.md or docs/HERMES.md for the full blind-review workflow.",
        ),
        ("dim", f"Rerun now: {command}"),
    ]


def _warn_integrity_notice_lines(
    *,
    count: int,
    target_display: float,
    command: str,
) -> list[tuple[str, str]]:
    dimension_label = "dimension is" if count == 1 else "dimensions are"
    return [
        (
            "yellow",
            "WARNING: "
            f"{count} subjective {dimension_label} parked on the scoring target. "
            "Re-run that review with evidence-first scoring before treating this score as final.",
        ),
        ("dim", f"Next step: {command}"),
    ]


def _at_target_integrity_notice_lines(
    *,
    count: int,
    command: str,
) -> list[tuple[str, str]]:
    return [
        (
            "yellow",
            "WARNING: "
            f"{count} of your subjective scores matches the target score, indicating a high risk of gaming. "
            f"Can you rerun them by running {command} taking extra care to be objective.",
        ),
    ]


def subjective_integrity_notice_lines(
    integrity_notice: dict[str, object] | None,
    *,
    fallback_target: float = DEFAULT_TARGET_STRICT_SCORE,
) -> list[tuple[str, str]]:
    if not integrity_notice:
        return []

    status, count, target_display, rendered, command = (
        _coerce_integrity_notice_fields(
            integrity_notice,
            fallback_target=fallback_target,
        )
    )

    if status == "penalized":
        return _penalized_integrity_notice_lines(
            count=count,
            target_display=target_display,
            rendered=rendered,
            command=command,
        )

    if status == "warn":
        return _warn_integrity_notice_lines(
            count=count,
            target_display=target_display,
            command=command,
        )

    if status == "at_target":
        return _at_target_integrity_notice_lines(
            count=count,
            command=command,
        )

    return []


# ---------------------------------------------------------------------------
# Output-oriented helpers (formerly scan_reporting_subjective_output)
# ---------------------------------------------------------------------------


def build_subjective_followup(
    state: dict,
    subjective_entries: list[dict],
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
    max_quality_items: int = 3,
    max_integrity_items: int = 5,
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
    rendered = render_subjective_scores(low_assessed, max_items=max_quality_items)
    command = subjective_rerun_command(
        low_assessed,
        max_items=max_quality_items,
    )
    integrity_notice = subjective_integrity_followup(
        state,
        subjective_entries,
        threshold=threshold_value,
        max_items=max_integrity_items,
    )
    integrity_lines = subjective_integrity_notice_lines(
        integrity_notice,
        fallback_target=threshold_value,
    )
    return SubjectiveFollowup(
        threshold=threshold_value,
        threshold_label=threshold_label,
        low_assessed=low_assessed,
        rendered=rendered,
        command=command,
        integrity_notice=integrity_notice,
        integrity_lines=integrity_lines,
    )


def _subjective_coverage_global(state: dict) -> int:
    all_issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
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
        parts.append(f"{coverage_global} files need review")
    return parts


def _should_render_subjective_paths(
    *,
    unassessed: list[dict],
    low_assessed: list[dict],
    stale_count: int,
    coverage_global: int,
    integrity_notice: dict[str, object] | None,
) -> bool:
    return bool(
        unassessed
        or low_assessed
        or stale_count
        or coverage_global > 0
        or integrity_notice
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
        max_integrity_items=5,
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
        integrity_notice=followup.integrity_notice,
    ):
        return

    # Integrity lines are always preserved (anti-gaming safeguard).
    for style, message in followup.integrity_lines:
        print(colorize_fn(f"    {message}", style))

    # Collapsed summary replacing verbose Subjective path section.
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
    "BLIND_PACKET_POINTER",
    "SubjectiveFollowup",
    "build_subjective_followup",
    "coerce_notice_count",
    "coerce_str_keys",
    "flatten_cli_keys",
    "render_subjective_names",
    "render_subjective_scores",
    "show_subjective_paths",
    "subjective_entries_for_dimension_keys",
    "subjective_integrity_followup",
    "subjective_integrity_notice_lines",
    "subjective_rerun_command",
]
