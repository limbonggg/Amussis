"""Sibling consolidation: fold ``state-*.json`` files into ``state.json``.

On load of the single default document, per-language siblings from the
old partitioned layout merge into it under the state lock — union by
record id (first wins in the merged view), per-language maps and scan
ledgers absorbed, doc-level keys classified by ownership (audit lists
union, user maps fill-missing, score fields fill-missing), history
unioned/sorted/capped — then each merged source rotates to ``.bak``.
A source whose records differ from what is already loaded on any
colliding id (work item or whole per-language entry) does NOT rotate:
the sibling stays on disk with the colliding ids named on stderr, so
no disposition is silently discarded; deep-equal records are not
collisions and rotate normally. The write goes through ``mutate_state``
unlocked — or the paired state+plan door when a pre-v4 sibling re-keys
ids, so live plan refs rewrite in the same transaction. Under a held
lock the merge lands in that transaction's document. Either way the
merged sources only *queue* a rotation: the holding door drains the
queue after its write, while still holding the state lock, so the
rotation can neither precede the durable merged state nor race a
lock-respecting writer. A rotation rechecks the source bytes against
the bytes that were merged: a writer that ignored the lock and updated
the sibling during the transaction leaves different bytes at the path,
and those stay in place for the next load instead of rotating silently
into ``.bak`` (see :func:`_rotate_source` for the residual window that
check cannot close). Mixed sets were previously read by preference
(one file loaded, rest orphaned); consolidation strictly reduces that
silent loss. The merge is pure dict work
(:mod:`amussis.engine._state.sibling_merge`); persistence injects
loader/mutator callbacks to avoid an import cycle.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, cast

from amussis.base.discovery.backup_rotation import backup_path
from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    JSON_PARSE_EXCEPTIONS,
)
from amussis.base.output.fallbacks import stderr_best_effort
from amussis.engine._state.id_migration import pre_v4_id_rename_map
from amussis.engine._state.persistence_paths import is_state_artifact_name
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine._state.sibling_merge import MergeOutcome, merge_sibling_documents
from amussis.engine.contracts.state_types import StateModel

logger = logging.getLogger(__name__)

_SUPPRESS: ContextVar[bool] = ContextVar(
    "state_consolidation_suppress", default=False
)
_HELD_LOCKS: ContextVar[frozenset[str]] = ContextVar(
    "state_consolidation_held_locks", default=frozenset()
)
_PENDING_ROTATIONS: ContextVar[tuple[tuple[Path, str], ...]] = ContextVar(
    "state_consolidation_pending_rotations", default=()
)
_BLOCKED_REPORTED: ContextVar[frozenset[Path]] = ContextVar(
    "state_consolidation_blocked_reported", default=frozenset()
)




def _lock_key(lock_path: Path) -> str:
    try:
        return str(lock_path.resolve())
    except (OSError, RuntimeError):
        return str(lock_path)


@contextmanager
def track_state_lock(lock_path: Path) -> Iterator[None]:
    """Record that this context holds *lock_path*'s state lock.

    ``mutate_state`` stores ``load_state`` under the lock, so consolidation
    on that path merges in memory instead of deadlocking on a nested
    ``mutate_state``. Locks are not reentrant; this set is the proof.

    This is also the abandonment boundary for queued rotations: the
    doors drain only on their success path, so if the transaction
    raises after a held-lock load queued a rotation, the entry would
    strand pre-mark and suppress re-queueing forever in this context.
    Dropping entries queued since lock entry (entries from before it
    belong to an outer transaction and stay) makes the next load retry.
    The blocked-source report marks roll back the same way: they exist
    to deduplicate warnings inside one transaction, so a transaction
    that never completed must not suppress the retry's re-flagging of
    collisions still on disk.
    """
    token = _HELD_LOCKS.set(_HELD_LOCKS.get() | {_lock_key(lock_path)})
    rotation_mark = len(_PENDING_ROTATIONS.get())
    blocked_snapshot = _BLOCKED_REPORTED.get()
    try:
        yield
    except BaseException:
        _drop_pending_rotations_since(rotation_mark)
        _BLOCKED_REPORTED.set(blocked_snapshot)
        raise
    finally:
        _HELD_LOCKS.reset(token)


def _state_lock_held(state_path: Path) -> bool:
    return _lock_key(state_path.with_suffix(".json.lock")) in _HELD_LOCKS.get()


def pending_rotation_mark() -> int:
    """Snapshot the pending-rotation queue length at a transaction's start."""
    return len(_PENDING_ROTATIONS.get())


