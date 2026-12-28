"""Atomic plan write door: serialization, save, and locked mutation."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from amussis.base.exception_sets import CommandError, ForwardIncompatibleWriteRefused
from amussis.engine._plan.persistence.backup import _quarantine_copy
from amussis.engine._plan.persistence.document import load_plan, resolve_plan_load_status
from amussis.engine._plan.persistence.document_payload import (
    _is_legacy_plan_file,
    _security_plan_rename,
)
from amussis.engine._plan.persistence.locking import (
    _FORWARD_INCOMPATIBLE_KEY,
    _default_plan_file,
    logger,
    plan_lock,
    unified_document_path,
)
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import (
    PLAN_VERSION,
    empty_plan,
    ensure_plan_defaults,
    validate_plan,
)
from amussis.engine.state_api import json_default

T = TypeVar("T")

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


def _report_plan_write_failure(plan_path: Path, error: OSError) -> None:
    logger.error("Failed to write plan to %s: %s", plan_path, error)
    print(f"  Warning: Could not save plan: {error}", file=sys.stderr)


def _prepare_plan_state(
    plan: PlanModel | dict, plan_path: Path
) -> tuple[dict[str, Any], bool]:
    from amussis.engine.plan_state import rewrite_plan_refs
    from amussis.engine.state_api import (
        empty_state,
        has_sibling_state_files,
        load_state,
        state_document_exists,
        v4_rename_for,
    )

    legacy = plan_path.parent / "plan.json"
    rename = (
        v4_rename_for(plan_path)
        if plan_path.exists() or legacy.exists()
        else None
    )
    has_siblings = has_sibling_state_files(plan_path)
    state = empty_state()
    # Never gate this on plan_path.exists(): with the SQLite backend the JSON
    # document is only a mirror. The state door's existence check knows about
    # the active db; loading only when there is something to load also avoids
    # consolidating a per-language sibling away as a side effect of a plan-only
    # save. A standalone legacy plan file is not a state document.
    if not _is_legacy_plan_file(plan_path) and state_document_exists(plan_path):
        state = load_state(plan_path)
    if rename is not None:
        rewrite_plan_refs(plan, rename)
    security_rename = _security_plan_rename(state)
    if security_rename is not None:
        rewrite_plan_refs(plan, security_rename)
    state["plan"] = cast(PlanModel, plan)
    return state, has_siblings


def _store_plan_state(
    state: dict[str, Any],
    plan_path: Path,
    *,
    rotate_backup: bool,
    stats_fresh: bool,
) -> None:
    from amussis.engine.state_api import save_state

    try:
        save_state(
            state,
            plan_path,
            rotate_backup=rotate_backup,
            stats_fresh=stats_fresh,
        )
    except OSError as ex:
        _report_plan_write_failure(plan_path, ex)
        raise


def save_plan(
    plan: PlanModel | dict,
    path: Path | None = None,
    *,
    rotate_backup: bool = True,
) -> None:
    """Validate and save plan into the unified state document atomically.

    ``rotate_backup=False`` skips refreshing the state backup so a multi-step
    command keeps the pre-transaction backup instead of the intermediate state
    it just wrote.

    A plan loaded from a newer-than-supported version refuses to save: the
    load path normalised it to the current schema, so writing it back would
    downgrade the file and the operator would never see the "newer version"
    warning again.  Upgrade the tool, or delete the file to start fresh —
    the same contract ``save_state`` enforces for state.
    """
    plan_path = unified_document_path(path or _default_plan_file())
    _refuse_forward_incompatible_plan(plan, plan_path)
    ensure_plan_defaults(cast(PlanModel, plan))
    plan["updated"] = utc_now()
    validate_plan(plan)

    try:
        with plan_lock(plan_path):
            from amussis.engine.state_api import (
                drain_pending_rotations,
                pending_rotation_mark,
            )

            rotation_mark = pending_rotation_mark()
            state, has_siblings = _prepare_plan_state(plan, plan_path)
            _store_plan_state(
                state,
                plan_path,
                rotate_backup=rotate_backup,
                stats_fresh=not has_siblings,
            )
            drain_pending_rotations(rotation_mark)
    except CommandError as ex:
        cause = ex.__cause__
        if isinstance(cause, OSError):
            _report_plan_write_failure(plan_path, cause)
            raise cause from ex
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

    Callers that touch plan state on disk must go through this instead of
    ``load_plan`` + ``save_plan``, which loses a concurrent writer's update
    between the two calls. Returns whatever ``fn`` returns.

    ``fn`` may mutate the loaded document in place or return a rebuilt one; see
    :func:`_adopt_plan_mutation` for the contract.

    A plan that cannot be loaded is repaired by overwrite (backup recovery, or a
    fresh start), so the pre-repair bytes are copied aside first — see
    :func:`_quarantine_copy`. The mutator must not call another write door
    (``mutate_plan``/``mutate_state``): the state lock is not reentrant.
    """
    plan_path = unified_document_path(path or _default_plan_file())
    if _is_legacy_plan_file(plan_path):
        with plan_lock(plan_path, timeout=timeout):
            status = resolve_plan_load_status(plan_path)
            if status.degraded:
                _quarantine_copy(plan_path)
            plan = status.plan or empty_plan()
            _refuse_forward_incompatible_plan(plan, plan_path)
            result = fn(plan)
            save_plan(
                _adopt_plan_mutation(plan, result),
                plan_path,
                rotate_backup=rotate_backup,
            )
            return result

    from amussis.engine.state_api import mutate_state

    box: dict[str, Any] = {}

    def _mutate(state: Any) -> None:
        plan = state.get("plan")
        if not isinstance(plan, dict):
            plan = empty_plan()
            state["plan"] = plan
        _refuse_forward_incompatible_plan(plan, plan_path)
        result = fn(plan)
        adopted = _adopt_plan_mutation(plan, result)
        adopted["updated"] = utc_now()
        state["plan"] = adopted
        box["result"] = result

    from amussis.engine.state_api import has_sibling_state_files

    mutate_state(
        _mutate,
        plan_path,
        timeout=timeout,
        rotate_backup=rotate_backup,
        stats_fresh=not has_sibling_state_files(plan_path),
    )
    return cast(T, box["result"])


def plan_path_for_state(state_path: Path) -> Path:
    """Return the unified document path for a state file path."""
    return state_path


def has_living_plan(
    path: Path | None = None, *, read_only: bool = False
) -> bool:
    """Return True if a plan exists and has user intent."""
    plan_path = path or _default_plan_file()
    plan = load_plan(plan_path, read_only=read_only)
    return bool(
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
    )



__all__ = [
    "_PLAN_DOCUMENT_KEY",
    "_adopt_plan_mutation",
    "_refuse_forward_incompatible_plan",
    "_serialized_plan_bytes",
    "has_living_plan",
    "mutate_plan",
    "plan_path_for_state",
    "save_plan",
]
