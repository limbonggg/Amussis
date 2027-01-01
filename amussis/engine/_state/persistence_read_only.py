"""State loading that never writes, for commands that only inspect state.

``load_state`` repairs what it can and preserves what it cannot, and both mean
writing: sibling consolidation, quarantine copies, pre-repair archives. A
command that only inspects state must leave the project byte-identical, so
this loader runs the same normalization without the recovery side effects and
refuses what it cannot read read-only instead of repairing it on disk.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from amussis.base.exception_sets import (
    JSON_PARSE_EXCEPTIONS,
    StateConsolidationRequiredError,
    StateUnreadableError,
)
from amussis.engine._state.persistence_paths import sibling_state_files
from amussis.engine._state.persistence_validation import declared_version
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine.contracts.state_types import StateModel

__all__ = [
    "load_state_preview",
    "load_state_preview_for_mutation",
    "load_state_read_only",
]

_RECOVERY_HINT = (
    "run `amussis scan` (or any command that writes state) to recover it, "
    "then re-run this command"
)


def load_state_read_only(path: Path | None = None) -> StateModel:
    """Return the state ``load_state`` would return, without writing anything.

    Refuses a pending legacy sibling layout and a document that cannot be
    normalized: recovering either rewrites state. A newer-than-supported
    document is loaded the same read-only way ``load_state`` loads it.
    SQLite storage exceptions propagate rather than being treated as JSON
    corruption, so a corrupt or read-only database is never rewritten here.
    """
    # Function-local: the persistence facade owns the load implementation this
    # delegates to, so a module-level import would cycle.
    from amussis.engine._state import persistence, persistence_io

    state_path = path or persistence._default_state_file()
    if sibling_state_files(state_path):
        raise StateConsolidationRequiredError(
            "Legacy per-language state files are pending consolidation into "
            f"{state_path}; run `amussis scan` to consolidate, then re-run "
            "this command."
        )
    if not persistence_io._state_exists(state_path):
        return persistence._reconstruct_from_saved_plan_if_available(
            state_path, persistence.empty_state(), read_only=True
        )
    try:
        data = persistence_io._load_state_raw(
            state_path, persistence_io.load_state_json
        )
    except JSON_PARSE_EXCEPTIONS as exc:
        raise StateUnreadableError(
            f"State file {state_path} cannot be parsed ({type(exc).__name__}); "
            f"{_RECOVERY_HINT}."
        ) from exc
    if declared_version(data) > CURRENT_VERSION:
        return persistence._load_forward_incompatible(data, state_path)
    try:
        normalized = persistence._normalize_loaded_state(
            data, source_file=state_path, strict_plan=True, read_only=True
        )
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise StateUnreadableError(
            f"State file {state_path} fails its invariants "
            f"({type(exc).__name__}); {_RECOVERY_HINT}."
        ) from exc
    return persistence._reconstruct_from_saved_plan_if_available(
        state_path, normalized, read_only=True
    )


def _preview_try_backup(state_path: Path) -> StateModel | None:
    from amussis.base.discovery.backup_rotation import backup_path
    from amussis.engine._state import persistence, persistence_io

    backup = backup_path(state_path)
    if not backup.exists():
        return None
    try:
        backup_data = persistence_io.load_state_json(backup)
        if persistence._declared_version(backup_data) > CURRENT_VERSION:
            return persistence._load_forward_incompatible(backup_data, backup)
        return persistence._normalize_loaded_state(
            backup_data,
            source_file=backup,
            strict_plan=True,
            read_only=True,
        )
    except JSON_PARSE_EXCEPTIONS + (TypeError, AttributeError, KeyError):
        return None


def _preview_plain_state(state_path: Path) -> StateModel:
    from amussis.engine._state import persistence, persistence_io
    from amussis.engine._state.persistence_helpers import (
        _RecoveryHooks,
        _load_missing_state,
        _load_parsed_state,
        _recover_corrupt_primary,
    )
    from amussis.engine._state.persistence_paths import _is_tool_owned_state_file

    primary_renamed = False

    def _normalize(
        data: object,
        *,
        source_file: Path | None = None,
        strict_plan: bool = False,
        **_kwargs: object,
    ) -> StateModel:
        return persistence._normalize_loaded_state(
            data,
            source_file=source_file,
            strict_plan=strict_plan,
            read_only=True,
        )

    def _preview_quarantine_copy(path: Path) -> Path:
        return path.with_name(f"{path.name}.preview-quarantine")

    def _preview_quarantine_rename(path: Path) -> Path | None:
        nonlocal primary_renamed
        if not _is_tool_owned_state_file(path):
            return None
        primary_renamed = True
        return path.with_name(f"{path.name}.preview-quarantine")

    def _preview_reconstruct(path: Path, state: StateModel) -> StateModel:
        effective_path = path
        if primary_renamed and path.exists():
            effective_path = path.with_name(f"{path.name}.preview-absent")
        return persistence._reconstruct_from_saved_plan_if_available(
            effective_path, state, read_only=True
        )

    hooks = _RecoveryHooks(
        normalize_loaded_state=_normalize,
        reconstruct=_preview_reconstruct,
        try_backup=_preview_try_backup,
        quarantine_copy=_preview_quarantine_copy,
        quarantine_rename=_preview_quarantine_rename,
        log=lambda _level, _message: None,
        stderr=lambda _message: None,
        load_forward_incompatible=persistence._load_forward_incompatible,
        read_only=True,
    )
    if not persistence_io._state_exists(state_path):
        return _load_missing_state(state_path, hooks)
    try:
        data = persistence_io._load_state_raw(
            state_path, persistence_io.load_state_json
        )
    except JSON_PARSE_EXCEPTIONS as ex:
        return _recover_corrupt_primary(state_path, ex, hooks)
    return _load_parsed_state(state_path, data, hooks)


def _preview_forward_incompatible(document: Mapping[str, object]) -> bool:
    plan = document.get("plan")
    return bool(
        document.get("_forward_incompatible")
        or (isinstance(plan, dict) and plan.get("_forward_incompatible"))
    )


def _preview_sources(state_path: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Prepare sibling sources in memory, matching the real load path."""
    from amussis.engine._state import persistence, state_consolidation

    siblings = sibling_state_files(state_path)
    if not siblings:
        return []
    sources, _skipped, _digests = state_consolidation._prepared_sources(
        siblings,
        lambda data: persistence._normalize_loaded_state(
            data, strict_plan=True, read_only=True
        ),
    )
    return sources


