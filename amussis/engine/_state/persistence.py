"""State persistence and migration routines."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import logging
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import Any, TypeVar, cast

from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    JSON_PARSE_EXCEPTIONS,
    PLAN_LOAD_EXCEPTIONS,
)

__all__ = [
    "detector_cache_path",
    "is_addressable_state_path",
    "is_in_state_dir",
    "is_state_artifact_name",
    "load_detector_cache",
    "load_state",
    "mutate_state",
    "mutate_state_and_plan",
    "resolve_state_path",
    "save_detector_cache",
    "save_state",
    "state_dir_anchor",
]

from amussis.base.discovery.backup_rotation import (
    QuarantineMessages,
    atomic_backup,
    backup_path,
    quarantine_copy_best_effort,
    take_backup_once,
)
from amussis.base.discovery.file_paths import (
    quarantine_path,
    safe_write_text,
)
from amussis.base.file_lock import (
    acquire_exclusive,
    exclusive_file_lock,
    release_exclusive,
)
from amussis.base.output.fallbacks import (
    log_best_effort,
    log_best_effort_failure,
    stderr_best_effort,
)
from amussis.base.text_utils import is_numeric
from amussis.engine.plan_state import PlanLoadStatus
from amussis.engine.plan_state import PlanModel
from amussis.engine.plan_state import load_plan as load_plan_state
from amussis.engine.plan_state import plan_lock as plan_file_lock
from amussis.engine.plan_state import plan_path_for_state
from amussis.engine.plan_state import save_plan as save_plan_state
from amussis.engine._state.recovery import (
    has_saved_plan_without_scan,
    reconstruct_state_from_saved_plan,
)
from amussis.engine._state.schema_scores import json_default
from amussis.engine.contracts.state_reads import (
    scan_source,
    work_items_of,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    RepairReport,
    empty_state,
    ensure_state_defaults,
    get_state_file,
    migrate_state_version,
    normalize_and_repair,
    validate_state_invariants,
)
from amussis.engine.plan_state import rewrite_plan_refs
from amussis.engine._state import persistence_io, state_consolidation
from amussis.engine._state.detector_cache import load_detector_cache, save_detector_cache
from amussis.engine._state.rename_map import v4_rename_for, write_with_paired_plan
from amussis.engine._state.persistence_paths import (
    _is_tool_owned_state_file,
    detector_cache_path,
    is_addressable_state_path,
    is_in_state_dir,
    is_state_artifact_name,
    resolve_state_path,
    state_dir_anchor,
)
logger = logging.getLogger(__name__)

_QUARANTINE_MESSAGES = QuarantineMessages(
    failure="Could not preserve a pre-repair copy of {path}: {error_kind}",
    preserved="Preserved pre-repair state at {target}",
)

_STATE_FILE_SENTINEL = object()
STATE_FILE = _STATE_FILE_SENTINEL

_NON_PERSISTED_STATE_KEYS = frozenset(
    {
        "issues",
        "_forward_incompatible",
        "_plan_start_scores_for_reveal",
    }
)

from amussis.engine._state import recompute_stats

T = TypeVar("T")


def _default_state_file() -> Path:
    """Resolve the default state path, honoring runtime context overrides.

    If tests monkeypatch ``STATE_FILE`` in this module, use that override.
    """
    if STATE_FILE is not _STATE_FILE_SENTINEL:
        return Path(cast(str | Path, STATE_FILE))
    return get_state_file()


def _acquire_state_lock(lock_fd: int) -> None:
    """The shared non-blocking exclusive lock.

    Named locally because ``test_state_persistence_cross_platform`` patches this
    module attribute to simulate a busy lock; the platform dance itself lives in
    ``amussis.base.file_lock`` so the two locks cannot drift.
    """
    acquire_exclusive(lock_fd)

def _release_state_lock(lock_fd: int) -> None:
    release_exclusive(lock_fd)


@contextlib.contextmanager
def _file_lock(lock_path: Path, *, timeout: float) -> Generator[None, None, None]:
    """Hold the exclusive state lock; the mechanism is shared with the plan door.

    ``_acquire_state_lock``/``_release_state_lock`` stay here because tests patch
    them (``test_state_persistence_cross_platform`` simulates a busy lock by
    making acquisition raise ``EACCES``), so they are passed as the seams.
    """
    with exclusive_file_lock(
        lock_path,
        timeout=timeout,
        label="state",
        acquire=_acquire_state_lock,
        release=_release_state_lock,
    ):
        with state_consolidation.track_state_lock(lock_path):
            yield


def _load_json(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("state file root must be a JSON object")
    return data


def _declared_version(data: dict[str, Any]) -> int:
    """Read the on-disk version as an int; unversioned payloads are v1."""
    raw = data.get("version")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return 1


def _stderr_best_effort(message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    stderr_best_effort(message)


def _log_best_effort(level: int, message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    log_best_effort(logger, level, message)


def _quarantine_copy(state_path: Path) -> Path | None:
    """Preserve a pre-repair state file; return None when preservation fails.

    Copy-not-rename, archive naming and the no-follow write live in
    ``quarantine_copy_best_effort``; this layer supplies only its message set
    and logger.  The caller is mid-repair, so any OSError (including a missing
    source) is logged and returns None instead of raising.
    """
    return quarantine_copy_best_effort(
        state_path, messages=_QUARANTINE_MESSAGES, logger=logger
    )


def _quarantine_rename(state_path: Path) -> Path | None:
    """Move an unparseable file aside so the next save cannot overwrite it.

    Only a file inside the tool's own state directory is moved -- see
    :func:`_is_tool_owned_state_file`.  ``--state`` accepts a path, and a
    rename is the one operation on the load path that *takes a path away from
    the user*: ``status --state ~/notes.txt`` renamed the notes out of
    existence because they did not parse, and ``/etc/hostname`` was one flag
    away from gone.  A state-shaped *name* is no defence against that --
    ``/tmp/state-foo.json`` is the same loss as ``~/notes.txt`` from the
    user's side -- so anything outside the state directory stays where it is
    and the caller preserves its bytes with a copy instead.

    The archived path is always a *real file*: a symlink is never renamed
    here, because renaming a link would archive the pointer and leave the
    "preserved bytes" claim describing whatever the link happens to reach.
    :func:`_is_tool_owned_state_file` refuses links for that reason, and
    the copy arm archives their content instead.
    """
    if not _is_tool_owned_state_file(state_path):
        _log_best_effort(
            logging.WARNING,
            f"Not quarantining unparseable file {state_path}: it is not a "
            "state file this tool wrote.",
        )
        return None
    target = quarantine_path(state_path)
    try:
        state_path.rename(target)
    except OSError as exc:
        _log_best_effort(
            logging.ERROR,
            f"Failed to quarantine corrupted state file {state_path}:"
            f" {type(exc).__name__}",
        )
        return None
    _log_best_effort(
        logging.WARNING,
        f"Quarantined corrupted state file {state_path} -> {target}",
    )
    return target


def _report_repair(report: RepairReport, state_path: Path, quarantine: Path | None) -> None:
    """Make a repair visible. A silent repair is the same bug as a silent wipe."""
    preserved = f"; original preserved at {quarantine}" if quarantine else ""
    summary = report.summary()
    _stderr_best_effort(f"  ⚠ State file repaired ({summary}){preserved}.")
    _log_best_effort(
        logging.WARNING, f"Repaired state {state_path} ({summary}){preserved}"
    )


def _normalize_loaded_state(
    data: object,
    *,
    source_file: Path | None = None,
) -> StateModel:
    """Default, migrate, repair, and validate one loaded payload.

    ``source_file`` is the file the payload came from; when supplied and the
    document needed repair, a copy of the pre-repair bytes is preserved before
    the repaired document is handed back.  (Named for the file rather than the
    archive it produces: ``quarantine_path`` is the shared name picker imported
    at the top of this module.)
    """
    if not isinstance(data, dict):
        raise ValueError("state file root must be a JSON object")

    migrate_state_version(data)
    report = normalize_and_repair(data)
    normalized = cast(StateModel, data)
    validate_state_invariants(normalized)

    if report.changed():
        quarantine = _quarantine_copy(source_file) if source_file else None
        if source_file is not None:
            _report_repair(report, source_file, quarantine)
        else:
            _log_best_effort(
                logging.WARNING,
                f"Repaired in-memory state payload ({report.summary()})",
            )
    return normalized


def _load_forward_incompatible(data: dict[str, Any], state_path: Path) -> StateModel:
    """Load a newer-than-supported payload read-only.

    Refusing to load it would strand the user's data behind a version check;
    silently downgrading and saving would destroy fields we do not understand.
    Read-only is the only option that keeps both.
    """
    version = _declared_version(data)
    _log_best_effort(
        logging.WARNING,
        f"State file {state_path} declares version {version} > supported"
        f" {CURRENT_VERSION}; loading read-only",
    )
    _stderr_best_effort(
        f"  ⚠ State file version {version} is newer than supported"
        f" ({CURRENT_VERSION}). It will be loaded read-only; saving over it is"
        " refused."
    )
    try:
        ensure_state_defaults(data)
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        log_best_effort_failure(logger, "normalize a newer-version state file", exc)
        fresh = empty_state()
        fresh["_forward_incompatible"] = True
        return fresh
    state = cast(StateModel, data)
    state["_forward_incompatible"] = True
    return state


def _reconstruct_from_saved_plan_if_available(
    state_path: Path,
    state: StateModel,
) -> StateModel:
    if state.get("_forward_incompatible"):
        return state

    plan_status = _saved_plan_load_status(state_path)
    if plan_status.degraded:
        _log_best_effort(
            logging.WARNING,
            f"Saved plan load degraded during state recovery for {state_path}:"
            f" {plan_status.error_kind}",
        )
        if scan_source(state) == "plan_reconstruction":
            return _normalize_loaded_state(empty_state())
        return state
    plan = plan_status.plan
    if plan is None:
        if scan_source(state) == "plan_reconstruction":
            return _normalize_loaded_state(empty_state())
        return state
    if has_saved_plan_without_scan(state, plan):
        reconstructed = reconstruct_state_from_saved_plan(empty_state(), plan)
        return _normalize_loaded_state(reconstructed)
    if scan_source(state) == "plan_reconstruction":
        return _normalize_loaded_state(empty_state())
    return state


def _saved_plan_load_status(state_path: Path) -> PlanLoadStatus:
    plan_path = plan_path_for_state(state_path)
    if not plan_path.exists():
        return PlanLoadStatus(plan=None, degraded=False, error_kind=None)
    try:
        return PlanLoadStatus(
            plan=load_plan_state(plan_path),
            degraded=False,
            error_kind=None,
        )
    except PLAN_LOAD_EXCEPTIONS as exc:
        return PlanLoadStatus(
            plan=None,
            degraded=True,
            error_kind=exc.__class__.__name__,
        )


def _try_load_backup(state_path: Path) -> StateModel | None:
    """Load, normalise, and validate ``state.json.bak``; None when unusable.

    Shared by both recovery arms so a backup faces the same genuine checks
    the primary just failed -- never a bare JSON parse.
    """
    backup = backup_path(state_path)
    if not backup.exists():
        return None
    try:
        backup_data = _load_json(backup)
        if _declared_version(backup_data) > CURRENT_VERSION:
            return _load_forward_incompatible(backup_data, backup)
        return _normalize_loaded_state(backup_data, source_file=backup)
    except JSON_PARSE_EXCEPTIONS + (TypeError, AttributeError, KeyError) as backup_ex:
        _log_best_effort(
            logging.WARNING,
            f"Backup state load failed from {backup}: {type(backup_ex).__name__}",
        )
        return None


def _is_failed_forward_fresh(state: StateModel) -> bool:
    """True only for _load_forward_incompatible's failed-normalize fresh
    return: flagged empty_state at CURRENT_VERSION. A genuine future
    payload keeps its declared future version, so valid forward loads pass."""
    return state.get("_forward_incompatible") is True and (
        state.get("version") == CURRENT_VERSION and not state.get("work_items")
    )


def load_state(path: Path | None = None) -> StateModel:
    """Load state from disk, repairing what can be repaired.

    Corruption is no longer a total loss. The order is:

    1. parse (JSON / unicode / IO errors still fall back to the backup, and the
       corrupt primary is preserved under a quarantine name so the next write
       cannot be the last place it existed)
    2. a newer-than-supported version loads read-only instead of being silently
       downgraded and then written back
    3. default, migrate, repair, validate — a document that only needs repair is
       repaired and reported, with a pre-repair copy preserved; a document
       that parses but fails migration/invariants falls back to the backup
       through the same checks before any fresh start, its defective bytes
       preserved under a quarantine name
    4. only a document that cannot be parsed at all (and no usable backup)
       yields ``empty_state()``, and the original is quarantined rather
       than overwritten
    """
    state_path = path or _default_state_file()
    consolidated = state_consolidation.consolidate_on_load(
        state_path,
        load_plain=load_state,
        mutate=mutate_state,
        mutate_paired=mutate_state_and_plan,
        normalize_source=lambda data: _normalize_loaded_state(data),
    )
    if consolidated is not None:
        return consolidated
    if not state_path.exists():
        plan_path = plan_path_for_state(state_path)
        if plan_path.exists():
            _stderr_best_effort(
                f"  ⚠ State file missing ({state_path.name}); attempting"
                f" recovery from {plan_path.name}."
            )
        return _reconstruct_from_saved_plan_if_available(state_path, empty_state())

    try:
        data = _load_json(state_path)
    except JSON_PARSE_EXCEPTIONS as ex:
        backup = backup_path(state_path)
        if backup.exists():
            _log_best_effort(
                logging.WARNING,
                f"Primary state load failed for {state_path};"
                f" attempting backup {backup}: {type(ex).__name__}",
            )
        normalized_backup = _try_load_backup(state_path)

        if normalized_backup is not None:
            quarantine = _quarantine_copy(state_path)
            preserved = (
                f"; corrupt copy preserved at {quarantine}"
                if quarantine is not None
                else ""
            )
            _log_best_effort(
                logging.WARNING,
                f"Recovered state from backup {backup} after primary load"
                f" failure at {state_path}",
            )
            _stderr_best_effort(
                f"  ⚠ State file corrupted ({type(ex).__name__}), loaded from"
                f" backup{preserved}."
            )
            return _reconstruct_from_saved_plan_if_available(
                state_path,
                normalized_backup,
            )

        _log_best_effort(
            logging.ERROR,
            f"State file load failed for {state_path} and backup recovery was"
            f" unavailable. Falling back to empty state: {type(ex).__name__}",
        )
        _stderr_best_effort(
            f"  ⚠ State file corrupted ({type(ex).__name__}). Starting fresh."
        )
        quarantine = _quarantine_rename(state_path)
        if quarantine is None:
            preserved_copy = _quarantine_copy(state_path)
            _log_best_effort(
                logging.ERROR,
                f"Corrupted state file retained at original path: {state_path}"
                + (f"; bytes preserved at {preserved_copy}" if preserved_copy else ""),
            )
            _stderr_best_effort(
                "  ⚠ Corrupted state file left at its original path"
                + (f"; a copy of its bytes is at {preserved_copy}" if preserved_copy else "")
                + "."
            )
        return _reconstruct_from_saved_plan_if_available(state_path, empty_state())

    if _declared_version(data) > CURRENT_VERSION:
        return _reconstruct_from_saved_plan_if_available(
            state_path,
            _load_forward_incompatible(data, state_path),
        )

    try:
        normalized = _normalize_loaded_state(data, source_file=state_path)
        return _reconstruct_from_saved_plan_if_available(state_path, normalized)
    except (ValueError, TypeError, AttributeError, KeyError) as normalize_ex:
        normalized_backup = _try_load_backup(state_path)
        if normalized_backup is not None and _is_failed_forward_fresh(normalized_backup):
            normalized_backup = None  # flagged-fresh substitute, not a recovery
        if normalized_backup is not None:
            quarantine = _quarantine_copy(state_path)
            preserved = (
                f"; defective copy preserved at {quarantine}"
                if quarantine is not None
                else ""
            )
            _log_best_effort(
                logging.WARNING,
                f"Recovered state from backup {backup_path(state_path)} after"
                f" invariant failure at {state_path}: {type(normalize_ex).__name__}",
            )
            _stderr_best_effort(
                f"  ⚠ State invariants invalid ({type(normalize_ex).__name__}),"
                f" loaded from backup{preserved}."
            )
            return _reconstruct_from_saved_plan_if_available(
                state_path,
                normalized_backup,
            )
        _log_best_effort(
            logging.ERROR,
            f"State invariants invalid for {state_path}; quarantining and"
            f" starting fresh: {type(normalize_ex).__name__}",
        )
        _stderr_best_effort(
            f"  ⚠ State invariants invalid ({type(normalize_ex).__name__})."
            " Starting fresh."
        )
        quarantine = _quarantine_copy(state_path)
        if quarantine is None:
            _quarantine_rename(state_path)
        return _reconstruct_from_saved_plan_if_available(state_path, empty_state())


def _coerce_integrity_target(value: object) -> float | None:
    if not isinstance(value, (str, bytes, int, float)) or not is_numeric(value):
        return None
    return max(0.0, min(100.0, float(value)))


def _resolve_integrity_target(
    state: StateModel,
    explicit_target: float | None,
) -> float | None:
    target = _coerce_integrity_target(explicit_target)
    if target is not None:
        return target

    raw_integrity = cast(object, state.get("subjective_integrity"))
    if not isinstance(raw_integrity, dict):
        return None
    return _coerce_integrity_target(raw_integrity.get("target_score"))


def _parses_as_state_document(data: bytes) -> bool:
    """True when ``data`` loads as a state document, not merely parses as JSON.

    The predicate runs the load path's own normalise-repair-and-validate
    sequence on a deep copy, so ``validate_state_invariants`` sees exactly
    what a load would validate and the byte check never mutates anything.  A
    JSON object whose document is invalid for the layer (a version with no
    migration path, for instance) must not be promoted over the backup,
    because the next load quarantines it and the backup was the only copy of
    the last good state.  The predicate itself has no side effects: no
    stderr, no quarantine.
    """
    try:
        payload = json.loads(data.decode("utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return False
    if not isinstance(payload, dict):
        return False
    try:
        candidate = copy.deepcopy(payload)
        _normalize_loaded_state(candidate)
    except (JSON_PARSE_EXCEPTIONS + (TypeError, AttributeError, KeyError)):
        return False
    return True


def _atomic_backup(state_path: Path, backup: Path) -> bool:
    """Write the backup via temp+fsync+rename; report whether it was written.

    ``OSError`` propagates: a rotation that failed mid-flight must abort the
    surrounding save.  Only the unparseable-primary case is a deliberate
    refusal; the fail-closed decision is made once, in :func:`_take_backup_once`.
    """
    return atomic_backup(state_path, backup, loadable=_parses_as_state_document)


def _take_backup_once(state_path: Path) -> bool:
    """Refresh ``state.json.bak`` from the current file, unless already current.

    "Once per transaction" is enforced by ``rotate_backup`` on the write path:
    a multi-step command passes ``rotate_backup=False`` for its later saves so
    the backup keeps the pre-transaction contents rather than the intermediate
    state it just wrote.

    Fail closed: the backup is the recovery path, so when it cannot be
    refreshed (an ``OSError`` from reading the primary or replacing the
    backup), the error propagates and the caller must not write the new
    primary — saving would otherwise advance the state with no good copy left
    behind. The one deliberate non-raise is the unparseable primary below:
    promoting it would overwrite the only good copy, which is exactly the
    state a recovery is trying to escape.
    """
    return take_backup_once(
        state_path,
        backup_path(state_path),
        loadable=_parses_as_state_document,
        label="state",
        messages=_QUARANTINE_MESSAGES,
        logger=logger,
    )


def _refuse_forward_incompatible_state(
    state: StateModel, state_path: Path
) -> None:
    """Raise the typed refusal when ``state`` came from a newer version.

    Shared by the door pre-check and the serializer so ``mutate_state`` and a
    direct ``save_state`` refuse with the same error: a ``ValueError`` for the
    library catches that degrade around writes, and a ``CommandError`` so the
    CLI funnel exits 3 instead of tracebacking.
    """
    if not state.get("_forward_incompatible"):
        return
    declared = state.get("version")
    if (
        isinstance(declared, int)
        and not isinstance(declared, bool)
        and declared > CURRENT_VERSION
    ):
        reason = (
            f"it declares version {declared}, newer than supported"
            f" {CURRENT_VERSION}, and was loaded read-only"
        )
    else:
        reason = (
            "it was written by a newer amussis version and was loaded read-only"
        )
    raise ForwardIncompatibleWriteRefused(
        f"Refusing to overwrite {state_path}: {reason}. "
        "Upgrade the tool, or delete the state file to start fresh.",
        details={
            "state_file": str(state_path),
            "declared_version": declared if isinstance(declared, int) else None,
        },
    )


def _serialize_state(
    state: StateModel,
    state_path: Path,
    *,
    subjective_integrity_target: float | None = None,
    stats_fresh: bool = False,
) -> str:
    """Recompute stats/score, validate, and return the exact bytes to write.

    Split out of :func:`save_state` so the door can compare the payload with
    what is already on disk before paying for a write (and for a backup
    rotation) — see :func:`mutate_state`.

    ``stats_fresh`` is the caller's proof that the stats/score pipeline already
    ran on this document after its last scoring-relevant mutation (see
    :func:`mutate_state`). It is only an assertion about *when* the pipeline
    ran, so the normalization and recompute are skipped; version migration and
    the invariant check still run because they are cheap and guard the bytes
    about to hit disk. Default ``False`` keeps the full pipeline for every
    caller that cannot prove freshness.
    """
    _refuse_forward_incompatible_state(state, state_path)

    migrate_state_version(state)
    if not stats_fresh:
        # ``recompute_stats`` runs ``ensure_state_defaults`` itself; calling it
        # here too normalized a 10k-item document twice per save.
        recompute_stats(
            state,
            subjective_integrity_target=_resolve_integrity_target(
                state,
                subjective_integrity_target,
            ),
        )
    validate_state_invariants(state)

    serialized_state = {
        key: value
        for key, value in state.items()
        if key not in _NON_PERSISTED_STATE_KEYS
    }
    serialized_state["work_items"] = dict(work_items_of(state))
    return json.dumps(serialized_state, indent=2, default=json_default) + "\n"


def save_state(
    state: StateModel,
    path: Path | None = None,
    *,
    subjective_integrity_target: float | None = None,
    rotate_backup: bool = True,
    stats_fresh: bool = False,
) -> None:
    """Recompute stats/score and save to disk atomically.

    ``rotate_backup=False`` skips refreshing ``state.json.bak``. Use it for the
    second and later writes of one logical transaction so the backup keeps the
    state the transaction started from.

    ``stats_fresh=True`` asserts that the caller already ran the stats pipeline
    on this exact document (a merge that just recomputed, for instance), so the
    write skips the redundant recompute. Skip only when no scoring-relevant
    field changed since that recompute — see :func:`_serialize_state`.

    This is the raw write: it always writes. Callers that loaded the document
    themselves should use :func:`mutate_state`, which additionally holds the
    lock, reloads from disk, and skips a write that would change nothing.
    """
    state_path = path or _default_state_file()
    content = _serialize_state(
        state,
        state_path,
        subjective_integrity_target=subjective_integrity_target,
        stats_fresh=stats_fresh,
    )
    write_with_paired_plan(state_path, lambda: persistence_io._write_state_file(state_path, content, rotate_backup=rotate_backup, take_backup_once=_take_backup_once, safe_write_text=safe_write_text), _plan_io(rotate_backup), restore_plan=lambda pp, snap: _restore_snapshots(((pp, snap),)))


_STATE_DOCUMENT_KEYS = ("work_items", "issues")


def _adopt_mutator_result(state: StateModel, result: object) -> StateModel:
    """Decide which document a ``mutate_state`` call has to persist.

    Two contracts are supported, and both are deliberate:

    * **mutate in place** — ``fn`` edits the document it was handed and returns
      anything that is not a state-shaped ``dict`` (usually ``None``). The
      loaded object is persisted, and the return value is passed back to the
      caller untouched.
    * **replace** — ``fn`` returns a *rebuilt* document (a ``dict`` carrying
      ``work_items``/``issues``). That document is persisted instead of the one
      that was loaded.

    The replace half used to be dropped silently: a mutator that rebuilt the
    document got its work thrown away and the command still exited 0. A
    ``dict`` that is *not* state-shaped raises instead of being written, because
    ``ensure_state_defaults`` would fill in the missing keys and turn a stray
    return value into an empty state file.
    """
    if result is None or result is state:
        return state
    if isinstance(result, dict):
        if not any(key in result for key in _STATE_DOCUMENT_KEYS):
            raise TypeError(
                "mutate_state: fn returned a dict that is not a state document "
                f"(no {' or '.join(_STATE_DOCUMENT_KEYS)} key). Mutate the "
                "document in place and return None, or return a full state "
                "document to replace it."
            )
        return cast(StateModel, result)
    return state


def mutate_state(
    fn: Callable[[StateModel], T],
    path: Path | None = None,
    *,
    timeout: float = 30.0,
    subjective_integrity_target: float | None = None,
    rotate_backup: bool = True,
    stats_fresh: bool = False,
) -> T:
    """Lock, load, mutate, save, unlock — the only safe read-modify-write door.

    Callers that touch state on disk must go through this instead of
    ``load_state`` + ``save_state``, which loses any concurrent writer's update
    between the two calls. The function returns whatever ``fn`` returns.

    ``fn`` may mutate the loaded document in place or return a rebuilt one; see
    :func:`_adopt_mutator_result` for the contract.

    ``stats_fresh=True`` asserts that ``fn`` ran the stats pipeline after its
    last scoring-relevant mutation (for instance because it calls
    :func:`~amussis.engine._state.merge.merge_scan`, which recomputes, and then
    only touches fields that do not feed scoring). The final write then skips
    the redundant recompute; see :func:`_serialize_state`. It does not relax
    any crash-safety step: the write is still temp+fsync+replace, and the
    on-disk comparison still runs.

    A mutation that leaves the document byte-identical to what is already on
    disk does not write at all. The write would be a no-op, and it would rotate
    ``state.json.bak`` off the copy worth keeping.
    """
    state_path = path or _default_state_file()
    rotation_mark = state_consolidation.pending_rotation_mark()
    with _file_lock(state_path.with_suffix(".json.lock"), timeout=timeout):
        state = load_state(state_path)
        _refuse_forward_incompatible_state(state, state_path)
        result = fn(state)
        document = _adopt_mutator_result(state, result)
        content = _serialize_state(
            document,
            state_path,
            subjective_integrity_target=subjective_integrity_target,
            stats_fresh=stats_fresh,
        )
        if not persistence_io._content_is_on_disk(state_path, content):
            write_with_paired_plan(state_path, lambda: persistence_io._write_state_file(state_path, content, rotate_backup=rotate_backup, take_backup_once=_take_backup_once, safe_write_text=safe_write_text), _plan_io(rotate_backup), restore_plan=lambda pp, snap: _restore_snapshots(((pp, snap),)))
        elif state_consolidation.has_pending_rotations_since(rotation_mark):
            # Byte-identical state still owes the paired-plan rewrite
            # when a pending sibling absorption re-keyed ids (pre-v4
            # sibling, crash-retry re-merge): rotating the sibling
            # first would orphan those refs permanently, since its
            # .bak is never re-read. The paired rewrite no-ops when
            # identity or no plan exists.
            write_with_paired_plan(state_path, lambda: None, _plan_io(rotate_backup), restore_plan=lambda pp, snap: _restore_snapshots(((pp, snap),)))
        state_consolidation.drain_pending_rotations(rotation_mark)
        return result


def _plan_io(rb: bool):  # facade load/save for the §6.2 paired rewrite
    return (lambda p: cast(dict[str, Any], load_plan_state(p)), lambda pl, p: save_plan_state(pl, p, rotate_backup=rb))


def _read_snapshot(path: Path) -> str | None:
    """Return a file's text, or ``None`` when it does not exist."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _restore_snapshots(
    snapshots: tuple[tuple[Path, str | None], ...],
) -> list[str]:
    """Put files back the way they were; return the ones that could not be."""
    failed: list[str] = []
    for path, snapshot in snapshots:
        try:
            if snapshot is None:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
            else:
                safe_write_text(path, snapshot, durable=True)
        except OSError:
            failed.append(str(path))
    return failed


