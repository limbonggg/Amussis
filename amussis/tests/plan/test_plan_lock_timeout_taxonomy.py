"""Every lock door built on the shared primitive gets the same taxonomy.

Design B raises ``LockTimeoutError`` at the shared deadline, so plan-only
doors (``mutate_plan``/``plan_lock``) and the state+plan transaction must
report exit 3 without a per-door wrapper. These assertions execute the
single-funnel claim instead of inferring it from the state door.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_BLOCKED, LockTimeoutError
from amussis.engine._plan.persistence import mutate_plan, plan_lock, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.persistence import mutate_state_and_plan, save_state
from amussis.engine._state.schema import empty_state


def test_plan_only_mutation_reports_lock_contention_as_blocked(tmp_path: Path) -> None:
    plan_path = tmp_path / "plan.json"
    save_plan(empty_plan(), plan_path)

    with plan_lock(plan_path, timeout=5.0):
        with pytest.raises(LockTimeoutError) as excinfo:
            mutate_plan(lambda plan: plan, plan_path, timeout=0.0)

    error = excinfo.value
    assert error.exit_code == EXIT_BLOCKED
    assert error.details == {"lock": "plan", "timeout_seconds": 0.0}
    assert isinstance(error, TimeoutError)


def test_state_and_plan_transaction_reports_plan_contention_as_blocked(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "state.json"
    save_state(empty_state(), state_path)
    plan_path = tmp_path / "state.plan.json"
    save_plan(empty_plan(), plan_path)

    with plan_lock(plan_path, timeout=5.0):
        with pytest.raises(LockTimeoutError) as excinfo:
            mutate_state_and_plan(
                lambda state, plan: None,
                state_path,
                plan_path=plan_path,
                timeout=0.0,
            )

    error = excinfo.value
    assert error.exit_code == EXIT_BLOCKED
    assert error.details == {"lock": "plan", "timeout_seconds": 0.0}
    assert isinstance(error, TimeoutError)
