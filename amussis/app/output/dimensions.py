"""Dimension and detector table reporting for scan command."""

from __future__ import annotations

from typing import cast

from amussis.base.enums import Status
import amussis.state_scoring as scoring_mod
from amussis import state as state_mod
from amussis.app.commands.helpers.subjective import (
    SubjectiveFollowup,
    build_subjective_followup,
    flatten_cli_keys,
    show_subjective_paths,
    subjective_entries_for_dimension_keys,
    subjective_integrity_followup,
    subjective_integrity_notice_lines,
    subjective_rerun_command,
)
from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base import registry as registry_mod
from amussis.base.output.terminal import colorize, format_percent_cell, safe_display
from amussis.state_io import work_items_of
from amussis.engine.scorecard.projection import (
    dimension_cli_key,
    scorecard_dimension_cli_keys,
    scorecard_dimension_rows,
    scorecard_subjective_entries,
)
import amussis.intelligence.narrative._constants as narrative_constants_mod

from . import presentation as presentation_mod


def show_detector_progress(state: dict) -> None:
    """Show per-detector progress bars — the heartbeat of a scan."""
    presentation_mod.show_detector_progress(
        state,
        state_mod=state_mod,
        narrative_mod=cast(presentation_mod._NarrativeMod, narrative_constants_mod),
        registry_mod=cast(presentation_mod._RegistryMod, registry_mod),
        colorize_fn=colorize,
    )


def _dimension_bar(score: float, *, bar_len: int = 15) -> str:
    """Render a score bar consistent with scan detector bars."""
    return presentation_mod.dimension_bar(score, colorize_fn=colorize, bar_len=bar_len)


def _count_or_none(value: object) -> int | None:
    """A non-negative persisted count, or ``None`` when it cannot be read.

    A negative count is corrupt input (no dimension has -5 checks), so it is
    unknown rather than zero.
    """
    return coerce_count(value)


def _string_list_field(data: dict, key: str) -> list[str]:
    value = data.get(key)
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value or []]
    return []


def _entry_flags(
    *,
    is_subjective: bool,
    detectors: dict,
    checks: int | None,
    data: dict,
    subjective_meta: dict | None,
) -> tuple[bool, bool, bool, bool]:
    placeholder = bool(subjective_meta.get("placeholder")) if subjective_meta else False
    not_scanned = bool(not is_subjective and not detectors and checks == 0)
    carried_forward = bool(not is_subjective and data.get("carried_forward"))
    partial_scope = bool(not is_subjective and data.get("partial_scope"))
    return placeholder, not_scanned, carried_forward, partial_scope


def _scorecard_entry(
    name: str,
    data: dict,
    subjective_meta: dict | None,
) -> dict:
    detectors = coerce_mapping(data.get("detectors"))
    is_subjective = subjective_meta is not None
    score = coerce_percent(data.get("score"))
    strict = coerce_percent(data.get("strict")) if "strict" in data else score
    issues = _count_or_none(data.get("failing"))
    checks = _count_or_none(data.get("checks"))
    placeholder, not_scanned, carried_forward, partial_scope = _entry_flags(
        is_subjective=is_subjective,
        detectors=detectors,
        checks=checks,
        data=data,
        subjective_meta=subjective_meta,
    )
    dim_key = str(subjective_meta.get("dimension_key", "")) if subjective_meta else ""
    stale = bool(subjective_meta.get("stale")) if subjective_meta else False
    cli_keys = (
        list(subjective_meta.get("cli_keys", []))
        if subjective_meta
        else scorecard_dimension_cli_keys(name, data)
    )
    components = list(subjective_meta.get("components", [])) if subjective_meta else []
    return {
        "name": name,
        "score": score,
        "strict": strict,
        "failing": issues,
        "checks": checks,
        "subjective": is_subjective,
        "placeholder": placeholder,
        "stale": stale,
        "dimension_key": dim_key,
        "not_scanned": not_scanned,
        "carried_forward": carried_forward,
        "partial_scope": partial_scope,
        "partial_detectors": _string_list_field(data, "partial_detectors"),
        "partial_scopes": _string_list_field(data, "partial_scopes"),
        "cli_keys": cli_keys,
        "components": components,
    }


def scorecard_dimension_entries(
    state: dict,
    *,
    dim_scores: dict | None = None,
) -> list[dict]:
    """Return scorecard rows with presentation-friendly metadata."""
    rows = scorecard_dimension_rows(state, dim_scores=dim_scores)
    subjective_by_name = {
        entry["name"]: entry
        for entry in scorecard_subjective_entries(
            state,
            dim_scores=dim_scores,
        )
    }
    return [
        _scorecard_entry(name, data, subjective_by_name.get(name))
        for name, data in rows
    ]


def show_scorecard_subjective_measures(state: dict) -> None:
    """Show canonical scorecard dimensions only (mechanical + subjective)."""
    entries = scorecard_dimension_entries(state)
    if not entries:
        return

    print(colorize(_scorecard_heading(entries), _scorecard_heading_style(entries)))
    for entry in entries:
        if entry.get("not_scanned"):
            print(
                "  "
                + f"{safe_display(entry['name']):<18} "
                + colorize("─── skipped ───────────────────  (run without --skip-slow)", "yellow")
            )
            continue
        score = entry.get("score")
        strict = entry.get("strict")
        bar = _dimension_bar(0.0 if score is None else score)
        print(
            "  "
            + f"{safe_display(entry['name']):<18} {bar} {format_percent_cell(score)}  "
            + colorize(f"(strict {format_percent_cell(strict)})", "dim")
            + _scorecard_entry_suffix(entry)
        )
    stale_keys = [e["dimension_key"] for e in entries if e.get("stale")]
    has_open = any(
        f.get("status") == Status.OPEN and not f.get("suppressed")
        for f in (work_items_of(state)).values()
    )
    stale_followup = _stale_subjective_followup(stale_keys, has_open=has_open)
    if stale_followup:
        print(colorize(stale_followup, "yellow"))
    print()