def has_pending_rotations_since(mark: int) -> bool:
    """True when sources were queued for rotation since *mark*."""
    return len(_PENDING_ROTATIONS.get()) > mark


def drain_pending_rotations(mark: int) -> None:
    """Rotate every source registered since *mark*; drop them from the queue.

    Also the transaction boundary for blocked-source reporting: the next
    transaction re-flags collisions that are still on disk.
    """
    pending = _PENDING_ROTATIONS.get()
    for path, digest in pending[mark:]:
        _rotate_source(path, digest)
    _PENDING_ROTATIONS.set(pending[:mark])
    _BLOCKED_REPORTED.set(frozenset())


#: Cap for one sibling read, mirroring the runtime text-read ceiling
#: (``runtime_state._MAX_READ_BYTES``, 64 MiB): an oversized sibling is
#: skipped (never rotated), never parsed from a partial prefix.
_SIBLING_MAX_BYTES = 64 * 1024 * 1024


def _read_bounded(path: Path) -> bytes | None:
    """Read *path* under the sibling cap; ``None`` when oversized."""
    with path.open("rb") as handle:
        raw = handle.read(_SIBLING_MAX_BYTES + 1)
    return None if len(raw) > _SIBLING_MAX_BYTES else raw


def _source_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _queue_rotations(
    sources: list[tuple[Path, dict[str, Any]]],
    digests: dict[Path, str],
    blocked: dict[Path, Any],
) -> int:
    """Queue rotations for merged (non-blocked) sources; return the count.

    Already-queued paths are skipped: under a held lock the merge runs
    on every load, and only the first queueing reports/rotates.
    """
    pending = _PENDING_ROTATIONS.get()
    pending_paths = {path for path, _digest in pending}
    new_rotations = tuple(
        (path, digests[path])
        for path, _doc in sources
        if path not in pending_paths and path not in blocked
    )
    if new_rotations:
        _PENDING_ROTATIONS.set(pending + new_rotations)
    return len(new_rotations)


def _drop_pending_rotations_since(mark: int) -> None:
    """Discard rotations queued since *mark* (abandoned transaction)."""
    _PENDING_ROTATIONS.set(_PENDING_ROTATIONS.get()[:mark])


def _rotate_source(path: Path, expected_digest: str) -> bool:
    """Move one merged sibling aside to ``<name>.json.bak`` (one rotation).

    Only called from :func:`drain_pending_rotations` (mutate door, after
    its write, still under the lock), so no lock-respecting writer can be
    between the merged read and this rename. The digest recheck covers a
    lock-ignoring writer that swapped the sibling mid-transaction: its
    bytes stay put for the next load instead of rotating unmerged.

    Residual window: a lock-ignoring writer acting between the recheck
    read and the rename can still lose that update to ``.bak`` — advisory
    locks cannot exclude such a writer and no portable atomic
    compare-and-rename exists, so the gap narrows to the rename itself.
    """
    try:
        if path.is_symlink() or not path.exists():
            return False
        if path.resolve().parent.name != ".amussis":
            return False
        try:
            current_raw = _read_bounded(path)
            if current_raw is None:
                logger.warning(
                    "Consolidated state %s exceeds the %s-byte read cap; "
                    "leaving it in place instead of rotating to .bak",
                    path, _SIBLING_MAX_BYTES,
                )
                return False
            current_digest = _source_digest(current_raw)
        except OSError as exc:
            logger.warning(
                "Consolidated state %s could not recheck before "
                "rotation to .bak: %s",
                path,
                exc,
            )
            return False
        if current_digest != expected_digest:
            message = (
                f"  ⚠ Sibling state {path.name} changed since it was "
                "merged; left in place so the update is merged on "
                "the next load."
            )
            stderr_best_effort(message)
            logger.warning("%s", message)
            return False
        path.replace(backup_path(path))
        return True
    except OSError as exc:
        logger.warning(
            "Consolidated state %s could not rotate to .bak: %s", path, exc
        )
        return False


def sibling_state_files(state_path: Path) -> list[Path]:
    """Per-language siblings beside the single doc, sorted for determinism.

    Consolidation triggers only for the canonical ``state.json`` inside an
    ``.amussis`` directory: an explicit ``--state .amussis/state-<lang>.json``
    stays a plain single-file load.
    """
    if state_path.name != "state.json" or state_path.parent.name != ".amussis":
        return []
    return sorted(
        path
        for path in state_path.parent.glob("state-*.json")
        if path.name != state_path.name and is_state_artifact_name(path.name)
    )


