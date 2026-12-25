"""Plan payload read, version check and validation for the document door.

Split out of :mod:`.document` to keep the facade under the module-size
ratchet: the facade owns store resolution and the degraded-load ladder, this
module owns one already-located plan payload.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.backup_rotation import read_document_text
from amussis.engine._plan.lifecycle.mode import migrate_legacy_phase
from amussis.engine._plan.persistence.backup import _quarantine_copy
from amussis.engine._plan.persistence.document_refs import _rewrite_pre_v4_plan_refs
from amussis.engine._plan.persistence.locking import (
    _FORWARD_INCOMPATIBLE_KEY,
    _log_best_effort,
    _report_plan_repair,
    _stderr_best_effort,
)
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import (
    PLAN_VERSION,
    ensure_plan_defaults,
    validate_plan,
)
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)


def _sqlite_store_supplies_payload(plan_path: Path) -> bool:
    """True when *plan_path* resolves to its active SQLite database."""
    if plan_path.suffix != ".json":
        return False
    from amussis.engine.state_api import (
        state_backend_is_sqlite,
        state_sqlite_database_present,
    )

    return (
        state_backend_is_sqlite(plan_path)
        and state_sqlite_database_present(plan_path)
    )


def _read_plan_payload(plan_path: Path) -> dict[str, Any]:
    """Read one plan payload, rejecting a root that is not a JSON object.

    Split out of :func:`_load_validated_plan` so the caller still holds the
    parsed document when validation rejects it: the protection record inside
    it is the only copy of that user intent a degraded load can carry.
    """
    data = json.loads(read_document_text(plan_path))
    if not isinstance(data, dict):
        raise ValueError("Plan file root must be a JSON object.")
    return data


def _is_legacy_plan_payload(raw: object) -> bool:
    """True when *raw* is a standalone legacy plan document shape."""
    return (
        isinstance(raw, dict)
        and "queue_order" in raw
        and "plan" not in raw
        and "work_items" not in raw
        and "issues" not in raw
    )


def _is_legacy_plan_file(path: Path) -> bool:
    """True when *path* is a standalone legacy plan document.

    A stale JSON mirror that happens to look like a bare legacy plan must not
    outrank an active SQLite store: the state door reads whichever store is
    authoritative, so the legacy shape only counts when the active payload is
    still that legacy document. A genuine standalone legacy plan has no store
    beside it and reads back through the JSON fallback unchanged.
    """
    if not path.exists():
        return False
    try:
        raw = json.loads(read_document_text(path))
    except (OSError, ValueError):
        return False
    if not _is_legacy_plan_payload(raw):
        return False
    if path.suffix != ".json":
        return True
    from amussis.engine.state_api import load_state_raw

    return _is_legacy_plan_payload(load_state_raw(path))


def _reconcile_unified_security_ids(payload: dict[str, Any]) -> None:
    """Re-key bandit security ids on a unified payload before plan extraction.

    Plan load must heal the same legacy digest spellings that state load
    reconciles; the work items carry the content the old->new map is derived
    from, so this runs only when both halves are present. A standalone legacy
    plan document has no work items and is left untouched.
    """
    if not isinstance(payload.get("work_items"), dict):
        return
    if not isinstance(payload.get("plan"), dict):
        return
    from amussis.engine.state_api import reconcile_security_ids

    reconcile_security_ids(payload)


def _security_plan_rename(
    state: dict[str, Any],
) -> Callable[[str], str] | None:
    """Return the bandit security-id rename callable for *state*, if any.

    ``save_plan`` loads state through the ordinary door, which reconciles its
    work items; a plan loaded before that reconciliation still carries the old
    spellings, so its live refs are rewritten with the same exact map before
    the document is saved.
    """
    items = state.get("work_items")
    if not isinstance(items, dict):
        return None
    from amussis.engine.state_api import security_id_rename_map

    rename = security_id_rename_map(items)
    if not rename:
        return None
    return lambda value: rename.get(value, value)


def _extract_plan_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return the plan sub-document from a unified state document.

    Legacy plan files are their own payload; a unified state document carries
    the plan under ``plan``. ``None`` means the document is neither (a state
    document whose embedded plan is missing).
    """
    embedded = payload.get("plan")
    if isinstance(embedded, dict):
        return embedded
    if "work_items" in payload or "issues" in payload:
        return None
    return payload


def _plan_payload_has_content(payload: dict[str, Any]) -> bool:
    """True when a plan payload carries user or lifecycle state."""
    from amussis.engine.plan_state import plan_has_content

    return plan_has_content(payload)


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


def _load_validated_plan(
    plan_path: Path,
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    read_only: bool = False,
) -> PlanModel:
    """Normalize and validate an already-parsed plan payload.

    The caller parses so that a validation failure leaves the document in
    hand for salvage. Raising stays load-bearing: it is what sends the caller
    to the ``.bak`` fallback, so this must never return a partial plan.

    *read_only* normalizes exactly the same way but preserves no pre-repair
    copy: a command that only previews must leave the project untouched.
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
    if report.changed() and not read_only:
        # A payload read from the SQLite store has no JSON file to preserve:
        # the store's own backup rotation owns preserving the database. A stale
        # JSON mirror is not the source of this payload, so it must not be
        # quarantined as if it were the corrupt plan; only a JSON source with
        # an existing file is preserved.
        quarantine = (
            _quarantine_copy(plan_path)
            if plan_path.exists()
            and not _sqlite_store_supplies_payload(plan_path)
            else None
        )
        _report_plan_repair(report, plan_path, quarantine)
    if forward_incompatible:
        data[_FORWARD_INCOMPATIBLE_KEY] = version
    _rewrite_pre_v4_plan_refs(cast(PlanModel, data), plan_path, state_path)
    return cast(PlanModel, data)


def _raw_cluster_memberships_from_payload(
    payload: dict[str, Any],
) -> dict[str, list[str]] | None:
    """Capture cluster memberships before load normalization strips them.

    ``None`` means the payload has no clusters mapping; callers then fall
    back to the loaded plan snapshot.
    """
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


__all__ = [
    "_declared_plan_version",
    "_extract_plan_payload",
    "_is_legacy_plan_file",
    "_load_validated_plan",
    "_plan_payload_has_content",
    "_raw_cluster_memberships_from_payload",
    "_read_plan_payload",
    "_reconcile_unified_security_ids",
    "_security_plan_rename",
    "_sqlite_store_supplies_payload",
]
