"""Regression tests for cross-platform state persistence.

These used to drive the ``state_lock`` shim. The shim is gone (it handed the
caller a state object it could save outside the lock, which is the defect the
door exists to remove), so the same coverage now runs against ``mutate_state``:
the platform's lock primitives have to acquire, round-trip, and time out
cleanly.
"""

from __future__ import annotations

import errno
import importlib
from unittest.mock import patch

import pytest


def test_mutate_state_round_trips_on_current_platform(tmp_path):
    persistence_mod = importlib.import_module("amussis.engine._state.persistence")

    state_path = tmp_path / "state.json"

    def _bump(state):
        state["scan_count"] = 3

    persistence_mod.mutate_state(_bump, state_path)

    loaded = persistence_mod.load_state(state_path)
    assert loaded["scan_metadata"]["unknown"]["scan_count"] == 3


def test_mutate_state_times_out_without_bad_file_descriptor(tmp_path):
    persistence_mod = importlib.import_module("amussis.engine._state.persistence")
    state_path = tmp_path / "state.json"

    with patch.object(
        persistence_mod,
        "_acquire_state_lock",
        side_effect=OSError(errno.EACCES, "busy"),
    ):
        with pytest.raises(TimeoutError, match="Could not acquire state lock"):
            persistence_mod.mutate_state(lambda state: state, state_path, timeout=0.0)


def test_state_lock_shim_is_gone():
    """D10: the deprecated shim must not come back through any facade.

    ``state_lock`` yielded a state object the caller could hand to ``save_state``
    outside the lock, so keeping it exported re-creates the unlocked-write hole
    the write doors were introduced to close.
    """
    persistence_mod = importlib.import_module("amussis.engine._state.persistence")
    state_io = importlib.import_module("amussis.state_io")
    state_ops = importlib.import_module("amussis.state_ops")

    assert not hasattr(persistence_mod, "state_lock")
    assert "state_lock" not in persistence_mod.__all__
    assert not hasattr(state_io, "state_lock")
    assert "state_lock" not in state_io.__all__
    assert not hasattr(state_ops, "state_lock")
    assert "state_lock" not in state_ops.__all__
