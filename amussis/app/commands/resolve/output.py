"""Resolve command rendering helpers."""

from __future__ import annotations

import argparse

import amussis.intelligence.narrative.core as narrative_mod
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of

from .apply import _write_resolve_query_entry
from .messages import print_fixed_next_user_message
from .render import (
    _print_next_command,
    _print_resolve_summary,
    _print_subjective_reset_hint,
    render_commit_guidance,
)
from .selection import ResolveQueryContext


def _resolve_lang_name(args: argparse.Namespace) -> str | None:
    lang = resolve_lang(args)
    return lang.name if lang else None


def _mid_cluster_context(cluster_ctx) -> bool:
    return cluster_ctx.cluster_name is not None and not cluster_ctx.cluster_completed


def _print_narrative_milestone(narrative: dict) -> None:
    if narrative.get("milestone"):
        print(colorize(f"  → {narrative['milestone']}", "green"))


def _count_reattributed(
    state: dict, all_resolved: list[str], status: str
) -> int:
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    if status != Status.FIXED:
        return 0
    return sum(
        1
        for issue_id in all_resolved
        if (
            coerce_mapping(work_items.get(issue_id, {}).get("resolution_attestation"))
            .get("previous_status")
            == Status.AUTO_RESOLVED
        )
    )


def _emit_resolve_summary(
    args: argparse.Namespace,
    *,
    state: dict,
    prev,
    plan: dict | None,
    mid_cluster: bool,
    all_resolved: list[str],
    prev_subjective_scores: dict[str, float],
) -> None:
    reattributed_count = _count_reattributed(state, all_resolved, args.status)
    _print_resolve_summary(
        status=args.status,
        all_resolved=all_resolved,
        reattributed_count=reattributed_count,
    )
    show_score_with_plan_context(state, prev)
    if not mid_cluster:
        render_commit_guidance(state, plan, all_resolved, args.status)
    _print_subjective_reset_hint(
        args=args,
        state=state,
        all_resolved=all_resolved,
        prev_subjective_scores=prev_subjective_scores,
    )


def _emit_resolve_completion(
    args: argparse.Namespace,
    *,
    state: dict,
    prev,
    plan: dict | None,
    cluster_ctx,
    mid_cluster: bool,
    all_resolved: list[str],
    attestation: str | None,
) -> None:
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(
            lang=_resolve_lang_name(args), command="resolve"
        ),
    )
    _print_narrative_milestone(narrative)
    next_command = _print_next_command(state, plan)
    _write_resolve_query_entry(
        ResolveQueryContext(
            patterns=args.patterns,
            status=args.status,
            resolved=all_resolved,
            next_command=next_command,
            prev_overall=prev.overall,
            prev_objective=prev.objective,
            prev_strict=prev.strict,
            prev_verified=prev.verified,
            attestation=attestation,
            narrative=narrative,
            state=state,
        )
    )
    print_fixed_next_user_message(
        args=args,
        plan=plan,
        next_command=next_command,
        mid_cluster=mid_cluster,
        cluster_ctx=cluster_ctx,
    )


__all__ = [
    "_count_reattributed",
    "_emit_resolve_completion",
    "_emit_resolve_summary",
    "_mid_cluster_context",
    "_resolve_lang_name",
]
