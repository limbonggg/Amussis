"""Stage-gate and fold-confirm helpers for triage completion."""

from __future__ import annotations

import amussis.engine._plan.triage.validation.completion_decisions as _core
from amussis.engine._plan.triage.validation.completion_decisions import (
    AutoConfirmStageRequest,
    _COMPLETE_AUTO_CONFIRM_STAGE_CONFIG,
)

from ..display.decisions import render_decision_message
from .stage_policy import confirm_stage


def _manual_cluster_names(plan: dict) -> list[str]:
    return _core._manual_cluster_names(plan)


def _first_missing_recorded_stage(stages: dict, *, through_stage: str) -> str | None:
    return _core._first_missing_recorded_stage(stages, through_stage=through_stage)


def _auto_confirm_stage_for_complete(
    *,
    plan: dict,
    stages: dict,
    stage: str,
    attestation: str | None,
    save_plan_fn=None,
) -> bool:
    return _core._auto_confirm_stage_for_complete(
        plan=plan,
        stages=stages,
        stage=stage,
        attestation=attestation,
        save_plan_fn=save_plan_fn,
        confirm_stage_fn=confirm_stage,
    )


def _require_enrich_stage_for_complete(
    *,
    plan: dict,
    meta: dict,
    stages: dict,
    underspec: list[tuple[str, int, int]] | None = None,
) -> bool:
    return _core._require_enrich_stage_for_complete(
        plan=plan,
        meta=meta,
        stages=stages,
        underspec=underspec,
        emit=render_decision_message,
    )


def _auto_confirm_enrich_for_complete(
    *,
    plan: dict,
    stages: dict,
    attestation: str | None,
    save_plan_fn=None,
    underspec: list[tuple[str, int, int]] | None = None,
) -> bool:
    return _core._auto_confirm_enrich_for_complete(
        plan=plan,
        stages=stages,
        attestation=attestation,
        save_plan_fn=save_plan_fn,
        underspec=underspec,
        emit=render_decision_message,
        confirm_stage_fn=confirm_stage,
    )


def _require_sense_check_stage_for_complete(
    *,
    plan: dict,
    meta: dict,
    stages: dict,
) -> bool:
    return _core._require_sense_check_stage_for_complete(
        plan=plan,
        meta=meta,
        stages=stages,
        emit=render_decision_message,
    )


def _require_organize_stage_for_complete(
    *,
    plan: dict,
    meta: dict,
    stages: dict,
) -> bool:
    return _core._require_organize_stage_for_complete(
        plan=plan,
        meta=meta,
        stages=stages,
        emit=render_decision_message,
    )


__all__ = [
    "_auto_confirm_enrich_for_complete",
    "_auto_confirm_stage_for_complete",
    "_require_enrich_stage_for_complete",
    "_require_organize_stage_for_complete",
    "_require_sense_check_stage_for_complete",
]
