"""Sibling consolidation: fold ``state-*.json`` files into ``state.json``.

On load of the single default document, per-language siblings from the
old partitioned layout merge into it under the state lock — union by
record id (first wins; collisions reported), per-language maps and scan
ledgers absorbed, doc-level keys classified by ownership (audit lists
union, user maps fill-missing, score fields fill-missing), history
unioned/sorted/capped — then each merged source rotates to ``.bak``.
The write goes through ``mutate_state`` unlocked; under a held lock the
merge lands in that transaction's document and rotations drain after
its write. Mixed sets were previously read by preference (one file
loaded, rest orphaned); consolidation strictly reduces that silent
loss. The merge is pure dict work (:func:`merge_sibling_documents`);
persistence injects loader/mutator callbacks to avoid an import cycle.
"""

from __future__ import annotations

import copy
import json
import logging
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, cast

from amussis.base.config.operator import OPERATOR_SCOPE_KEYS
from amussis.base.discovery.backup_rotation import backup_path
from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    JSON_PARSE_EXCEPTIONS,
)
from amussis.base.output.fallbacks import stderr_best_effort
from amussis.engine._state.id_migration import normalize_lang_scan_entry
from amussis.engine._state.persistence_paths import is_state_artifact_name
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine.contracts.state_types import (
    SCAN_METADATA_RESERVED_KEYS,
    StateModel,
)
from amussis.engine.state_lang import resolve_state_lang

logger = logging.getLogger(__name__)

_SUPPRESS: ContextVar[bool] = ContextVar(
    "state_consolidation_suppress", default=False
)
_HELD_LOCKS: ContextVar[frozenset[str]] = ContextVar(
    "state_consolidation_held_locks", default=frozenset()
)
_PENDING_ROTATIONS: ContextVar[tuple[Path, ...]] = ContextVar(
    "state_consolidation_pending_rotations", default=()
)

_PER_LANG_MAP_KEYS = (
    "potentials", "codebase_metrics", "scan_completeness", "lang_capabilities",
    "scan_coverage",
)
# Doc-level keys by ownership: audit lists UNION; user maps fill-missing;
# all else is per-scan analytics recomputed whole-doc at the next scan.
_AUDIT_LIST_KEYS = ("attestation_log", "assessment_import_audit")
_FILL_MISSING_MAP_KEYS = (
    "subjective_assessments", "subjective_integrity", "runner_usage",
    "concern_dismissals", "dimension_contexts", "dimension_scores",
)
# Persisted scores are display state, not per-scan scratch: fill-missing
# (target 0/absent lacks the field; first source carrying it wins).
_SCORE_SCALAR_KEYS = ("overall_score", "objective_score", "strict_score", "verified_strict_score")
_HISTORY_CAP = 20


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
    """
    token = _HELD_LOCKS.set(_HELD_LOCKS.get() | {_lock_key(lock_path)})
    try:
        yield
    finally:
        _HELD_LOCKS.reset(token)


def _state_lock_held(state_path: Path) -> bool:
    return _lock_key(state_path.with_suffix(".json.lock")) in _HELD_LOCKS.get()


def pending_rotation_mark() -> int:
    """Snapshot the pending-rotation queue length at a transaction's start."""
    return len(_PENDING_ROTATIONS.get())


def drain_pending_rotations(mark: int) -> None:
    """Rotate every source registered since *mark*; drop them from the queue."""
    pending = _PENDING_ROTATIONS.get()
    for path in pending[mark:]:
        _rotate_source(path)
    _PENDING_ROTATIONS.set(pending[:mark])


def _rotate_source(path: Path) -> bool:
    """Move one merged sibling aside to ``<name>.json.bak`` (one rotation).

    Only a real file inside a ``.amussis`` directory rotates: a symlink or
    outside path stays put (next load re-merges idempotently).
    """
    try:
        if path.is_symlink() or not path.exists():
            return False
        if path.resolve().parent.name != ".amussis":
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