def _scorecard_heading(entries: list[dict]) -> str:
    unscored_subj = [e for e in entries if e.get("subjective") and e.get("placeholder")]
    total_subj = [e for e in entries if e.get("subjective")]
    if not unscored_subj:
        return "  Scorecard dimensions (matches scorecard.png):"
    if len(unscored_subj) == len(total_subj):
        return (
            f"  Scorecard dimensions — all {len(unscored_subj)} subjective dimensions "
            "are [unassessed]:"
        )
    return (
        f"  Scorecard dimensions — {len(unscored_subj)} of {len(total_subj)} "
        "subjective dimensions are [unassessed]:"
    )


def _scorecard_heading_style(entries: list[dict]) -> str:
    return "yellow" if any(e.get("subjective") and e.get("placeholder") for e in entries) else "dim"


def _displayable_scope(scope: object) -> bool:
    return bool(scope) and scope not in ("unknown", "project")


def _partial_scope_suffix(entry: dict) -> str:
    scopes = [
        str(scope)
        for scope in entry.get("partial_scopes") or ()
        if _displayable_scope(scope)
    ]
    if scopes:
        joined = ", ".join(safe_display(scope, limit=0) for scope in scopes)
        return colorize(f"  [partial scope: {joined}]", "yellow")
    return colorize("  [incomplete measurement]", "yellow")


def _components_suffix(entry: dict) -> str:
    components = entry.get("components")
    if isinstance(components, list) and components:
        return colorize(f"[{len(components)} components]", "dim")
    return ""


def _assessment_state_suffix(entry: dict) -> str:
    if entry.get("placeholder"):
        return colorize("[unassessed]", "yellow")
    if entry.get("stale"):
        return colorize("[stale — re-review]", "yellow")
    return ""


def _scorecard_entry_suffix(entry: dict) -> str:
    """Suffix disclosing aggregate structure and assessment state.

    Components are structural (this row stands for N dimensions) and stay
    visible even when the aggregate is unassessed, because the re-review
    command targets those components; the state marker then says the score is
    not a real measurement. A carried-forward row is not this scan's reading at
    all, so its prior-scan marker stays exclusive.
    """
    if entry.get("carried_forward"):
        return colorize("  ⟲ prior scan", "dim")
    if entry.get("partial_scope"):
        return _partial_scope_suffix(entry)
    parts = [
        part
        for part in (_components_suffix(entry), _assessment_state_suffix(entry))
        if part
    ]
    return ("  " + " ".join(parts)) if parts else ""


def _stale_subjective_followup(stale_keys: list[str], *, has_open: bool) -> str:
    if not stale_keys or has_open:
        return ""
    count = len(stale_keys)
    dims_arg = ",".join(safe_display(key) for key in stale_keys)
    return (
        f"  {count} stale subjective dimension{'s' if count != 1 else ''}"
        f" — run `amussis review --prepare --dimensions {dims_arg}`, review the batches, then `amussis review --import issues.json`"
    )


def show_score_model_breakdown(state: dict, *, dim_scores: dict | None = None) -> None:
    """Show score recipe and weighted drags so users can see what drives the north star."""
    presentation_mod.show_score_model_breakdown(
        state,
        scoring_mod=scoring_mod,
        colorize_fn=colorize,
        dim_scores=dim_scores,
    )


def show_dimension_deltas(prev: dict, current: dict) -> None:
    """Show which dimensions changed between scans (health and strict)."""
    presentation_mod.show_dimension_deltas(
        prev,
        current,
        scoring_mod=scoring_mod,
        colorize_fn=colorize,
    )


def show_low_dimension_hints(dim_scores: dict) -> None:
    """Show actionable hints for dimensions below 50%."""
    presentation_mod.show_low_dimension_hints(
        dim_scores,
        scoring_mod=scoring_mod,
        colorize_fn=colorize,
    )


def show_subjective_paths_section(
    state: dict,
    dim_scores: dict,
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
) -> None:
    """Show explicit subjective-score improvement paths (coverage vs quality)."""
    show_subjective_paths(
        state,
        dim_scores,
        colorize_fn=colorize,
        scorecard_subjective_entries_fn=scorecard_subjective_entries,
        threshold=threshold,
    )


__all__ = [
    "SubjectiveFollowup",
    "build_subjective_followup",
    "dimension_cli_key",
    "flatten_cli_keys",
    "scorecard_dimension_entries",
    "subjective_entries_for_dimension_keys",
    "subjective_integrity_followup",
    "subjective_integrity_notice_lines",
    "subjective_rerun_command",
    "show_detector_progress",
    "show_score_model_breakdown",
    "show_scorecard_subjective_measures",
    "show_dimension_deltas",
    "show_low_dimension_hints",
    "show_subjective_paths_section",
]
