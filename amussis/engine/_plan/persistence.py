"""Plan persistence — load/save with atomic writes."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

# The crash-safety primitives live in ``file_paths``: ``atomic_write_bytes``
# (temp+fsync+rename, which also replaces a symlink instead of following it),
# ``safe_write_text``, and the quarantine pair (``quarantine_path`` picks the
# name, ``quarantine_copy`` preserves bytes beside it). Duplicating any of them
# here would be two copies of logic that must agree. The state layer imports the
# same set.
from amussis.base.discovery.file_paths import (
    atomic_write_bytes,
    quarantine_copy,
    safe_write_text,
)
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.file_lock import exclusive_file_lock
from amussis.base.output.fallbacks import (
    log_best_effort,
    stderr_best_effort,
)
from amussis.base.runtime_state import current_runtime_context
from amussis.base.repair import RepairReport
from amussis.engine._plan.refresh_lifecycle import migrate_legacy_phase
from amussis.engine._plan.schema import (
    PLAN_VERSION,
    PlanModel,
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
from amussis.engine._state.schema import (
    get_state_dir,
    json_default,
    utc_now,
)

logger = logging.getLogger(__name__)

_PLAN_FILE_SENTINEL = object()
PLAN_FILE = _PLAN_FILE_SENTINEL
_INITIAL_PLAN_FILE = _PLAN_FILE_SENTINEL

#: Runtime-only marker for a plan loaded from a newer-than-supported version.
#: The value is the version the FILE declared, so the write refusal can name
#: it: normalisation has already stamped the in-memory ``version`` down to
#: PLAN_VERSION, which no longer tells the truth about the file.  Never
#: serialized: the write path strips it and refuses the write (the state
#: layer's ``_forward_incompatible``, same contract, same name shape).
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
        return Path(PLAN_FILE)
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
        # The FILE is from the future; normalisation must not make the write
        # path forget that.  Without this marker ``save_plan`` would persist
        # the downgraded document as a current-version plan, the warning above
        # would have fired once at load and never again, and every later run
        # would treat the file as one this version fully understands.  The
        # state layer made the same call with ``_forward_incompatible``.
        forward_incompatible = True
        _stderr_best_effort(
            f"  Warning: Plan file version {version} is newer than supported "
            f"({PLAN_VERSION}). Some features may not work correctly."
        )
        _log_best_effort(
            logging.WARNING,
            f"Plan file version {version} > supported {PLAN_VERSION}.",
        )

    # Container repairs run first and report what they discard: a replaced
    # ``queue_order`` or ``clusters`` is data loss, and the state layer's
    # precedent is quarantine + warning rather than silent acceptance.
    # ``ensure_plan_defaults`` runs the same normalizer idempotently inside
    # the version ladder, so a repair recorded here is not recorded twice.
    report = ensure_container_types(data)
    normalize_cluster_defaults(data, report=report)
    ensure_plan_defaults(data)
    migrate_legacy_phase(data)
    validate_plan(data)
    if report.changed():
        quarantine = _quarantine_copy(plan_path)
        _report_plan_repair(report, plan_path, quarantine)
    if forward_incompatible:
        # Runtime-only marker carrying the version the FILE declared; stripped
        # again by the write path.  Normalisation has already stamped
        # ``version`` down to PLAN_VERSION, so the document in memory no
        # longer tells the truth about the file it came from — the marker is
        # the only place the declared version survives.
        cast(PlanModel, data)[_FORWARD_INCOMPATIBLE_KEY] = version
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
    # The classifier already rejected non-string and blank entries; keep the
    # user's order while collapsing duplicates.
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
        # Verbatim, mirroring ``protection_state_from_meta``: a usable list
        # re-classifies usable (an explicit ``[]`` is the deliberate "protect
        # nothing" that heals a stale marker); an unusable one re-classifies
        # corrupt, so the gate stays shut. A dict meta WITHOUT the key falls
        # through — the top-level marker may still be what makes it corrupt.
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
        # The whole meta section was unrecoverable: the top-level marker is
        # what keeps the gate closed across the triage flows that rebuild the
        # meta wholesale (see ``triage.protection.protection_state``).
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
        plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: ids}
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
        backup = plan_path.with_suffix(".json.bak")
        backup_payload: dict[str, Any] | None = None
        if backup.exists():
            try:
                backup_payload = _read_plan_payload(backup)
                plan = _load_validated_plan(backup, backup_payload)
                _stderr_best_effort(
                    f"  Warning: Plan file load degraded ({exc}); recovered from backup."
                )
                _log_best_effort(
                    logging.WARNING,
                    f"Plan file load degraded for {plan_path} ({exc});"
                    f" recovered from backup {backup}.",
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
                    f" {exc} / {backup_exc}",
                )

        # The backup is one write stale, so when both files are unusable its
        # own record is the authoritative one for the file it came from.
        salvage_payload: dict[str, Any] | None
        if backup_payload is not None:
            salvage_payload, salvage_source = backup_payload, backup
        else:
            salvage_payload, salvage_source = payload, plan_path
        # This is the one path whose job is "the plan is broken, keep going":
        # if salvage ever raises, ``resolve_plan_load_status`` raises, and
        # every command that touches a plan dies on a corrupt file. The
        # classifier is total today; the guard is what keeps a later edit
        # from turning a bad plan into an unusable tool.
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
            # The record was unusable rather than absent, and it was carried
            # into the fresh plan: say so, or the user reads "starting fresh"
            # as "your protection is gone" and never re-declares it.
            note = (
                " The protection record was unreadable and has been kept as-is:"
                " triage stays blocked until it is re-declared under"
                f' "{PROTECTED_REVIEW_ISSUE_IDS_KEY}" in plan.json.'
            )
        _stderr_best_effort(
            f"  Warning: Plan file load degraded ({exc}); starting fresh.{note}"
        )
        _log_best_effort(
            logging.WARNING,
            f"Plan file load degraded for {plan_path} ({exc}); starting fresh.{note}",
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
    user's only evidence of it.  Repeated observations of the same bytes reuse
    the first archive, which is the shared quarantine core's job
    (:func:`file_paths.quarantine_copy`) -- the same primitive the state and
    config layers use, so one glob finds every archive the tool has kept.  This
    layer keeps only its error contract: a failed preservation is logged and
    reported as ``None``, never raised, because the caller is mid-load.
    """
    try:
        target = quarantine_copy(plan_path)
    except OSError as exc:
        _log_best_effort(
            logging.ERROR,
            f"Could not preserve a copy of corrupt plan {plan_path}: {exc}",
        )
        return None
    _log_best_effort(logging.WARNING, f"Preserved corrupt plan at {target}")
    return target


