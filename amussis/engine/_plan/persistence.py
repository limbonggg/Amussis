"""Plan persistence — load/save with atomic writes."""

from __future__ import annotations

import copy
import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

from amussis.base.discovery.backup_rotation import (
    QuarantineMessages,
    atomic_backup,
    backup_path,
    quarantine_copy_best_effort,
    take_backup_once,
)
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import (
    PLAN_LOAD_EXCEPTIONS,
    ForwardIncompatibleWriteRefused,
)
from amussis.base.file_lock import exclusive_file_lock
from amussis.base.output.fallbacks import (
    log_best_effort,
    stderr_best_effort,
)
from amussis.base.runtime_state import current_runtime_context
from amussis.base.repair import RepairReport
from amussis.engine._plan.refresh_lifecycle import migrate_legacy_phase
from amussis.engine.contracts.plan_types import (
    PLAN_VERSION,
    EpicTriageMeta,
    PlanModel,
)
from amussis.engine._plan.schema import (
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
from amussis.engine._state.schema import get_state_dir
from amussis.engine.contracts.issues import utc_now
from amussis.engine.state_api import json_default

logger = logging.getLogger(__name__)

_QUARANTINE_MESSAGES = QuarantineMessages(
    failure="Could not preserve a copy of corrupt plan {path}: {error_kind}",
    preserved="Preserved corrupt plan at {target}",
)

_PLAN_FILE_SENTINEL = object()
PLAN_FILE = _PLAN_FILE_SENTINEL
_INITIAL_PLAN_FILE = _PLAN_FILE_SENTINEL

_FORWARD_INCOMPATIBLE_KEY = "_forward_incompatible"

T = TypeVar("T")


@dataclass(frozen=True)
class PlanLoadStatus:
    """Resolved plan load result with degraded-mode signaling."""

    plan: PlanModel | None
    degraded: bool
    error_kind: str | None = None
    recovery: str | None = None


def get_plan_file() -> Path:
    """Return the default plan file for the current runtime context."""
    return current_runtime_context().plan_file or get_state_dir() / "plan.json"


def _default_plan_file() -> Path:
    """Resolve the effective default plan path.

    If tests monkeypatch ``PLAN_FILE`` in this module, use the patched value.
    """
    if PLAN_FILE != _INITIAL_PLAN_FILE:
        return Path(cast(str | Path, PLAN_FILE))
    return get_plan_file()


@contextmanager
def _file_lock(lock_path: Path, *, timeout: float) -> Iterator[None]:
    """Hold the exclusive plan lock; the mechanism is shared with the state door."""
    with exclusive_file_lock(lock_path, timeout=timeout, label="plan"):
        yield


@contextmanager
def plan_lock(path: Path | None = None, *, timeout: float = 30.0) -> Iterator[None]:
    """Acquire exclusive lock on plan file for read-modify-write safety.

    Prefer :func:`mutate_plan`, which cannot be used to save outside the lock.

    Raises ``CommandError`` (exit 1) when the lock cannot be opened or locked at
    all -- a ``plan.lock`` that is a directory, a parent that is a file, an
    unsupported filesystem -- because ``cli.main`` only turns ``CommandError``
    into a message. Raises ``TimeoutError`` when another holder keeps it past
    ``timeout``; callers that can degrade (the import sync) catch that one.
    """
    plan_path = path or _default_plan_file()
    with _file_lock(plan_path.with_suffix(".lock"), timeout=timeout):
        yield


def _stderr_best_effort(message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    stderr_best_effort(message)


def _log_best_effort(level: int, message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    log_best_effort(logger, level, message)


def _report_plan_repair(
    report: RepairReport, plan_path: Path, quarantine: Path | None
) -> None:
    """Make a plan repair visible. A silent repair is the same bug as a silent wipe."""
    preserved = f"; original preserved at {quarantine}" if quarantine else ""
    summary = report.summary()
    _stderr_best_effort(f"  ⚠ Plan file repaired ({summary}){preserved}.")
    _log_best_effort(
        logging.WARNING, f"Repaired plan {plan_path} ({summary}){preserved}"
    )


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


def _serialized_plan_bytes(plan: PlanModel | dict) -> str:
    """Return the exact bytes ``save_plan`` writes, with the runtime marker gone.

    The marker must never reach disk: a plan file that contains it would
    re-mark itself on the next load even after the operator upgraded the tool.
    ``mutate_plan`` mutates the loaded document in place and hands the SAME
    object back, so the strip happens on a copy here rather than on the
    caller's document.
    """
    payload = {k: v for k, v in plan.items() if k != _FORWARD_INCOMPATIBLE_KEY}
    return json.dumps(payload, indent=2, default=json_default) + "\n"


def _refuse_forward_incompatible_plan(
    plan: PlanModel | dict, plan_path: Path
) -> None:
    """Raise the typed refusal when ``plan`` came from a newer version.

    Shared by the door pre-check and ``save_plan`` so both refuse with the
    same error: a ``ValueError`` for the library catches that degrade around
    writes, and a ``CommandError`` so the CLI funnel exits 3 instead of
    tracebacking.
    """
    declared = plan.get(_FORWARD_INCOMPATIBLE_KEY)
    if not declared:
        return
    raise ForwardIncompatibleWriteRefused(
        f"Refusing to save plan written by a newer amussis version "
        f"(file declared version {declared}, supported {PLAN_VERSION}). "
        "Upgrade the tool, or delete the plan file to start fresh.",
        details={"plan_file": str(plan_path), "declared_version": declared},
    )


def save_plan(
    plan: PlanModel | dict,
    path: Path | None = None,
    *,
    rotate_backup: bool = True,
) -> None:
    """Validate and save plan to disk atomically.

    ``rotate_backup=False`` skips refreshing ``plan.json.bak`` so a multi-step
    command keeps the pre-transaction backup instead of the intermediate state
    it just wrote.

    A plan loaded from a newer-than-supported version refuses to save: the
    load path normalised it to the current schema, so writing it back would
    downgrade the file and the operator would never see the "newer version"
    warning again.  Upgrade the tool, or delete the file to start fresh —
    the same contract ``save_state`` enforces for state.
    """
    plan_path = path or _default_plan_file()
    _refuse_forward_incompatible_plan(plan, plan_path)
    ensure_plan_defaults(cast(PlanModel, plan))
    plan["updated"] = utc_now()
    validate_plan(plan)

    content = _serialized_plan_bytes(plan)

    try:
        if rotate_backup and plan_path.exists():
            _take_backup_once(plan_path)
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        safe_write_text(plan_path, content, durable=True)
    except OSError as ex:
        logger.error("Failed to write plan to %s: %s", plan_path, ex)
        print(f"  Warning: Could not save plan: {ex}", file=sys.stderr)
        raise


_PLAN_DOCUMENT_KEY = "queue_order"


def _adopt_plan_mutation(plan: PlanModel, result: object) -> PlanModel:
    """Decide which plan document a ``mutate_plan`` call has to persist.

    Two contracts are supported, and both are deliberate:

    * **mutate in place** — ``fn`` edits the plan it was handed and returns
      anything that is not a plan-shaped ``dict`` (usually ``None``, an id
      count, a list of removed ids). The loaded document is persisted and the
      return value is passed back to the caller untouched.
    * **replace** — ``fn`` returns a *rebuilt* plan (a ``dict`` carrying
      ``queue_order``). That document is persisted instead.

    The replace half used to be dropped silently: a mutator that rebuilt the
    plan got its work thrown away and the command still exited 0. A ``dict``
    that is *not* plan-shaped raises instead of being written, because
    ``ensure_plan_defaults`` would fill in the missing keys and turn a stray
    return value into an empty plan.
    """
    if result is None or result is plan:
        return plan
    if isinstance(result, dict):
        if _PLAN_DOCUMENT_KEY not in result:
            raise TypeError(
                "mutate_plan: fn returned a dict that is not a plan document "
                f"(no {_PLAN_DOCUMENT_KEY!r} key). Mutate the plan in place and "
                "return None, or return a full plan document to replace it."
            )
        return cast(PlanModel, result)
    return plan


def mutate_plan(
    fn: Callable[[PlanModel], T],
    path: Path | None = None,
    *,
    timeout: float = 30.0,
    rotate_backup: bool = True,
) -> T:
    """Lock, load, mutate, save, unlock — the only safe plan read-modify-write.

    Callers that touch plan.json on disk must go through this instead of
    ``load_plan`` + ``save_plan``, which loses a concurrent writer's update
    between the two calls. Returns whatever ``fn`` returns.

    ``fn`` may mutate the loaded document in place or return a rebuilt one; see
    :func:`_adopt_plan_mutation` for the contract.

    A plan that cannot be loaded is repaired by overwrite (backup recovery, or a
    fresh start), so the pre-repair bytes are copied aside first — see
    :func:`_quarantine_copy`. The mutator must not call another write door
    (``mutate_plan``/``mutate_state``): the file lock is not reentrant.
    """
    plan_path = path or _default_plan_file()
    with _file_lock(plan_path.with_suffix(".lock"), timeout=timeout):
        status = resolve_plan_load_status(plan_path)
        if status.degraded:
            _quarantine_copy(plan_path)
        plan = status.plan or empty_plan()
        _refuse_forward_incompatible_plan(plan, plan_path)
        result = fn(plan)
        save_plan(_adopt_plan_mutation(plan, result), plan_path, rotate_backup=rotate_backup)
        return result


def plan_path_for_state(state_path: Path) -> Path:
    """Derive plan.json path from a state file path."""
    return state_path.parent / "plan.json"


def has_living_plan(path: Path | None = None) -> bool:
    """Return True if a plan.json exists and has user intent."""
    plan_path = path or _default_plan_file()
    if not plan_path.exists():
        return False
    plan = load_plan(plan_path)
    return bool(
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
    )


__all__ = [
    "PLAN_FILE",
    "PlanLoadStatus",
    "get_plan_file",
    "has_living_plan",
    "load_plan",
    "mutate_plan",
    "plan_lock",
    "plan_path_for_state",
    "resolve_plan_load_status",
    "save_plan",
]
