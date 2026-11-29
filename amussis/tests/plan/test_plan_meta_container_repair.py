"""A corrupt ``epic_triage_meta`` id-list CONTAINER is repaired, visibly.

The normalizer filtered the ENTRIES of the triage id lists but returned early
when the CONTAINER itself was not a list, so ``"triaged_ids": null`` survived
the load untouched. The raw readers then hashed or iterated that container
(``set(meta.get("triaged_ids", []))`` and friends) and raised ``TypeError``
AFTER the plan had already loaded — and ``TypeError`` is not in
``PLAN_LOAD_EXCEPTIONS``, so there was no degraded load and no backup
fallback: a raw traceback for ``plan queue``, the post-scan reconcile and
every triage command.

The container is now repaired where every other container is repaired: it
becomes ``[]`` and the replacement is recorded in the repair report, so the
load tells the user what went away and keeps a pre-repair copy. No issue id is
invented, and a valid list is never touched.
"""

from __future__ import annotations

import json

import pytest

from amussis.base.repair import discarded_shape
from amussis.engine._plan.policy.stale import compute_new_issue_ids
from amussis.engine._plan.refresh_lifecycle import has_live_triaged_execution_board
from amussis.engine._plan.schema.normalize import ensure_container_types
from amussis.engine._plan.sync.triage import sync_triage_needed
from amussis.engine._plan.sync.triage_start_policy import decide_triage_start
from amussis.engine._plan.triage.prompt import collect_triage_input
from amussis.engine.plan_state import load_plan, resolve_plan_load_status

#: The id-list containers nested under ``epic_triage_meta`` that the raw
#: readers hash or iterate. Mirrors ``normalize._META_ID_LISTS``.
META_ID_LIST_KEYS = (
    "triaged_ids",
    "synthesized_ids",
    "active_triage_issue_ids",
    "dismissed_ids",
    "undispositioned_issue_ids",
)

#: Shapes a hand-edited or truncated payload can leave behind.
CORRUPT_CONTAINERS = (
    pytest.param(None, id="null"),
    pytest.param(42, id="number"),
    pytest.param("review::a.py::x", id="string"),
    pytest.param({"review::a.py::x": True}, id="object"),
)


def _state() -> dict:
    """A state with one open objective item and no review item."""
    return {
        "issues": {
            "objective::a.py::thing": {
                "status": "open",
                "detector": "objective",
                "file": "a.py",
                "summary": "objective item",
            }
        },
        "scan_count": 1,
    }


def _write(path, payload: dict) -> None:
    path.write_text(json.dumps(payload))


def _load(tmp_path, payload: dict) -> dict:
    """Write a plan payload and load it through the real load path."""
    path = tmp_path / "plan.json"
    _write(path, payload)
    return load_plan(path)


# ---------------------------------------------------------------------------
# The normalizer repairs the container and records it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", CORRUPT_CONTAINERS)
def test_a_corrupt_id_list_container_is_replaced_and_reported(corrupt) -> None:
    """The container becomes ``[]`` and the replacement is recorded."""
    plan = {"epic_triage_meta": {"triaged_ids": corrupt}}

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"]["triaged_ids"] == []
    assert report.replaced["epic_triage_meta[triaged_ids]"] == discarded_shape(corrupt)
    assert report.changed()
    assert "epic_triage_meta[triaged_ids]" in report.summary()


@pytest.mark.parametrize("key", META_ID_LIST_KEYS)
def test_every_meta_id_list_container_is_repaired(key) -> None:
    """Each id-list container under ``epic_triage_meta`` is guarded."""
    plan = {"epic_triage_meta": {key: None}}

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"][key] == []
    assert f"epic_triage_meta[{key}]" in report.replaced


def test_a_valid_id_list_is_left_alone() -> None:
    """A real list survives, and no repair is reported for it."""
    plan = {"epic_triage_meta": {"triaged_ids": ["review::a.py::x"]}}

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"]["triaged_ids"] == ["review::a.py::x"]
    assert not report.replaced
    assert not report.changed()