def _read_source(path: Path) -> dict[str, Any] | None:
    """Parse one sibling raw; skip (never rotate) anything unusable."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        logger.warning("Sibling state %s is unreadable; leaving it in place", path)
        return None
    if not isinstance(document, dict):
        logger.warning("Sibling state %s is not a document; leaving it", path)
        return None
    version = document.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > CURRENT_VERSION:
        logger.warning(
            "Sibling state %s declares version %s > supported %s; leaving it",
            path, version, CURRENT_VERSION,
        )
        return None
    return document


def _filename_lang(path: Path) -> str | None:
    stem = path.stem
    if stem.startswith("state-") and len(stem) > len("state-"):
        return stem[len("state-"):].strip().lower() or None
    return None


def _source_lang(document: dict[str, Any], path: Path) -> str:
    lang = _filename_lang(path) or resolve_state_lang(document)
    if lang is None or lang in SCAN_METADATA_RESERVED_KEYS:
        return "unknown"
    return lang


def _source_entry(document: dict[str, Any], lang: str) -> dict[str, Any] | None:
    """One source's scan ledger as a v5 entry, from either document shape."""
    metadata = document.get("scan_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    raw_entry = metadata.get(lang)
    if isinstance(raw_entry, dict):
        return normalize_lang_scan_entry(raw_entry)
    if any(key in document for key in ("last_scan", "scan_count", "scan_path")) or (
        "last_deferred_scan" in metadata or "deferred_scans_since_boundary" in metadata
    ):
        return normalize_lang_scan_entry(
            {
                "scan_path": document.get("scan_path"),
                "last_scan": document.get("last_scan"),
                "scan_count": document.get("scan_count", 0),
                "deferred_scans_since_boundary": metadata.get(
                    "deferred_scans_since_boundary", 0
                ),
                "last_deferred_scan": metadata.get("last_deferred_scan"),
            }
        )
    return None


def _absorb_source_config(target: dict[str, Any], document: dict[str, Any]) -> None:
    """Union a source's embedded ``config`` into the target, target-first.

    Sources fill missing keys (lists append, dicts recurse); operator-
    scoped keys are dropped with a warning: the repo cannot set operator config.
    """
    source_config = document.get("config")
    if not isinstance(source_config, dict) or not source_config:
        return
    target_config = target.get("config")
    if not isinstance(target_config, dict):
        target_config = target["config"] = {}
    for key, value in source_config.items():
        if key in OPERATOR_SCOPE_KEYS:
            logger.warning(
                "Ignoring operator-scoped key %r in consolidated state "
                "config: set it deliberately with the attested command "
                "if you reviewed it.",
                key,
            )
            continue
        _fill_config_key(target_config, key, value)


def _fill_config_key(target_config: dict[str, Any], key: str, value: Any) -> None:
    if key not in target_config:
        target_config[key] = copy.deepcopy(value)
        return
    if isinstance(value, list) and isinstance(target_config[key], list):
        for item in value:
            if item not in target_config[key]:
                target_config[key].append(copy.deepcopy(item))
        return
    if isinstance(value, dict) and isinstance(target_config[key], dict):
        for nested_key, nested_value in value.items():
            _fill_config_key(target_config[key], nested_key, nested_value)


def merge_sibling_documents(
    target: dict[str, Any], sources: list[tuple[Path, dict[str, Any]]]
) -> int:
    """Merge raw sibling documents into the normalized *target* in place.

    First occurrence wins (target first, then siblings in order): work items
    by id (collisions counted), per-lang maps/ledgers by language, history
    and audit rows identity-deduped, doc-level keys by ownership class.
    """
    items = target.get("work_items")
    if not isinstance(items, dict):
        items = {}
        target["work_items"] = items
    collisions = 0
    for _path, document in sources:
        raw_items = document.get("work_items") or document.get("issues")
        if not isinstance(raw_items, dict):
            continue
        for issue_id, record in raw_items.items():
            if issue_id in items:
                collisions += 1
            else:
                items[issue_id] = record
    target["issues"] = items

    for key in _PER_LANG_MAP_KEYS:
        target_map = target.get(key)
        if not isinstance(target_map, dict):
            target_map = {}
            target[key] = target_map
        for _path, document in sources:
            source_map = document.get(key)
            if isinstance(source_map, dict):
                for lang, value in source_map.items():
                    target_map.setdefault(lang, value)

    for key in _AUDIT_LIST_KEYS:
        audit_rows = target.get(key)
        if not isinstance(audit_rows, list):
            audit_rows = []
        audit_seen = {json.dumps(row, sort_keys=True, default=str) for row in audit_rows}
        for _path, document in sources:
            source_rows = document.get(key)
            if isinstance(source_rows, list):
                for row in source_rows:
                    identity = json.dumps(row, sort_keys=True, default=str)
                    if identity not in audit_seen:
                        audit_seen.add(identity)
                        audit_rows.append(row)
        if audit_rows or key in target:
            target[key] = audit_rows
    # reminder_history counters take the max per key: neither file's
    # cadence state may regress to the staler value.
    for key in (*_FILL_MISSING_MAP_KEYS, "reminder_history"):
        filled = target.get(key)
        if not isinstance(filled, dict):
            filled = {}
        for _path, document in sources:
            source_map = document.get(key)
            if isinstance(source_map, dict):
                for entry_key, value in source_map.items():
                    current = filled.get(entry_key)
                    if key == "reminder_history" and type(current) is int and type(value) is int:
                        filled[entry_key] = max(current, value)
                    else:
                        filled.setdefault(entry_key, value)
        if filled or key in target:
            target[key] = filled
    for key in _SCORE_SCALAR_KEYS:
        if not target.get(key):
            for _path, document in sources:
                value = document.get(key)
                finite = isinstance(value, int) or isinstance(value, float) and math.isfinite(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value and finite:
                    target[key] = value
                    break

    for _path, document in sources:
        _absorb_source_config(target, document)

    metadata = target.get("scan_metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        target["scan_metadata"] = metadata
    for path, document in sources:
        absorbed = False
        source_metadata = document.get("scan_metadata")
        if isinstance(source_metadata, dict):
            for entry_lang, raw_entry in source_metadata.items():
                if entry_lang in SCAN_METADATA_RESERVED_KEYS or not isinstance(
                    raw_entry, dict
                ):
                    continue
                if entry_lang not in metadata:
                    metadata[entry_lang] = normalize_lang_scan_entry(raw_entry)
                    absorbed = True
        if absorbed:
            continue
        lang = _source_lang(document, path)
        if lang in metadata:
            continue
        entry = _source_entry(document, lang)
        if entry is not None:
            metadata[lang] = entry

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    history_sources = [target.get("scan_history")]
    history_sources.extend(document.get("scan_history") for _p, document in sources)
    for history in history_sources:
        if not isinstance(history, list):
            continue
        for row in history:
            if not isinstance(row, dict):
                continue
            identity = json.dumps(row, sort_keys=True, default=str)
            if identity not in seen:
                seen.add(identity)
                rows.append(row)
    rows.sort(
        key=lambda row: (str(row.get("timestamp") or ""), str(row.get("lang") or ""))
    )
    target["scan_history"] = rows[-_HISTORY_CAP:]
    return collisions


def _report(target_name: str, merged: int, collisions: int, skipped: int) -> None:
    if merged <= 0:
        return
    suffix = f"; {skipped} unreadable sibling(s) left in place" if skipped else ""
    if collisions:
        stderr_best_effort(
            f"  ⚠ Consolidated {merged} sibling state file(s) into {target_name}: "
            f"{collisions} collision(s) kept the first record{suffix}."
        )
    logger.info(
        "Consolidated %s sibling state file(s) into %s (%s collision(s)%s)",
        merged, target_name, collisions, suffix,
    )


def _plain_load(
    load_plain: Callable[[Path], StateModel], state_path: Path
) -> StateModel:
    token = _SUPPRESS.set(True)
    try:
        return load_plain(state_path)
    finally:
        _SUPPRESS.reset(token)


def _prepared_sources(
    siblings: list[Path],
    normalize_source: Callable[[dict[str, Any]], Any] | None,
) -> tuple[list[tuple[Path, dict[str, Any]]], int]:
    """Read siblings, optionally normalize each in memory; skip failures.

    ``normalize_source`` drops shape-invalid sources here (left in place
    for a later retry) instead of merging garbage into the target.
    """
    prepared: list[tuple[Path, dict[str, Any]]] = []
    skipped = 0
    for path in siblings:
        document = _read_source(path)
        if document is None:
            skipped += 1
            continue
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
    return prepared, skipped


def consolidate_on_load(
    state_path: Path,
    *,
    load_plain: Callable[[Path], StateModel],
    mutate: Callable[..., Any],
    normalize_source: Callable[[dict[str, Any]], Any] | None = None,
) -> StateModel | None:
    """Consolidate siblings into *state_path*, or ``None`` to load plainly.

    ``None`` when consolidation does not apply (suppressed, no siblings,
    nothing readable, forward-incompatible target). Under a held lock the
    merge folds into the loaded document and rotations queue for the
    holding transaction; otherwise it persists through ``mutate``.
    """
    if _SUPPRESS.get():
        return None
    siblings = sibling_state_files(state_path)
    if not siblings:
        return None
    sources, skipped = _prepared_sources(siblings, normalize_source)
    if not sources:
        return None

    if _state_lock_held(state_path):
        target = _plain_load(load_plain, state_path)
        if target.get("_forward_incompatible"):
            return None
        collisions = merge_sibling_documents(cast(dict[str, Any], target), sources)
        # Merge on every load (consistent view); queue + report once per source.
        pending = _PENDING_ROTATIONS.get()
        new_paths = tuple(path for path, _doc in sources if path not in pending)
        if new_paths:
            _PENDING_ROTATIONS.set(pending + new_paths)
            _report(state_path.name, len(sources), collisions, skipped)
        return target

    merged: list[Path] = []
    outcome: dict[str, int] = {"collisions": 0, "skipped": 0}

    def _merge(state: StateModel) -> StateModel:
        fresh, fresh_skipped = _prepared_sources(siblings, normalize_source)
        outcome["collisions"] = merge_sibling_documents(
            cast(dict[str, Any], state), fresh
        )
        outcome["skipped"] = fresh_skipped
        merged.extend(path for path, _doc in fresh)
        return state

    # The mutate's inner load must stay plain: _merge performs the single
    # merge (and single report) from fresh reads, or the held-lock branch
    # would merge+report first and _merge would count every record again.
    token = _SUPPRESS.set(True)
    try:
        mutate(_merge, state_path)
    except ForwardIncompatibleWriteRefused:
        return None
    except Exception as exc:  # best-effort on the load path; retry next load
        logger.warning("Sibling consolidation for %s deferred: %s", state_path, exc)
        stderr_best_effort(
            f"  ⚠ Sibling state consolidation deferred ({type(exc).__name__}); "
            "per-language state files still on disk will be merged on a later load."
        )
        return None
    finally:
        _SUPPRESS.reset(token)
    for path in merged:
        _rotate_source(path)
    _report(state_path.name, len(merged), outcome["collisions"], outcome["skipped"])
    return _plain_load(load_plain, state_path)
