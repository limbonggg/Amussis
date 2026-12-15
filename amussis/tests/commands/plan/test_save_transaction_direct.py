"""Direct tests for the per-file ``.bak`` rotation ledger."""

from __future__ import annotations

from amussis.app.commands.plan.save_transaction import PlanSaveTransaction
from amussis.engine.plan_state import empty_plan, get_plan_file, save_plan


def _plan_with(queue: list[str]) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(queue)
    return plan


def test_rotated_at_tracks_each_file_separately(tmp_path) -> None:
    transaction = PlanSaveTransaction(save_plan)
    custom_file = tmp_path / "plan.json"

    assert transaction.rotated is False
    assert transaction.rotated_at() is False
    assert transaction.rotated_at(custom_file) is False

    save_plan(_plan_with(["a"]), custom_file)
    transaction(_plan_with(["a", "b"]), custom_file)

    assert transaction.rotated is True
    assert transaction.rotated_at(custom_file) is True
    # Writing a different file says nothing about the default plan's backup.
    assert transaction.rotated_at() is False


def test_each_plan_file_rotates_only_on_its_first_save(tmp_path) -> None:
    """One ledger, two files: neither backup may move after its first save."""
    default_file = get_plan_file()
    save_plan(_plan_with(["seed"]))
    default_before = default_file.read_bytes()

    custom_file = tmp_path / "state.json"
    save_plan(_plan_with(["seed"]), custom_file)
    custom_before = custom_file.read_bytes()

    transaction = PlanSaveTransaction(save_plan)
    transaction(_plan_with(["seed", "custom-1"]), custom_file)
    transaction(_plan_with(["seed", "default-1"]))
    transaction(_plan_with(["seed", "custom-1", "custom-2"]), custom_file)
    transaction(_plan_with(["seed", "default-1", "default-2"]))

    assert custom_file.with_suffix(".json.bak").read_bytes() == custom_before
    assert default_file.with_suffix(".json.bak").read_bytes() == default_before
