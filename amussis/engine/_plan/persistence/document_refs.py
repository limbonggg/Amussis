"""Reference-rewrite and fallback helpers for plan document loading."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.engine.contracts.plan_types import PlanModel


def _sibling_state_document(plan_path: Path) -> Path | None:
    """Return the first state artifact beside a legacy plan path."""
    for candidate in sorted(plan_path.parent.glob("state*.json")):
        name = candidate.name
        if name == "state.json" or (
            name.startswith("state-") and name.endswith(".json")
        ):
            if candidate.is_file():
                return candidate
    return None


def _plan_ref_rename(plan_path: Path, state_path: Path | None = None):
    """Return the pre-v4 rename callable for *plan_path*, or ``None``."""
    from amussis.engine.state_api import v4_rename_for

    if state_path is None:
        state_path = (
            plan_path.parent / "state.json"
            if plan_path.name.startswith("plan.json")
            else plan_path
        )
    if not state_path.exists():
        state_path = _sibling_state_document(plan_path)
    if state_path is None or not state_path.exists():
        return None
    return v4_rename_for(state_path)


def _rewrite_pre_v4_plan_refs(
    plan: PlanModel,
    plan_path: Path,
    state_path: Path | None = None,
) -> None:
    """Keep loaded plan refs aligned with a pre-v4 sibling state document."""
    from amussis.engine.plan_state import rewrite_plan_refs

    rename = _plan_ref_rename(plan_path, state_path)
    if rename is not None:
        rewrite_plan_refs(plan, rename)


def _rewrite_raw_members(
    raw_members: dict[str, list[str]] | None,
    plan_path: Path,
    state_path: Path | None = None,
) -> dict[str, list[str]] | None:
    """Apply the same pre-v4 rename to raw cluster memberships."""
    if raw_members is None:
        return None
    rename = _plan_ref_rename(plan_path, state_path)
    if rename is None:
        return raw_members
    return {
        name: [rename(member) for member in members]
        for name, members in raw_members.items()
    }


def _is_forward_state_payload(payload: object) -> bool:
    """True when a unified state payload declares a newer schema."""
    if not isinstance(payload, dict):
        return False
    from amussis.engine.state_api import current_state_version

    version = payload.get("version")
    return (
        isinstance(version, int)
        and not isinstance(version, bool)
        and version > current_state_version()
    )


def _state_path_for_payload(
    plan_path: Path, payload: object
) -> Path | None:
    """Return *plan_path* when the payload is a unified state document."""
    if isinstance(payload, dict) and any(
        key in payload for key in ("plan", "work_items", "issues")
    ):
        return plan_path
    return None


def _legacy_plan_fallback(
    plan_path: Path, state_path: Path | None
) -> Path | None:
    """Return a legacy plan or archive source for *plan_path*, if any."""
    from amussis.engine.state_api import legacy_plan_source

    base = state_path or plan_path
    candidate = legacy_plan_source(base, include_archive=True)
    if candidate != plan_path and candidate.exists():
        return candidate
    legacy = plan_path.parent / "plan.json"
    if legacy != plan_path and legacy.exists():
        return legacy
    return None
