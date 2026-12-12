"""A review import is not evidence that a mechanical detector ran (#809)."""

from copy import deepcopy

import pytest

from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.policy.core import is_failure
from amussis.engine._state.merge_issues import verify_disappeared
from amussis.state import MergeScanOptions, empty_state, merge_scan
from amussis.tests.state.test_state import _make_raw_issue


@pytest.mark.parametrize("status", ["fixed", "wontfix", "false_positive"])
@pytest.mark.parametrize("scan_path", [".", "other"])
@pytest.mark.parametrize("confirmed_detectors", [None, set(), {"review"}])
def test_manual_resolution_requires_detector_evidence(
    status, scan_path, confirmed_detectors
):
    issue = _make_raw_issue(
        "smells::src/a.py::item", detector="smells", file="src/a.py", status=status
    )
    issue["note"] = "Manual disposition"
    issue["resolution_attestation"] = {
        "kind": "manual", "text": "reviewed", "scan_verified": False,
    }
    existing = {issue["id"]: issue}
    before = deepcopy(existing)

    result = verify_disappeared(
        existing, set(), set(), "2026-03-14T00:00:00+00:00",
        lang=None, scan_path=scan_path, confirmed_detectors=confirmed_detectors,
    )

    assert result == (0, 0, 0, set())
    assert existing == before


@pytest.mark.parametrize("status", ["fixed", "wontfix", "false_positive"])
@pytest.mark.parametrize("evidence", ["potentials", "output"])
def test_manual_resolution_is_verified_when_detector_ran(status, evidence):
    state = empty_state()
    issue = _make_raw_issue(
        "smells::a.py::item", detector="smells", file="a.py", status=status
    )
    state["work_items"][issue["id"]] = issue
    output = []
    options = MergeScanOptions(potentials={"smells": 10})
    if evidence == "output":
        output = [_make_raw_issue("smells::b.py::item", detector="smells", file="b.py")]
        options = MergeScanOptions()

    diff = merge_scan(state, output, options)

    assert diff["auto_resolved"] == 1
    assert issue["status"] == status
    assert issue["resolution_attestation"]["scan_verified"] is True
    if status == "wontfix":
        assert issue.get("resolution_kind") is None
    else:
        assert issue["resolution_kind"] == "scan_corroborated"


def test_force_resolve_does_not_invent_detector_evidence():
    state = empty_state()
    issue = _make_raw_issue("smells::a.py::item", detector="smells", status="fixed")
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(state, [], MergeScanOptions(force_resolve=True, potentials={"review": 1}))

    assert diff["auto_resolved"] == 0
    assert "resolution_attestation" not in issue


_EXCLUDE = ("billing/*",)
_AFTER_SCOPE_CHANGE = "2025-06-01T00:00:00+00:00"

def _attestation_log_entry(pattern: str, *, affected: int = 1) -> dict:
    """The audit row `amussis exclude` writes (record_attested_lever)."""
    return {
        "timestamp": _AFTER_SCOPE_CHANGE,
        "scan_at": None,
        "command": "exclude",
        "pattern": pattern,
        "attestation": (
            "I have actually reviewed this exclusion and I am not gaming the score"
        ),
        "affected": affected,
    }


def _verify_scope_change(existing, *, current_ids=(), suspects=(), confirmed=("smells",)):
    """Run the post-scan reconciliation the way a narrowed-scope scan does."""
    return verify_disappeared(
        existing,
        set(current_ids),
        set(suspects),
        _AFTER_SCOPE_CHANGE,
        lang="python",
        scan_path=None,
        exclude=_EXCLUDE,
        project_root=None,
        zone_map=None,
        confirmed_detectors=set(confirmed),
        semantic_correction_ids=set(),
    )


def test_open_record_on_scan_time_excluded_file_resolves_but_keeps_failing_strict():
    existing = {"i1": _make_raw_issue("i1", detector="smells", file="billing/ledger.py", lang="python")}

    resolved, _, _, changed = _verify_scope_change(existing)

    assert resolved == 1
    assert changed == {"smells"}
    rec = existing["i1"]
    assert rec["status"] == "auto_resolved"
    assert rec["resolved_at"] == _AFTER_SCOPE_CHANGE
    assert rec["resolution_kind"] == "scan_excluded"
    assert is_failure(rec, "strict") is True

def test_attested_exclude_keeps_the_strict_exemption():
    state = empty_state()
    issue = _make_raw_issue(
        "smells::billing/ledger.py::item", detector="smells", file="billing/ledger.py"
    )
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            exclude=_EXCLUDE, attested_excludes=_EXCLUDE, potentials={"smells": 1}
        ),
    )

    assert diff["auto_resolved"] == 1
    rec = state["work_items"][issue["id"]]
    assert rec["status"] == "auto_resolved"
    assert rec["resolution_kind"] == "excluded"
    assert not is_failure(rec, "strict")

    pass_rate, failing, _ = detector_stats_by_mode("smells", state["work_items"], 1)["strict"]
    assert failing == 0
    assert pass_rate == 1.0


