"""Unified plan storage: legacy fold, archive recovery, and forward refusal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis import state as state_mod
from amussis.base.exception_sets import ForwardIncompatibleWriteRefused
from amussis.engine.plan_state import empty_plan, load_plan, save_plan


def _legacy_plan(queue_order: list[str]) -> dict[str, object]:
    plan = empty_plan()
    plan["queue_order"] = queue_order
    return plan


def test_load_state_folds_legacy_plan_and_archives_it(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    legacy_path = state_dir / "plan.json"
    state = state_mod.empty_state()
    state["version"] = 6
    state.pop("plan", None)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    legacy_path.write_text(
        json.dumps(_legacy_plan(["review::a.py::issue-1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["version"] == 7
    assert loaded["plan"]["queue_order"] == ["review::a.py::issue-1"]

    state_mod.mutate_state(lambda _state: None, state_path)

    assert not legacy_path.exists()
    archives = list(state_dir.glob("plan.json.pre-v7*"))
    assert len(archives) == 1
    assert json.loads(archives[0].read_text(encoding="utf-8"))["queue_order"] == [
        "review::a.py::issue-1"
    ]
    persisted = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted["plan"]["queue_order"] == ["review::a.py::issue-1"]


def test_embedded_plan_wins_over_a_legacy_archive(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    state = state_mod.empty_state()
    state["plan"]["queue_order"] = ["review::embedded::1"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == ["review::embedded::1"]


def test_cleared_v7_plan_does_not_fold_a_live_legacy_plan(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state-py.json"
    legacy_path = state_dir / "plan.json"
    state = state_mod.empty_state()
    state["plan"] = empty_plan()
    state_path.write_text(json.dumps(state), encoding="utf-8")
    legacy_path.write_text(
        json.dumps(_legacy_plan(["review::live::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == []


def test_future_legacy_plan_refusal_names_the_plan_source(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    legacy_path = state_dir / "plan.json"
    state = state_mod.empty_state()
    state["version"] = 6
    state.pop("plan", None)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    future = _legacy_plan(["review::future::1"])
    future["version"] = 99
    legacy_path.write_text(json.dumps(future), encoding="utf-8")

    loaded = state_mod.load_state(state_path)

    assert loaded["_forward_incompatible"] is True
    with pytest.raises(ForwardIncompatibleWriteRefused) as excinfo:
        state_mod.save_state(loaded, state_path)
    message = str(excinfo.value)
    assert "embedded plan" in message
    assert "legacy plan.json" in message


def test_invalid_embedded_plan_recovers_from_backup_and_keeps_it(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    good = state_mod.empty_state()
    good["plan"] = _legacy_plan(["review::good::1"])
    state_mod.save_state(good, state_path)
    newer = state_mod.empty_state()
    newer["plan"] = _legacy_plan(["review::good::2"])
    state_mod.save_state(newer, state_path)
    backup = state_path.with_suffix(".json.bak")
    backup_before = backup.read_bytes()
    corrupt = state_mod.empty_state()
    corrupt["plan"] = _legacy_plan(["review::bad::1"])
    corrupt["plan"]["skipped"] = {"review::bad::1": {"kind": "temporary"}}
    state_path.write_text(json.dumps(corrupt), encoding="utf-8")

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == ["review::good::1"]
    state_mod.mutate_state(
        lambda state: state.__setitem__("scan_count", 1), state_path
    )
    assert backup.read_bytes() == backup_before


def test_plan_less_backup_falls_through_to_the_legacy_archive(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    backup = state_path.with_suffix(".json.bak")
    archive = state_dir / "plan.json.pre-v7"
    backup_state = state_mod.empty_state()
    backup_state["version"] = 6
    backup_state.pop("plan", None)
    backup.write_text(json.dumps(backup_state), encoding="utf-8")
    state_path.write_text("{ this is not json", encoding="utf-8")
    archive.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = load_plan(state_path)

    assert loaded["queue_order"] == ["review::archive::1"]


def test_cleared_v7_plan_does_not_resurrect_the_legacy_archive(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    state = state_mod.empty_state()
    state_path.write_text(json.dumps(state), encoding="utf-8")
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == []


def test_missing_state_recovers_from_the_legacy_plan_archive(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::a.py::issue-1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["version"] == 7
    assert loaded["plan"]["queue_order"] == ["review::a.py::issue-1"]
    assert loaded["scan_metadata"]["source"] == "plan_reconstruction"


def test_future_embedded_plan_loads_read_only_and_refuses_saves(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    state = state_mod.empty_state()
    state["plan"]["version"] = 99
    state_path.write_text(json.dumps(state), encoding="utf-8")

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["version"] == 99
    assert loaded["_forward_incompatible"] is True
    with pytest.raises(ForwardIncompatibleWriteRefused):
        state_mod.save_state(loaded, state_path)
    with pytest.raises(ForwardIncompatibleWriteRefused):
        save_plan(loaded["plan"], state_path)


@pytest.mark.parametrize("version", [7, "7", 7.0, " 7 "])
def test_numeric_version_spellings_never_fold_the_archive(
    tmp_path: Path, version: object
) -> None:
    """Kills: a v7 document read as v1 by the migration ladder, replaying every
    migration and letting the pre-v7 archive replace the live plan."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    state = state_mod.empty_state()
    state["version"] = version  # type: ignore[typeddict-item]
    state["plan"]["queue_order"] = ["review::live::1"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == ["review::live::1"]


def test_unreadable_version_never_folds_over_an_embedded_plan(
    tmp_path: Path,
) -> None:
    """Kills: a hand-edited version string silently discarding the live plan."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    state = state_mod.empty_state()
    state["version"] = "garbage"  # type: ignore[typeddict-item]
    state["plan"]["queue_order"] = ["review::live::1"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == ["review::live::1"]


def test_unreadable_version_without_a_plan_still_folds_the_archive(
    tmp_path: Path,
) -> None:
    """Control: the archive stays the recovery path when no plan is embedded."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_path = state_dir / "state.json"
    archive_path = state_dir / "plan.json.pre-v7"
    state = state_mod.empty_state()
    state["version"] = "garbage"  # type: ignore[typeddict-item]
    state.pop("plan", None)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    archive_path.write_text(
        json.dumps(_legacy_plan(["review::archive::1"])), encoding="utf-8"
    )

    loaded = state_mod.load_state(state_path)

    assert loaded["plan"]["queue_order"] == ["review::archive::1"]
