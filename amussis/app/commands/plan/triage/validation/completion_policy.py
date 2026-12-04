"""Completion strategy/policy validation helpers for triage workflow."""

from __future__ import annotations

from amussis.engine.plan_triage import (
    CompletionReadiness,
    completion_clusters_valid,
    completion_strategy_valid,
    confirm_existing_stages_valid,
    confirm_note_valid,
    confirm_strategy_valid,
    confirmed_text_or_error,
    evaluate_completion_readiness as _engine_completion_readiness,
    find_all_trivial_clusters,
    note_cites_new_issues_or_error,
    require_prior_strategy_for_confirm,
    required_completion_stages_valid,
    resolve_completion_strategy,
    resolve_confirm_existing_strategy,
    resolve_strategy_input,
    strategy_valid_or_error,
    validate_cluster_dependency_cycles,
)

from ..display.dashboard import show_plan_summary
from ..display.decisions import render_decision_message
from .completion_stages import (
    _auto_confirm_enrich_for_complete,
    _require_enrich_stage_for_complete,
    _require_organize_stage_for_complete,
    _require_sense_check_stage_for_complete,
)


def _resolve_strategy_input(
    strategy: str | None,
    *,
    meta: dict,
    has_only_additions: bool = False,
) -> str | None:
    return resolve_strategy_input(
        strategy,
        meta=meta,
        has_only_additions=has_only_additions,
        emit=render_decision_message,
    )


def _strategy_valid_or_error(
    strategy: str,
    *,
    include_guidance: bool,
) -> bool:
    return strategy_valid_or_error(
        strategy,
        include_guidance=include_guidance,
        emit=render_decision_message,
    )


def _completion_clusters_valid(plan: dict, state: dict | None = None) -> bool:
    return completion_clusters_valid(
        plan,
        state,
        emit=render_decision_message,
    )


def _required_completion_stages_valid(stages: dict) -> tuple[bool, str]:
    """Validate that the triage completion stages are present and confirmed."""
    return required_completion_stages_valid(stages)


def _validate_cluster_dependency_cycles(clusters: dict) -> tuple[bool, str]:
    """Reject self-referential cluster dependencies."""
    return validate_cluster_dependency_cycles(clusters)


def _find_all_trivial_clusters(clusters: dict) -> list[str]:
    """Return manual clusters whose action steps are all marked trivial."""
    return find_all_trivial_clusters(clusters)


def evaluate_completion_readiness(
    plan: dict,
    state: dict | None,
    *,
    require_confirmed_stages: bool = False,
) -> CompletionReadiness:
    """Evaluate whether triage completion is ready from one owned boundary."""
    return _engine_completion_readiness(
        plan,
        state,
        require_confirmed_stages=require_confirmed_stages,
        emit=render_decision_message,
    )


def _resolve_completion_strategy(strategy: str | None, *, meta: dict) -> str | None:
    return resolve_completion_strategy(
        strategy,
        meta=meta,
        emit=render_decision_message,
    )


def _completion_strategy_valid(strategy: str) -> bool:
    return completion_strategy_valid(
        strategy,
        emit=render_decision_message,
    )


def _require_prior_strategy_for_confirm(meta: dict) -> bool:
    return require_prior_strategy_for_confirm(
        meta,
        emit=render_decision_message,
    )


def _confirm_existing_stages_valid(*, stages: dict, has_only_additions: bool, si) -> bool:
    from ..stages.rendering import _print_new_issues_since_last  # noqa: PLC0415

    return confirm_existing_stages_valid(
        stages=stages,
        has_only_additions=has_only_additions,
        si=si,
        emit=render_decision_message,
        print_new_issues_since_last_fn=_print_new_issues_since_last,
    )


def _confirm_note_valid(note: str | None) -> bool:
    return confirm_note_valid(
        note,
        emit=render_decision_message,
    )


def _resolve_confirm_existing_strategy(
    strategy: str | None,
    *,
    has_only_additions: bool,
    meta: dict,
) -> str | None:
    return resolve_confirm_existing_strategy(
        strategy,
        has_only_additions=has_only_additions,
        meta=meta,
        emit=render_decision_message,
    )


def _confirm_strategy_valid(strategy: str) -> bool:
    return confirm_strategy_valid(
        strategy,
        emit=render_decision_message,
    )


def _confirmed_text_or_error(*, plan: dict, state: dict, confirmed: str | None) -> str | None:
    from ..confirmations.basic import MIN_ATTESTATION_LEN  # noqa: PLC0415

    return confirmed_text_or_error(
        plan=plan,
        state=state,
        confirmed=confirmed,
        emit=render_decision_message,
        show_plan_summary_fn=show_plan_summary,
        min_attestation_len=MIN_ATTESTATION_LEN,
    )


def _note_cites_new_issues_or_error(note: str, si) -> bool:
    return note_cites_new_issues_or_error(
        note,
        si,
        emit=render_decision_message,
    )


__all__ = [
    "_auto_confirm_enrich_for_complete",
    "CompletionReadiness",
    "_completion_clusters_valid",
    "_completion_strategy_valid",
    "_confirm_existing_stages_valid",
    "_confirm_note_valid",
    "_confirm_strategy_valid",
    "_confirmed_text_or_error",
    "_note_cites_new_issues_or_error",
    "_require_enrich_stage_for_complete",
    "_require_organize_stage_for_complete",
    "_require_prior_strategy_for_confirm",
    "_require_sense_check_stage_for_complete",
    "_required_completion_stages_valid",
    "_resolve_completion_strategy",
    "_resolve_confirm_existing_strategy",
    "evaluate_completion_readiness",
]
