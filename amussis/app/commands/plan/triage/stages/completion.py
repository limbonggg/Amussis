"""Completion/confirm command handlers for triage flow."""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
from collections.abc import Callable

from amussis.base.output.terminal import colorize, safe_block, safe_display
from amussis.base.output.user_message import print_user_message

from ..completion_flow import apply_completion
from amussis.engine._plan.triage.review_coverage import (
    manual_clusters_with_issues,
    sync_undispositioned_triage_meta,
    triage_coverage,
    triage_open_review_ids_from_state,
)
from ..services import TriageServices, default_triage_services, plan_lock_scope
from amussis.engine._plan.triage.stage_queue import has_triage_in_queue
from ..validation.completion_policy import (
    _completion_strategy_valid,
    _confirm_existing_stages_valid,
    _confirm_note_valid,
    _confirm_strategy_valid,
    _confirmed_text_or_error,
    _note_cites_new_issues_or_error,
    _require_prior_strategy_for_confirm,
    _resolve_completion_strategy,
    _resolve_confirm_existing_strategy,
    evaluate_completion_readiness,
)
from ..validation.completion_stages import (
    _auto_confirm_enrich_for_complete,
    _auto_confirm_stage_for_complete,
    _require_enrich_stage_for_complete,
    _require_organize_stage_for_complete,
    _require_sense_check_stage_for_complete,
)
from ..validation.refusals import (
    refusal_from_lines,
    refuse_blocked,
    refuse_usage,
)
from amussis.engine._plan.triage.validation.enrich_checks import _underspecified_steps
from amussis.engine._plan.triage.stages.helpers import active_triage_issue_scope, triage_scoped_plan
from amussis.engine._plan.triage.stages.records import record_confirm_existing_completion
from .rendering import _print_complete_summary
from amussis.base.coercions import coerce_mapping


class _TtyMirror(io.StringIO):
    """A capture buffer that reports the real stdout's TTY status.

    ``colorize`` resolves ``sys.stdout`` at call time and gates on
    ``isatty()``. A plain in-memory buffer is not a TTY, so every captured
    print would render without colour and the replay would silently drop the
    escapes a terminal user would have seen. Mirroring the real stdout keeps
    the captured text byte-identical to what the callee prints on its own.
    """

    def __init__(self, tty: bool, encoding: str) -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:
        return self._encoding


def _capture_stdout_verbatim(
    fn: Callable[..., object], *args: object, **kwargs: object
) -> tuple[object, str]:
    """Run ``fn`` with stdout captured verbatim, escape sequences included.

    Returns ``(result, captured_text)``. The text keeps the colour and the
    indentation the callee produced, so a caller that replays it on stdout
    reproduces exactly what the callee would have printed. A caller that puts
    it on an exception must run it through :func:`safe_block` first: refusals
    are plain text by contract, and a log file must not collect terminal
    control sequences.

    The replay stays verbatim because the only thing it can carry is what the
    captured code printed: when stdout is a live terminal ``_TtyMirror``
    reports True and ``colorize`` emits its escape pairs into the capture, and
    on a redirected stdout it reports False and the capture holds plain text,
    where :func:`safe_block` would have been a no-op. Mirroring itself bounds
    nothing -- a CSI sequence inside an untrusted *fragment* would ride the
    replay untouched. So the hardening lives one level down, where fragments
    are composed: every printer under this capture wraps its repo-derived
    names in ``safe_display(..., limit=0)``, the same rule the engine decision
    cores follow, and what is left on stdout is only ``colorize``'s own pairs.
    A new printer that prints a raw name breaks that rule, not the replay.

    This is deliberately not :func:`captured_stdout`: that helper strips the
    captured text, which is right for an exception payload but destroys the
    replay of a gate's success-path output. The gate cannot be run twice to
    recover the two renderings — the auto-confirm gates persist the plan.

    A stream that cannot answer ``isatty()`` is treated as not-a-TTY, which is
    the safe direction: no escapes are emitted into the capture, so the replay
    stays plain rather than crashing the gate it wraps.
    """
    try:
        tty = sys.stdout.isatty()
    except Exception:
        tty = False
    buffer = _TtyMirror(tty, getattr(sys.stdout, "encoding", None) or "utf-8")
    with contextlib.redirect_stdout(buffer):
        result = fn(*args, **kwargs)
    return result, buffer.getvalue()


