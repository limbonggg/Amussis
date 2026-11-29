"""Shared holistic review packet construction and next-command helpers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import amussis.intelligence.narrative.core as narrative_mod
from amussis.base.coercions import coerce_positive_int
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._state.schema import StateModel
from amussis.engine.plan_state import plan_path_for_state
from amussis.intelligence.review.dimensions.parse import (
    parse_dimension_list,
    validate_requested_dimensions,
)
from amussis.intelligence.review.packet.policy import (
    coerce_review_batch_file_limit,
    redacted_review_config,
)
from amussis.intelligence.review.prepare import (
    HolisticReviewPrepareOptions,
    prepare_holistic_review,
)

@dataclass(frozen=True)
class ReviewPacketContext:
    """Normalized review-packet CLI options shared across entrypoints."""

    path: Path
    state_path: Path | None
    dimensions: list[str] | None
    retrospective: bool
    retrospective_max_issues: int
    retrospective_max_batch_items: int


def resolve_review_packet_context(args: Any) -> ReviewPacketContext:
    """Parse shared packet options from CLI args."""
    # CLI order, not set order: the packet, its prompts and the echoed
    # ``--dimensions`` value must be reproducible across processes.
    dimensions = parse_dimension_list(args)
    retrospective = bool(getattr(args, "retrospective", True))
    retrospective_max_issues = coerce_positive_int(
        getattr(args, "retrospective_max_issues", None),
        default=30,
        minimum=1,
    )
    retrospective_max_batch_items = coerce_positive_int(
        getattr(args, "retrospective_max_batch_items", None),
        default=20,
        minimum=1,
    )
    return ReviewPacketContext(
        path=Path(getattr(args, "path", ".") or "."),
        state_path=(
            Path(getattr(args, "state"))
            if getattr(args, "state", None)
            else None
        ),
        dimensions=dimensions,
        retrospective=retrospective,
        retrospective_max_issues=retrospective_max_issues,
        retrospective_max_batch_items=retrospective_max_batch_items,
    )


def build_holistic_packet(
    *,
    state: StateModel,
    lang: Any,
    config: dict[str, Any],
    context: ReviewPacketContext,
    setup_lang_fn,
    prepare_holistic_review_fn=None,
) -> tuple[dict[str, Any], str]:
    """Build the canonical holistic review packet payload and lang name."""
    lang_run, found_files = setup_lang_fn(lang, context.path, config)
    lang_name = lang_run.name
    # The language is known here and nowhere earlier, so this is the door
    # every prepare caller shares. A dimension the language does not score
    # has no rubric in the packet and no score to count, so the invocation is
    # refused instead of prepared.
    validate_requested_dimensions(context.dimensions, lang_name=lang_name)
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=lang_name, command="review"),
    )
    prepare_fn = prepare_holistic_review_fn or prepare_holistic_review
    packet = prepare_fn(
        context.path,
        lang_run,
        state,
        options=HolisticReviewPrepareOptions(
            dimensions=context.dimensions,
            files=found_files or None,
            max_files_per_batch=coerce_review_batch_file_limit(config),
            include_issue_history=context.retrospective,
            issue_history_max_issues=context.retrospective_max_issues,
            issue_history_max_batch_items=context.retrospective_max_batch_items,
        ),
    )
    packet["narrative"] = narrative
    _attach_plan_deferral_context(packet, state_path=context.state_path)
    return packet, lang_name


def _attach_plan_deferral_context(
    packet: dict[str, Any],
    *,
    state_path: Path | None,
) -> None:
    """Attach subjective_defer_meta from plan to investigation batches."""
    try:
        from amussis.engine.plan_state import load_plan

        plan = load_plan(
            plan_path_for_state(state_path) if state_path is not None else None
        )
    except PLAN_LOAD_EXCEPTIONS:
        return
    defer_meta = plan.get("subjective_defer_meta") if isinstance(plan, dict) else None
    if not isinstance(defer_meta, dict) or not defer_meta:
        return
    defer_count = defer_meta.get("defer_count", 0)
    if not isinstance(defer_count, int) or defer_count < 1:
        return
    deferred_ids = set(defer_meta.get("deferred_review_ids", []))
    batches = packet.get("investigation_batches")
    if not isinstance(batches, list):
        return
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        dims = batch.get("dimensions", [])
        batch_defer: dict[str, dict] = {}
        for dim in dims:
            dim_id = f"subjective::{dim}"
            if dim_id in deferred_ids or dim in deferred_ids:
                batch_defer[dim] = {"deferred_cycles": defer_count}
        if batch_defer:
            batch["subjective_defer_meta"] = batch_defer


def build_run_batches_next_command(context: ReviewPacketContext) -> str:
    """Return the canonical next command for local batch-based review."""
    parts: list[str] = [
        "amussis",
        "review",
        "--run-batches",
        "--runner",
        "codex",
        "--parallel",
        "--scan-after-import",
    ]
    if context.state_path is not None:
        parts.extend(["--state", str(context.state_path)])
    if context.dimensions:
        parts.extend(["--dimensions", ",".join(context.dimensions)])
    if not context.retrospective:
        parts.append("--no-retrospective")
    else:
        if context.retrospective_max_issues != 30:
            parts.extend(["--retrospective-max-issues", str(context.retrospective_max_issues)])
        if context.retrospective_max_batch_items != 20:
            parts.extend(["--retrospective-max-batch-items", str(context.retrospective_max_batch_items)])
    return " ".join(parts)


def prepared_packet_contract(
    context: ReviewPacketContext,
    *,
    config: dict[str, Any] | None,
) -> dict[str, object]:
    """Build normalized invocation contract for prepared packet reuse."""
    redacted = redacted_review_config(config or {})
    payload = json.dumps(redacted, sort_keys=True, separators=(",", ":"))
    return {
        "path": str(context.path.resolve()),
        "state_path": str(context.state_path.resolve()) if context.state_path is not None else None,
        "dimensions": sorted(context.dimensions or []),
        "retrospective": context.retrospective,
        "retrospective_max_issues": context.retrospective_max_issues,
        "retrospective_max_batch_items": context.retrospective_max_batch_items,
        "config_hash": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }


def build_external_submit_next_command(context: ReviewPacketContext) -> str:
    """Return the canonical next command for external-session submit."""
    parts: list[str] = [
        "amussis",
        "review",
        "--external-submit",
        "--session-id",
        "<id>",
        "--import",
        "<file>",
    ]
    if context.state_path is not None:
        parts.extend(["--state", str(context.state_path)])
    if not context.retrospective:
        parts.append("--no-retrospective")
    return " ".join(parts)


def require_non_empty_packet(packet: dict[str, Any], *, path: Path) -> int:
    """Return packet total_files, raising ValueError when no reviewable files exist."""
    total = packet.get("total_files", 0)
    if isinstance(total, bool) or not isinstance(total, int):
        raise ValueError(
            f"invalid review packet shape for path '{path}': total_files must be an integer"
        )
    if total <= 0:
        raise ValueError(f"no files found at path '{path}'. Nothing to review.")
    return total


def build_review_packet_payload(
    *,
    state: StateModel,
    lang: Any,
    config: dict[str, Any],
    context: ReviewPacketContext,
    next_command: str,
    setup_lang_fn,
    prepare_holistic_review_fn=None,
) -> dict[str, Any]:
    """Build and validate a holistic review packet without persisting artifacts."""
    packet, _lang_name = build_holistic_packet(
        state=state,
        lang=lang,
        config=config,
        context=context,
        setup_lang_fn=setup_lang_fn,
        prepare_holistic_review_fn=prepare_holistic_review_fn,
    )
    packet["config"] = redacted_review_config(config)
    packet["prepared_packet_contract"] = prepared_packet_contract(
        context,
        config=config,
    )
    packet["next_command"] = next_command
    require_non_empty_packet(packet, path=context.path)
    return packet


__all__ = [
    "ReviewPacketContext",
    "build_external_submit_next_command",
    "build_holistic_packet",
    "prepared_packet_contract",
    "build_review_packet_payload",
    "build_run_batches_next_command",
    "require_non_empty_packet",
    "resolve_review_packet_context",
]
