"""Protection gate fails closed on an unreadable persisted record.

A non-dict ``epic_triage_meta`` or a present-but-non-list
``protected_review_issue_ids`` must refuse enforcement commands (skip /
resolve / reopen) — never silently proceed with an empty protection set.
Absent keys stay a correct empty set; read-only consumers stay lenient.
"""

from __future__ import annotations

import json

import pytest

from amussis.engine._plan.triage.protection import (
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
    clear_protected_triage_artifacts,
    guarded_protected_ids,
    protected_review_issue_ids,
    protection_refusal_detail,
    protection_state,
)
from amussis.engine.plan_state import load_plan
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    require_protected_review_issue_ids,
)


def _plan_with_meta(meta) -> dict:
    return {"epic_triage_meta": meta}


def test_absent_record_is_a_correct_empty_set() -> None:
    assert require_protected_review_issue_ids(_plan_with_meta({})) == set()
    assert require_protected_review_issue_ids({}) == set()
    assert protection_state(_plan_with_meta({})).corrupt is False


def test_well_formed_list_is_normalized() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": [" a ", "b", " a "]})
    assert require_protected_review_issue_ids(plan) == {"a", "b"}


def test_unusable_entry_makes_the_whole_record_corrupt() -> None:
    # Filtering out bad entries would produce a healthy-looking empty gate set.
    for ids in ([""], [5], ["a", 5], ["a", " "]):
        plan = _plan_with_meta({"protected_review_issue_ids": ids})
        assert protection_state(plan).corrupt is True, ids
        with pytest.raises(ProtectedIdsCorrupt):
            require_protected_review_issue_ids(plan)


def test_empty_list_reestablishes_protection_and_clears_marker() -> None:
    # A user healing by writing [] must not stay blocked behind a stale marker.
    plan = _plan_with_meta({"protected_review_issue_ids": []})
    plan["epic_triage_meta_corrupt"] = "list"
    state = protection_state(plan)
    assert state.corrupt is False
    assert require_protected_review_issue_ids(plan) == set()


def test_non_list_protected_ids_is_corrupt_and_strict_refuses() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": "x"})
    assert protection_state(plan).corrupt is True
    with pytest.raises(ProtectedIdsCorrupt):
        require_protected_review_issue_ids(plan)
    # The lenient accessor used by read-only consumers still yields a set.
    assert protected_review_issue_ids(plan) == set()


def test_null_protected_ids_is_corrupt() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": None})
    with pytest.raises(ProtectedIdsCorrupt):
        require_protected_review_issue_ids(plan)


def test_non_dict_meta_is_corrupt() -> None:
    plan = _plan_with_meta([1, 2])
    assert protection_state(plan).corrupt is True
    with pytest.raises(ProtectedIdsCorrupt):
        require_protected_review_issue_ids(plan)


def test_corrupt_meta_marker_from_load_refuses(tmp_path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps({"version": 8, "epic_triage_meta": [1, 2]}))

    plan = load_plan(path)

    with pytest.raises(ProtectedIdsCorrupt):
        require_protected_review_issue_ids(plan)


def test_reestablished_protection_clears_marker_at_load(tmp_path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(
        json.dumps(
            {
                "version": 8,
                "epic_triage_meta_corrupt": "list",
                "epic_triage_meta": {"protected_review_issue_ids": ["a"]},
            }
        )
    )

    plan = load_plan(path)

    assert "epic_triage_meta_corrupt" not in plan
    assert require_protected_review_issue_ids(plan) == {"a"}


def test_cleanup_on_corrupt_plan_removes_nothing_and_does_not_crash() -> None:
    plan = {"epic_triage_meta_corrupt": "list", "epic_triage_meta": {}}
    clear_protected_triage_artifacts(plan)
    # Nothing was removed and the marker is left for the gate.
    assert plan["epic_triage_meta_corrupt"] == "list"


def test_guarded_over_approximates_only_review_candidates_when_corrupt() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": 5})
    candidates = ["review::a", "concerns::b", "obj::c", "smells::d"]
    assert guarded_protected_ids(plan, candidates=candidates) == {
        "review::a",
        "concerns::b",
    }


def test_guarded_returns_the_strict_set_when_the_record_is_readable() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": ["review::a"]})
    candidates = ["review::a", "review::b", "obj::c"]
    # No over-approximation on the readable path: only the declared id.
    assert guarded_protected_ids(plan, candidates=candidates) == {"review::a"}


def test_guarded_never_raises_and_defaults_to_empty_without_evidence() -> None:
    # Absent, None, and missing-plan all mean "nothing declared": no ids, and
    # no over-approximation, because nothing is known to be corrupt.
    assert guarded_protected_ids({}, candidates=["review::a"]) == set()
    assert guarded_protected_ids(None, candidates=["review::a"]) == set()
    assert (
        guarded_protected_ids(_plan_with_meta(None), candidates=["review::a"])
        == set()
    )
    # A corrupt record over-approximates instead of raising.
    assert guarded_protected_ids(
        _plan_with_meta("x"), candidates=["review::a"]
    ) == {"review::a"}


def test_refusal_detail_names_the_key_that_actually_clears_the_marker() -> None:
    detail = protection_refusal_detail("epic_triage_meta is str, not an object")
    # The recovery instruction must name the list the loader honours, because
    # repairing the meta into {} alone leaves the marker in place.
    assert PROTECTED_REVIEW_ISSUE_IDS_KEY in detail
    assert "epic_triage_meta" in detail
    assert "empty list is fine" in detail


def test_refusal_detail_matches_the_recovery_the_loader_accepts(tmp_path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(
        json.dumps(
            {
                "version": 8,
                "epic_triage_meta_corrupt": "str",
                "epic_triage_meta": {},
            }
        )
    )
    plan = load_plan(path)
    assert protection_state(plan).corrupt is True

    # Do exactly what the message says.
    path.write_text(
        json.dumps(
            {
                "version": 8,
                "epic_triage_meta_corrupt": "str",
                "epic_triage_meta": {PROTECTED_REVIEW_ISSUE_IDS_KEY: []},
            }
        )
    )
    healed = load_plan(path)
    assert protection_state(healed).corrupt is False
