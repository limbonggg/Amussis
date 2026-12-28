"""Shared helpers for triage stage confirmation flows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from amussis.base.output.terminal import colorize, safe_display
from amussis.state_io import utc_now
from ..diagnostics import Diagnostic

from amussis.base.coercions import coerce_mapping

from amussis.engine.plan_triage import purge_triage_stage
from ..validation.refusals import refuse_blocked, refuse_usage

_STAGE_LABELS = {
    "strategize": "Strategize",
    "observe": "Observe",
    "reflect": "Reflect",
    "organize": "Organize",
    "enrich": "Enrich",
    "sense-check": "Sense-check",
}


@dataclass(frozen=True)
class StageConfirmationRequest:
    """Input contract for shared stage-confirmation behavior."""

    stage: str
    attestation: str | None
    command_hint: str
    validation_stage: str
    validate_attestation_fn: Callable[..., object]
    log_action: str
    validation_kwargs: dict[str, object] | None = None
    log_detail: dict[str, object] | None = None
    not_satisfied_hint: str | None = None


def ensure_stage_is_confirmable(stages: dict, *, stage: str) -> bool:
    """Guard a confirmation, refusing (exit 3) when the stage is absent.

    A stage that was never recorded cannot be confirmed, and re-running the
    same ``--confirm`` will not change that — the caller has to record the
    stage first. That is a workflow gate, so it raises.

    An already-confirmed stage is *not* a refusal: confirming twice is
    idempotent, so it stays an exit-0 no-op reported on stdout and returns
    ``False`` to stop the flow without an error.
    """
    if not isinstance(stages.get(stage), dict):
        raise refuse_blocked(
            f"Cannot confirm: {stage} stage not recorded.\n"
            f'  Run: amussis plan triage --stage {stage} --report "..."'
        )
    if coerce_mapping(stages[stage]).get("confirmed_at"):
        label = _STAGE_LABELS.get(stage, stage.title())
        print(colorize(f"  {label} stage already confirmed.", "green"))
        return False
    return True


def _confirmation_usage_reason(request: StageConfirmationRequest) -> str:
    reason = "If satisfied, confirm:\n" f"    {request.command_hint}"
    if request.not_satisfied_hint:
        reason += f"\n  {request.not_satisfied_hint}"
    return reason


def _validate_confirmation_attestation(
    request: StageConfirmationRequest, attestation_text: str
) -> None:
    result = request.validate_attestation_fn(
        attestation_text,
        request.validation_stage,
        **(request.validation_kwargs or {}),
    )
    if not result:
        return
    display = (
        result.display
        if isinstance(result, Diagnostic)
        else safe_display(result, limit=0)
    )
    raise refuse_usage(display)


def _apply_confirmed_stage(
    *,
    plan: dict,
    stages: dict,
    request: StageConfirmationRequest,
    services,
    attestation_text: str,
) -> None:
    stage_payload = stages[request.stage]
    stage_payload["confirmed_at"] = utc_now()
    stage_payload["confirmed_text"] = attestation_text
    purge_triage_stage(plan, request.stage)

    detail: dict[str, object] = {"attestation": attestation_text}
    if request.log_detail:
        detail.update(request.log_detail)
    services.append_log_entry(
        plan,
        request.log_action,
        actor="user",
        detail=detail,
    )
    services.save_plan(plan)


def finalize_stage_confirmation(
    *,
    plan: dict,
    stages: dict,
    request: StageConfirmationRequest,
    services,
) -> bool:
    """Apply shared attestation validation + state mutation + log/save flow.

    The caller must hold the plan lock and must pass the document it loaded
    under that lock: this mutates ``plan`` and saves it.

    With ``--confirm`` an attestation is not optional sugar, it is the
    argument the command requires, so a missing or content-invalid one is a
    usage refusal (exit 2): rewrite the argument and the same command
    succeeds. A stage that vanished between the guard and the write is a
    workflow refusal (exit 3) — record the stage first.
    """
    attestation_text = (request.attestation or "").strip()
    if not attestation_text:
        raise refuse_usage(_confirmation_usage_reason(request))

    _validate_confirmation_attestation(request, attestation_text)
    if not isinstance(stages.get(request.stage), dict):
        raise refuse_blocked(f"Cannot confirm: {request.stage} stage not recorded.")
    _apply_confirmed_stage(
        plan=plan,
        stages=stages,
        request=request,
        services=services,
        attestation_text=attestation_text,
    )
    label = _STAGE_LABELS.get(request.stage, request.stage.title())
    print(colorize(f'  ✓ {label} confirmed: "{safe_display(attestation_text, limit=0)}"', "green"))
    return True


__all__ = [
    "StageConfirmationRequest",
    "ensure_stage_is_confirmable",
    "finalize_stage_confirmation",
]
