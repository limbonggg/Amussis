"""Plan persistence package — facades the document door.

Splits the former single ``persistence`` module by concern:

- :mod:`.locking` — plan file singleton, lock, path resolution
- :mod:`.document` — validated load, salvage, resolution
- :mod:`.backup` — quarantine + backup rotation predicate
- :mod:`.write` — serialization, atomic save, locked mutation

Public names are re-exported here so existing importers
(``amussis.engine._plan.persistence``) keep working unchanged.
"""

from __future__ import annotations

from amussis.engine._plan.persistence.backup import (
    _atomic_backup,
    _parses_as_plan_document,
    _quarantine_copy,
    _take_backup_once,
)
from amussis.engine._plan.persistence.document import (
    PlanLoadStatus,
    _carry_unreadable_protection,
    _declared_plan_version,
    _load_validated_plan,
    _plan_with_salvaged_protection,
    _read_plan_payload,
    _salvaged_protected_ids,
    load_plan,
    raw_cluster_memberships,
    resolve_plan_load_status,
)
from amussis.engine._plan.persistence.write import (
    _PLAN_DOCUMENT_KEY,
    _adopt_plan_mutation,
    _refuse_forward_incompatible_plan,
    _serialized_plan_bytes,
    has_living_plan,
    mutate_plan,
    plan_path_for_state,
    save_plan,
)
from amussis.engine._plan.persistence.locking import (
    PLAN_FILE,
    _PLAN_FILE_SENTINEL,
    _INITIAL_PLAN_FILE,
    _file_lock,
    _default_plan_file,
    get_plan_file,
    plan_lock,
)
from amussis.engine._plan.persistence.locking import (
    _FORWARD_INCOMPATIBLE_KEY,
    _log_best_effort,
    _report_plan_repair,
    _stderr_best_effort,
    _QUARANTINE_MESSAGES,
    logger,
)

__all__ = [
    "PLAN_FILE",
    "PlanLoadStatus",
    "_PLAN_DOCUMENT_KEY",
    "_PLAN_FILE_SENTINEL",
    "_INITIAL_PLAN_FILE",
    "_QUARANTINE_MESSAGES",
    "_FORWARD_INCOMPATIBLE_KEY",
    "_adopt_plan_mutation",
    "_atomic_backup",
    "_carry_unreadable_protection",
    "_declared_plan_version",
    "_default_plan_file",
    "_file_lock",
    "_load_validated_plan",
    "_log_best_effort",
    "_parses_as_plan_document",
    "_plan_with_salvaged_protection",
    "_quarantine_copy",
    "_read_plan_payload",
    "_refuse_forward_incompatible_plan",
    "_report_plan_repair",
    "_salvaged_protected_ids",
    "_serialized_plan_bytes",
    "_stderr_best_effort",
    "get_plan_file",
    "has_living_plan",
    "load_plan",
    "logger",
    "mutate_plan",
    "plan_lock",
    "plan_path_for_state",
    "raw_cluster_memberships",
    "resolve_plan_load_status",
    "save_plan",
]