def _print_completion_coverage_warning(*, organized: int, total: int) -> None:
    """Print the benign partial-coverage notice at completion time.

    Only the ``organized < total`` case lives here, and it is a notice rather
    than a refusal — completion proceeds, so it stays on stdout at exit 0.
    The zero-coverage case used to print from this function and then ``return``
    one line later; it is a refusal and now raises at the call site, so the
    text reaches stderr instead of being read as progress by an agent driver.
    """
    if total <= 0 or organized >= total:
        return
    remaining = total - organized
    print(
        colorize(
            f"  Warning: {remaining}/{total} issues are not yet in any cluster.",
            "yellow",
        )
    )


def _run_refusing_gate(
    gate: Callable[[], object],
    refuse: Callable[[str], Exception],
    fallback: str,
) -> object:
    """Run a guidance-emitting gate and turn its refusal into a non-zero exit.

    The completion gates print their guidance and return a falsy value. A
    refusal on stdout with exit 0 is read as success by whatever drives
    ``plan triage``, so the captured text goes onto the exception instead:
    stderr, non-zero, one machine-readable outcome. The exception carries the
    :func:`safe_block` copy, so the whole control-sequence class is gone — not
    just the CSI forms — while the guidance keeps its line breaks.

    A gate that PASSES can still print — the auto-confirm line, the
    new-issues recap — so benign output is replayed rather than swallowed,
    and it is replayed verbatim so its colour and indentation survive.
    """
    result, captured = _capture_stdout_verbatim(gate)
    if not result:
        raise refuse(safe_block(captured).strip() or fallback)
    if captured.strip():
        sys.stdout.write(captured)
    return result


def _run_refusing_lookup(
    fn: Callable[..., object],
    refuse: Callable[[str], Exception],
    fallback: str,
    *args: object,
    **kwargs: object,
) -> object:
    """Run a helper that signals refusal by returning ``None``.

    Same contract as :func:`_run_refusing_gate` for the validators that hand
    back a resolved value instead of a boolean — ``--strategy`` resolution, the
    attestation prompt. Their guidance is printed by the decision core, so it
    is captured onto the exception; a helper that succeeds while printing a
    recap keeps that recap on stdout.
    """
    result, captured = _capture_stdout_verbatim(fn, *args, **kwargs)
    if result is None:
        raise refuse(
            refusal_from_lines(safe_block(captured).splitlines()) or fallback
        )
    if captured.strip():
        sys.stdout.write(captured)
    return result


def _print_completion_jump_back_guidance() -> None:
    """Print the post-summary guidance for revisiting earlier triage stages."""
    print()
    print(
        colorize(
            "  To revise an earlier stage: amussis plan triage --stage <observe|reflect|organize|enrich|sense-check>",
            "dim",
        )
    )
    print(colorize("  Pass --report to update, or omit to keep existing analysis.", "dim"))


def _record_incomplete_recovery(
    *,
    plan: dict,
    state: dict,
    services: TriageServices,
    reason: str,
) -> list[str]:
    """Persist the current missing-disposition set for recovery guidance."""
    missing = sync_undispositioned_triage_meta(plan, state)
    services.save_plan(plan)
    if missing:
        print(
            colorize(
                f"  Triage recovery blocked: {len(missing)} issue(s) still need cluster/skip dispositions ({reason}).",
                "yellow",
            )
        )
        for issue_id in missing[:5]:
            print(colorize(f"    {safe_display(issue_id, limit=0)}", "dim"))
        if len(missing) > 5:
            print(colorize(f"    ... and {len(missing) - 5} more", "dim"))
    return missing


