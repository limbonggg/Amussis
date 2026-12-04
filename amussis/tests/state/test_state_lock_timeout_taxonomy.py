"""Lock contention must be a taxonomy error, not a raw ``TimeoutError``.

A second command that waits out ``mutate_state``'s 30s lock deadline used to
hand ``cli.main`` a bare ``TimeoutError``. The CLI funnel catches only
``CommandError``, so the user got a traceback instead of the lock-wait message
and exit 3. The taxonomy class keeps ``TimeoutError`` in its MRO so callers
that can degrade (the review-import plan sync) still catch contention.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_BLOCKED, CommandError
from amussis.engine._state.persistence import mutate_state, save_state
from amussis.engine._state.schema import empty_state


def test_state_lock_contention_is_a_blocked_command_error(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    save_state(empty_state(), state_path)

    def _nested(state):
        mutate_state(lambda inner: inner, state_path, timeout=0.0)
        return state

    with pytest.raises(CommandError) as excinfo:
        mutate_state(_nested, state_path, timeout=5.0)

    error = excinfo.value
    assert error.exit_code == EXIT_BLOCKED
    assert error.code == "blocked"
    assert "Could not acquire state lock" in error.message
    assert "Another amussis command may be running" in error.message
    assert error.details == {"lock": "state", "timeout_seconds": 0.0}
    # Degrade-capable callers still catch contention by its own type.
    assert isinstance(error, TimeoutError)