def _parses_as_plan_document(data: bytes) -> bool:
    """True when ``data`` is a JSON object, the root a plan file must have.

    Mirrors ``_state.persistence._parses_as_state_document``: the two layers
    cannot share the predicate, because ``_state.persistence`` imports
    ``plan_state`` (which re-exports this module), so importing back would close
    an import cycle. Both guards must agree on what counts as promotable.
    """
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(parsed, dict)

def _atomic_backup(plan_path: Path, backup: Path) -> bool:
    """Write the plan backup via temp+fsync+rename; return whether it was written.

    ``shutil.copy2`` truncated the destination first, so a crash mid-copy left a
    truncated file where the last good plan used to be. The backup is the
    recovery path for the primary file; it must be at least as atomic as the
    primary.

    Returns ``False`` without touching ``backup`` when the primary does not
    parse: promoting a corrupt document would overwrite the only good copy,
    which is exactly the state a recovery is trying to escape.

    ``atomic_write_bytes`` supplies the temp file (unique per writer) and the
    rename; that primitive's docstring records why a fixed temp name was unsafe.

    ``OSError`` propagates: a rotation that failed mid-flight (unreadable
    primary, backup that cannot be replaced — a directory occupying the name,
    permissions, disk full) must abort the surrounding save. Only the
    unparseable-primary case below is a deliberate refusal. Fail-closed is
    decided once, in :func:`_take_backup_once`.
    """
    data = plan_path.read_bytes()
    if not _parses_as_plan_document(data):
        return False
    atomic_write_bytes(backup, data)
    return True


def _backup_is_current(plan_path: Path, backup: Path) -> bool:
    try:
        if backup.stat().st_size != plan_path.stat().st_size:
            return False
        return backup.read_bytes() == plan_path.read_bytes()
    except OSError:
        return False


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
    backup = plan_path.with_suffix(".json.bak")
    if _backup_is_current(plan_path, backup):
        return False
    promoted = _atomic_backup(plan_path, backup)
    if not promoted:
        # The primary is unparseable. Copying it would destroy the backup that
        # recovery just loaded from, so preserve it instead and leave the
        # backup alone.
        _quarantine_copy(plan_path)
        logger.warning(
            "Refusing to rotate plan backup %s: %s is not a parseable plan document",
            backup,
            plan_path,
        )
        return False
    return True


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
    if plan.get(_FORWARD_INCOMPATIBLE_KEY):
        declared = plan[_FORWARD_INCOMPATIBLE_KEY]
        raise ValueError(
            f"Refusing to save plan written by a newer amussis version "
            f"(file declared version {declared}, supported {PLAN_VERSION}). "
            "Upgrade the tool, or delete the plan file to start fresh."
        )
    ensure_plan_defaults(plan)
    plan["updated"] = utc_now()
    validate_plan(plan)

    plan_path = path or _default_plan_file()

    content = _serialized_plan_bytes(plan)

    if rotate_backup and plan_path.exists():
        _take_backup_once(plan_path)

    try:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        safe_write_text(plan_path, content, durable=True)
    except OSError as ex:
        # ``print`` is the user-facing channel and must not depend on the log
        # level; ``logger.error`` carries the path and survives --quiet.
        # The directory creation belongs here too: a save that cannot create
        # its own directory is the same user-facing failure as one that cannot
        # write the file, and a caller that suppresses ``emit_warning`` for
        # ``OSError`` (plan_reconcile) would otherwise report nothing.
        logger.error("Failed to write plan to %s: %s", plan_path, ex)
        print(f"  Warning: Could not save plan: {ex}", file=sys.stderr)
        raise


#: Key that identifies a document as a plan payload. A mutator returning a
#: ``dict`` without it is almost certainly returning something else.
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