def _resolve_confirm_existing_context(
    *,
    args: argparse.Namespace,
    plan: dict,
    services: TriageServices,
    stages: dict,
) -> tuple[object, bool]:
    """Load confirm-existing triage context and validate the stage prerequisites.

    Raises rather than returning ``None``: the caller used to collapse every
    refusal into one sentinel and ``return`` at exit 0, so a driver could not
    tell "prerequisites unmet" from success.
    """
    runtime = services.command_runtime(args)
    state = runtime.state
    si = services.collect_triage_input(plan, state)
    has_only_additions = bool(si.new_since_last) and not si.resolved_since_last
    _run_refusing_gate(
        lambda: _confirm_existing_stages_valid(
            stages=stages,
            has_only_additions=has_only_additions,
            si=si,
        ),
        refuse_blocked,
        "Cannot confirm existing: the recorded stages do not support the fast-track.",
    )
    return si, has_only_additions


def _resolve_confirm_existing_inputs(
    *,
    note: str | None,
    strategy: str | None,
    confirmed: str | None,
    plan: dict,
    state: dict,
    meta: dict,
    si,
    has_only_additions: bool,
) -> tuple[str, str, str]:
    """Validate and resolve note/strategy/confirmed inputs for confirm-existing.

    Every branch raises through the refusal taxonomy instead of returning
    ``None``: the five distinct refusals used to share one sentinel, so the
    caller's ``return`` exited 0 and a driver read a completed confirm-existing
    from a command that wrote nothing. Input-shape failures are usage (2); the
    note-citation rule is a workflow gate (3), matching the split the CLI
    contract documents for ``plan triage --confirm-existing``.
    """
    _run_refusing_gate(
        lambda: _confirm_note_valid(note),
        refuse_usage,
        "Cannot confirm existing: --note is required.",
    )
    resolved_strategy = _run_refusing_lookup(
        _resolve_confirm_existing_strategy,
        refuse_usage,
        "Cannot confirm existing: --strategy is required.",
        strategy,
        has_only_additions=has_only_additions,
        meta=meta,
    )
    _run_refusing_gate(
        lambda: _confirm_strategy_valid(resolved_strategy),
        refuse_usage,
        "Cannot confirm existing: the strategy is too short.",
    )
    confirmed_text = _run_refusing_lookup(
        _confirmed_text_or_error,
        refuse_usage,
        "Cannot confirm existing: --confirmed is required.",
        plan=plan,
        state=state,
        confirmed=confirmed,
    )
    _run_refusing_gate(
        lambda: _note_cites_new_issues_or_error(note, si),
        refuse_blocked,
        "Cannot confirm existing: the note does not cite enough of the new issues.",
    )
    return note or "", str(resolved_strategy), str(confirmed_text)


