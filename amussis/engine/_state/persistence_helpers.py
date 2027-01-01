"""Helpers for state loading, normalization, and recovery."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.backup_rotation import backup_path
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.engine._state import persistence_io
from amussis.engine._state.persistence_io import load_state_json
from amussis.engine._state.persistence_validation import declared_version as _declared_version
from amussis.engine._state.plan_fold import (
    _fold_legacy_plan,
    _legacy_plan_source,
    _plan_has_content,
)
from amussis.engine._state.rename_map import v4_rename_for
from amussis.engine._state.schema import CURRENT_VERSION, empty_state
from amussis.engine._state.versioning import coerce_declared_version
from amussis.engine.contracts.state_reads import scan_source
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import (
    resolve_plan_load_status,
    rewrite_plan_refs,
)


@dataclass(frozen=True)
class _RecoveryHooks:
    normalize_loaded_state: Callable[..., StateModel]
    reconstruct: Callable[[Path, StateModel], StateModel]
    try_backup: Callable[[Path], StateModel | None]
    quarantine_copy: Callable[[Path], Path | None]
    quarantine_rename: Callable[[Path], Path | None]
    log: Callable[[int, str], None]
    stderr: Callable[[str], None]
    load_forward_incompatible: Callable[[dict[str, Any], Path], StateModel]
    read_only: bool = False


def _has_unreadable_version(data: dict[str, Any]) -> bool:
    return (
        "version" in data
        and coerce_declared_version(data.get("version")) is None
    )


def _fold_loaded_plan(
    data: dict[str, Any],
    source_file: Path,
    *,
    start_version: int,
    had_plan_key: bool,
    read_only: bool,
    version_bad: bool,
) -> None:
    _fold_legacy_plan(
        data,
        source_file,
        start_version,
        had_plan_key=had_plan_key,
        read_only=read_only,
        declared_version_unreadable=version_bad,
    )
    if start_version < 4:
        plan = data.get("plan")
        if isinstance(plan, dict):
            rewrite_plan_refs(plan, v4_rename_for(source_file))


def _should_skip_reconstruction(state: StateModel) -> bool:
    if state.get("_forward_incompatible"):
        return True
    return bool(state.get("work_items")) and scan_source(state) != "plan_reconstruction"


def _has_explicit_plan_key(state: StateModel, state_path: Path) -> bool:
    return bool(state.get("_plan_key_present")) and state_path.exists()


def _plan_needs_saved_plan(plan: object, explicit_empty: bool) -> bool:
    if not isinstance(plan, dict):
        return True
    return not _plan_has_content(plan) and not explicit_empty


def _is_failed_forward_fresh(state: StateModel) -> bool:
    """True only for _load_forward_incompatible's failed-normalize fresh
    return: flagged empty_state at CURRENT_VERSION. A genuine future
    payload keeps its declared future version, so valid forward loads pass."""
    return state.get("_forward_incompatible") is True and (
        state.get("version") == CURRENT_VERSION and not state.get("work_items")
    )


def _load_missing_state(state_path: Path, hooks: _RecoveryHooks) -> StateModel:
    plan_path = _legacy_plan_source(state_path)
    if plan_path.exists():
        hooks.stderr(
            f"  ⚠ State file missing ({state_path.name}); attempting"
            f" recovery from {plan_path.name}."
        )
        status = resolve_plan_load_status(plan_path, read_only=hooks.read_only)
        if status.plan is not None:
            base = empty_state()
            base["plan"] = status.plan
            reconstructed = hooks.reconstruct(state_path, base)
            plan = reconstructed.get("plan")
            if isinstance(plan, dict) and plan.get("_forward_incompatible"):
                reconstructed["_forward_incompatible"] = True
            return reconstructed
    return hooks.reconstruct(state_path, empty_state())


def _log_primary_load_failure(
    state_path: Path, backup: Path, ex: BaseException, hooks: _RecoveryHooks
) -> None:
    if backup.exists():
        hooks.log(
            logging.WARNING,
            f"Primary state load failed for {state_path};"
            f" attempting backup {backup}: {type(ex).__name__}",
        )


def _usable_backup(
    state_path: Path, hooks: _RecoveryHooks
) -> StateModel | None:
    normalized_backup = hooks.try_backup(state_path)
    if normalized_backup is not None and _is_failed_forward_fresh(normalized_backup):
        return None
    return normalized_backup


def _recover_backup_corrupt(
    state_path: Path,
    backup: Path,
    ex: BaseException,
    normalized_backup: StateModel,
    hooks: _RecoveryHooks,
) -> StateModel:
    quarantine = hooks.quarantine_copy(state_path)
    preserved = (
        f"; corrupt copy preserved at {quarantine}" if quarantine is not None else ""
    )
    hooks.log(
        logging.WARNING,
        f"Recovered state from backup {backup} after primary load"
        f" failure at {state_path}",
    )
    hooks.stderr(
        f"  ⚠ State file corrupted ({type(ex).__name__}), loaded from"
        f" backup{preserved}."
    )
    return hooks.reconstruct(state_path, normalized_backup)


def _log_corrupt_fallback(
    state_path: Path, ex: BaseException, hooks: _RecoveryHooks
) -> None:
    hooks.log(
        logging.ERROR,
        f"State file load failed for {state_path} and backup recovery was"
        f" unavailable. Falling back to empty state: {type(ex).__name__}",
    )
    hooks.stderr(
        f"  ⚠ State file corrupted ({type(ex).__name__}). Starting fresh."
    )


def _report_preserved_corrupt_copy(
    state_path: Path, hooks: _RecoveryHooks
) -> None:
    preserved_copy = hooks.quarantine_copy(state_path)
    log_suffix = f"; bytes preserved at {preserved_copy}" if preserved_copy else ""
    stderr_suffix = (
        f"; a copy of its bytes is at {preserved_copy}" if preserved_copy else ""
    )
    hooks.log(
        logging.ERROR,
        f"Corrupted state file retained at original path: {state_path}{log_suffix}",
    )
    hooks.stderr(
        "  ⚠ Corrupted state file left at its original path"
        f"{stderr_suffix}."
    )


def _recover_corrupt_primary(
    state_path: Path, ex: BaseException, hooks: _RecoveryHooks
) -> StateModel:
    backup = backup_path(state_path)
    _log_primary_load_failure(state_path, backup, ex, hooks)
    normalized_backup = _usable_backup(state_path, hooks)
    if normalized_backup is not None:
        return _recover_backup_corrupt(
            state_path, backup, ex, normalized_backup, hooks
        )
    _log_corrupt_fallback(state_path, ex, hooks)
    quarantine = hooks.quarantine_rename(state_path)
    if quarantine is None:
        _report_preserved_corrupt_copy(state_path, hooks)
    return hooks.reconstruct(state_path, empty_state())


def _recover_invalid_backup(
    state_path: Path,
    normalize_ex: BaseException,
    normalized_backup: StateModel,
    hooks: _RecoveryHooks,
) -> StateModel:
    quarantine = hooks.quarantine_copy(state_path)
    preserved = (
        f"; defective copy preserved at {quarantine}"
        if quarantine is not None
        else ""
    )
    hooks.log(
        logging.WARNING,
        f"Recovered state from backup {backup_path(state_path)} after"
        f" invariant failure at {state_path}: {type(normalize_ex).__name__}",
    )
    hooks.stderr(
        f"  ⚠ State invariants invalid ({type(normalize_ex).__name__}),"
        f" loaded from backup{preserved}."
    )
    return hooks.reconstruct(state_path, normalized_backup)


def _salvage_normalized_state(
    state_path: Path, hooks: _RecoveryHooks
) -> StateModel | None:
    try:
        salvaged = hooks.normalize_loaded_state(
            persistence_io._load_state_raw(state_path, load_state_json),
            source_file=state_path,
        )
        return hooks.reconstruct(state_path, salvaged)
    except JSON_PARSE_EXCEPTIONS + (TypeError, AttributeError, KeyError):
        return None


def _log_invalid_fallback(
    state_path: Path, normalize_ex: BaseException, hooks: _RecoveryHooks
) -> None:
    hooks.log(
        logging.ERROR,
        f"State invariants invalid for {state_path}; quarantining and"
        f" starting fresh: {type(normalize_ex).__name__}",
    )
    hooks.stderr(
        f"  ⚠ State invariants invalid ({type(normalize_ex).__name__})."
        " Starting fresh."
    )


def _quarantine_invalid_primary(state_path: Path, hooks: _RecoveryHooks) -> None:
    quarantine = hooks.quarantine_copy(state_path)
    if quarantine is None:
        hooks.quarantine_rename(state_path)


def _recover_invalid_primary(
    state_path: Path, normalize_ex: BaseException, hooks: _RecoveryHooks
) -> StateModel:
    normalized_backup = _usable_backup(state_path, hooks)
    if normalized_backup is not None:
        return _recover_invalid_backup(
            state_path, normalize_ex, normalized_backup, hooks
        )
    salvaged = _salvage_normalized_state(state_path, hooks)
    if salvaged is not None:
        return salvaged
    _log_invalid_fallback(state_path, normalize_ex, hooks)
    _quarantine_invalid_primary(state_path, hooks)
    return hooks.reconstruct(state_path, empty_state())


def _load_parsed_state(
    state_path: Path, data: dict[str, object], hooks: _RecoveryHooks
) -> StateModel:
    if _declared_version(data) > CURRENT_VERSION:
        return hooks.reconstruct(
            state_path,
            hooks.load_forward_incompatible(data, state_path),
        )
    try:
        normalized = hooks.normalize_loaded_state(
            data, source_file=state_path, strict_plan=True
        )
        return hooks.reconstruct(state_path, normalized)
    except (ValueError, TypeError, AttributeError, KeyError) as normalize_ex:
        return _recover_invalid_primary(state_path, normalize_ex, hooks)
