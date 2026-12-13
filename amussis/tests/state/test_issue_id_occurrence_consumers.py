"""#N-aware consumers (identity contract §7, I3).

Covers the matcher name-segment extraction, the recovery positional
parser, ``_ref_matches_fixed`` short-ref resolution, the display helper,
and the prefix-semantics verifications for ``patterns``/work-queue
scope matching. All ids are hand-built fixtures; no scans.
"""

from __future__ import annotations

from amussis.app.commands.helpers.issue_id_display import short_issue_id
from amussis.engine._plan.operations.steps import _ref_matches_fixed, auto_complete_steps
from amussis.engine._state.filtering import _matches_pattern
from amussis.engine._state.recovery import (
    _recovered_generic_summary,
    _recovered_review_summary,
    recover_state_from_saved_plan,
)
from amussis.engine._work_queue.helpers import scope_matches

_ISSUE = {"detector": "unused", "file": "a.py"}


# --- filtering matchers: name segment --------------------------------------


def test_name_segment_matches_bare_and_occurrence() -> None:
    assert _matches_pattern("unused::a.py::os", _ISSUE, "os") is True
    assert _matches_pattern("unused::a.py::os#2", _ISSUE, "os") is True
    assert _matches_pattern("unused::a.py::os#2", _ISSUE, "os#2") is True
    assert _matches_pattern("unused::a.py::os", _ISSUE, "os#2") is False


def test_name_segment_hex8_cooccurs_with_occurrence() -> None:
    hashed = "review::a.py::timing_attack::7fd735cf"
    assert _matches_pattern(hashed, _ISSUE, "timing_attack") is True
    # Both suffixes: `#N` strips first, then the hex8 rule still applies.
    occ_hashed = "review::a.py::timing_attack::7fd735cf#2"
    assert _matches_pattern(occ_hashed, _ISSUE, "timing_attack") is True
    assert _matches_pattern(occ_hashed, _ISSUE, "7fd735cf#2") is True
    assert _matches_pattern("review::a.py::os#2::7fd735cf", _ISSUE, "os") is True


def test_name_segment_partial_still_no_match() -> None:
    assert _matches_pattern("unused::a.py::os#2", _ISSUE, "o") is False
    assert _matches_pattern("unused::a.py::os#2", _ISSUE, "os#") is False


# --- recovery positional parser ------------------------------------------------


def test_recovery_summary_strips_occurrence_suffix() -> None:
    assert (
        _recovered_review_summary("review::a.py::os#2")
        == "Recovered review item for a.py: os"
    )
    assert (
        _recovered_generic_summary("unused::a.py::os#2")
        == "Recovered unused item for a.py: os"
    )
    bare = _recovered_generic_summary("unused::a.py::os")
    assert bare == "Recovered unused item for a.py: os"


def test_recovery_holistic_keeps_dimension_semantics() -> None:
    summary = _recovered_review_summary("review::.::holistic::naming::os#2")
    assert "naming" in summary
    assert "os" in summary
    assert "#2" not in summary


def test_recovery_round_trip_keeps_full_id() -> None:
    plan = {"queue_order": ["review::a.py::os#2"], "clusters": {}}
    recovered = recover_state_from_saved_plan({"issues": {}, "last_scan": None}, plan)
    assert "review::a.py::os#2" in recovered["issues"]
    assert "#2" not in recovered["issues"]["review::a.py::os#2"]["summary"]


# --- steps _ref_matches_fixed ----------------------------------------------------


def test_ref_matches_fixed_strips_occurrence() -> None:
    fixed = {"unused::a.py::os#2", "review::done::gone1"}
    # Short ref against the bare semantic name matches the #2 fixed id.
    assert _ref_matches_fixed("os", fixed) is True
    assert _ref_matches_fixed("gone1", fixed) is True
    # Exact occurrence ref still matches exactly.
    assert _ref_matches_fixed("unused::a.py::os#2", fixed) is True
    # Explicit occurrence short refs match their occurrence fixed ids
    # (both sides strip before the boundary compare).
    assert _ref_matches_fixed("os#2", fixed) is True
    assert _ref_matches_fixed("a.py::os", fixed) is True
    assert _ref_matches_fixed("a.py::os#2", fixed) is True
    # Substring suffix must never match (boundary rule preserved).
    assert _ref_matches_fixed("s", fixed) is False
    assert _ref_matches_fixed("missing", fixed) is False
    # Occurrence numbers are bookkeeping: any #N ref matches any #N
    # fixed id of the same semantic name (stripped on both sides).
    assert _ref_matches_fixed("os#3", {"unused::a.py::os#2"}) is True


def test_auto_complete_steps_with_occurrence_refs() -> None:
    plan = {
        "execution_log": [
            {
                "action": "resolve",
                "issue_ids": ["unused::a.py::os#2"],
                "detail": {"status": "fixed"},
            }
        ],
        "clusters": {
            "c": {
                "action_steps": [
                    {"title": "Fix dup", "issue_refs": ["os"]},
                ]
            }
        },
    }
    messages = auto_complete_steps(plan)
    assert plan["clusters"]["c"]["action_steps"][0]["done"] is True
    assert messages


# --- display ---------------------------------------------------------------------


def test_short_issue_id_occurrence_renders_sanely() -> None:
    assert short_issue_id("unused::a.py::os#2") == "unused::a.py::os#2"
    assert short_issue_id("unused::a.py::os") == "unused::a.py::os"
    # Long name segment: truncation applies to the segment including #N,
    # never splitting the id at a :: boundary it does not own.
    long_id = "unused::a.py::someverylongname#2"
    rendered = short_issue_id(long_id)
    assert rendered == "somevery"
    assert "::" not in rendered


# --- prefix semantics unchanged (detector::file) ---------------------------------


def test_scope_matches_prefix_semantics_unchanged() -> None:
    item = {"id": "unused::a.py::os#2", "detector": "unused", "file": "a.py", "summary": "", "detail": {}, "kind": ""}
    assert scope_matches(item, "unused::a.py") is True
    assert scope_matches(item, "unused") is True
    assert scope_matches(item, "a.py") is True
    # A bare-name scope is not a prefix rule; it must not gain new matches
    # beyond the existing detector/file/hash rules.
    assert scope_matches(item, "os") is False


def test_scope_matches_hash_suffix_with_occurrence() -> None:
    item = {
        "id": "smells::a.py::1497da0b#2",
        "detector": "smells",
        "file": "a.py",
        "summary": "",
        "detail": {},
        "kind": "",
    }
    assert scope_matches(item, "1497da0b") is True
    assert scope_matches(item, "deadbeef") is False