def mutate_state_and_plan(
    fn: Callable[[StateModel, PlanModel], T],
    state_path: Path | None = None,
    *,
    plan_path: Path | None = None,
    timeout: float = 30.0,
    subjective_integrity_target: float | None = None,
    rotate_backup: bool = True,
) -> T:
    """Lock, load, mutate, and save state+plan as one transaction.

    ``mutate_state`` and ``mutate_plan`` each serialize a single file. Commands
    that change both (plan skip/unskip/backlog/reopen) used to load state, load
    plan, mutate both and write both without any lock, so a concurrent writer's
    update was silently dropped. Two files cannot be replaced atomically, so
    both are snapshotted under the locks and restored if the second write fails.

    Locks are taken in the fixed order state -> plan. Nothing in the code base
    takes them the other way round, and each lock has a deadline, so a surprise
    is a ``TimeoutError`` rather than a hang. The mutator must not call another
    write door: neither lock is reentrant.

    Unlike :func:`mutate_state`, this door has no replace semantics: two
    documents are in play, so a returned ``dict`` cannot say which one it
    replaces. Mutate ``state`` and ``plan`` in place; the return value is handed
    back to the caller untouched.

    ``rotate_backup=False`` applies to both files, like the single-file doors:
    use it for a save that is not the first write of one logical transaction,
    so each ``.bak`` keeps the document the transaction started from.
    """
    effective_state_path = state_path or _default_state_file()
    rotation_mark = state_consolidation.pending_rotation_mark()
    effective_plan_path = plan_path or plan_path_for_state(effective_state_path)
    with _file_lock(effective_state_path.with_suffix(".json.lock"), timeout=timeout):
        with plan_file_lock(effective_plan_path, timeout=timeout):
            state = load_state(effective_state_path)
            plan = load_plan_state(effective_plan_path)
            rewrite_plan_refs(cast(dict[str, Any], plan), v4_rename_for(effective_state_path))
            snapshots = (
                (effective_state_path, _read_snapshot(effective_state_path)),
                (effective_plan_path, _read_snapshot(effective_plan_path)),
            )
            result = fn(state, plan)
            try:
                save_state(
                    state,
                    effective_state_path,
                    subjective_integrity_target=subjective_integrity_target,
                    rotate_backup=rotate_backup,
                )
                save_plan_state(
                    plan, effective_plan_path, rotate_backup=rotate_backup
                )
            except (OSError, ValueError, TypeError, KeyError):
                failed = _restore_snapshots(snapshots)
                if failed:
                    logger.error(
                        "State/plan transaction failed and rollback could not "
                        "restore: %s",
                        ", ".join(failed),
                    )
                raise
            state_consolidation.drain_pending_rotations(rotation_mark)
            return result

