"""Validated plan document load and protection salvage."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.backup_rotation import backup_path
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._plan.persistence.document_payload import (
    _declared_plan_version,
    _extract_plan_payload,
    _load_validated_plan,
    _plan_payload_has_content,
    _raw_cluster_memberships_from_payload,
    _read_plan_payload,
    _reconcile_unified_security_ids,
    _sqlite_store_supplies_payload,
)
from amussis.engine._plan.persistence.document_refs import (
    _is_forward_state_payload,
    _legacy_plan_fallback,
    _rewrite_raw_members,
    _state_path_for_payload,
)
from amussis.engine._plan.persistence.locking import (
    _default_plan_file,
    _log_best_effort,
    _stderr_best_effort,
)
from amussis.engine.contracts.plan_types import (
    EpicTriageMeta,
    PlanModel,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.triage.protection import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
    protection_state,
    protection_state_from_meta,
)

@dataclass(frozen=True)
class PlanLoadStatus:
    """Resolved plan load result with degraded-mode signaling."""

    plan: PlanModel | None
    degraded: bool
    error_kind: str | None = None
    recovery: str | None = None
    raw_members: dict[str, list[str]] | None = None


def _state_document_present(state_path: Path) -> bool:
    """True when *state_path* or its active SQLite companion exists.

    ``state.json`` is only a best-effort mirror under the SQLite backend, so a
    plan load deciding whether there is a document to read must ask the state
    door, never ``state_path.exists()``.
    """
    from amussis.engine.state_api import state_document_exists

    return state_document_exists(state_path)


def _read_unified_payload(state_path: Path) -> dict[str, Any]:
    """Read a unified state payload from whichever store is active.

    A non-JSON legacy plan archive is its own JSON document; the state door
    rejects non-``.json`` paths whenever SQLite is enabled, so it is read
    directly instead. Every state document goes through the same door, which
    prefers the authoritative SQLite store and falls back to JSON: routing a
    JSON-looking file around it let a stale hand-restored mirror outrank the
    database and the next save overwrite the real plan. Storage errors are
    deliberately not caught here: a corrupt, unowned or forward-incompatible
    store must fail closed instead of degrading into an empty plan that the
    next save would write over the database.
    """
    from amussis.engine.state_api import load_state_raw

    if state_path.suffix != ".json":
        return _read_plan_payload(state_path)
    return load_state_raw(state_path)


def _salvaged_protected_ids(payload: object) -> list[str]:
    """Return the protection record a rejected plan payload still carries.

    A payload that fails validation is otherwise discarded, but
    ``epic_triage_meta.protected_review_issue_ids`` is user intent: dropping it
    makes the gate read "protect nothing", which is how a corrupt plan lets
    automated triage touch items the user excluded. Only that one record is
    salvaged — a half-loaded plan would be worse than an empty one — and an
    unusable record yields no ids rather than a partially trusted list, so a
    bad record never comes back as a different bad record.
    """
    if not isinstance(payload, dict):
        return []
    meta = payload.get("epic_triage_meta")
    if protection_state_from_meta(meta).corrupt or not isinstance(meta, dict):
        return []
    raw_ids = meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY)
    if not isinstance(raw_ids, list):
        return []
    return list(dict.fromkeys(entry.strip() for entry in raw_ids))


def _carry_unreadable_protection(plan: PlanModel, payload: object) -> None:
    """Carry an unreadable protection record into the replacement plan.

    A degraded load must not turn "the protection record cannot be read" into
    "nothing is protected": the fresh plan would open the gate the corrupt
    record kept closed, and the exclusion the user wrote would be dropped
    without a trace. The unusable value is carried verbatim so
    :func:`~amussis.engine._plan.triage.protection.protection_state` still
    reports it corrupt and every enforcement site keeps refusing, until the
    user re-declares the record.
    """
    carried = cast("dict[str, Any]", plan)
    if not isinstance(payload, dict):
        return
    meta = payload.get("epic_triage_meta")
    if isinstance(meta, dict) and PROTECTED_REVIEW_ISSUE_IDS_KEY in meta:
        raw_ids = meta[PROTECTED_REVIEW_ISSUE_IDS_KEY]
        carried["epic_triage_meta"] = {
            PROTECTED_REVIEW_ISSUE_IDS_KEY: (
                list(raw_ids) if isinstance(raw_ids, list) else raw_ids
            )
        }
        return
    marker = payload.get(EPIC_TRIAGE_META_CORRUPT_KEY)
    if marker is not None:
        carried[EPIC_TRIAGE_META_CORRUPT_KEY] = marker
        return
    if meta is not None and not isinstance(meta, dict):
        carried[EPIC_TRIAGE_META_CORRUPT_KEY] = type(meta).__name__


def _plan_with_salvaged_protection(payload: object) -> tuple[PlanModel, list[str]]:
    """Build the fresh-start plan, carrying what survives of the protection record.

    Returns the ids carried so the caller can report the recovery; a silent
    salvage is the same bug class as the silent wipe this module already warns
    about. A record that cannot be read is not salvageable into ids, but it is
    still carried (see :func:`_carry_unreadable_protection`) so a degraded load
    can never quietly open the protection gate.
    """
    plan = empty_plan()
    ids = _salvaged_protected_ids(payload)
    if ids:
        meta: EpicTriageMeta = {}
        cast(dict[str, Any], meta)[PROTECTED_REVIEW_ISSUE_IDS_KEY] = ids
        plan["epic_triage_meta"] = meta
        return plan, ids
    _carry_unreadable_protection(plan, payload)
    return plan, ids


def _preload_plan_status(
    plan_path: Path, *, state_path: Path | None, read_only: bool
) -> PlanLoadStatus | None:
    """Resolve sibling state or legacy redirects before loading *plan_path*."""
    if plan_path.name == "plan.json":
        unified = plan_path.parent / "state.json"
        if unified != plan_path and _state_document_present(unified):
            try:
                unified_payload = _read_unified_payload(unified)
                _reconcile_unified_security_ids(unified_payload)
                unified_plan = _extract_plan_payload(unified_payload)
            except PLAN_LOAD_EXCEPTIONS:
                unified_plan = None
            if unified_plan is not None and (
                _plan_payload_has_content(unified_plan)
                or not _is_forward_state_payload(unified_payload)
            ):
                return resolve_plan_load_status(
                    unified, state_path=state_path or unified, read_only=read_only
                )
    if not plan_path.exists():
        if plan_path.name == "plan.json":
            unified = plan_path.parent / "state.json"
            if _state_document_present(unified):
                return resolve_plan_load_status(
                    unified, state_path=state_path or unified, read_only=read_only
                )
        if not _state_document_present(plan_path):
            legacy = plan_path.parent / "plan.json"
            if legacy != plan_path and legacy.exists():
                return resolve_plan_load_status(
                    legacy, state_path=state_path or plan_path, read_only=read_only
                )
            return PlanLoadStatus(
                plan=None, degraded=False, error_kind=None, recovery=None
            )
    return None


def _legacy_plan_redirect_status(
    plan_path: Path,
    payload: dict[str, Any],
    *,
    origin_state_path: Path | None,
    read_only: bool,
) -> PlanLoadStatus | None:
    """Redirect a contentless plan payload to an existing legacy plan."""
    has_embedded_plan = isinstance(payload, dict) and isinstance(
        payload.get("plan"), dict
    )
    if not has_embedded_plan or _is_forward_state_payload(payload):
        legacy = plan_path.parent / "plan.json"
        if legacy != plan_path and legacy.exists():
            return resolve_plan_load_status(
                legacy, state_path=origin_state_path, read_only=read_only
            )
    return None


def _salvaged_plan(
    payload: dict[str, Any] | None, salvage_source: Path
) -> tuple[PlanModel, list[str]]:
    """Build the fresh-start plan, never failing the load on salvage errors."""
    try:
        return _plan_with_salvaged_protection(payload)
    except Exception:  # noqa: BLE001 - a salvage must never fail a load
        _log_best_effort(
            logging.WARNING,
            f"Could not salvage the protection record from {salvage_source};"
            " starting fresh with no protected ids.",
        )
        return empty_plan(), []


def _salvage_note(plan: PlanModel, salvaged: list[str]) -> str:
    """Describe how much of the protection record survived the salvage."""
    if salvaged:
        return (
            f" Protection preserved: {len(salvaged)} protected review id(s)"
            " salvaged from the unreadable plan."
        )
    if protection_state(plan).corrupt:
        return (
            " The protection record was unreadable and has been kept as-is:"
            " triage stays blocked until it is re-declared under"
            f' "{PROTECTED_REVIEW_ISSUE_IDS_KEY}" in the embedded plan'
            " in state.json."
        )
    return ""


def _fresh_start_plan_status(
    plan_path: Path,
    *,
    payload: dict[str, Any] | None,
    backup: Path,
    backup_payload: dict[str, Any] | None,
    exc: Exception,
) -> PlanLoadStatus:
    """Build the degraded fresh-start status, salvaging the protection record."""
    salvage_payload: dict[str, Any] | None
    if backup_payload is not None:
        salvage_payload, salvage_source = backup_payload, backup
    else:
        salvage_payload, salvage_source = payload, plan_path
    if salvage_payload is not None:
        extracted = _extract_plan_payload(salvage_payload)
        if extracted is not None:
            salvage_payload = extracted
    plan, salvaged = _salvaged_plan(salvage_payload, salvage_source)
    note = _salvage_note(plan, salvaged)
    _stderr_best_effort(
        f"  Warning: Plan file load degraded ({type(exc).__name__});"
        f" starting fresh.{note}"
    )
    _log_best_effort(
        logging.WARNING,
        f"Plan file load degraded for {plan_path}"
        f" ({type(exc).__name__}); starting fresh.{note}",
    )
    if salvaged:
        _log_best_effort(
            logging.WARNING,
            f"Salvaged {len(salvaged)} protected review id(s) from"
            f" {salvage_source} after the plan failed validation.",
        )
    return PlanLoadStatus(
        plan=plan,
        degraded=True,
        error_kind=exc.__class__.__name__,
        recovery="fresh_start",
    )


def _backup_plan_load_status(
    backup: Path,
    backup_payload: dict[str, Any],
    *,
    plan_path: Path,
    state_path: Path | None,
    origin_state_path: Path | None,
    read_only: bool,
    exc: Exception,
) -> PlanLoadStatus | None:
    """Load a validated replacement from the backup, or a legacy fallback."""
    _reconcile_unified_security_ids(backup_payload)
    backup_plan_payload = _extract_plan_payload(backup_payload)
    if backup_plan_payload is None:
        fallback = _legacy_plan_fallback(plan_path, origin_state_path)
        if fallback is not None:
            return resolve_plan_load_status(
                fallback,
                state_path=origin_state_path,
                read_only=read_only,
            )
        return None
    backup_state_path = state_path or _state_path_for_payload(backup, backup_payload)
    backup_raw_members = _raw_cluster_memberships_from_payload(backup_plan_payload)
    plan = _load_validated_plan(
        backup,
        backup_plan_payload,
        state_path=backup_state_path,
        read_only=read_only,
    )
    backup_raw_members = _rewrite_raw_members(
        backup_raw_members, backup, backup_state_path
    )
    _stderr_best_effort(
        f"  Warning: Plan file load degraded ({type(exc).__name__});"
        " recovered from backup."
    )
    _log_best_effort(
        logging.WARNING,
        f"Plan file load degraded for {plan_path}"
        f" ({type(exc).__name__}); recovered from backup {backup}.",
    )
    return PlanLoadStatus(
        plan=plan,
        degraded=True,
        error_kind=exc.__class__.__name__,
        recovery="backup",
        raw_members=backup_raw_members,
    )


def _recover_plan_load_status(
    plan_path: Path,
    *,
    payload: dict[str, Any] | None,
    origin_state_path: Path | None,
    state_path: Path | None,
    read_only: bool,
    exc: Exception,
) -> PlanLoadStatus:
    """Recover a failed plan load from its backup, else start fresh."""
    backup = backup_path(plan_path)
    backup_payload: dict[str, Any] | None = None
    # Under SQLite the JSON backup is a rotated best-effort mirror, not a
    # checkpoint of the authoritative plan; recovering from it would hand
    # stale entries to a later save_plan. Decide by the path that supplied
    # the payload, not by a supplied sibling state path: a standalone
    # legacy plan.json keeps its own JSON backup even when state.db exists.
    json_backup_recovery_allowed = not _sqlite_store_supplies_payload(plan_path)
    if backup.exists() and json_backup_recovery_allowed:
        try:
            backup_payload = _read_plan_payload(backup)
            backup_status = _backup_plan_load_status(
                backup,
                backup_payload,
                plan_path=plan_path,
                state_path=state_path,
                origin_state_path=origin_state_path,
                read_only=read_only,
                exc=exc,
            )
            if backup_status is not None:
                return backup_status
        except PLAN_LOAD_EXCEPTIONS as backup_exc:
            _log_best_effort(
                logging.WARNING,
                f"Plan file and backup both failed for {plan_path}:"
                f" {type(exc).__name__} / {type(backup_exc).__name__}",
            )
    return _fresh_start_plan_status(
        plan_path,
        payload=payload,
        backup=backup,
        backup_payload=backup_payload,
        exc=exc,
    )


def _load_present_plan_status(
    plan_path: Path, *, state_path: Path | None, read_only: bool
) -> PlanLoadStatus:
    """Read and validate a present plan document, recovering on failure."""
    payload: dict[str, Any] | None = None
    origin_state_path = state_path or (
        plan_path if plan_path.name != "plan.json" else None
    )
    try:
        payload = _read_unified_payload(plan_path)
        _reconcile_unified_security_ids(payload)
        origin_state_path = state_path or _state_path_for_payload(plan_path, payload)
        plan_payload = _extract_plan_payload(payload)
        if plan_payload is None or not _plan_payload_has_content(plan_payload):
            redirect_status = _legacy_plan_redirect_status(
                plan_path,
                payload,
                origin_state_path=origin_state_path,
                read_only=read_only,
            )
            if redirect_status is not None:
                return redirect_status
            if plan_payload is None:
                return PlanLoadStatus(
                    plan=empty_plan(),
                    degraded=False,
                    error_kind=None,
                    recovery=None,
                )
        raw_members = _raw_cluster_memberships_from_payload(plan_payload)
        plan = _load_validated_plan(
            plan_path,
            plan_payload,
            state_path=origin_state_path,
            read_only=read_only,
        )
        return PlanLoadStatus(
            plan=plan,
            degraded=False,
            error_kind=None,
            recovery=None,
            raw_members=_rewrite_raw_members(
                raw_members, plan_path, origin_state_path
            ),
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        return _recover_plan_load_status(
            plan_path,
            payload=payload,
            origin_state_path=origin_state_path,
            state_path=state_path,
            read_only=read_only,
            exc=exc,
        )


def resolve_plan_load_status(
    path: Path | None = None,
    *,
    state_path: Path | None = None,
    read_only: bool = False,
) -> PlanLoadStatus:
    """Load a plan with explicit degraded-mode metadata.

    *read_only* keeps the load from writing: a repairable document is still
    normalized in memory, but no pre-repair copy is preserved.
    """
    plan_path = path or _default_plan_file()
    preload_status = _preload_plan_status(
        plan_path, state_path=state_path, read_only=read_only
    )
    if preload_status is not None:
        return preload_status
    return _load_present_plan_status(
        plan_path, state_path=state_path, read_only=read_only
    )


def load_plan(path: Path | None = None, *, read_only: bool = False) -> PlanModel:
    """Load plan from disk, or return empty plan on missing/corruption.

    *read_only* keeps the load from writing: a repairable document is still
    normalized in memory, but no pre-repair copy is preserved.
    """
    status = resolve_plan_load_status(path, read_only=read_only)
    return status.plan or empty_plan()


__all__ = [
    "PlanLoadStatus",
    "_carry_unreadable_protection",
    "_declared_plan_version",
    "_extract_plan_payload",
    "_load_validated_plan",
    "_plan_with_salvaged_protection",
    "_read_plan_payload",
    "_salvaged_protected_ids",
    "load_plan",
    "resolve_plan_load_status",
]