def _preview_merged_state(
    state_path: Path,
    base: StateModel,
    sources: list[tuple[Path, dict[str, Any]]],
) -> StateModel:
    """Merge prepared siblings into a copy of *base* without queueing."""
    from amussis.engine._state import state_consolidation
    from amussis.engine._state.sibling_merge import merge_sibling_documents

    merged = copy.deepcopy(base)
    merge_sibling_documents(cast(dict[str, Any], merged), sources)
    state_consolidation._rewrite_embedded_plan_refs(merged, state_path)
    return merged


def load_state_preview_for_mutation(path: Path | None = None) -> StateModel:
    """Return exactly what ``load_state`` supplies to a mutator under its lock.

    The held-lock consolidation path returns the merged document before stats
    recomputation, post-merge normalization and saved-plan reconstruction; this
    preview mirrors that path in memory without queueing rotations or writing.
    """
    from amussis.engine._state import persistence

    state_path = path or persistence._default_state_file()
    base = _preview_plain_state(state_path)
    if _preview_forward_incompatible(base):
        return base
    sources = _preview_sources(state_path)
    if not sources:
        return base
    return _preview_merged_state(state_path, base, sources)


def load_state_preview(path: Path | None = None) -> StateModel:
    """Return the loadable state without writing anything.

    Unlike :func:`load_state_read_only`, this previews the recovery and
    sibling-consolidation result in memory: a corrupt primary is recovered
    from its backup, legacy siblings are merged, and a missing state is
    reconstructed from the saved plan.  Every recovery hook that would
    preserve, quarantine, rotate, or report an artifact is a no-op, so a
    caller that later refuses leaves the tree byte-identical.  A prepared
    forward-incompatible sibling marks the merged result the same way the
    real merge does, so callers refuse a write the merge cannot perform.
    """
    from amussis.engine._state import persistence

    state_path = path or persistence._default_state_file()
    base = _preview_plain_state(state_path)
    if _preview_forward_incompatible(base):
        return base
    sources = _preview_sources(state_path)
    if not sources:
        return base
    sources_forward = any(
        _preview_forward_incompatible(document) for _path, document in sources
    )
    try:
        merged = _preview_merged_state(state_path, base, sources)
        if _preview_forward_incompatible(merged):
            # The real merge would hand this document to a write door that
            # refuses it before scoring or serializing. Return the marked
            # merged state so a caller cannot authorize a write the merge
            # would refuse.
            return merged
        # The write door recomputes scores while serializing the merged
        # document; preview must apply the same pipeline in memory so the
        # returned state matches a real consolidated load.
        persistence.recompute_stats(
            merged,
            subjective_integrity_target=persistence._resolve_integrity_target(
                merged, None
            ),
        )
        normalized = persistence._normalize_loaded_state(
            merged,
            source_file=state_path,
            strict_plan=True,
            read_only=True,
        )
        return persistence._reconstruct_from_saved_plan_if_available(
            state_path, normalized, read_only=True
        )
    except Exception:
        # A real consolidation mutation is best-effort on the load path: a
        # failed merge/serialization defers it and the plain base state is
        # returned. Mirror that boundary here without writing anything, but
        # keep the forward marker when a prepared source carried one so the
        # failed preview cannot authorize a write the merge would refuse.
        if sources_forward:
            marked = copy.deepcopy(base)
            marked["_forward_incompatible"] = True
            return marked
        return base
