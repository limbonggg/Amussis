"""I/O and transactional persistence helpers for plan override commands."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from amussis.base.exception_sets import CommandError, LockTimeoutError
from amussis.engine.plan_state import PlanModel
from amussis.state_io import mutate_state_and_plan
from amussis.engine.plan_state import plan_path_for_state
from amussis.state_io import StateModel, get_state_file

T = TypeVar("T")


def _resolve_state_file(path: Path | None) -> Path:
    return path if path is not None else get_state_file()


def _plan_file_for_state(state_file: Path | None) -> Path | None:
    if state_file is None:
        return None
    return plan_path_for_state(state_file)


def plan_state_transaction(
    fn: Callable[[StateModel, PlanModel], T],
    *,
    state_path: Path | None = None,
    plan_path: Path | None = None,
) -> T:
    """Run ``fn(state, plan)`` with both files locked, then save both or neither.

    Replaces the unlocked ``load_state`` + ``load_plan`` + ``save_state`` +
    ``save_plan`` sequence these commands used: two overrides running at once
    each loaded the same document, and the second save silently dropped the
    first one's change. ``mutate_state_and_plan`` owns the locks, the write
    order and the rollback; this wrapper adds the CLI error boundary.

    ``fn`` must not call another write door (``mutate_state``, ``mutate_plan``):
    neither lock is reentrant.
    """
    effective_state_path = _resolve_state_file(state_path)
    effective_plan_path = plan_path or plan_path_for_state(effective_state_path)
    try:
        return mutate_state_and_plan(
            fn,
            effective_state_path,
            plan_path=effective_plan_path,
        )
    except LockTimeoutError:
        # Exit 3 (blocked), not this wrapper's generic failure: the lock
        # error is an ``OSError`` subclass, so name it first (C2).
        raise
    except OSError as exc:
        raise CommandError(f"could not save plan/state transaction: {exc}") from exc


__all__ = [
    "_plan_file_for_state",
    "plan_state_transaction",
]
