"""State loading that never writes, for commands that only inspect state.

``load_state`` repairs what it can and preserves what it cannot, and both mean
writing: sibling consolidation, quarantine copies, pre-repair archives. A
command that only inspects state must leave the project byte-identical, so
this loader runs the same normalization without the recovery side effects and
refuses what it cannot read read-only instead of repairing it on disk.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.exception_sets import (
    JSON_PARSE_EXCEPTIONS,
    StateConsolidationRequiredError,
    StateUnreadableError,
)
from amussis.engine._state.persistence_paths import sibling_state_files
from amussis.engine._state.persistence_validation import declared_version
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine.contracts.state_types import StateModel

__all__ = ["load_state_read_only"]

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
