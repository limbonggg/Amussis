"""Shared holistic review packet construction and next-command helpers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import amussis.intelligence.narrative.core as narrative_mod
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import plan_path_for_state
from amussis.intelligence.review.dimensions.parse import (
    validate_requested_dimensions,
)
from amussis.intelligence.review.packet.policy import (
    coerce_review_batch_file_limit,
    history_carried_verdicts,
    label_packet_mode,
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
    label_packet_mode(
        packet,
        prior_verdicts=history_carried_verdicts(
            packet.get("historical_review_issues")
        ),
    )
    return packet, lang_name


def _load_plan_for_state(state_path: Path | None) -> object | None:
    try:
        from amussis.engine.plan_state import load_plan

        return load_plan(
            plan_path_for_state(state_path) if state_path is not None else None
        )
    except PLAN_LOAD_EXCEPTIONS:
        return None


def _defer_meta_from_plan(plan: object) -> dict[str, Any] | None:
    if not isinstance(plan, dict):
        return None
    defer_meta = plan.get("subjective_defer_meta")
    if not isinstance(defer_meta, dict) or not defer_meta:
        return None
    return defer_meta


def _valid_defer_count(defer_meta: dict[str, Any]) -> int | None:
    defer_count = defer_meta.get("defer_count", 0)
    if not isinstance(defer_count, int) or defer_count < 1:
        return None
    return defer_count


def _apply_defer_meta_to_batches(
    packet: dict[str, Any],
    defer_count: int,
    deferred_ids: set[Any],
) -> None:
    batches = packet.get("investigation_batches")
    if not isinstance(batches, list):
        return
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        batch_defer = _batch_defer_meta(batch, defer_count, deferred_ids)
        if batch_defer:
            batch["subjective_defer_meta"] = batch_defer


def _attach_plan_deferral_context(
    packet: dict[str, Any],
    *,
    state_path: Path | None,
) -> None:
    """Attach subjective_defer_meta from plan to investigation batches."""
    plan = _load_plan_for_state(state_path)
    defer_meta = _defer_meta_from_plan(plan)
    if defer_meta is None:
        return
    defer_count = _valid_defer_count(defer_meta)
    if defer_count is None:
        return
    _apply_defer_meta_to_batches(
        packet,
        defer_count,
        set(defer_meta.get("deferred_review_ids", [])),
    )


def _batch_defer_meta(
    batch: dict[str, Any],
    defer_count: int,
    deferred_ids: set[Any],
) -> dict[str, dict]:
    """Return per-dimension deferral metadata for *batch*."""
    dims = batch.get("dimensions", [])
    batch_defer: dict[str, dict] = {}
    for dim in dims:
        dim_id = f"subjective::{dim}"
        if dim_id in deferred_ids or dim in deferred_ids:
            batch_defer[dim] = {"deferred_cycles": defer_count}
    return batch_defer


def build_import_next_command(context: ReviewPacketContext) -> str:
    """Return the canonical next command for importing reviewed findings."""
    parts: list[str] = [
        "amussis",
        "review",
        "--import",
        "issues.json",
        "--scan-after-import",
    ]
    if context.state_path is not None:
        parts.extend(["--state", str(context.state_path)])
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
    attach_session_baseline(packet, state=state, project_root=context.path)
    return packet


def attach_session_baseline(
    packet: dict[str, Any],
    *,
    state: StateModel,
    project_root: Any,
) -> None:
    """Stamp ``session_baseline`` onto *packet* in place.

    Best-effort: baseline failure sets ``None`` and never raises —
    prepare must not fail because drift fingerprints could not be
    captured. The import door reads this stamp from the printed
    provenance template to refuse attested imports after drift.
    """
    try:
        from amussis.intelligence.review.coordinator import (
            build_review_session_baseline,
        )
        from pathlib import Path as _Path

        packet["session_baseline"] = build_review_session_baseline(
            state=state,
            packet=packet,
            project_root=_Path(project_root),
        )
    except Exception:  # noqa: BLE001 - best-effort stamp
        packet["session_baseline"] = None


__all__ = [
    "ReviewPacketContext",
    "attach_session_baseline",
    "build_holistic_packet",
    "prepared_packet_contract",
    "build_review_packet_payload",
    "build_import_next_command",
    "require_non_empty_packet",
]