def _cmd_triage_complete(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Complete triage — requires organize stage (or confirm-existing path)."""
    resolved_services = services or default_triage_services()
    strategy: str | None = getattr(args, "strategy", None)
    attestation: str | None = getattr(args, "attestation", None)
    plan = resolved_services.load_plan()
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))

    if not has_triage_in_queue(plan):
        # An empty queue is ambiguous: ``apply_completion`` purges TRIAGE_IDS,
        # so the same state means "already completed" for a finished run and
        # "never started" for a premature one. Only the first is a benign no-op;
        # refusing the second is what stops an agent driver from reading a
        # printed line at exit 0 as a completed triage.
        if meta.get("last_triage") or stages:
            print(colorize("  No planning stages in the queue — nothing to complete.", "yellow"))
            return
        raise refuse_blocked(
            "Cannot complete: triage has not started. "
            "Run: amussis plan triage --stage strategize --report \"...\""
        )

    state = resolved_services.command_runtime(args).state
    triage_scope = active_triage_issue_scope(plan, state)
    review_ids = (
        triage_open_review_ids_from_state(plan, state)
        if triage_scope is None
        else triage_scope
    )

    # Organize gate
    _run_refusing_gate(
        lambda: _require_organize_stage_for_complete(plan=plan, meta=meta, stages=stages),
        refuse_blocked,
        "Cannot complete: the organize stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_stage_for_complete(
            plan=plan, stages=stages, stage="organize",
            attestation=attestation, save_plan_fn=resolved_services.save_plan,
        ),
        refuse_blocked,
        "Cannot complete: the organize stage could not be confirmed.",
    )

    # Enrich gate — compute underspecified steps once, share across require + confirm
    underspec = _underspecified_steps(triage_scoped_plan(plan, state))
    _run_refusing_gate(
        lambda: _require_enrich_stage_for_complete(
            plan=plan, meta=meta, stages=stages, underspec=underspec,
        ),
        refuse_blocked,
        "Cannot complete: the enrich stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_enrich_for_complete(
            plan=plan, stages=stages, attestation=attestation,
            save_plan_fn=resolved_services.save_plan, underspec=underspec,
        ),
        refuse_blocked,
        "Cannot complete: the enrich stage could not be confirmed.",
    )

    # Sense-check gate
    _run_refusing_gate(
        lambda: _require_sense_check_stage_for_complete(plan=plan, meta=meta, stages=stages),
        refuse_blocked,
        "Cannot complete: the sense-check stage prerequisites are not met.",
    )
    _run_refusing_gate(
        lambda: _auto_confirm_stage_for_complete(
            plan=plan, stages=stages, stage="sense-check",
            attestation=attestation, save_plan_fn=resolved_services.save_plan,
        ),
        refuse_blocked,
        "Cannot complete: the sense-check stage could not be confirmed.",
    )

    # The evaluator renders its cluster/disposition guidance through the peer's
    # ``render_decision_message`` emit, so it is captured here and put on the
    # refusal instead of reaching stdout at exit 0.
    readiness, captured = _capture_stdout_verbatim(
        evaluate_completion_readiness,
        plan,
        state,
        require_confirmed_stages=True,
    )
    if not readiness.ok:
        if readiness.stage_gate_failed:
            # The stage gate emits no guidance of its own, so the message is
            # the whole refusal: ``PlanGateBlockedError`` reaches stderr with
            # ``EXIT_BLOCKED`` (3), matching what the runner's
            # ``validate_completion`` already enforces for the same plan.
            # Before this, the manual path asked for ``False`` — the only
            # six-stage enforcement in the product was switched off exactly
            # where a user could see the result, so ``--complete`` finalized
            # plans the runner rejected.
            raise refuse_blocked(readiness.message)
        # The disposition/cluster gates are a workflow refusal too, but the
        # missing-disposition set is a legitimate side effect the recovery
        # guidance reads back, so it is persisted FIRST and then refused.
        _record_incomplete_recovery(
            plan=plan,
            state=state,
            services=resolved_services,
            reason="completion validation failed",
        )
        raise refuse_blocked(
            refusal_from_lines(safe_block(captured).splitlines())
            or readiness.message
            or "Cannot complete: triage validation failed."
        )

    # The evaluator emits only on its refusal branches, so a passing
    # readiness captures nothing — but replay rather than discard keeps the
    # capture non-destructive if that ever changes.
    if captured.strip():
        sys.stdout.write(captured)

    organized = readiness.organized
    total = readiness.total
    if total > 0 and organized == 0:
        raise refuse_blocked(
            f"Cannot complete: no issues have been organized into clusters. "
            f"{total} issues are waiting."
        )
    _print_completion_coverage_warning(organized=organized, total=total)

    strategy = _run_refusing_lookup(
        _resolve_completion_strategy,
        refuse_usage,
        "Cannot complete: --strategy is required.",
        strategy,
        meta=meta,
    )
    _run_refusing_gate(
        lambda: _completion_strategy_valid(strategy),
        refuse_usage,
        "Cannot complete: the strategy is too short.",
    )

    # Show summary
    _print_complete_summary(plan, stages)

    organized, total, _ = triage_coverage(plan, open_review_ids=review_ids)

    _print_completion_jump_back_guidance()

    resolved_services.append_log_entry(
        plan,
        "triage_complete",
        actor="user",
        detail={
            "strategy_len": len(strategy.strip()),
            "coverage": f"{organized}/{total}",
        },
    )

    apply_completion(args, plan, strategy, services=resolved_services)

    print_user_message(
        "Hey — triage is done. Run `amussis next` and start"
        " executing the plan. Don't stop until you're done —"
        " unless I've told you otherwise, just go."
    )


def _cmd_confirm_existing(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Fast-track: confirm existing plan structure is still valid."""
    resolved_services = services or default_triage_services()
    note: str | None = getattr(args, "note", None)
    strategy: str | None = getattr(args, "strategy", None)
    confirmed: str | None = getattr(args, "confirmed", None)
    plan = resolved_services.load_plan()
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    stages = coerce_mapping(meta.get("triage_stages"))

    if not has_triage_in_queue(plan):
        # Same ambiguity as --complete: a purged queue means "already done"
        # only if triage actually ran. Otherwise this is a first run with no
        # stages, and a printed line at exit 0 hides it.
        if meta.get("last_triage") or stages:
            print(colorize("  No planning stages in the queue — nothing to confirm.", "yellow"))
            return
        raise refuse_blocked(
            "Cannot confirm existing: triage has not started. "
            "Run: amussis plan triage --stage strategize --report \"...\""
        )

    # Require a prior completed triage — can't skip the full flow on first run
    _run_refusing_gate(
        lambda: _require_prior_strategy_for_confirm(meta),
        refuse_blocked,
        "Cannot confirm existing: no prior completed triage exists to fast-track.",
    )

    si, has_only_additions = _resolve_confirm_existing_context(
        args=args,
        plan=plan,
        services=resolved_services,
        stages=stages,
    )
    state = resolved_services.command_runtime(args).state

    clusters_with_issues = manual_clusters_with_issues(plan)
    if not clusters_with_issues:
        raise refuse_blocked(
            "Cannot confirm existing: no clusters with issues exist. "
            "Use the full organize flow instead."
        )

    note_text, strategy, confirmed_text = _resolve_confirm_existing_inputs(
        note=note,
        strategy=strategy,
        confirmed=confirmed,
        plan=plan,
        state=state,
        meta=meta,
        si=si,
        has_only_additions=has_only_additions,
    )

    # Record organize as confirmed-existing and complete
    plan["epic_triage_meta"] = meta
    stages = coerce_mapping(meta.get("triage_stages"))
    meta["triage_stages"] = stages
    record_confirm_existing_completion(
        stages=stages,
        note=note_text,
        issue_count=len(clusters_with_issues),
        confirmed_text=confirmed_text,
    )

    resolved_services.append_log_entry(
        plan,
        "triage_confirm_existing",
        actor="user",
        detail={"confirmed_text": confirmed_text},
    )

    apply_completion(
        args,
        plan,
        strategy,
        services=resolved_services,
        completion_mode="confirm_existing",
        completion_note=note_text,
    )
    print(
        colorize(
            "  Confirmed existing plan — reused the current enriched cluster plan.",
            "green",
        )
    )


def cmd_triage_complete(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for triage completion."""
    resolved_services = services or default_triage_services()
    # Completion saves the document it loads inside, so the load and every save
    # are one critical section against the scan's post-scan reconcile.
    with plan_lock_scope(resolved_services):
        _cmd_triage_complete(args, services=resolved_services)


def cmd_confirm_existing(
    args: argparse.Namespace,
    *,
    services: TriageServices | None = None,
) -> None:
    """Public entrypoint for confirm-existing completion path."""
    resolved_services = services or default_triage_services()
    with plan_lock_scope(resolved_services):
        _cmd_confirm_existing(args, services=resolved_services)


__all__ = [
    "cmd_confirm_existing",
    "cmd_triage_complete",
    "_cmd_confirm_existing",
    "_cmd_triage_complete",
]