def test_user_disposition_on_excluded_file_is_preserved():
    existing = {
        "i1": _make_raw_issue(
            "i1", detector="smells", file="billing/ledger.py", status="wontfix"
        )
    }
    existing["i1"]["note"] = "Legacy module, scheduled for retirement"
    before = deepcopy(existing)

    resolved, _, _, _ = _verify_scope_change(existing)

    assert resolved == 0
    assert existing == before, "a wontfix must survive a scope change untouched"


def test_suspect_record_on_excluded_file_is_never_touched():
    existing = {"i1": _make_raw_issue("i1", detector="review", file="billing/ledger.py")}
    before = deepcopy(existing)

    resolved, _, _, _ = _verify_scope_change(existing, suspects=("review",), confirmed=())

    assert resolved == 0
    assert existing == before


def test_in_scope_absence_from_confirmed_detector_is_scan_absent_evidence():
    existing = {"i1": _make_raw_issue("i1", detector="smells", file="src/app.py", lang="python")}

    resolved, _, _, _ = _verify_scope_change(existing)

    assert resolved == 1
    rec = existing["i1"]
    assert rec["status"] == "auto_resolved"
    assert rec["resolution_kind"] == "scan_absent"
    assert not is_failure(rec, "strict")
    assert not is_failure(rec, "verified_strict")


def test_attested_excluded_records_stop_being_charged_against_the_shrunk_denominator():
    state = empty_state()
    in_scope = _make_raw_issue("in-scope", detector="smells", file="src/app.py")
    state["work_items"]["in-scope"] = in_scope
    for i in range(4):
        state["work_items"][f"stale-{i}"] = _make_raw_issue(
            f"stale-{i}", detector="smells", file=f"billing/b{i}.py"
        )

    diff = merge_scan(
        state,
        [in_scope],
        MergeScanOptions(
            exclude=_EXCLUDE, attested_excludes=_EXCLUDE, potentials={"smells": 4}
        ),
    )

    assert diff["auto_resolved"] == 4

    for mode in ("lenient", "strict", "verified_strict"):
        pass_rate, failing, weighted = detector_stats_by_mode("smells", state["work_items"], 4)[mode]
        assert failing == 1, f"{mode} charged {failing} findings against 4 in-scope files"
        assert weighted == 0.7
        assert pass_rate == (4 - 0.7) / 4

def test_unattested_excluded_records_stay_charged_against_strict():
    state = empty_state()
    in_scope = _make_raw_issue("in-scope", detector="smells", file="src/app.py")
    state["work_items"]["in-scope"] = in_scope
    for i in range(4):
        state["work_items"][f"stale-{i}"] = _make_raw_issue(
            f"stale-{i}", detector="smells", file=f"billing/b{i}.py"
        )

    diff = merge_scan(state, [in_scope], MergeScanOptions(exclude=_EXCLUDE, potentials={"smells": 4}))

    assert diff["auto_resolved"] == 4
    for i in range(4):
        assert state["work_items"][f"stale-{i}"]["resolution_kind"] == "scan_excluded"

    stats = detector_stats_by_mode("smells", state["work_items"], 4)
    lenient, strict, verified = stats["lenient"], stats["strict"], stats["verified_strict"]
    assert strict[1] == 5
    assert strict[0] < 1.0
    assert lenient[1] == 1
    assert verified[1] == 5
    assert verified[0] == strict[0]

def test_stale_attestation_log_row_alone_does_not_grant_the_exemption():
    state = empty_state()
    state["attestation_log"] = [_attestation_log_entry(_EXCLUDE[0])]
    issue = _make_raw_issue(
        "smells::billing/ledger.py::item", detector="smells", file="billing/ledger.py"
    )
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(state, [], MergeScanOptions(exclude=_EXCLUDE, potentials={"smells": 1}))

    assert diff["auto_resolved"] == 1
    rec = state["work_items"][issue["id"]]
    assert rec["resolution_kind"] == "scan_excluded"
    assert is_failure(rec, "strict") is True

    _pass_rate, failing, _weighted = detector_stats_by_mode(
        "smells", state["work_items"], 1
    )["strict"]
    assert failing == 1


def test_non_open_excluded_record_outside_scope_keeps_the_scope_attestation():
    """The exclusion shortcut for open records must not swallow scope evidence.

    A manually resolved record on an excluded file outside a narrowed
    ``scan_path`` still receives ``scan_out_of_scope``: the exclusive
    exclusion branch only owns open records.
    """
    issue = _make_raw_issue(
        "i1", detector="smells", file="billing/ledger.py", status="fixed", lang="python"
    )
    existing = {"i1": issue}

    result = verify_disappeared(
        existing,
        set(),
        set(),
        _AFTER_SCOPE_CHANGE,
        lang="python",
        scan_path="src",
        exclude=_EXCLUDE,
        project_root=None,
        zone_map=None,
        confirmed_detectors={"smells"},
        semantic_correction_ids=set(),
    )

    assert result[2] == 1
    assert issue["status"] == "fixed"
    assert issue["resolution_kind"] == "scan_out_of_scope"
    assert issue["resolution_attestation"].get("scan_verified") is not True
