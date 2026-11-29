"""`verified_strict` charges only work no scan has confirmed.

The mode is the verification channel. Its correct shape is

    verified_strict failures = strict failures
                               + unverified `fixed`/`false_positive`
                               - resolutions carrying direct evidence

and nothing else. It was inverted in both directions: it charged corroborated
`fixed`/`false_positive` work (harsher than strict on verified work) while
exempting `auto_resolved` outright (more lenient than strict on pure
absence-inference), so a green suite said nothing about what "Verified score"
meant. These pins fix both directions and the mechanics that keep them honest:

* the predicate's evidence rule (`is_failure`),
* the score channels (`compute_score_bundle` / a real two-scan merge),
* the record structure the merge writes (`resolution_kind` + the attestation),
* the repair of records an older version stamped as verified without ever
  covering their file.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.policy.core import (
    ATTESTED_RESOLUTION_STATUSES,
    SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS,
    VERIFIED_RESOLUTION_KINDS,
    is_failure,
)
from amussis.engine._scoring.results.core import compute_score_bundle
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.merge_issues import verify_disappeared
from amussis.engine._state.resolution import resolve_issues
from amussis.engine._state.schema import empty_state
from amussis.state import MergeScanOptions, merge_scan

NOW = "2026-03-01T00:00:00+00:00"


def _attestation(*, scan_verified: bool) -> dict:
    return {
        "kind": "manual",
        "text": "I fixed this and checked the call sites",
        "attested_at": "2026-02-01T00:00:00+00:00",
        "scan_verified": scan_verified,
    }


def _record(
    status: str,
    *,
    scan_verified: bool | None = None,
    kind: str | None = None,
) -> dict:
    record: dict = {"status": status}
    if scan_verified is not None:
        record["resolution_attestation"] = _attestation(scan_verified=scan_verified)
    if kind is not None:
        record["resolution_kind"] = kind
    return record


def _scored_issue(file: str, *, status: str = "open", **evidence) -> dict:
    issue = {
        "detector": "unused",
        "status": status,
        "confidence": "high",
        "file": file,
        "zone": "production",
    }
    issue.update(evidence)
    return issue


def _bundle(*issues: dict) -> object:
    return compute_score_bundle(
        {str(index): issue for index, issue in enumerate(issues)},
        {"unused": 10},
    )


def _manual_record(
    file: str = "src/a.py",
    *,
    status: str = "fixed",
    scan_verified: bool = False,
    **extra,
) -> dict:
    issue = make_issue(
        "smells",
        file,
        "item",
        tier=3,
        confidence="high",
        summary="Synthetic structural concern",
    )
    issue.update(status=status, resolved_at=NOW)
    issue["resolution_attestation"] = _attestation(scan_verified=scan_verified)
    issue.update(extra)
    return issue


# ---------------------------------------------------------------------------
# The predicate
# ---------------------------------------------------------------------------


class TestVerifiedStrictPredicate:
    def test_corroborated_fixed_work_stops_failing(self) -> None:
        assert is_failure(_record("fixed", scan_verified=True), "verified_strict") is False

    def test_corroborated_false_positive_stops_failing(self) -> None:
        assert (
            is_failure(_record("false_positive", scan_verified=True), "verified_strict")
            is False
        )

    @pytest.mark.parametrize("status", sorted(ATTESTED_RESOLUTION_STATUSES))
    def test_unverified_manual_resolution_still_fails(self, status: str) -> None:
        # This is the point of the mode: a person's label is not evidence.
        assert is_failure(_record(status), "verified_strict") is True
        assert is_failure(_record(status, scan_verified=False), "verified_strict") is True

    def test_unverified_absence_is_charged(self) -> None:
        # `auto_resolved` with no verified kind is inference from absence; it
        # must not buy a better verified score than strict.
        assert is_failure({"status": "auto_resolved"}, "verified_strict") is True
        assert (
            is_failure(
                {"status": "auto_resolved", "resolution_kind": None},
                "verified_strict",
            )
            is True
        )

    @pytest.mark.parametrize("kind", sorted(VERIFIED_RESOLUTION_KINDS))
    def test_verified_absence_kinds_stay_exempt(self, kind: str) -> None:
        record = {"status": "auto_resolved", "resolution_kind": kind}
        assert is_failure(record, "verified_strict") is False
        assert is_failure(record, "strict") is False

    def test_an_invented_kind_is_not_evidence(self) -> None:
        record = {"status": "auto_resolved", "resolution_kind": "because_i_said_so"}
        assert is_failure(record, "verified_strict") is True

    @pytest.mark.parametrize("kind", sorted(SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS))
    def test_out_of_scope_kind_cannot_read_as_verification(self, kind: str) -> None:
        # A narrowed scan that never covered the file records this kind. A
        # stale record can carry both it and the flag; the structure wins.
        record = _record("fixed", scan_verified=True)
        record["resolution_kind"] = kind
        assert is_failure(record, "verified_strict") is True

    def test_lenient_and_strict_keep_their_status_semantics(self) -> None:
        for status in ("fixed", "false_positive", "auto_resolved"):
            assert is_failure({"status": status}, "lenient") is False
        assert is_failure({"status": "fixed"}, "strict") is False
        assert is_failure({"status": "false_positive"}, "strict") is False
        assert is_failure({"status": "auto_resolved"}, "strict") is True
        for status in ("open", "wontfix", "deferred", "triaged_out"):
            assert is_failure({"status": status}, "verified_strict") is True


# ---------------------------------------------------------------------------
# The score channels
# ---------------------------------------------------------------------------


class TestVerifiedStrictScore:
    def test_verified_strict_never_exceeds_strict(self) -> None:
        """The one-line statement of what the mode means."""
        bundle = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="wontfix"),
            _scored_issue("c.py", status="auto_resolved"),
            _scored_issue("d.py", status="fixed"),
            _scored_issue(
                "e.py",
                status="false_positive",
                resolution_attestation=_attestation(scan_verified=True),
            ),
        )
        assert bundle.verified_strict_score <= bundle.strict_score
        for dimension, row in bundle.strict_dimension_scores.items():
            assert (
                bundle.verified_strict_dimension_scores[dimension]["score"]
                <= row["score"]
            ), dimension

    def test_absence_inference_is_charged_by_both_strict_and_verified(self) -> None:
        bundle = _bundle(_scored_issue("a.py", status="auto_resolved"))
        assert bundle.strict_dimension_scores["Code quality"]["score"] == 90.0
        assert bundle.verified_strict_dimension_scores["Code quality"]["score"] == 90.0

    def test_adding_unverified_absence_does_not_raise_the_verified_score(self) -> None:
        before = _bundle(_scored_issue("a.py"))
        after = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="auto_resolved"),
        )
        assert after.verified_strict_score < before.verified_strict_score
        assert after.verified_strict_score == after.strict_score

    def test_adding_a_corroborated_resolution_raises_the_verified_score(self) -> None:
        unverified = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="fixed", resolution_attestation=_attestation(scan_verified=False)),
        )
        corroborated = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="fixed", resolution_attestation=_attestation(scan_verified=True)),
        )
        assert corroborated.verified_strict_score > unverified.verified_strict_score
        # Strict never charged the manual resolution in either case.
        assert corroborated.strict_score == unverified.strict_score

    def test_a_scan_that_fixes_nothing_does_not_raise_the_verified_score(self) -> None:
        """Two real scans: three findings merely vanish, nobody fixes anything."""
        state = empty_state()
        state["potentials"] = {"python": {"unused": 10}}
        for index in range(3):
            issue = make_issue(
                "unused",
                f"src/mod{index}.py",
                "helper",
                tier=3,
                confidence="high",
                summary="unused helper",
            )
            issue["lang"] = "python"
            state["work_items"][issue["id"]] = issue

        diff = merge_scan(
            state,
            [],
            MergeScanOptions(
                lang="python",
                force_resolve=True,
                potentials={"unused": 10},
            ),
        )

        assert diff["auto_resolved"] == 3
        for issue in state["work_items"].values():
            assert issue["status"] == "auto_resolved"
            assert issue["resolution_kind"] is None
        assert state["strict_score"] == 70.0
        assert state["verified_strict_score"] == state["strict_score"]


# ---------------------------------------------------------------------------
# The merge's evidence record
# ---------------------------------------------------------------------------


class TestOutOfScopeEvidence:
    def test_a_narrowed_scan_records_absence_without_verifying(self) -> None:
        issue = _manual_record()
        existing = {issue["id"]: issue}

        resolved, _lang, out_of_scope, detectors = verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path="other",
            confirmed_detectors={"smells"},
        )

        assert issue["status"] == "fixed"
        assert issue["resolution_kind"] in SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS
        assert issue["resolution_attestation"]["scan_verified"] is False
        assert "Still absent in current scan scope" in issue["note"]
        assert (resolved, out_of_scope) == (0, 1)
        assert detectors == {"smells"}
        assert is_failure(issue, "verified_strict") is True

    def test_repeating_the_same_narrowed_scan_is_not_new_evidence(self) -> None:
        issue = _manual_record()
        existing = {issue["id"]: issue}
        kwargs = dict(
            current_ids=set(),
            suspect_detectors=set(),
            now=NOW,
            lang=None,
            scan_path="other",
            confirmed_detectors={"smells"},
        )
        verify_disappeared(existing, **kwargs)
        _resolved, _lang, out_of_scope, detectors = verify_disappeared(
            existing, **kwargs
        )

        assert out_of_scope == 0
        assert detectors == set()
        assert is_failure(issue, "verified_strict") is True

    def test_in_scope_absence_records_corroboration(self) -> None:
        issue = _manual_record()
        existing = {issue["id"]: issue}

        resolved, _lang, out_of_scope, _detectors = verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path=".",
            confirmed_detectors={"smells"},
        )

        assert resolved == 1
        assert out_of_scope == 0
        assert issue["resolution_kind"] == "scan_corroborated"
        assert issue["resolution_attestation"]["scan_verified"] is True
        assert is_failure(issue, "verified_strict") is False

    def test_earlier_corroboration_survives_a_narrowed_scan(self) -> None:
        issue = _manual_record(scan_verified=True, resolution_kind="scan_corroborated")
        existing = {issue["id"]: issue}

        _resolved, _lang, out_of_scope, _detectors = verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path="other",
            confirmed_detectors={"smells"},
        )

        assert out_of_scope == 1
        assert issue["resolution_kind"] == "scan_corroborated"
        assert issue["resolution_attestation"]["scan_verified"] is True
        assert is_failure(issue, "verified_strict") is False

    def test_a_full_scan_later_corroborates_a_previously_out_of_scope_record(self) -> None:
        # The out-of-scope kind records an observation, not a verdict: a later
        # scan that actually covers the file can still establish the evidence.
        issue = _manual_record()
        existing = {issue["id"]: issue}
        verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path="other",
            confirmed_detectors={"smells"},
        )
        assert issue["resolution_kind"] in SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS
        assert is_failure(issue, "verified_strict") is True

        resolved, _lang, out_of_scope, _detectors = verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path=".",
            confirmed_detectors={"smells"},
        )

        assert (resolved, out_of_scope) == (1, 0)
        assert issue["resolution_kind"] == "scan_corroborated"
        assert issue["resolution_attestation"]["scan_verified"] is True
        assert is_failure(issue, "verified_strict") is False

    def test_legacy_narrowed_scan_stamp_is_repaired(self) -> None:
        # Older versions stamped `scan_verified` for an absence they never
        # checked and wrote the scope note as the verification text. Left
        # alone, the inversion fix would treat that stamp as evidence.
        issue = _manual_record(scan_verified=True)
        issue["resolution_attestation"]["scan_verified_at"] = NOW
        issue["resolution_attestation"]["scan_verification_text"] = (
            "Still absent in current scan scope (src)"
        )
        existing = {issue["id"]: issue}

        verify_disappeared(
            existing,
            set(),
            set(),
            NOW,
            lang=None,
            scan_path="other",
            confirmed_detectors={"smells"},
        )

        attestation = issue["resolution_attestation"]
        assert attestation["scan_verified"] is False
        assert "scan_verified_at" not in attestation
        assert "scan_verification_text" not in attestation
        assert issue["resolution_kind"] in SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS
        assert is_failure(issue, "verified_strict") is True


def test_reappearance_clears_the_resolution_reason() -> None:
    state = empty_state()
    issue = _manual_record(scan_verified=False, resolution_kind="scan_out_of_scope")
    issue["detail"] = {"kind": "complex", "key": "k", "line": "1"}
    state["work_items"][issue["id"]] = issue
    assert is_failure(issue, "verified_strict") is True

    current = make_issue(
        "smells",
        "src/a.py",
        "item",
        tier=3,
        confidence="high",
        summary="Synthetic structural concern",
        detail={"kind": "complex", "key": "k", "line": "1"},
    )
    assert current["id"] == issue["id"]

    merge_scan(
        state,
        [current],
        MergeScanOptions(force_resolve=True, potentials={"smells": 1}),
    )

    record = state["work_items"][issue["id"]]
    assert record["status"] == "open"
    # The resolution ended, so its reason ended with it. A stale
    # `scan_out_of_scope` here would veto a later detector correction.
    assert record.get("resolution_kind") is None
    assert "resolution_attestation" not in record
    assert is_failure(record, "verified_strict") is True

    # A later full scan proves the finding a false positive. The detector's
    # own evidence resolves it even though the record once carried an
    # out-of-scope absence reason; the correction replaces the reason.
    correction = {
        "detector": "smells",
        "kind": "complex",
        "file": "src/a.py",
        "key": "k",
        "line": "1",
        "rule": "rule.v1",
        "evidence": "proof",
    }
    merge_scan(
        state,
        [],
        MergeScanOptions(
            force_resolve=True,
            scan_path=".",
            potentials={"smells": 1},
            semantic_corrections={issue["id"]: correction},
        ),
    )

    assert record["status"] == "false_positive"
    assert record.get("resolution_kind") is None
    attestation = record["resolution_attestation"]
    assert attestation["kind"] == "detector_semantic_correction"
    assert attestation["scan_verified"] is True
    assert is_failure(record, "verified_strict") is False


# ---------------------------------------------------------------------------
# A person's disposition replaces the scan's record
# ---------------------------------------------------------------------------


def test_manual_resolution_clears_the_scan_reason() -> None:
    state = empty_state()
    issue = make_issue(
        "unused",
        "src/dead.py",
        "helper",
        tier=3,
        confidence="high",
        summary="unused helper",
    )
    issue.update(status="auto_resolved", resolved_at=NOW, resolution_kind="file_deleted")
    state["work_items"][issue["id"]] = issue

    resolved = resolve_issues(
        state,
        issue["id"],
        status="fixed",
        note="Removed the dead helper",
        attestation="I deleted the function and its only call site.",
    )

    assert resolved == [issue["id"]]
    assert issue["status"] == "fixed"
    # The scan's reason for the old resolution must not carry over as if it
    # described this one.
    assert issue["resolution_kind"] is None
    assert issue["resolution_attestation"]["scan_verified"] is False
    assert is_failure(issue, "verified_strict") is True
