"""Resolve command handler for plan overrides."""

from __future__ import annotations

import argparse
import contextlib
import io
import logging
import sys

from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.emit import emit_document
from amussis.engine.plan_state import PlanModel
from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.resolve.cmd import resolve_with_outcome
from amussis.app.commands.resolve.selection import ResolveOutcome
from amussis.base.exception_sets import (
    PLAN_LOAD_EXCEPTIONS,
    CommandError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine.plan_state import STRATEGY_PREFIX
from amussis.engine.plan_state import load_plan

from amussis.engine.plan_ops import (
    _refuse_retired_subjective_ids,
    split_synthetic_patterns,
)

from .resolve_helpers import (
    check_cluster_guard,
    refuse_protected_resolution,
)

from .resolve_workflow import resolve_workflow_patterns

from amussis.engine.state_api import (
    FORBIDDEN_CALLER_EVIDENCE_FIELDS,
    normalize_operator_verdict,
    normalize_verdict_reason,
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
    lands (final-gate C12 hole on the new surface).
    """
    if not text:
        return
    try:
        sys.stderr.write(text)
    except Exception as exc:  # noqa: BLE001 - diagnostics are best-effort
        with contextlib.suppress(Exception):
            log_best_effort_failure(logger, "replay resolve prose to stderr", exc)


def _resolve_error_payload(
    exc: CommandError, *, remedy: str | None = None
) -> dict[str, object]:
    """The machine-readable refusal for a ``plan resolve --json`` request."""
    details = dict(exc.details or {})
    if remedy:
        details.setdefault("remedy", remedy)
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": details,
        }
    }


def cmd_plan_resolve(args: argparse.Namespace) -> None:
    """Mark issues as fixed and delegate to resolve command UX.

    ``--json`` swaps stdout for one result document (``resolved``,
    ``gate``, ``next``) built from the inner flow's actual outcome, never
    from a persisted query entry. A refusal in JSON mode emits the standard
    error document before re-raising, replaying captured gate prose to stderr.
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
        prose = buffer.getvalue()
        is_gate = isinstance(exc, PlanGateBlockedError)
        # The remedy is the gate's own: captured prose can hold an earlier
        # phase's output (a bypass warning, a resolved half), which is not
        # what this refusal tells the caller to do.
        remedy = (exc.message.strip() or None) if is_gate else None
        emit_document(_resolve_error_payload(exc, remedy=remedy))
        exc.document_emitted = True
        if is_gate:
            _replay_prose_best_effort(prose)
        raise
    resolved_list = list(outcome.resolved)
    payload: dict[str, object] = {
        "resolved": resolved_list,
        "count": len(resolved_list),
        "gate": None,
        "next": outcome.next_command or "amussis next",
    }
    if outcome.bypassed_gates:
        payload["gate"] = {
            "status": "bypassed",
            "gates": list(outcome.bypassed_gates),
        }
    emit_document(payload)
    _replay_prose_best_effort(buffer.getvalue())


def _cmd_plan_resolve_inner(args: argparse.Namespace) -> ResolveOutcome:
    """Run the prose resolve flow; return its actual mutation outcome.

    ``resolved`` holds the exact ids this invocation changed: expanded
    synthetic ids plus real ids for a mixed batch, or the real resolve's
    own ``all_resolved`` list. ``next`` is the post-mutation successor hint
    (``amussis next`` for the runtime-free workflow-handled path and the
    normalized ``_print_next_command`` result otherwise).
    """
    patterns: list[str] = getattr(args, "patterns", [])
    attestation: str | None = getattr(args, "attest", None)
    note: str | None = getattr(args, "note", None)
    verdict, verdict_reason = _validate_typed_verdict(args)

    if getattr(args, "confirm", False):
        if not note or not note.strip():
            raise UsageError(
                "  --confirm requires --note to describe what you did."
            )
        # The operator's own --note is the attestation record when no
        # explicit --attest was supplied. The tool must not fabricate a
        # statement ("I have actually ... not gaming ...") and then
        # validate its own fabrication.
        if not validate_attestation(attestation):
            attestation = note.strip()
            args.attest = attestation

    strategy_state = None
    if any(pattern.startswith(STRATEGY_PREFIX) for pattern in patterns):
        strategy_state = command_runtime(args).state
    synthetic_ids, real_patterns = split_synthetic_patterns(patterns, state=strategy_state)
    _refuse_retired_subjective_ids(real_patterns)

    if verdict == "false_positive" and synthetic_ids:
        raise UsageError(
            "  --verdict false_positive applies to real findings, not "
            "synthetic workflow items. Resolve the finding id, or use "
            "`plan skip --false-positive` for a durable skip."
        )

    if real_patterns or not synthetic_ids:
        if not note or not note.strip():
            raise UsageError("  --note is required to describe what you did.")
        if not validate_attestation(attestation):
            show_attestation_requirement("Plan resolve")
            raise UsageError(
                "  --attest is required to resolve as "
                + (verdict or "fixed")
                + "."
            )

    save_once = None
    workflow_resolved: tuple[str, ...] = ()
    workflow_bypasses: tuple[str, ...] = ()
    if synthetic_ids:
        workflow_state = strategy_state
        if real_patterns and workflow_state is None:
            workflow_state = command_runtime(args).state
        workflow_outcome = resolve_workflow_patterns(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            state=workflow_state,
        )
        if workflow_outcome.status == "blocked":
            details = (
                {"gate": workflow_outcome.blocked_gate}
                if workflow_outcome.blocked_gate
                else {}
            )
            if workflow_outcome.remedy:
                details["remedy"] = workflow_outcome.remedy
            raise PlanGateBlockedError(
                "Workflow resolution was blocked; nothing was resolved.",
                details=details,
            )
        if workflow_outcome.status == "handled":
            return ResolveOutcome(
                resolved=workflow_outcome.resolved_ids,
                next_command="amussis next",
                bypassed_gates=workflow_outcome.bypassed_gates,
            )
        workflow_resolved = workflow_outcome.resolved_ids
        workflow_bypasses = workflow_outcome.bypassed_gates
        patterns = workflow_outcome.remaining_patterns
        save_once = workflow_outcome.save_transaction
        args.patterns = patterns

    plan: PlanModel | None = None
    try:
        runtime = command_runtime(args)
        state = runtime.state
        plan = load_plan()
        remedies: list[str] = []
        if check_cluster_guard(patterns, plan, state, remedy_out=remedies):
            raise PlanGateBlockedError(
                "Cluster guard refused the request; nothing was resolved.",
                details={"gate": "cluster", "remedy": "".join(remedies).strip()},
            )
        refuse_protected_resolution(plan, patterns, state)
    except PlanGateBlockedError:
        raise
    except PLAN_LOAD_EXCEPTIONS:
        logger.warning(
            "Failed to load plan or state while checking resolve guards; "
            "continuing without plan guards",
            exc_info=True,
        )
        plan = None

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
    outcome = resolve_with_outcome(resolve_args)
    if not workflow_resolved:
        return outcome
    return ResolveOutcome(
        resolved=tuple(dict.fromkeys((*workflow_resolved, *outcome.resolved))),
        next_command=outcome.next_command or "amussis next",
        bypassed_gates=tuple(
            dict.fromkeys((*workflow_bypasses, *outcome.bypassed_gates))
        ),
    )


__all__ = ["cmd_plan_resolve"]
