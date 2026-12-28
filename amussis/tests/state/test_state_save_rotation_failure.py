"""A failed backup rotation must reach the user, like a failed primary write.

``_write_state_file`` rotated ``state.json.bak`` before its only ``OSError``
handler, so an unreadable primary or unreplaceable backup escaped as a raw
traceback with no warning. The handler now covers the rotation path and the
save still fails closed: the primary is not replaced.
"""

from __future__ import annotations

import pytest

from amussis.engine._state.persistence import save_state
from amussis.engine._state.schema import empty_state
from amussis.tests import _persistence_rotation_checks as checks


def test_state_rotation_failure_warns_and_leaves_the_primary_untouched(
    tmp_path, monkeypatch, capsys
):
    checks.assert_rotation_failure_warns_and_preserves_primary(
        tmp_path,
        monkeypatch,
        capsys,
        save=save_state,
        empty_model=empty_state,
        warning="Could not save state",
    )


def test_state_directory_creation_failure_warns_and_leaves_the_blocker(
    tmp_path, capsys
):
    checks.assert_directory_creation_failure_warns_and_preserves_blocker(
        tmp_path,
        capsys,
        save=save_state,
        empty_model=empty_state,
        warning="Could not save state",
        file_name="state.json",
    )
