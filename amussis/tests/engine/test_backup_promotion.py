"""Backup promotion is a document-load test, not a JSON-object test.

A primary that merely parses as a JSON object is not necessarily a document the
loader can use: a plan with an invalid skip kind, or a state stamped with an
impossible version, parses fine and still gets quarantined by its loader.
Promoting such bytes over ``.bak`` destroys the last good copy, so rotation
asks the layer's own load predicate before it touches the backup.

The sequences mirror the reviewer's report: keep-a (first save), keep-b (second
save), then the corrupted primary and a failed repair write.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from amussis.engine._plan import persistence as plan_persistence
from amussis.engine.contracts.plan_types import PLAN_VERSION
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state import persistence as state_persistence
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine.contracts.state_reads import scan_count_total

_PLAN_A = "review::a.py::issue-1"
_PLAN_B = "review::b.py::issue-2"
_PLAN_BOGUS_SKIP = "bogus-kind"
_STATE_BOGUS_MARKER = "state-bogus"


def _plan(queue: list[str]) -> dict[str, Any]:
    plan = empty_plan()
    plan["queue_order"] = list(queue)
    return plan


_ITEM_DEFAULTS = {
    "detector": "unused_import",
    "tier": 2,
    "status": "open",
    "file": "a.py",
    "confidence": "high",
    "summary": "s",
}


def _item(item_id: str) -> dict[str, Any]:
    return {"id": item_id, **_ITEM_DEFAULTS}


def _state(scan_count: int = 0) -> dict[str, Any]:
    return {
        "version": CURRENT_VERSION,
        "work_items": {"a": _item("a")},
        "scan_count": scan_count,
    }


def _seed_plan_pair(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    """Save keep-a, then keep-b: primary holds B, ``.bak`` holds A."""
    path = tmp_path / "state.json"
    plan_persistence.save_plan(_plan([_PLAN_A]), path)
    a_bytes = path.read_bytes()
    plan_persistence.save_plan(_plan([_PLAN_B]), path)
    return path, path.with_suffix(".json.bak"), a_bytes, path.read_bytes()

def test_deeply_nested_object_fails_closed_instead_of_crashing() -> None:
    """A document json.loads accepts but deepcopy cannot walk is un-loadable.

    At depth 500 the scanner still parses, but the recursive deep copy the
    predicate performs blows the interpreter stack. That ``RecursionError``
    must turn into a refused promotion, never into a crash mid-save while the
    deep primary is still on disk.
    """
    data = b'{"a":' * 500 + b"1" + b"}" * 500

    assert plan_persistence._parses_as_plan_document(data) is False
    assert state_persistence._parses_as_state_document(data) is False


def _seed_state_pair(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    path = tmp_path / "state.json"
    state_persistence.save_state(_state(0), path)
    a_bytes = path.read_bytes()
    state_persistence.save_state(_state(1), path)
    return path, path.with_suffix(".json.bak"), a_bytes, path.read_bytes()


def _bogus_plan_bytes() -> bytes:
    """A plan object whose skip kind fails ``validate_plan``."""
    payload = {
        "version": PLAN_VERSION,
        "queue_order": [],
        "skipped": {
            "iss1": {"kind": _PLAN_BOGUS_SKIP},
        },
    }
    return (json.dumps(payload) + "\n").encode("utf-8")


def _bogus_state_bytes() -> bytes:
    """A state object whose version has no migration path into v3."""
    payload = {
        "version": -1,
        "bogus_marker": _STATE_BOGUS_MARKER,
        "work_items": {"a": _item("a")},
    }
    return (json.dumps(payload) + "\n").encode("utf-8")


def _quarantined(tmp_path: Path, name: str) -> list[Path]:
    return sorted(tmp_path.glob(f"{name}.corrupted*"))


def test_keep_a_healthy_primary_is_kept_by_rotation(tmp_path: Path) -> None:
    """Healthy primary + healthy backup: the primary is never replaced."""
    path, backup, _, b_bytes = _seed_plan_pair(tmp_path)

    assert plan_persistence._take_backup_once(path) is True

    assert path.read_bytes() == b_bytes
    assert json.loads(backup.read_text(encoding="utf-8"))["plan"]["queue_order"] == [
        _PLAN_B
    ]

    state_path, state_backup, _, state_b_bytes = _seed_state_pair(tmp_path / "state")
    state_path.parent.mkdir(exist_ok=True)

    assert state_persistence._take_backup_once(state_path) is True

    assert state_path.read_bytes() == state_b_bytes
    assert scan_count_total(json.loads(state_backup.read_text(encoding="utf-8"))) == 1


def test_keep_b_corrupt_primary_is_repaired_from_healthy_backup(
    tmp_path: Path,
) -> None:
    """An unparseable primary is repaired from ``.bak``; the backup survives."""
    path, backup, a_bytes, _ = _seed_plan_pair(tmp_path)
    path.write_text("{ not json", encoding="utf-8")

    plan_persistence.mutate_plan(lambda plan: None, path)

    assert json.loads(backup.read_text(encoding="utf-8"))["plan"]["queue_order"] == [
        _PLAN_A
    ]
    assert backup.read_bytes() == a_bytes
    assert json.loads(path.read_text(encoding="utf-8"))["plan"]["queue_order"] == [
        _PLAN_A
    ]

    state_path, state_backup, state_a_bytes, _ = _seed_state_pair(tmp_path / "state")
    state_path.write_text("{ not json", encoding="utf-8")

    state_persistence.mutate_state(lambda state: None, state_path)

    repaired = json.loads(state_path.read_text(encoding="utf-8"))
    assert repaired["work_items"]["a"]["id"] == "a"
    assert state_backup.read_bytes() == state_a_bytes


def test_bogus_plan_document_is_not_promoted_over_the_good_backup(
    tmp_path: Path,
) -> None:
    """A JSON object that fails ``validate_plan`` must not become the backup."""
    path, backup, a_bytes, _ = _seed_plan_pair(tmp_path)
    bogus = _bogus_plan_bytes()
    path.write_bytes(bogus)

    plan_persistence.mutate_plan(lambda plan: None, path)

    assert backup.read_bytes() == a_bytes
    assert _PLAN_BOGUS_SKIP not in backup.read_text(encoding="utf-8")
    assert _PLAN_BOGUS_SKIP not in path.read_text(encoding="utf-8")
    quarantined = _quarantined(tmp_path, "state.json")
    assert [archive.read_bytes() for archive in quarantined] == [bogus]


def test_bogus_state_document_is_not_promoted_over_the_good_backup(
    tmp_path: Path,
) -> None:
    """A JSON object whose version cannot migrate must not become the backup."""
    path, backup, a_bytes, _ = _seed_state_pair(tmp_path)
    bogus = _bogus_state_bytes()
    path.write_bytes(bogus)

    state_persistence.mutate_state(lambda state: None, path)

    assert backup.read_bytes() == a_bytes
    assert _STATE_BOGUS_MARKER not in backup.read_text(encoding="utf-8")
    assert _STATE_BOGUS_MARKER not in path.read_text(encoding="utf-8")
    quarantined = _quarantined(tmp_path, "state.json")
    assert [archive.read_bytes() for archive in quarantined] == [bogus]


def test_failed_plan_write_keeps_the_good_backup_and_the_primary_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refused promotion must happen before the repair write can fail."""
    path, backup, a_bytes, _ = _seed_plan_pair(tmp_path)
    bogus = _bogus_plan_bytes()
    path.write_bytes(bogus)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state_persistence, "safe_write_text", _fail)

    with pytest.raises(OSError):
        plan_persistence.mutate_plan(lambda plan: None, path)

    assert backup.read_bytes() == a_bytes
    assert path.read_bytes() == bogus
    assert [archive.read_bytes() for archive in _quarantined(tmp_path, "state.json")] == [
        bogus
    ]
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_state_write_keeps_the_good_backup_and_the_primary_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repair write that fails must leave ``.bak`` untouched."""
    path, backup, a_bytes, _ = _seed_state_pair(tmp_path)
    bogus = _bogus_state_bytes()
    path.write_bytes(bogus)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(state_persistence, "safe_write_text", _fail)

    with pytest.raises(OSError):
        state_persistence.mutate_state(lambda state: None, path)

    assert backup.read_bytes() == a_bytes
    assert path.read_bytes() == bogus
    assert [
        archive.read_bytes() for archive in _quarantined(tmp_path, "state.json")
    ] == [bogus]
    assert not list(tmp_path.glob("*.tmp"))
