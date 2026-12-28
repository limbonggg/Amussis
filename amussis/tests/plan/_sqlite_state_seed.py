"""Shared SQLite-only state seeding for plan persistence tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.engine._state.sqlite_store import save_state_sqlite, state_db_path
from amussis.tests._state_fixtures import prepare_state_path


def seed_sqlite_only(state_path: Path, state: dict) -> Path:
    """Persist *state* to ``state.db`` only and return the database path."""
    db_path = state_db_path(state_path)
    save_state_sqlite(db_path, state)
    return db_path


@pytest.fixture(params=[False, True], ids=["auto-detected", "env-sqlite"])
def sqlite_backend_state_path(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Prepared state path for each storage backend mode under test."""
    return prepare_state_path(
        tmp_path, monkeypatch, explicit_backend=bool(request.param)
    )
