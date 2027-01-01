"""Resolve command handler for plan overrides."""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import sys

from amussis.app.commands.helpers.query import load_query_result
from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.emit import emit_document
from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory, state_path
from amussis.app.commands.resolve.apply import refuse_zero_match_resolution
from amussis.app.commands.resolve.cmd import cmd_resolve
from amussis.base.exception_sets import (
    PLAN_LOAD_EXCEPTIONS,
    CommandError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine.plan_state import STRATEGY_PREFIX
from amussis.engine.plan_state import load_plan, plan_has_content

from amussis.engine.plan_ops import (
    _refuse_retired_subjective_ids,
    split_synthetic_patterns,
)

from .resolve_helpers import (
    check_cluster_guard,
    refuse_protected_resolution,
)

from .resolve_workflow import WorkflowResolveOutcome, resolve_workflow_patterns
from .resolve_atomic import make_workflow_before_real, preflight_workflow_resolution
from amussis.state_io import StateModel

from amussis.engine.state_api import (
    FORBIDDEN_CALLER_EVIDENCE_FIELDS,
    normalize_operator_verdict,
    normalize_verdict_reason,
    load_state_preview,
)

logger = logging.getLogger(__name__)


def _validate_typed_verdict(
    args: argparse.Namespace,
) -> tuple[str | None, str | None]:
    """Validate the typed ``--verdict``/``--verdict-reason`` pair.

    Returns ``(None, None)`` for the legacy untyped invocation (plan
    resolve has always meant ``fixed`` there). Once either flag is
    present both must be exact: the verdict normalizes through the one
    state-boundary helper and the reason must be the corroboration
    token. Caller-stamped reconciliation evidence fields on the
    namespace are rejected outright — they are injection, not input.
    """
    injected = sorted(
        field
        for field in FORBIDDEN_CALLER_EVIDENCE_FIELDS
        if getattr(args, field, None) is not None
    )
    if injected:
        raise UsageError(
            "  Caller-supplied reconciliation evidence is not accepted: "
            + ", ".join(injected)
            + ". Only a covering scan may write those fields."
        )
    verdict_raw = getattr(args, "verdict", None)
    reason_raw = getattr(args, "verdict_reason", None)
    if verdict_raw is None and reason_raw is None:
        return None, None
    try:
        verdict = normalize_operator_verdict(verdict_raw)
        reason = normalize_verdict_reason(reason_raw)
    except ValueError as exc:
        raise UsageError(f"  {exc}") from exc
    return verdict, reason


def _replay_prose_best_effort(text: str) -> None:
    """Replay captured prose to stderr; a dead stderr must not fail success.

    Exit 0 plus the stdout document is the contract; the prose replay is a
    courtesy for terminal readers and must never abort before the document
    lands.
    """
    if not text:
        return
    try:
        sys.stderr.write(text)
    except Exception as exc:  # noqa: BLE001 - diagnostics are best-effort
        with contextlib.suppress(Exception):
            log_best_effort_failure(logger, "replay resolve prose to stderr", exc)


def _resolve_error_payload(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a ``plan resolve --json`` request."""
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details or {}),
        }
    }


def cmd_plan_resolve(args: argparse.Namespace) -> None:
    """Mark issues as fixed and delegate to resolve command UX.

    ``--json`` swaps stdout for one result document (``resolved``,
    ``gate``, ``next``) so a polling loop never scrapes colored prose
    whose ``Resolved:`` line is unreliable: the prose flow
    runs with stdout captured, and the document is built from the query
    entry the resolve flow already persisted. A refusal in JSON mode
    emits the standard error document before re-raising.
    """
    if getattr(args, "json", False):
        _cmd_plan_resolve_json(args)
        return
    _cmd_plan_resolve_inner(args)


def _cmd_plan_resolve_json(args: argparse.Namespace) -> None:
    """The JSON-document form of :func:`cmd_plan_resolve`.

    The document is built from the inner flow's *actual outcome* (the ids
    it resolved and the next command it computed), never from a persisted
    query entry: the workflow-handled path writes no query entry, and a
    best-effort query write may silently fail after a successful mutation
    -- either way, re-reading it would emit a stale or empty document for
    work that did happen.
    """
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            outcome = _cmd_plan_resolve_inner(args)
    except CommandError as exc:
        emit_document(_resolve_error_payload(exc))
        exc.document_emitted = True
        raise
    resolved = outcome["resolved"]
    resolved_list = list(resolved) if isinstance(resolved, list) else []
    emit_document(
        {
            "resolved": resolved_list,
            "count": len(resolved_list),
            "gate": None,
            "next": str(outcome["next"]),
        }
    )
    _replay_prose_best_effort(buffer.getvalue())


def _confirm_note_as_attestation(
    args: argparse.Namespace,
    note: str | None,
    attestation: str | None,
) -> str | None:
    """Validate ``--confirm`` and record the operator's note as attestation."""
    if not note or not note.strip():
        raise UsageError(
            "  --confirm requires --note to describe what you did."
        )
    # The operator's own --note is the attestation record when no
    # explicit --attest was supplied. The tool must not fabricate a
    # statement ("I have actually ... not gaming ...") and then
    # validate its own fabrication.
    if not validate_attestation(attestation):
        candidate = note.strip()
        if not validate_attestation(candidate):
            raise UsageError(
                "  --confirm requires a substantive --note: describe what you did "
                "(at least 10 characters, not a placeholder), or pass a "
                "substantive --attest."
            )
        attestation = candidate
        args.attest = attestation
    return attestation


def _has_note_text(note: str | None) -> bool:
    return bool(note and note.strip())


def _uses_attestation_as_note(
    args: argparse.Namespace,
    note: str | None,
    attestation: str | None,
) -> bool:
    return (
        not getattr(args, "force_resolve", False)
        and not _has_note_text(note)
        and validate_attestation(attestation)
    )


def _requires_force_note(args: argparse.Namespace, note: str | None) -> bool:
    return bool(getattr(args, "force_resolve", False)) and not _has_note_text(note)


def _prepare_note_and_attestation(
    args: argparse.Namespace,
    note: str | None,
    attestation: str | None,
) -> tuple[str | None, str | None]:
    """Apply attestation/note policy and reject incomplete confirmations.

    --attest is the documented alternative to --note on the normal path: a
    substantive attestation already states what was done, so record it as
    the note instead of refusing an invocation the help advertises. Force
    resolution must still supply its own --note: an attestation alone cannot
    stand in for the explanation required to override a gate.
    """
    if _uses_attestation_as_note(args, note, attestation):
        note = attestation

    if getattr(args, "confirm", False):
        attestation = _confirm_note_as_attestation(args, note, attestation)

    if _requires_force_note(args, note):
        raise UsageError(
            "  --note is required to describe what you did, "
            "including with --force-resolve."
        )
    return note, attestation


def _classify_resolve_patterns(
    args: argparse.Namespace,
    patterns: list[str],
    verdict: str | None,
) -> tuple[list[str], list[str], StateModel | None]:
    """Split synthetic workflow ids from real patterns and refuse bad targets."""
    strategy_state: StateModel | None = None
    if any(pattern.startswith(STRATEGY_PREFIX) for pattern in patterns):
        strategy_state = command_runtime(
            args, read_only=True, preview_recovery=True
        ).state
    synthetic_ids, real_patterns = split_synthetic_patterns(
        patterns, state=strategy_state
    )
    _refuse_retired_subjective_ids(real_patterns)

    if verdict == "false_positive" and synthetic_ids:
        raise UsageError(
            "  --verdict false_positive applies to real findings, not "
            "synthetic workflow items. Resolve the finding id, or use "
            "`plan skip --false-positive` for a durable skip."
        )
    return synthetic_ids, real_patterns, strategy_state


def _require_real_path_attestation(
    *,
    real_patterns: list[str],
    synthetic_ids: list[str],
    note: str | None,
    attestation: str | None,
    verdict: str | None,
) -> None:
    """Require note and attestation whenever the real resolution path runs."""
    if not (real_patterns or not synthetic_ids):
        return
    if not note or not note.strip():
        raise UsageError("  --note is required to describe what you did.")
    if not validate_attestation(attestation):
        show_attestation_requirement("Plan resolve")
        raise UsageError(
            "  --attest is required to resolve as "
            + (verdict or "fixed")
            + " (or pass --confirm to record --note as the attestation)."
        )


def _run_synthetic_workflow(
    args: argparse.Namespace,
    *,
    synthetic_ids: list[str],
    note: str | None,
    strategy_state: StateModel | None,
) -> WorkflowResolveOutcome:
    """Run the synthetic-only half of ``plan resolve`` and return its outcome."""
    workflow_outcome = resolve_workflow_patterns(
        args,
        synthetic_ids=synthetic_ids,
        real_patterns=[],
        note=note,
        state=strategy_state,
    )
    if workflow_outcome.status == "blocked":
        raise PlanGateBlockedError(
            "Workflow resolution was blocked; nothing was resolved."
        )
    return workflow_outcome


def _guard_plan(state: dict) -> dict:
    """Load the raw plan, falling back to the previewed state's embedded plan."""
    plan = load_plan(read_only=True)
    if plan_has_content(plan):
        return plan
    embedded = state.get("plan")
    if isinstance(embedded, dict) and plan_has_content(embedded):
        return embedded
    return plan


def _check_plan_guards(patterns: list[str], state: dict) -> None:
    """Refuse guarded or unmatched resolutions before opening a write door."""
    try:
        plan = _guard_plan(state)
        if check_cluster_guard(patterns, plan, state):
            raise PlanGateBlockedError(
                "Cluster guard refused the request; nothing was resolved."
            )
        refuse_protected_resolution(plan, patterns, state)
        refuse_zero_match_resolution(state, patterns, plan=plan)
    except PlanGateBlockedError:
        raise
    except PLAN_LOAD_EXCEPTIONS:
        logger.warning(
            "Failed to load plan or state while checking resolve guards; "
            "continuing without plan guards",
            exc_info=True,
        )
        try:
            refuse_zero_match_resolution(state, patterns, plan=None)
        except UsageError as no_match:
            raise PlanGateBlockedError(
                "Cannot validate unmatched resolution targets while the plan is "
                "unavailable; repair the plan and retry."
            ) from no_match


def _build_resolve_args(
    args: argparse.Namespace,
    *,
    patterns: list[str],
    note: str | None,
    verdict: str | None,
    verdict_reason: str | None,
    attestation: str | None,
    save_once: object | None,
) -> argparse.Namespace:
    """Build the ``cmd_resolve`` namespace for this invocation."""
    resolve_args = argparse.Namespace(
        status=verdict or "fixed",
        verdict=verdict,
        verdict_reason=verdict_reason,
        patterns=patterns,
        note=note,
        attest=attestation,
        force_resolve=bool(getattr(args, "force_resolve", False)),
        state=getattr(args, "state", None),
        lang=getattr(args, "lang", None),
        path=getattr(args, "path", None),
        exclude=getattr(args, "exclude", None),
    )
    if save_once is not None:
        resolve_args.plan_save_transaction = save_once
    return resolve_args


def _resolve_outcome_from_query() -> dict[str, object]:
    """Read the outcome ``cmd_resolve`` just wrote for this invocation."""
    payload = load_query_result().payload or {}
    resolved = payload.get("resolved")
    return {
        "resolved": list(resolved) if isinstance(resolved, list) else [],
        "next": str(payload.get("next_command") or "amussis next"),
    }


def _cmd_plan_resolve_inner(args: argparse.Namespace) -> dict[str, object]:
    """Run the prose resolve flow; return its actual outcome.

    ``resolved`` holds the ids this invocation changed (synthetic ids on
    the workflow-handled path, real ids on the fall-through path);
    ``next`` is the successor hint the flow computed, read from the query
    entry ``cmd_resolve`` just wrote *for this invocation* (the entry
    carries the flow's own next-command derivation). The workflow path
    writes no entry, so ``next`` defaults to ``amussis next`` there.
    """
    patterns: list[str] = getattr(args, "patterns", [])
    attestation: str | None = getattr(args, "attest", None)
    note: str | None = getattr(args, "note", None)
    verdict, verdict_reason = _validate_typed_verdict(args)
    note, attestation = _prepare_note_and_attestation(args, note, attestation)
    synthetic_ids, real_patterns, strategy_state = _classify_resolve_patterns(
        args, patterns, verdict
    )
    _require_real_path_attestation(
        real_patterns=real_patterns,
        synthetic_ids=synthetic_ids,
        note=note,
        attestation=attestation,
        verdict=verdict,
    )

    if synthetic_ids and real_patterns:
        resolve_args = _build_resolve_args(
            args,
            patterns=real_patterns,
            note=note,
            verdict=verdict,
            verdict_reason=verdict_reason,
            attestation=attestation,
            save_once=None,
        )
        preflight_workflow_resolution(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            real_args=resolve_args,
        )
        before_real = make_workflow_before_real(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            real_args=resolve_args,
        )
        from amussis.app.commands.resolve.cmd import cmd_resolve_atomic

        cmd_resolve_atomic(resolve_args, before_real=before_real)
        return _resolve_outcome_from_query()

    real_state = None
    if real_patterns and not synthetic_ids:
        real_state = load_state_preview(state_path(args))
        require_issue_inventory(real_state)

    if synthetic_ids:
        workflow_outcome = _run_synthetic_workflow(
            args,
            synthetic_ids=synthetic_ids,
            note=note,
            strategy_state=strategy_state,
        )
        if workflow_outcome.status == "handled":
            return {"resolved": list(synthetic_ids), "next": "amussis next"}
        patterns = workflow_outcome.remaining_patterns
        args.patterns = patterns

    if real_state is None:
        real_state = load_state_preview(state_path(args))
    _check_plan_guards(patterns, real_state)
    resolve_args = _build_resolve_args(
        args,
        patterns=patterns,
        note=note,
        verdict=verdict,
        verdict_reason=verdict_reason,
        attestation=attestation,
        save_once=None,
    )
    cmd_resolve(resolve_args)
    return _resolve_outcome_from_query()


__all__ = ["cmd_plan_resolve"]
