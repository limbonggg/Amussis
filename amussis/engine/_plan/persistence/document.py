"""Validated plan document load and protection salvage."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.backup_rotation import backup_path
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._plan.lifecycle.mode import migrate_legacy_phase
from amussis.engine._plan.persistence.backup import _quarantine_copy
from amussis.engine._plan.persistence.locking import (
    _FORWARD_INCOMPATIBLE_KEY,
    _default_plan_file,
    _log_best_effort,
    _report_plan_repair,
    _stderr_best_effort,
)
from amussis.engine.contracts.plan_types import (
    EpicTriageMeta,
    PlanModel,
)
from amussis.engine._plan.schema import (
    PLAN_VERSION,
    empty_plan,
    ensure_plan_defaults,
    validate_plan,
)
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)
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


def _read_plan_payload(plan_path: Path) -> dict[str, Any]:
    """Read one plan payload, rejecting a root that is not a JSON object.

    Split out of :func:`_load_validated_plan` so the caller still holds the
    parsed document when validation rejects it: the protection record inside
    it is the only copy of that user intent a degraded load can carry.
    """
    data = json.loads(plan_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Plan file root must be a JSON object.")
    return data


def _declared_plan_version(data: dict[str, Any]) -> int | None:
    """Return the version the payload declares, or ``None`` when unreadable.

    This field is compared *before* normalisation, unlike every other number in
    the plan, so ``"version": "8"`` or ``"version": null`` raised ``TypeError``
    straight out of :func:`_load_validated_plan` — and ``TypeError`` is not in
    ``PLAN_LOAD_EXCEPTIONS``, so the load neither fell back to the ``.bak`` nor
    degraded: every command that touches a plan died on a hand-edited version
    field. A numeric string is read as the number it spells, because that is
    what a hand-edited file means. Anything else is unreadable and says so in
    the caller rather than being silently assumed old: assuming 1 would run the
    migration ladder over a file that may be from the future.
    """
    raw = data.get("version", 1)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else None
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return None
    return None

def _load_validated_plan(plan_path: Path, data: dict[str, Any]) -> PlanModel:
    """Normalize and validate an already-parsed plan payload.

    The caller parses so that a validation failure leaves the document in
    hand for salvage. Raising stays load-bearing: it is what sends the caller
    to the ``.bak`` fallback, so this must never return a partial plan.
    """
    version = _declared_plan_version(data)
    forward_incompatible = False
    if version is None:
        _stderr_best_effort(
            f"  Warning: Plan file version {data.get('version')!r} is not a "
            f"number; treating it as v1 and upgrading to v{PLAN_VERSION}."
        )
        _log_best_effort(
            logging.WARNING,
            f"Plan file version {data.get('version')!r} is not a number;"
            f" treating it as v1 and upgrading to v{PLAN_VERSION}.",
        )
    elif version > PLAN_VERSION:
        forward_incompatible = True
        _stderr_best_effort(
            f"  Warning: Plan file version {version} is newer than supported "
            f"({PLAN_VERSION}). Some features may not work correctly."
        )
        _log_best_effort(
            logging.WARNING,
            f"Plan file version {version} > supported {PLAN_VERSION}.",
        )

    report = ensure_container_types(data)
    normalize_cluster_defaults(data, report=report)
    ensure_plan_defaults(cast(PlanModel, data))
    migrate_legacy_phase(data)
    validate_plan(data)
    if report.changed():
        quarantine = _quarantine_copy(plan_path)
        _report_plan_repair(report, plan_path, quarantine)
    if forward_incompatible:
        data[_FORWARD_INCOMPATIBLE_KEY] = version
    return cast(PlanModel, data)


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


def resolve_plan_load_status(path: Path | None = None) -> PlanLoadStatus:
    """Load a plan with explicit degraded-mode metadata."""
    plan_path = path or _default_plan_file()
    if not plan_path.exists():
        return PlanLoadStatus(plan=None, degraded=False, error_kind=None, recovery=None)
    payload: dict[str, Any] | None = None
    try:
        payload = _read_plan_payload(plan_path)
        return PlanLoadStatus(
            plan=_load_validated_plan(plan_path, payload),
            degraded=False,
            error_kind=None,
            recovery=None,
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        backup = backup_path(plan_path)
        backup_payload: dict[str, Any] | None = None
        if backup.exists():
            try:
                backup_payload = _read_plan_payload(backup)
                plan = _load_validated_plan(backup, backup_payload)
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
                )
            except PLAN_LOAD_EXCEPTIONS as backup_exc:
                _log_best_effort(
                    logging.WARNING,
                    f"Plan file and backup both failed for {plan_path}:"
                    f" {type(exc).__name__} / {type(backup_exc).__name__}",
                )

        salvage_payload: dict[str, Any] | None
        if backup_payload is not None:
            salvage_payload, salvage_source = backup_payload, backup
        else:
            salvage_payload, salvage_source = payload, plan_path
        try:
            plan, salvaged = _plan_with_salvaged_protection(salvage_payload)
        except Exception:  # noqa: BLE001 - a salvage must never fail a load
            _log_best_effort(
                logging.WARNING,
                f"Could not salvage the protection record from {salvage_source};"
                " starting fresh with no protected ids.",
            )
            plan, salvaged = empty_plan(), []
        note = ""
        if salvaged:
            note = (
                f" Protection preserved: {len(salvaged)} protected review id(s)"
                " salvaged from the unreadable plan."
            )
        elif protection_state(plan).corrupt:
            note = (
                " The protection record was unreadable and has been kept as-is:"
                " triage stays blocked until it is re-declared under"
                f' "{PROTECTED_REVIEW_ISSUE_IDS_KEY}" in plan.json.'
            )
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



def load_plan(path: Path | None = None) -> PlanModel:
    """Load plan from disk, or return empty plan on missing/corruption."""
    status = resolve_plan_load_status(path)
    return status.plan or empty_plan()


def raw_cluster_memberships(path: Path | None = None) -> dict[str, list[str]] | None:
    """Raw cluster memberships from disk before load normalization strips them.

    ``None`` means no readable raw document (missing, malformed, or no
    clusters mapping); callers then fall back to the live plan snapshot.
    """
    plan_path = path or _default_plan_file()
    for candidate in (plan_path, backup_path(plan_path)):
        if not candidate.exists():
            continue
        try:
            payload = _read_plan_payload(candidate)
        except PLAN_LOAD_EXCEPTIONS:
            continue
        clusters = payload.get("clusters")
        if not isinstance(clusters, dict):
            return None
        memberships: dict[str, list[str]] = {}
        for name, cluster in clusters.items():
            if not isinstance(name, str) or not isinstance(cluster, dict):
                continue
            issue_ids = cluster.get("issue_ids")
            if isinstance(issue_ids, list):
                memberships[name] = [
                    fid for fid in issue_ids if isinstance(fid, str)
                ]
        return memberships
    return None


__all__ = [
    "PlanLoadStatus",
    "_carry_unreadable_protection",
    "_declared_plan_version",
    "_load_validated_plan",
    "_plan_with_salvaged_protection",
    "_read_plan_payload",
    "_salvaged_protected_ids",
    "load_plan",
    "raw_cluster_memberships",
    "resolve_plan_load_status",
]
