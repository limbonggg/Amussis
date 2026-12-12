"""Plan quarantine and backup-rotation predicate."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.backup_rotation import (
    atomic_backup,
    backup_path,
    quarantine_copy_best_effort,
    take_backup_once,
)
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._plan.lifecycle.mode import migrate_legacy_phase
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.persistence.locking import _QUARANTINE_MESSAGES, logger
from amussis.engine._plan.schema import (
    ensure_plan_defaults,
    validate_plan,
)
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)

def _quarantine_copy(plan_path: Path) -> Path | None:
    """Copy a corrupt plan aside, leaving the original in place.

    ``mutate_plan`` repairs by overwrite: it loads a degraded plan (backup
    recovery or a fresh start) and saves it back over the primary. That is the
    same repair-by-overwrite the state path stopped doing, so it keeps the
    pre-repair bytes here instead of destroying the only forensic record.

    Copy, not rename: a repair that drops a record must not also remove the
    user's only evidence of it.  The mechanics -- the non-colliding name, the
    no-follow write, the reuse of an identical archive -- are the shared
    quarantine core's job, so one glob finds every archive the tool has kept.
    This layer keeps only its error contract: a failed preservation is logged
    and reported as ``None``, never raised, because the caller is mid-load.
    """
    return quarantine_copy_best_effort(
        plan_path, messages=_QUARANTINE_MESSAGES, logger=logger
    )


def _parses_as_plan_document(data: bytes) -> bool:
    """True when ``data`` loads as a plan document, not merely parses as JSON.

    The predicate runs the load path's own normalise-and-validate sequence on
    a deep copy: ``validate_plan`` sees exactly what a load would validate,
    and the byte check never mutates anything.  A JSON object whose document
    is invalid for the layer (an unknown skip kind, for instance) must not be
    promoted over the backup, because the next load quarantines it and the
    backup was the only copy of the last good plan.  The predicate itself has
    no side effects: no stderr, no quarantine, no repair report.
    """
    try:
        payload = json.loads(data.decode("utf-8"))
    except PLAN_LOAD_EXCEPTIONS:
        return False
    if not isinstance(payload, dict):
        return False
    try:
        candidate = copy.deepcopy(payload)
        report = ensure_container_types(candidate)
        normalize_cluster_defaults(candidate, report=report)
        ensure_plan_defaults(cast(PlanModel, candidate))
        migrate_legacy_phase(candidate)
        validate_plan(candidate)
    except (
        *PLAN_LOAD_EXCEPTIONS,
        TypeError,
        AttributeError,
        KeyError,
    ):
        return False
    return True


def _atomic_backup(plan_path: Path, backup: Path) -> bool:
    """Write the plan backup via temp+fsync+rename; report whether it was written.

    ``OSError`` propagates: a rotation that failed mid-flight must abort the
    surrounding save.  Only the unparseable-primary case is a deliberate
    refusal; the fail-closed decision is made once, in :func:`_take_backup_once`.
    """
    return atomic_backup(plan_path, backup, loadable=_parses_as_plan_document)


def _take_backup_once(plan_path: Path) -> bool:
    """Refresh ``plan.json.bak`` from the current file, unless already current.

    "Once per transaction" is enforced by ``rotate_backup`` on the write path:
    a multi-step command passes ``rotate_backup=False`` for its later saves so
    the backup keeps the pre-transaction contents rather than the intermediate
    state it just wrote.

    Fail closed: the backup is the recovery path, so when it cannot be
    refreshed (an ``OSError`` from reading the primary or replacing the
    backup), the error propagates and the caller must not write the new
    primary — saving would otherwise advance the plan with no good copy left
    behind. The one deliberate non-raise is the unparseable primary below:
    promoting it would overwrite the only good copy, which is exactly the
    state a recovery is trying to escape.
    """
    return take_backup_once(
        plan_path,
        backup_path(plan_path),
        loadable=_parses_as_plan_document,
        label="plan",
        messages=_QUARANTINE_MESSAGES,
        logger=logger,
    )



__all__ = [
    "_atomic_backup",
    "_parses_as_plan_document",
    "_quarantine_copy",
    "_take_backup_once",
]
