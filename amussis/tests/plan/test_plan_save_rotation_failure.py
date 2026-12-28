"""A failed plan backup rotation must reach the user, like the state door.

``save_plan`` rotated ``plan.json.bak`` before its only ``OSError`` handler --
the same defect ``save_state`` had -- so an unreadable primary or
unreplaceable backup escaped as a raw traceback with no warning. The handler
now covers the rotation path and the save still fails closed.
"""

from __future__ import annotations

import pytest

from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.tests import _persistence_rotation_checks as checks


def test_plan_rotation_failure_warns_and_leaves_the_primary_untouched(
    tmp_path, monkeypatch, capsys
):
    checks.assert_rotation_failure_warns_and_preserves_primary(
        tmp_path,
        monkeypatch,
        capsys,
        save=save_plan,
        empty_model=empty_plan,
        warning="Could not save plan",
    )


def test_plan_directory_creation_failure_warns_and_leaves_the_blocker(
    tmp_path, capsys
):
    checks.assert_directory_creation_failure_warns_and_preserves_blocker(
        tmp_path,
        capsys,
        save=save_plan,
        empty_model=empty_plan,
        warning="Could not save plan",
        file_name="plan.json",
    )
