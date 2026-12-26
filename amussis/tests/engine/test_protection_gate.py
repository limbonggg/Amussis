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
from amussis.base.enums import Status
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.sync import ReconcileResult, reconcile_plan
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
    for ids in ([""], [5], ["a", 5], ["a", " "]):
        plan = _plan_with_meta({"protected_review_issue_ids": ids})
        assert protection_state(plan).corrupt is True, ids
        with pytest.raises(ProtectedIdsCorrupt):
            require_protected_review_issue_ids(plan)


def test_empty_list_reestablishes_protection_and_clears_marker() -> None:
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
    assert guarded_protected_ids(plan, candidates=candidates) == {"review::a"}


def test_guarded_never_raises_and_defaults_to_empty_without_evidence() -> None:
    assert guarded_protected_ids({}, candidates=["review::a"]) == set()
    assert guarded_protected_ids(None, candidates=["review::a"]) == set()
    assert (
        guarded_protected_ids(_plan_with_meta(None), candidates=["review::a"])
        == set()
    )
    assert guarded_protected_ids(
        _plan_with_meta("x"), candidates=["review::a"]
    ) == {"review::a"}


def test_refusal_detail_names_the_key_that_actually_clears_the_marker() -> None:
    detail = protection_refusal_detail("epic_triage_meta is str, not an object")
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


def test_clear_returns_empty_when_nothing_is_protected() -> None:
    assert clear_protected_triage_artifacts({}) == []
    assert clear_protected_triage_artifacts(_plan_with_meta({})) == []


def test_clear_returns_only_protected_ids_it_acted_on() -> None:
    plan = {
        "epic_triage_meta": {
            "protected_review_issue_ids": ["review::a", "review::b"]
        },
        "queue_order": ["review::a", "obj::c"],
    }
    state = {
        "issues": {
            "review::a": {"status": Status.OPEN},
            "review::b": {"status": Status.OPEN},
        }
    }
    assert clear_protected_triage_artifacts(plan, state) == ["review::a"]
    assert plan["queue_order"] == ["obj::c"]


def test_clear_returns_ids_whose_status_it_flipped_open() -> None:
    plan = _plan_with_meta({"protected_review_issue_ids": ["review::a"]})
    state = {"issues": {"review::a": {"status": Status.TRIAGED_OUT}}}
    assert clear_protected_triage_artifacts(plan, state) == ["review::a"]
    assert state["issues"]["review::a"]["status"] == Status.OPEN


def test_clear_reopens_false_positive_only_for_automated_provenance() -> None:
    plan = {
        "epic_triage_meta": {
            "protected_review_issue_ids": [
                "review::meta",
                "review::root",
                "review::skip",
                "review::user",
            ],
            "issue_dispositions": {
                "review::meta": {"decision_source": "observe_auto"},
            },
        },
        "issue_dispositions": {
            "review::root": {"decision_source": "observe_auto"},
        },
        "skipped": {
            "review::skip": {"kind": "triage_observe_auto"},
            "review::user": {"kind": "temporary"},
        },
    }
    state = {
        "work_items": {
            issue_id: {"status": Status.FALSE_POSITIVE}
            for issue_id in (
                "review::meta",
                "review::root",
                "review::skip",
                "review::user",
            )
        }
    }
    assert clear_protected_triage_artifacts(plan, state) == [
        "review::meta",
        "review::root",
        "review::skip",
        "review::user",
    ]
    assert state["work_items"]["review::meta"]["status"] == Status.OPEN
    assert state["work_items"]["review::root"]["status"] == Status.OPEN
    assert state["work_items"]["review::skip"]["status"] == Status.OPEN
    assert state["work_items"]["review::user"]["status"] == Status.FALSE_POSITIVE
    assert plan["epic_triage_meta"]["issue_dispositions"] == {}
    assert plan["issue_dispositions"] == {}
    assert plan["skipped"] == {}


def test_clear_filters_meta_id_lists_and_resets_active_auto_cluster() -> None:
    plan = {
        "epic_triage_meta": {
            "protected_review_issue_ids": ["review::a"],
            "dismissed_ids": ["review::a", "obj::keep"],
            "undispositioned_issue_ids": ["review::a"],
        },
        "overrides": {"review::a": {"description": "keep me"}},
        "clusters": {
            "auto/x": {"auto": True, "issue_ids": ["review::a"]},
        },
        "active_cluster": "auto/x",
    }
    assert clear_protected_triage_artifacts(plan) == ["review::a"]
    assert plan["epic_triage_meta"]["dismissed_ids"] == ["obj::keep"]
    assert plan["epic_triage_meta"]["undispositioned_issue_ids"] == []
    assert plan["overrides"]["review::a"] == {
        "description": "keep me",
        "cluster": None,
    }
    assert plan["clusters"]["auto/x"]["issue_ids"] == []
    assert plan["active_cluster"] is None


def test_clear_adds_missing_override_cluster_without_reporting_an_action() -> None:
    plan = {
        "epic_triage_meta": {"protected_review_issue_ids": ["review::a"]},
        "overrides": {"review::a": {"note": "keep"}},
    }
    assert clear_protected_triage_artifacts(plan) == []
    assert plan["overrides"]["review::a"] == {"note": "keep", "cluster": None}


def test_clear_ignores_corrupt_mixed_protection_record() -> None:
    plan = {
        "epic_triage_meta": {"protected_review_issue_ids": ["review::a", 5]},
        "queue_order": ["review::a"],
        "skipped": {"review::a": {"kind": "triaged_out"}},
    }
    state = {"issues": {"review::a": {"status": Status.TRIAGED_OUT}}}
    assert clear_protected_triage_artifacts(plan, state) == []
    assert plan["queue_order"] == ["review::a"]
    assert plan["skipped"] == {"review::a": {"kind": "triaged_out"}}
    assert state["issues"]["review::a"]["status"] == Status.TRIAGED_OUT


def test_clear_reports_override_cluster_clear_and_keeps_user_prose() -> None:
    plan = {
        "epic_triage_meta": {"protected_review_issue_ids": ["review::a"]},
        "overrides": {
            "review::a": {"cluster": "auto-x", "description": "keep me"}
        },
    }
    assert clear_protected_triage_artifacts(plan) == ["review::a"]
    assert plan["overrides"]["review::a"] == {
        "cluster": None,
        "description": "keep me",
    }


def test_reconcile_result_carries_protected_flips_and_marks_dirty() -> None:
    assert ReconcileResult(protected_triage_flipped=["review::a"]).dirty is True
    plan = empty_plan()
    plan["epic_triage_meta"] = {"protected_review_issue_ids": ["review::a"]}
    plan["queue_order"] = ["review::a"]
    state = {
        "issues": {"review::a": {"status": Status.OPEN}},
        "dimension_scores": {},
        "scan_count": 1,
    }
    result = reconcile_plan(plan, state, target_strict=95.0)
    assert result.protected_triage_flipped == ["review::a"]
    assert "review::a" not in plan["queue_order"]
