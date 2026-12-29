"""Fold the legacy sibling ``plan.json`` into the unified state document."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from amussis.base.discovery.file_paths import quarantine_copy
from amussis.base.output.fallbacks import log_best_effort, stderr_best_effort
from amussis.base.repair import RepairReport
from amussis.engine.plan_state import (
    PLAN_VERSION,
    PlanModel,
    _plan_with_salvaged_protection,
    declared_plan_version,
    empty_plan,
    ensure_plan_defaults,
    plan_has_content as _plan_has_content,
    resolve_plan_load_status,
    validate_plan,
)
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine._state.persistence_paths import _is_tool_owned_state_file

if TYPE_CHECKING:
    from amussis.engine.plan_state import PlanLoadStatus

logger = logging.getLogger(__name__)

def _legacy_plan_path(state_path: Path) -> Path:
    """Return the legacy sibling plan path for a state file."""
    return state_path.parent / "plan.json"


def _legacy_plan_source(state_path: Path, *, include_archive: bool = True) -> Path:
    """Return plan.json, or the newest pre-v7 archive when it is gone.

    ``include_archive=False`` keeps a v7 state with a deliberately empty plan
    from resurrecting an archived plan on every load.
    """
    legacy = _legacy_plan_path(state_path)
    if legacy.exists() or not include_archive:
        return legacy
    archives: list[tuple[float, str, Path]] = []
    for candidate in state_path.parent.glob("plan.json.pre-v7*"):
        try:
            if candidate.is_file():
                archives.append((candidate.stat().st_mtime, candidate.name, candidate))
        except OSError:
            continue
    if not archives:
        return legacy
    return max(archives, key=lambda item: (item[0], item[1]))[2]


def forward_incompatible_refusal(
    state: dict[str, Any], state_path: Path
) -> tuple[str, dict[str, Any]]:
    """Build the refusal message and details for a read-only state document."""
    declared = state.get("version")
    plan = state.get("plan")
    plan_declared = (
        plan.get("_forward_incompatible") if isinstance(plan, dict) else None
    )
    if (
        isinstance(declared, int)
        and not isinstance(declared, bool)
        and declared > CURRENT_VERSION
    ):
        reason = (
            f"it declares version {declared}, newer than supported"
            f" {CURRENT_VERSION}, and was loaded read-only"
        )
        remedy = "Upgrade the tool, or delete the state file to start fresh."
    elif plan_declared:
        reason = (
            "its embedded plan was written by a newer amussis version"
            f" (declared version {plan_declared}) and was loaded read-only"
        )
        remedy = (
            "Upgrade the tool, or remove the newer plan source"
            " (legacy plan.json or embedded plan) to start fresh."
        )
    else:
        reason = (
            "it was written by a newer amussis version and was loaded read-only"
        )
        remedy = "Upgrade the tool, or delete the state file to start fresh."
    message = f"Refusing to overwrite {state_path}: {reason}. {remedy}"
    details = {
        "state_file": str(state_path),
        "declared_version": declared if isinstance(declared, int) else None,
    }
    return message, details


def _legacy_fold_precheck(
    source_file: Path,
    start_version: int,
    *,
    had_plan_key: bool,
    declared_version_unreadable: bool,
) -> bool:
    if declared_version_unreadable and had_plan_key:
        log_best_effort(
            logger, logging.WARNING,
            f"Unreadable state version in {source_file};"
            " not folding a legacy plan over the embedded one",
        )
        return True
    return start_version >= 7 and had_plan_key


def _legacy_fold_status(
    data: dict[str, Any],
    legacy: Path,
    source_file: Path,
    *,
    read_only: bool,
) -> PlanLoadStatus | None:
    if not legacy.exists() or legacy == source_file:
        return None
    status = resolve_plan_load_status(
        legacy, state_path=source_file, read_only=read_only
    )
    if status.plan is None:
        return None
    if (
        status.degraded
        and status.recovery == "fresh_start"
        and _plan_has_content(data.get("plan"))
    ):
        return None
    return status


def _fold_legacy_plan(
    data: dict[str, Any],
    source_file: Path,
    start_version: int,
    *,
    had_plan_key: bool = False,
    read_only: bool = False,
    declared_version_unreadable: bool = False,
) -> None:
    """Fold a legacy sibling plan.json into a state document without plan content."""
    if _legacy_fold_precheck(
        source_file,
        start_version,
        had_plan_key=had_plan_key,
        declared_version_unreadable=declared_version_unreadable,
    ):
        return
    legacy = _legacy_plan_source(source_file, include_archive=start_version < 7)
    status = _legacy_fold_status(data, legacy, source_file, read_only=read_only)
    if status is None or status.plan is None:
        return
    data["plan"] = status.plan
    if status.degraded:
        log_best_effort(
            logger, logging.WARNING,
            f"Legacy plan {legacy} loaded degraded while folding into {source_file}:"
            f" {status.error_kind}",
        )
    if status.plan.get("_forward_incompatible"):
        data["_forward_incompatible"] = True


def _ensure_plan_mapping(
    data: dict[str, Any], report: RepairReport | None
) -> dict[str, Any]:
    plan = data.get("plan")
    if isinstance(plan, dict):
        return cast(dict[str, Any], plan)
    if plan is not None and report is not None:
        report.replaced["plan"] = f"{type(plan).__name__} -> empty_plan"
    empty = cast(dict[str, Any], empty_plan())
    data["plan"] = empty
    return empty


def _mark_forward_plan_version(
    plan: dict[str, Any], data: dict[str, Any]
) -> int | None:
    declared = declared_plan_version(plan)
    if declared is not None and declared > PLAN_VERSION:
        plan["_forward_incompatible"] = declared
        data["_forward_incompatible"] = True
    return declared


def _validate_plan_with_defaults(
    plan: dict[str, Any], declared: int | None
) -> None:
    ensure_plan_defaults(cast(PlanModel, plan))
    if declared is not None and declared > PLAN_VERSION:
        plan["version"] = declared
    validate_plan(plan)


def _salvage_plan_after_validation_error(
    plan: dict[str, Any],
    data: dict[str, Any],
    exc: Exception,
    *,
    source_file: Path | None,
    report: RepairReport | None,
) -> dict[str, Any]:
    salvaged, ids = _plan_with_salvaged_protection(plan)
    salvaged_plan = cast(dict[str, Any], salvaged)
    data["plan"] = salvaged_plan
    if report is not None:
        report.replaced["plan"] = f"{type(exc).__name__} -> salvaged"
    log_best_effort(
        logger, logging.WARNING,
        f"Embedded plan in {source_file or 'state payload'} failed validation"
        f" ({type(exc).__name__}); started fresh"
        + (f" with {len(ids)} protected id(s) salvaged" if ids else ""),
    )
    return salvaged_plan


def _normalize_plan_subdocument(
    data: dict[str, Any],
    source_file: Path | None,
    *,
    strict: bool = False,
    report: RepairReport | None = None,
) -> None:
    """Validate the embedded plan; salvage its protection record on failure.

    A salvage is a repair: when *report* is supplied it is recorded there, so
    the load path preserves a pre-repair copy and cannot hand back a nearly
    empty plan as if it were the loaded document.
    """
    plan = _ensure_plan_mapping(data, report)
    declared = _mark_forward_plan_version(plan, data)
    try:
        _validate_plan_with_defaults(plan, declared)
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        if strict:
            raise
        plan = _salvage_plan_after_validation_error(
            plan,
            data,
            exc,
            source_file=source_file,
            report=report,
        )
    if plan.get("_forward_incompatible"):
        data["_forward_incompatible"] = True


def _archive_legacy_plan(state_path: Path) -> None:
    """Archive the legacy sibling plan.json after the first unified write."""
    if state_path.name != "state.json":
        return
    legacy = _legacy_plan_path(state_path)
    if not legacy.exists() or legacy == state_path:
        return
    try:
        target = quarantine_copy(legacy, suffix="pre-v7")
        if _is_tool_owned_state_file(legacy):
            legacy.unlink()
    except OSError as exc:
        log_best_effort(
            logger, logging.WARNING,
            f"Could not archive legacy plan {legacy}: {type(exc).__name__}",
        )
        return
    log_best_effort(
        logger, logging.WARNING,
        f"Archived legacy plan {legacy} -> {target}",
    )
    stderr_best_effort(
        f"  ⚠ Archived legacy plan {legacy.name} at {target.name}."
    )


__all__ = [
    "_archive_legacy_plan",
    "_fold_legacy_plan",
    "_legacy_plan_path",
    "_legacy_plan_source",
    "_normalize_plan_subdocument",
    "_plan_has_content",
]
