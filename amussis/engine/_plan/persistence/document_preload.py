"""Pre-load store resolution and redirects for plan document loading.

Split out of :mod:`.document` to keep the facade under the module-size
ratchet and each load-redirect decision small: the facade owns validation and
the degraded-load ladder, this module owns the sibling state and legacy plan
redirects resolved before a plan document is read.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._plan.persistence.document_payload import (
    _extract_plan_payload,
    _plan_payload_has_content,
    _read_plan_payload,
    _reconcile_unified_security_ids,
)
from amussis.engine._plan.persistence.document_refs import _is_forward_state_payload


@dataclass(frozen=True)
class _PreloadDecision:
    """Resolved pre-load redirect for a plan path, or definitive absence."""

    redirect: tuple[Path, Path] | None = None
    absent: bool = False


def _state_document_present(state_path: Path) -> bool:
    """True when *state_path* or its active SQLite companion exists.

    ``state.json`` is only a best-effort mirror under the SQLite backend, so a
    plan load deciding whether there is a document to read must ask the state
    door, never ``state_path.exists()``.
    """
    from amussis.engine.state_api import state_document_exists

    return state_document_exists(state_path)


def _read_unified_payload(state_path: Path) -> dict[str, Any]:
    """Read a unified state payload from whichever store is active.

    A non-JSON legacy plan archive is its own JSON document; the state door
    rejects non-``.json`` paths whenever SQLite is enabled, so it is read
    directly instead. Every state document goes through the same door, which
    prefers the authoritative SQLite store and falls back to JSON: routing a
    JSON-looking file around it let a stale hand-restored mirror outrank the
    database and the next save overwrite the real plan. Storage errors are
    deliberately not caught here: a corrupt, unowned or forward-incompatible
    store must fail closed instead of degrading into an empty plan that the
    next save would write over the database.
    """
    from amussis.engine.state_api import load_state_raw

    if state_path.suffix != ".json":
        return _read_plan_payload(state_path)
    return load_state_raw(state_path)


def _sibling_unified_state(plan_path: Path) -> Path | None:
    """Return the sibling unified state path for a legacy plan path."""
    if plan_path.name != "plan.json":
        return None
    return plan_path.parent / "state.json"


def _unified_plan_ready(unified: Path) -> bool:
    """True when a sibling unified state document carries a winning plan."""
    try:
        unified_payload = _read_unified_payload(unified)
        _reconcile_unified_security_ids(unified_payload)
        unified_plan = _extract_plan_payload(unified_payload)
    except PLAN_LOAD_EXCEPTIONS:
        return False
    return unified_plan is not None and (
        _plan_payload_has_content(unified_plan)
        or not _is_forward_state_payload(unified_payload)
    )


def _unified_redirect_target(plan_path: Path) -> tuple[Path, Path] | None:
    """Redirect a legacy plan path to a ready sibling unified state document."""
    unified = _sibling_unified_state(plan_path)
    if unified is None or unified == plan_path:
        return None
    if not _state_document_present(unified):
        return None
    if not _unified_plan_ready(unified):
        return None
    return unified, unified


def _missing_unified_target(plan_path: Path) -> tuple[Path, Path] | None:
    """Redirect an absent plan path to its existing sibling state document."""
    unified = _sibling_unified_state(plan_path)
    if unified is None:
        return None
    if not _state_document_present(unified):
        return None
    return unified, unified


def _legacy_redirect_target(plan_path: Path) -> tuple[Path, Path] | None:
    """Redirect a missing plan path to a sibling legacy ``plan.json``."""
    legacy = plan_path.parent / "plan.json"
    if legacy == plan_path or not legacy.exists():
        return None
    return legacy, plan_path


def _preload_decision(plan_path: Path) -> _PreloadDecision:
    """Resolve a pre-load redirect or definitive absence for *plan_path*."""
    redirect = _unified_redirect_target(plan_path)
    if redirect is not None:
        return _PreloadDecision(redirect=redirect)
    if plan_path.exists():
        return _PreloadDecision()
    redirect = _missing_unified_target(plan_path)
    if redirect is not None:
        return _PreloadDecision(redirect=redirect)
    if _state_document_present(plan_path):
        return _PreloadDecision()
    redirect = _legacy_redirect_target(plan_path)
    if redirect is not None:
        return _PreloadDecision(redirect=redirect)
    return _PreloadDecision(absent=True)


__all__ = [
    "_PreloadDecision",
    "_legacy_redirect_target",
    "_missing_unified_target",
    "_preload_decision",
    "_read_unified_payload",
    "_state_document_present",
    "_sibling_unified_state",
    "_unified_plan_ready",
    "_unified_redirect_target",
]