def _read_source(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Parse one sibling raw; skip (never rotate) anything unusable.

    Returns the document plus the digest of the exact bytes it was
    parsed from, so a later rotation can prove the path still holds
    the bytes that were merged.
    """
    try:
        raw = _read_bounded(path)
    except OSError:
        logger.warning("Sibling state %s is unreadable; leaving it in place", path)
        return None, ""
    if raw is None:
        logger.warning(
            "Sibling state %s exceeds the %s-byte read cap; leaving it in place",
            path, _SIBLING_MAX_BYTES,
        )
        return None, ""
    try:
        document = json.loads(raw.decode("utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        logger.warning("Sibling state %s is unreadable; leaving it in place", path)
        return None, ""
    digest = _source_digest(raw)
    if not isinstance(document, dict):
        logger.warning("Sibling state %s is not a document; leaving it", path)
        return None, digest
    version = document.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > CURRENT_VERSION:
        logger.warning(
            "Sibling state %s declares version %s > supported %s; leaving it",
            path, version, CURRENT_VERSION,
        )
        return None, digest
    return document, digest


def _report(target_name: str, merged: int, skipped: int) -> None:
    if merged <= 0:
        return
    suffix = f"; {skipped} unreadable sibling(s) left in place" if skipped else ""
    if skipped:
        stderr_best_effort(
            f"  ⚠ Consolidated {merged} sibling state file(s) into {target_name}{suffix}."
        )
    logger.info(
        "Consolidated %s sibling state file(s) into %s%s",
        merged, target_name, suffix,
    )


def _report_blocked(outcome: MergeOutcome) -> None:
    """Name each blocked source and its colliding ids on stderr (once
    per transaction; the next load after the transaction re-flags)."""
    if not outcome.blocked:
        return
    reported = _BLOCKED_REPORTED.get()
    for path, labels in outcome.blocked.items():
        if path in reported:
            continue
        reported = reported | {path}
        _BLOCKED_REPORTED.set(reported)
        message = (
            f"  ⚠ Sibling state {path.name} left in place (not consolidated): "
            f"{len(labels)} differing record(s) collide with state already "
            f"loaded ({', '.join(labels)}). Resolve the duplicate(s), then "
            "remove the sibling file."
        )
        stderr_best_effort(message)
        logger.warning("%s", message)


def _plain_load(
    load_plain: Callable[[Path], StateModel], state_path: Path
) -> StateModel:
    token = _SUPPRESS.set(True)
    try:
        return load_plain(state_path)
    finally:
        _SUPPRESS.reset(token)


def _sibling_rename_map(document: dict[str, Any]) -> dict[str, str]:
    """Changed-id rename map for one raw sibling (pre-v4 only, else empty).

    Computed from the *raw* document: normalization re-keys pre-v4 ids
    in memory, and the paired-plan rewrite needs the old->new pairs the
    sibling migration produces. Only entries that actually change
    count — an absorbed sibling whose ids were already position-free
    needs no plan rewrite.
    """
    rename = pre_v4_id_rename_map(document) or {}
    return {
        old_id: new_id
        for old_id, new_id in rename.items()
        if old_id != new_id
    }


def _prepared_sources(
    siblings: list[Path],
    normalize_source: Callable[[dict[str, Any]], Any] | None,
) -> tuple[
    list[tuple[Path, dict[str, Any]]],
    int,
    dict[Path, dict[str, str]],
    dict[Path, str],
]:
    """Read siblings, optionally normalize each in memory; skip failures.

    ``normalize_source`` drops shape-invalid sources here (left in place
    for a later retry) instead of merging garbage into the target.
    Also returns each prepared source's v3 rename map (changed ids only)
    and the digest of the bytes each prepared source was read from.
    """
    prepared: list[tuple[Path, dict[str, Any]]] = []
    renames: dict[Path, dict[str, str]] = {}
    digests: dict[Path, str] = {}
    skipped = 0
    for path in siblings:
        document, digest = _read_source(path)
        if document is None:
            skipped += 1
            continue
        rename_map = _sibling_rename_map(document)
        if normalize_source is not None:
            try:
                normalized = normalize_source(copy.deepcopy(document))
            except (ValueError, TypeError, AttributeError, KeyError):
                logger.warning(
                    "Sibling state %s failed validation; leaving it in place", path
                )
                skipped += 1
                continue
            if not isinstance(normalized, dict):
                skipped += 1
                continue
            document = normalized
        prepared.append((path, document))
        digests[path] = digest
        if rename_map:
            renames[path] = rename_map
    return prepared, skipped, renames, digests


def consolidate_on_load(
    state_path: Path,
    *,
    load_plain: Callable[[Path], StateModel],
    mutate: Callable[..., Any],
    mutate_paired: Callable[..., Any],
    normalize_source: Callable[[dict[str, Any]], Any] | None = None,
) -> StateModel | None:
    """Consolidate siblings into *state_path*, or ``None`` to load plainly.

    ``None`` when consolidation does not apply (suppressed, no siblings,
    nothing readable, forward-incompatible target). Under a held lock the
    merge folds into the loaded document; otherwise it persists through
    a mutate door. Both branches only queue rotations (blocked sources
    never queue): the holding door drains them after its write, still
    under the state lock — rotation after the durable merged write,
    never before it and never after unlock. When a pre-v4 sibling
    actually re-keys ids and a plan sits beside the target, the
    persisting transaction is the paired state+plan door (state ->
    plan lock order), so live plan refs rewrite in the same transaction
    as the absorption; the mutator itself touches only the state
    document and never calls another write door.
    """
    if _SUPPRESS.get():
        return None
    siblings = sibling_state_files(state_path)
    if not siblings:
        return None
    sources, skipped, renames, digests = _prepared_sources(siblings, normalize_source)
    if not sources:
        return None

    if _state_lock_held(state_path):
        target = _plain_load(load_plain, state_path)
        if target.get("_forward_incompatible"):
            return None
        outcome = merge_sibling_documents(cast(dict[str, Any], target), sources)
        # Merge on every load (consistent view); queue + report once per
        # source. Blocked sources are reported here but never queued:
        # their losing records survive only in the sibling file.
        queued = _queue_rotations(sources, digests, outcome.blocked)
        if queued:
            _report(state_path.name, queued, skipped)
        _report_blocked(outcome)
        return target

    result_box: dict[str, Any] = {"outcome": None, "skipped": 0, "queued": 0}

    def _merge(state: StateModel, _plan: Any = None) -> StateModel:
        # Runs inside the door's lock: queue (never rotate here — the
        # merged write has not happened yet), and the door drains the
        # queue after that write, still under the lock.
        fresh, fresh_skipped, _fresh_renames, fresh_digests = _prepared_sources(
            siblings, normalize_source
        )
        outcome = merge_sibling_documents(cast(dict[str, Any], state), fresh)
        result_box["outcome"] = outcome
        result_box["skipped"] = fresh_skipped
        result_box["queued"] = _queue_rotations(
            fresh, fresh_digests, outcome.blocked
        )
        return state

    # A pre-v4 sibling that re-keys ids rewrites live plan refs; ride the
    # paired door (state -> plan locks) when a plan exists to rewrite.
    plan_path = state_path.parent / "plan.json"
    door = (
        mutate_paired
        if renames and plan_path.exists()
        else mutate
    )
    # The mutate's inner load must stay plain: _merge performs the single
    # merge (and single report) from fresh reads, or the held-lock branch
    # would merge+report first and _merge would count every record again.
    queue_mark = pending_rotation_mark()
    token = _SUPPRESS.set(True)
    try:
        door(_merge, state_path)
    except ForwardIncompatibleWriteRefused:
        _drop_pending_rotations_since(queue_mark)
        return None
    except Exception as exc:  # best-effort on the load path; retry next load
        # The door never drained (its write failed or its mutator
        # raised): drop the queued rotations so a later transaction's
        # mark cannot strand them, and retry the merge on a later load.
        _drop_pending_rotations_since(queue_mark)
        logger.warning("Sibling consolidation for %s deferred: %s", state_path, exc)
        stderr_best_effort(
            f"  ⚠ Sibling state consolidation deferred ({type(exc).__name__}); "
            "per-language state files still on disk will be merged on a later load."
        )
        return None
    finally:
        _SUPPRESS.reset(token)
    _report(state_path.name, int(result_box["queued"]), int(result_box["skipped"]))
    if result_box["outcome"] is not None:
        _report_blocked(cast(MergeOutcome, result_box["outcome"]))
    return _plain_load(load_plain, state_path)