def test_an_absent_id_list_key_is_not_invented() -> None:
    """A missing key is a default, not a loss: it stays missing."""
    plan = {"epic_triage_meta": {}}

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"] == {}
    assert not report.replaced
    assert not report.changed()


# ---------------------------------------------------------------------------
# The load path repairs it, says so, and keeps a pre-repair copy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("corrupt", CORRUPT_CONTAINERS)
def test_a_corrupt_container_loads_and_the_repair_is_visible(
    tmp_path, capsys, corrupt
) -> None:
    """The plan loads, the container is ``[]``, and the user is told."""
    path = tmp_path / "plan.json"
    _write(path, {"version": 8, "epic_triage_meta": {"triaged_ids": corrupt}})

    status = resolve_plan_load_status(path)

    assert not status.degraded
    assert status.plan is not None
    assert status.plan["epic_triage_meta"]["triaged_ids"] == []
    stderr = capsys.readouterr().err
    assert "repaired" in stderr.lower()
    assert "triaged_ids" in stderr
    # The pre-repair bytes are preserved beside the plan.
    assert len(list(tmp_path.glob("plan.json.corrupted*"))) == 1


def test_a_valid_container_loads_without_a_repair_warning(tmp_path, capsys) -> None:
    """A healthy plan is neither rewritten nor reported."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {"version": 8, "epic_triage_meta": {"triaged_ids": ["review::a.py::x"]}},
    )

    plan = load_plan(path)

    assert plan["epic_triage_meta"]["triaged_ids"] == ["review::a.py::x"]
    assert "repaired" not in capsys.readouterr().err.lower()
    assert not list(tmp_path.glob("plan.json.corrupted*"))


# ---------------------------------------------------------------------------
# The readers that used to raise TypeError now run
# ---------------------------------------------------------------------------


def test_the_stale_policy_reader_survives_the_repaired_container(tmp_path) -> None:
    """``compute_new_issue_ids`` hashes the container raw."""
    plan = _load(tmp_path, {"version": 8, "epic_triage_meta": {"triaged_ids": None}})

    assert compute_new_issue_ids(plan, _state()) == set()


def test_the_triage_prompt_reader_survives_the_repaired_container(tmp_path) -> None:
    """``collect_triage_input`` hashes ``triaged_ids`` and reads ``dismissed_ids``."""
    plan = _load(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {"triaged_ids": None, "dismissed_ids": None},
        },
    )

    collected = collect_triage_input(plan, _state())

    assert collected.review_issues == {}
    assert collected.previously_dismissed == []


def test_the_refresh_lifecycle_reader_survives_the_repaired_container(
    tmp_path,
) -> None:
    """``has_live_triaged_execution_board`` iterates the container raw."""
    plan = _load(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {
                "triaged_ids": None,
                "last_completed_at": "2026-01-01T00:00:00+00:00",
            },
        },
    )

    assert has_live_triaged_execution_board(plan, _state()) is False


def test_the_triage_start_policy_reader_survives_the_repaired_container(
    tmp_path,
) -> None:
    """``decide_triage_start`` hashes the container raw."""
    plan = _load(tmp_path, {"version": 8, "epic_triage_meta": {"triaged_ids": None}})

    assert decide_triage_start(plan, _state()).action == "inject"


def test_the_queue_sync_reader_survives_the_repaired_container(tmp_path) -> None:
    """``sync_triage_needed`` hashes the container raw while pruning stages."""
    plan = _load(
        tmp_path,
        {
            "version": 8,
            "queue_order": ["triage::observe"],
            "epic_triage_meta": {"triaged_ids": None, "issue_snapshot_hash": "abc123"},
        },
    )

    result = sync_triage_needed(plan, _state())

    assert "triage::observe" in result.pruned
