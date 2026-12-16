"""Clean-zero detector runs must auto-resolve absent findings.

A detector that ran successfully and reported zero findings is authoritative
evidence its old findings are gone — it is not a suspect/transient run. The
suspect guard must still protect detectors whose run failed (reduced
coverage), and detector-confirmed resolves carry the evidence-backed
``scan_absent`` kind so verified scoring credits them.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.policy.core import is_failure
from amussis.state import MergeScanOptions, empty_state, merge_scan
from amussis.tests.state.test_state import _make_raw_issue


def test_scan_absent_is_verified_but_not_a_scope_departure():
    """Attribution must count scan_absent fixes as resolved, not scope exits."""
    from amussis.engine._scoring.attribution_diff import SCOPE_RESOLUTION_KINDS
    from amussis.engine._scoring.policy.core import VERIFIED_RESOLUTION_KINDS

    assert "scan_absent" in VERIFIED_RESOLUTION_KINDS
    assert "scan_absent" not in SCOPE_RESOLUTION_KINDS

def _state_with_cargo_error() -> dict:
    state = empty_state()
    issue = _make_raw_issue(
        "cargo_error::src/lib.rs::boom",
        detector="cargo_error",
        file="src/lib.rs",
        lang="rust",
    )
    state["work_items"][issue["id"]] = issue
    # Previous scan's inventory: cargo_error was part of the rust phase set.
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}
    return state


def test_clean_zero_missing_potential_key_auto_resolves():
    """Kills: a clean run with no potentials entry reads as 'never ran'."""
    state = _state_with_cargo_error()

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            # cargo_error ran clean: phases that return {} on empty omit the
            # key entirely instead of publishing {detector: 0}.
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert diff["auto_resolved"] == 1
    assert diff["suspect_detectors"] == []
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"
    assert is_failure(record, "verified_strict") is False


def test_clean_zero_potential_zero_carries_scan_absent_kind():
    """Kills: detector-confirmed resolves keeping resolution_kind null."""
    state = _state_with_cargo_error()

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(lang="rust", potentials={"cargo_error": 0}),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"
    assert is_failure(record, "verified_strict") is False
    assert is_failure(record, "strict") is False


def test_failed_detector_missing_key_stays_open():
    """Guard pin: reduced coverage (tool failure) still blocks absence."""
    state = _state_with_cargo_error()

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            unconfirmed_detectors=frozenset({"cargo_error"}),
            include_slow=True,
        ),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert record.get("resolution_kind") is None


def test_skip_slow_keeps_missing_key_suspect():
    """Guard pin: with slow phases skipped, absence of a key proves nothing."""
    state = _state_with_cargo_error()

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=False,
        ),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert "cargo_error" in diff["suspect_detectors"]


def test_legacy_null_absent_note_is_backfilled_to_scan_absent():
    """Kills: pre-kind auto_resolved records staying kind-null forever."""
    state = empty_state()
    issue = _make_raw_issue(
        "cargo_error::src/lib.rs::boom",
        detector="cargo_error",
        file="src/lib.rs",
        lang="rust",
        status="auto_resolved",
    )
    issue["resolution_kind"] = None
    issue["note"] = "Auto-resolved: absent from latest detector output"
    state["work_items"][issue["id"]] = issue

    merge_scan(
        state,
        [],
        MergeScanOptions(lang="rust", potentials={"clippy_warning": 1}),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert record["resolution_kind"] == "scan_absent"
    assert is_failure(record, "verified_strict") is False


def test_operator_resolutions_keep_their_own_kinds():
    """Completion authority: manual/wontfix records never get scan_absent."""
    state = empty_state()
    fixed = _make_raw_issue(
        "cargo_error::src/lib.rs::fixed",
        detector="cargo_error",
        file="src/lib.rs",
        lang="rust",
        status="fixed",
    )
    fixed["resolution_kind"] = None
    fixed["resolution_attestation"] = {"kind": "manual", "scan_verified": False}
    state["work_items"][fixed["id"]] = fixed
    wontfix = _make_raw_issue(
        "cargo_error::src/lib.rs::kept",
        detector="cargo_error",
        file="src/lib.rs",
        lang="rust",
        status="wontfix",
    )
    wontfix["resolution_kind"] = None
    state["work_items"][wontfix["id"]] = wontfix

    merge_scan(
        state,
        [],
        MergeScanOptions(lang="rust", potentials={"cargo_error": 0}),
    )

    assert state["work_items"][fixed["id"]]["resolution_kind"] == "scan_corroborated"
    assert state["work_items"][wontfix["id"]].get("resolution_kind") is None
    assert state["work_items"][wontfix["id"]]["status"] == "wontfix"


def _complete_record(value: int) -> dict:
    return {
        "value": value,
        "unit": "check",
        "scope": "project",
        "scan": "2026-01-01T00:00:00+00:00",
        "complete": True,
        "scoped": None,
    }


def test_clean_zero_preserves_prior_complete_record_while_resolving():
    state = _state_with_cargo_error()
    previous = _complete_record(7)
    state["potentials"] = {"rust": {"cargo_error": previous, "clippy_warning": 2}}

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"
    assert state["potentials"]["rust"]["cargo_error"] == previous
    assert state["potentials"]["rust"]["clippy_warning"]["value"] == 3
    assert state["potentials"]["rust"]["clippy_warning"]["complete"] is True


def test_clean_zero_preserves_legacy_int_without_fabricating_complete():
    state = _state_with_cargo_error()

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    preserved = state["potentials"]["rust"]["cargo_error"]
    assert preserved == 1
    assert type(preserved) is int
    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"


@pytest.mark.parametrize(
    "extra",
    [
        {"unconfirmed_detectors": frozenset({"cargo_error"})},
        {"unexecuted_detectors": frozenset({"cargo_error"})},
        {"declared_detectors": frozenset({"clippy_warning"})},
    ],
)
def test_clean_zero_guards_drop_unpreserved_prior_record(extra):
    state = _state_with_cargo_error()
    state["potentials"] = {
        "rust": {"cargo_error": _complete_record(7), "clippy_warning": 2}
    }

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            **extra,
        ),
    )

    assert "cargo_error" not in state["potentials"]["rust"]
    record = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert record["status"] == "open"


def test_clean_zero_preserves_excludes_scoring_excluded_records():
    state = _state_with_cargo_error()
    state["potentials"] = {
        "rust": {"review": _complete_record(5), "clippy_warning": 2}
    }

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    assert "review" not in state["potentials"]["rust"]


def test_explicit_zero_remeasures_complete_zero():
    state = _state_with_cargo_error()
    state["potentials"] = {"rust": {"cargo_error": _complete_record(7)}}

    merge_scan(
        state,
        [],
        MergeScanOptions(lang="rust", potentials={"cargo_error": 0}),
    )

    record = state["potentials"]["rust"]["cargo_error"]
    assert record["value"] == 0
    assert record["complete"] is True
    finding = state["work_items"]["cargo_error::src/lib.rs::boom"]
    assert finding["status"] == "auto_resolved"
    assert finding["resolution_kind"] == "scan_absent"
