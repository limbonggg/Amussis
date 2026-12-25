"""Direct regression tests for carrying scan-accumulated state onto the locked document.

The scan builds state changes in memory, then merges them onto a freshly
reloaded document under the state lock. Carrying a whole top-level value
would overwrite a concurrent writer's update to a *different* sub-entry of
the same mapping (a lost update), so ``_carry_scan_accumulated_state`` merges
per sub-entry: baseline -> runtime -> fresh.
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from amussis.app.commands.scan.workflow_reporting import (
    _carry_scan_accumulated_state,
)


def _runtime(state: dict, baseline: dict) -> SimpleNamespace:
    """The carry only reads ``state`` and ``state_baseline`` from the runtime."""
    return SimpleNamespace(state=state, state_baseline=baseline)


def _assessment(score: float, **extra: object) -> dict:
    return {"score": score, "source": "scan", **extra}


def test_carry_preserves_concurrent_sub_entry_update() -> None:
    baseline = {
        "subjective_assessments": {
            "security": _assessment(10.0),
            "elegance": _assessment(40.0),
        }
    }
    # This scan resets security; it does not touch elegance.
    runtime_state = {
        "subjective_assessments": {
            "security": _assessment(0.0, reset_by="scan_reset_subjective"),
            "elegance": _assessment(40.0),
        }
    }
    # A concurrent writer scored elegance under the lock, and added a dimension.
    fresh = {
        "subjective_assessments": {
            "security": _assessment(10.0),
            "elegance": _assessment(95.0, source="manual_override"),
            "maintainability": _assessment(70.0),
        }
    }

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    assessments = fresh["subjective_assessments"]
    assert assessments["security"] == _assessment(0.0, reset_by="scan_reset_subjective")
    assert assessments["elegance"] == _assessment(95.0, source="manual_override")
    assert assessments["maintainability"] == _assessment(70.0)


def test_carry_deletes_sub_entry_removed_by_scan() -> None:
    baseline = {
        "concern_dismissals": {
            "stale-concern": {"reason": "old"},
            "kept-concern": {"reason": "kept"},
        }
    }
    # This scan pruned the stale concern.
    runtime_state = {"concern_dismissals": {"kept-concern": {"reason": "kept"}}}
    fresh = {
        "concern_dismissals": {
            "stale-concern": {"reason": "old"},
            "kept-concern": {"reason": "kept"},
            "concurrent-concern": {"reason": "other scan"},
        }
    }

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    dismissals = fresh["concern_dismissals"]
    assert "stale-concern" not in dismissals
    assert dismissals["kept-concern"] == {"reason": "kept"}
    assert dismissals["concurrent-concern"] == {"reason": "other scan"}


def test_carry_merges_mapping_entries_when_key_is_new_to_the_document() -> None:
    baseline: dict = {}
    runtime_state = {"lang_capabilities": {"python": {"files": 3}}}
    fresh = {"lang_capabilities": {"typescript": {"files": 2}}}

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    assert fresh["lang_capabilities"] == {
        "python": {"files": 3},
        "typescript": {"files": 2},
    }


def test_carry_leaves_untouched_top_level_key_to_concurrent_writer() -> None:
    baseline = {"dimension_contexts": {"security": {"note": "old"}}}
    runtime_state = {"dimension_contexts": {"security": {"note": "old"}}}
    fresh = {
        "dimension_contexts": {
            "security": {"note": "concurrent"},
            "elegance": {"note": "new"},
        }
    }

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    assert fresh["dimension_contexts"] == {
        "security": {"note": "concurrent"},
        "elegance": {"note": "new"},
    }


def test_carry_keeps_scalar_carry_whole() -> None:
    baseline = {"scan_count": 1}
    runtime_state = {"scan_count": 2}
    fresh = {"scan_count": 3}

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    assert fresh["scan_count"] == 2


def test_carry_matches_runtime_state_without_concurrent_writer() -> None:
    baseline = {
        "scan_metadata": {"source": "scan", "python": {"scan_count": 1}},
        "subjective_assessments": {
            "security": _assessment(10.0),
            "elegance": _assessment(40.0),
        },
        "lang_capabilities": {"python": {"files": 2}},
        "review_cache": {"hash-a": {"verdict": "clean"}},
        "scan_count": 1,
        "work_items": {"w1": {"status": "open"}},
        "issues": {"i1": {"status": "open"}},
        "plan": {"queue_order": ["stale"]},
    }
    runtime_state = deepcopy(baseline)
    runtime_state["scan_metadata"]["python"]["scan_count"] = 2
    runtime_state["subjective_assessments"]["security"] = _assessment(
        0.0, reset_by="scan_reset_subjective"
    )
    del runtime_state["review_cache"]["hash-a"]
    runtime_state["review_cache"]["hash-b"] = {"verdict": "dirty"}
    runtime_state["lang_capabilities"]["typescript"] = {"files": 1}
    runtime_state["scan_count"] = 2
    runtime_state["work_items"]["w2"] = {"status": "open"}
    runtime_state["issues"]["i2"] = {"status": "open"}
    runtime_state["plan"] = {"queue_order": []}
    fresh = deepcopy(baseline)

    _carry_scan_accumulated_state(_runtime(runtime_state, baseline), fresh)

    for key, value in runtime_state.items():
        if key in ("work_items", "issues", "plan"):
            assert fresh[key] == baseline[key], key
        else:
            assert fresh[key] == value, key
