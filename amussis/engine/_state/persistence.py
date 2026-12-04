"""State persistence and migration routines."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any, TypeVar, cast

from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    JSON_PARSE_EXCEPTIONS,
    PLAN_LOAD_EXCEPTIONS,
)

__all__ = [
    "is_addressable_state_path",
    "is_in_state_dir",
    "is_state_artifact_name",
    "load_state",
    "mutate_state",
    "mutate_state_and_plan",
    "resolve_state_path",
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
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    RepairReport,
    StateModel,
    empty_state,
    ensure_state_defaults,
    get_state_file,
    json_default,
    migrate_state_version,
    normalize_and_repair,
    scan_source,
    validate_state_invariants,
    work_items_of,
)

logger = logging.getLogger(__name__)

_QUARANTINE_MESSAGES = QuarantineMessages(
    failure="Could not preserve a pre-repair copy of {path}: {exc}",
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


from amussis.engine._state import _recompute_stats

T = TypeVar("T")


def _default_state_file() -> Path:
    """Resolve the default state path, honoring runtime context overrides.

    If tests monkeypatch ``STATE_FILE`` in this module, use that override.
    """
    if STATE_FILE is not _STATE_FILE_SENTINEL:
        return Path(STATE_FILE)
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


_STATE_DIR_NAME = ".amussis"


def is_state_artifact_name(name: str) -> bool:
    """Whether *name* is one of the state file names this tool writes.

    The tool writes ``state.json`` and the per-language ``state-<lang>.json``
    (``engine._state.schema.get_state_file`` and the language helpers).

    A name is one conjunct, never a licence on its own.  It says nothing about
    who wrote the bytes, so it neither licenses moving a file out of the way
    (:func:`_is_tool_owned_state_file`) nor licensing writing one in place
    (:func:`is_addressable_state_path`, the gate behind ``--state``).  Both
    tests pair it with :func:`is_in_state_dir`.
    """
    return name == "state.json" or (
        name.startswith("state-") and name.endswith(".json")
    )


def resolve_state_path(path: Path | str) -> Path | None:
    """Resolve a possibly missing state path, or ``None`` when it cannot resolve.

    Python 3.13+ returns a partially resolved path for a symlink loop in
    non-strict mode instead of raising.  A strict pass therefore validates the
    resolved spelling; ``FileNotFoundError`` still returns that spelling
    because a state file (and even its ``.amussis`` parent) is allowed not
    to exist yet.
    """
    candidate = Path(path)
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    try:
        resolved.resolve(strict=True)
    except FileNotFoundError:
        return resolved
    except (OSError, RuntimeError):
        return None
    return resolved


def _state_dir_for_resolved(resolved: Path) -> Path | None:
    """Return the nearest ``.amussis`` ancestor of an already-resolved path."""
    for parent in resolved.parents:
        if parent.name == _STATE_DIR_NAME:
            return parent
    return None


def is_in_state_dir(path: Path | str) -> bool:
    """Whether *path* sits inside some tree's ``.amussis`` state directory.

    The one directory predicate behind both state-path tests.  It is compared
    by name on the *resolved* path, so it never builds a state directory and
    never trusts a link: ``/tmp/link/state.json`` whose target is
    ``/home/me/state.json`` is judged by the target.

    An unresolvable path (a symlink loop, an unreadable ancestor) is *not* in a
    state directory -- the property cannot be proven, and both callers treat
    "not proven" as "not ours to touch".
    """
    resolved = resolve_state_path(path)
    return resolved is not None and _state_dir_for_resolved(resolved) is not None


def state_dir_anchor(path: Path | str) -> Path | None:
    """Return the project root whose ``.amussis`` addresses *path*.

    This is the anchor-returning form of :func:`is_addressable_state_path`:
    both conjuncts (a state-artifact name and a ``.amussis`` ancestor) are
    judged once on the resolved path.  ``None`` means the path is not provably
    a state artifact -- including when resolution itself fails -- never merely
    that the file does not exist yet.
    """
    resolved = resolve_state_path(path)
    if resolved is None or not is_state_artifact_name(resolved.name):
        return None
    state_dir = _state_dir_for_resolved(resolved)
    if state_dir is None:
        return None
    return state_dir.parent


def is_addressable_state_path(path: Path | str) -> bool:
    """Whether a ``--state`` flag may name *path* at all.

    Addressing and ownership are the same question -- "could this tool have
    written this file?" -- asked at two moments: before opening it, and before
    moving it aside.  So the addressing test is the ownership test's directory
    conjunct plus the name conjunct, and nothing else:

    * the name has to be one the tool writes (:func:`is_state_artifact_name`);
    * the file has to sit in a ``.amussis`` directory
      (:func:`is_in_state_dir`), which is what makes it addressable as *some*
      project's state -- ``cli._project_root_from_state_path`` re-anchors the
      active project to that directory's parent, so config, plan and history
      stay beside the state they belong to.

    Existence is deliberately not required: ``scan --state
    <other>/.amussis/state.json`` names a file the scan is about to create.

    A state-shaped name anywhere else -- ``/tmp/state.json``,
    ``~/state.json`` -- is somebody else's file that happens to be named like
    ours.  Accepting it opens a write door: the file is loaded, repaired, and
    OVERWRITTEN IN PLACE by the next save, truncating bytes this tool did not
    create.  That is the same loss the quarantine rename gate exists to
    prevent, one step earlier.

    Both conjuncts are judged on the *resolved* path, because a write follows
    the link.  Judging the name on the spelling and the directory on the target
    -- the split this replaced -- let ``<tree>/.amussis/state.json`` be a
    symlink to ``<tree>/.amussis/config.json``: the name looked like state,
    the target sat in a state directory, and the save truncated the config
    file.  A link is now judged by where it lands, the same rule
    :func:`_is_tool_owned_state_file` applies to a rename, so the two tests
    cannot drift apart again.
    """
    return state_dir_anchor(path) is not None


def _is_tool_owned_state_file(state_path: Path) -> bool:
    """Whether this tool wrote *state_path*, and may therefore move it aside.

    Only a file inside the tool's own ``.amussis`` directory counts: that
    directory is the sole place the state writers create paths, so anything in
    it is ours to move, and anything outside it is somebody else's file
    whatever it is named.

    A name is not evidence of ownership.  ``/tmp/state-foo.json`` is
    indistinguishable from a real state file by name alone, and renaming it
    away is the data loss this gate exists to prevent -- so a state-shaped name
    outside the state directory is preserved by :func:`_quarantine_copy`
    instead: the bytes are kept, and the file stays where its owner left it.
    The legacy flat layout (a ``state.json`` directly at a project root, see
    ``cli.py``'s ``_project_root_from_state_path``) is copy-only on the same
    rule, and that costs no evidence: the copy holds the corrupt bytes either
    way, and the next save overwrites a file that parses as empty state
    regardless of where the old bytes sit.

    The check is on the *resolved* path, so a symlink planted at a state path
    is judged by what it points at: a link to ``/etc/passwd`` is not the
    tool's state file, and moving the link aside would still take a file the
    user made out of the way at the other end.  The directory conjunct is the
    same one the addressing test uses (:func:`is_addressable_state_path`), so
    the two agree: a nominal name alone never licenses a touch of the file.
    """
    if state_path.is_symlink():
        return False
    try:
        resolved = state_path.resolve()
    except (OSError, RuntimeError):
        return False
    if not resolved.is_file():
        return False
    return is_in_state_dir(resolved)


def _quarantine_copy(state_path: Path) -> Path | None:
    """Copy the *pre-repair* file aside, leaving the original in place.

    Copy, not rename: a repair that drops a record must not also remove the
    user's only evidence of it.  It is also the fallback for a file the tool
    does not own -- the bytes are preserved, the file stays where it is.

    The name, the no-follow write and the byte-identical reuse are the shared
    quarantine core's job, so one glob finds every archive the tool has kept.
    What stays here is this layer's error contract: a preservation that fails is
    logged and reported as ``None``, never raised, because the caller is
    mid-repair and has to hand back a usable document either way.  The WARNING
    is logged on every preservation, including a reuse of an identical archive —
    the caller reports the repair to stderr each time it happens, so the log
    line stays in step with what the user sees.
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
            f"Failed to quarantine corrupted state file {state_path}: {exc}",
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
        fresh = cast(StateModel, empty_state())
        fresh["_forward_incompatible"] = True  # type: ignore[typeddict-unknown-key]
        return fresh
    state = cast(StateModel, data)
    state["_forward_incompatible"] = True  # type: ignore[typeddict-unknown-key]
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
            return cast(StateModel, _normalize_loaded_state(empty_state()))
        return state
    plan = plan_status.plan
    if plan is None:
        if scan_source(state) == "plan_reconstruction":
            return cast(StateModel, _normalize_loaded_state(empty_state()))
        return state
    if has_saved_plan_without_scan(state, plan):
        reconstructed = reconstruct_state_from_saved_plan(empty_state(), plan)
        return cast(StateModel, _normalize_loaded_state(reconstructed))
    if scan_source(state) == "plan_reconstruction":
        return cast(StateModel, _normalize_loaded_state(empty_state()))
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


def load_state(path: Path | None = None) -> StateModel:
    """Load state from disk, repairing what can be repaired.

    Corruption is no longer a total loss. The order is:

    1. parse (JSON / unicode / IO errors still fall back to the backup, and the
       corrupt primary is preserved under a quarantine name so the next write
       cannot be the last place it existed)
    2. a newer-than-supported version loads read-only instead of being
       silently downgraded and then written back
    3. default, migrate, repair, validate — a document that only needs repair
       is repaired and reported, with a pre-repair copy preserved
    4. only a document that cannot be parsed at all yields ``empty_state()``,
       and the original is quarantined rather than overwritten
    """
    state_path = path or _default_state_file()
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
        normalized_backup: StateModel | None = None
        if backup.exists():
            _log_best_effort(
                logging.WARNING,
                f"Primary state load failed for {state_path};"
                f" attempting backup {backup}: {ex}",
            )
            try:
                backup_data = _load_json(backup)
                if _declared_version(backup_data) > CURRENT_VERSION:
                    normalized_backup = _load_forward_incompatible(
                        backup_data, backup
                    )
                else:
                    normalized_backup = _normalize_loaded_state(
                        backup_data, source_file=backup
                    )
            except (
                *JSON_PARSE_EXCEPTIONS,
                TypeError,
                AttributeError,
            ) as backup_ex:
                _log_best_effort(
                    logging.WARNING,
                    f"Backup state load failed from {backup} after corruption"
                    f" in {state_path}: {backup_ex}",
                )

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
                f"  ⚠ State file corrupted ({ex}), loaded from backup{preserved}."
            )
            return _reconstruct_from_saved_plan_if_available(
                state_path,
                normalized_backup,
            )

        _log_best_effort(
            logging.ERROR,
            f"State file load failed for {state_path} and backup recovery was"
            f" unavailable. Falling back to empty state: {ex}",
        )
        _stderr_best_effort(f"  ⚠ State file corrupted ({ex}). Starting fresh.")
        quarantine = _quarantine_rename(state_path)
        if quarantine is None:
            preserved = _quarantine_copy(state_path)
            _log_best_effort(
                logging.ERROR,
                f"Corrupted state file retained at original path: {state_path}"
                + (f"; bytes preserved at {preserved}" if preserved else ""),
            )
            _stderr_best_effort(
                "  ⚠ Corrupted state file left at its original path"
                + (f"; a copy of its bytes is at {preserved}" if preserved else "")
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
    except (ValueError, TypeError, AttributeError) as normalize_ex:
        _log_best_effort(
            logging.ERROR,
            f"State invariants invalid for {state_path}; quarantining and"
            f" starting fresh: {normalize_ex}",
        )
        _stderr_best_effort(
            f"  ⚠ State invariants invalid ({normalize_ex}). Starting fresh."
        )
        quarantine = _quarantine_copy(state_path)
        if quarantine is None:
            _quarantine_rename(state_path)
        return _reconstruct_from_saved_plan_if_available(state_path, empty_state())


def _coerce_integrity_target(value: object) -> float | None:
    if not is_numeric(value):
        return None
    return max(0.0, min(100.0, float(value)))


def _resolve_integrity_target(
    state: StateModel,
    explicit_target: float | None,
) -> float | None:
    target = _coerce_integrity_target(explicit_target)
    if target is not None:
        return target

    integrity = state.get("subjective_integrity")
    if not isinstance(integrity, dict):
        return None
    return _coerce_integrity_target(integrity.get("target_score"))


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
    except (
        *JSON_PARSE_EXCEPTIONS,
        TypeError,
        AttributeError,
        KeyError,
    ):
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
) -> str:
    """Recompute stats/score, validate, and return the exact bytes to write.

    Split out of :func:`save_state` so the door can compare the payload with
    what is already on disk before paying for a write (and for a backup
    rotation) — see :func:`mutate_state`.
    """
    _refuse_forward_incompatible_state(state, state_path)

    ensure_state_defaults(state)
    migrate_state_version(state)
    _recompute_stats(
        state,
        scan_path=state.get("scan_path"),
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


def _write_state_file(state_path: Path, content: str, *, rotate_backup: bool) -> None:
    """Write already-serialized state bytes atomically, rotating the backup first.

    A rotation ``OSError`` propagates from :func:`_take_backup_once` before the
    primary write starts: a save that cannot leave a good ``state.json.bak``
    behind must not replace the primary either. It goes through the same
    warning, logged error and re-raise as a failed primary write -- the
    rotation read is exactly where an unreadable primary surfaces, and a raw
    traceback there told the user nothing.
    """
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        if rotate_backup and state_path.exists():
            _take_backup_once(state_path)
        safe_write_text(state_path, content, durable=True)
    except OSError as ex:
        logger.error("Failed to write state to %s: %s", state_path, ex)
        print(f"  Warning: Could not save state: {ex}", file=sys.stderr)
        raise


def _content_is_on_disk(state_path: Path, content: str) -> bool:
    """True when ``content`` is already exactly what the file holds.

    ``safe_write_text`` writes through a text handle, so on Windows the file
    carries CRLF while ``content`` has LF. ``read_text`` opens in universal-newline
    mode and normalizes both back to LF, which is what makes this comparable.
    """
    try:
        return state_path.read_text(encoding="utf-8") == content
    except (OSError, UnicodeDecodeError):
        return False


def save_state(
    state: StateModel,
    path: Path | None = None,
    *,
    subjective_integrity_target: float | None = None,
    rotate_backup: bool = True,
) -> None:
    """Recompute stats/score and save to disk atomically.

    ``rotate_backup=False`` skips refreshing ``state.json.bak``. Use it for the
    second and later writes of one logical transaction so the backup keeps the
    state the transaction started from.

    This is the raw write: it always writes. Callers that loaded the document
    themselves should use :func:`mutate_state`, which additionally holds the
    lock, reloads from disk, and skips a write that would change nothing.
    """
    state_path = path or _default_state_file()
    content = _serialize_state(
        state,
        state_path,
        subjective_integrity_target=subjective_integrity_target,
    )
    _write_state_file(state_path, content, rotate_backup=rotate_backup)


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
) -> T:
    """Lock, load, mutate, save, unlock — the only safe read-modify-write door.

    Callers that touch state on disk must go through this instead of
    ``load_state`` + ``save_state``, which loses any concurrent writer's update
    between the two calls. The function returns whatever ``fn`` returns.

    ``fn`` may mutate the loaded document in place or return a rebuilt one; see
    :func:`_adopt_mutator_result` for the contract.

    A mutation that leaves the document byte-identical to what is already on
    disk does not write at all. The write would be a no-op, and it would rotate
    ``state.json.bak`` off the copy worth keeping.
    """
    state_path = path or _default_state_file()
    with _file_lock(state_path.with_suffix(".json.lock"), timeout=timeout):
        state = load_state(state_path)
        _refuse_forward_incompatible_state(state, state_path)
        result = fn(state)
        document = _adopt_mutator_result(state, result)
        content = _serialize_state(
            document,
            state_path,
            subjective_integrity_target=subjective_integrity_target,
        )
        if not _content_is_on_disk(state_path, content):
            _write_state_file(state_path, content, rotate_backup=rotate_backup)
        return result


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
    """
    effective_state_path = state_path or _default_state_file()
    effective_plan_path = plan_path or plan_path_for_state(effective_state_path)
    with _file_lock(effective_state_path.with_suffix(".json.lock"), timeout=timeout):
        with plan_file_lock(effective_plan_path, timeout=timeout):
            state = load_state(effective_state_path)
            plan = load_plan_state(effective_plan_path)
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
                )
                save_plan_state(plan, effective_plan_path)
            except (OSError, ValueError, TypeError, KeyError):
                failed = _restore_snapshots(snapshots)
                if failed:
                    logger.error(
                        "State/plan transaction failed and rollback could not "
                        "restore: %s",
                        ", ".join(failed),
                    )
                raise
            return result

