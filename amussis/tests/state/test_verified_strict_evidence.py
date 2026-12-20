"""Strict channels charge only work no scan has confirmed.

`strict` and `verified_strict` share one failure predicate: open work,
wontfix/quarantine/deferral, unconfirmed absence, and unverified
`fixed`/`false_positive` all count in both, while scan-corroborated
resolutions and the verified auto-resolution kinds pass both. Lenient
keeps its narrower status semantics. Suppressed findings are excluded
only from lenient scoring; the strict channels still charge them until
a scan corroborates the disposition. These pins fix both directions
and the mechanics that keep them honest:

* the predicate's evidence rule (`is_failure`),
* the score channels (`compute_score_bundle` / a real two-scan merge),
* the record structure the merge writes (`resolution_kind` + the attestation),
* the repair of records an older version stamped as verified without ever
  covering their file.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.attribution import compute_score_attribution
from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.policy.core import (
    ATTESTED_RESOLUTION_STATUSES,
    SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS,
    VERIFIED_RESOLUTION_KINDS,
    is_failure,
)
from amussis.engine._scoring.results.core import (
    compute_health_score,
    compute_score_bundle,
)
from amussis.engine.contracts.issues import make_issue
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
        assert is_failure(_record(status), "verified_strict") is True
        assert is_failure(_record(status, scan_verified=False), "verified_strict") is True

    def test_unverified_absence_is_charged(self) -> None:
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
        record = _record("fixed", scan_verified=True)
        record["resolution_kind"] = kind
        assert is_failure(record, "verified_strict") is True

    def test_lenient_passes_unverified_resolutions_strict_charges_them(self) -> None:
        for status in ("fixed", "false_positive", "auto_resolved"):
            assert is_failure({"status": status}, "lenient") is False
        assert is_failure({"status": "fixed"}, "strict") is True
        assert is_failure({"status": "false_positive"}, "strict") is True
        assert is_failure({"status": "auto_resolved"}, "strict") is True
        for status in ("open", "wontfix", "deferred", "triaged_out"):
            assert is_failure({"status": status}, "verified_strict") is True

    @pytest.mark.parametrize(
        "status",
        [
            "open",
            "wontfix",
            "quarantined",
            "deferred",
            "triaged_out",
            "fixed",
            "false_positive",
            "auto_resolved",
        ],
    )
    @pytest.mark.parametrize("scan_verified", [None, False, True])
    @pytest.mark.parametrize(
        "kind",
        [None, "because_i_said_so", *sorted(SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS), *sorted(VERIFIED_RESOLUTION_KINDS)],
    )
    def test_strict_and_verified_agree_on_every_evidence_shape(
        self, status: str, scan_verified: bool | None, kind: str | None
    ) -> None:
        record = _record(status, scan_verified=scan_verified, kind=kind)
        assert is_failure(record, "strict") == is_failure(record, "verified_strict")

    @pytest.mark.parametrize("status", sorted(ATTESTED_RESOLUTION_STATUSES))
    def test_detector_stats_strict_matches_verified_until_corroborated(
        self, status: str
    ) -> None:
        issues = {
            "a": _scored_issue("a.py"),
            "b": _scored_issue("b.py", status=status),
        }
        stats = detector_stats_by_mode("unused", issues, 10)
        assert stats["strict"] == stats["verified_strict"]
        assert stats["strict"][1] == 2
        assert stats["lenient"][1] == 1
        corroborated = {
            "a": _scored_issue("a.py"),
            "b": _scored_issue(
                "b.py",
                status=status,
                resolution_attestation=_attestation(scan_verified=True),
            ),
        }
        stats = detector_stats_by_mode("unused", corroborated, 10)
        assert stats["strict"] == stats["verified_strict"]
        assert stats["strict"][1] == 1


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
        assert compute_health_score(
            bundle.verified_strict_dimension_scores
        ) == compute_health_score(bundle.strict_dimension_scores)
        for dimension, row in bundle.strict_dimension_scores.items():
            assert (
                bundle.verified_strict_dimension_scores[dimension]["score"]
                == row["score"]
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
        assert compute_health_score(
            after.verified_strict_dimension_scores
        ) < compute_health_score(before.verified_strict_dimension_scores)
        assert compute_health_score(
            after.verified_strict_dimension_scores
        ) == compute_health_score(after.strict_dimension_scores)

    def test_adding_a_corroborated_resolution_raises_both_strict_scores(self) -> None:
        unverified = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="fixed", resolution_attestation=_attestation(scan_verified=False)),
        )
        corroborated = _bundle(
            _scored_issue("a.py"),
            _scored_issue("b.py", status="fixed", resolution_attestation=_attestation(scan_verified=True)),
        )
        assert (
            compute_health_score(unverified.strict_dimension_scores)
            == compute_health_score(unverified.verified_strict_dimension_scores)
            < 100.0
        )
        assert compute_health_score(
            corroborated.verified_strict_dimension_scores
        ) > compute_health_score(unverified.verified_strict_dimension_scores)
        assert compute_health_score(
            corroborated.strict_dimension_scores
        ) > compute_health_score(unverified.strict_dimension_scores)
        assert compute_health_score(
            corroborated.strict_dimension_scores
        ) == compute_health_score(corroborated.verified_strict_dimension_scores)

    @pytest.mark.parametrize(
        "status,scan_verified,expected_strict_failing",
        [
            ("open", None, 2),
            ("wontfix", None, 2),
            ("fixed", False, 2),
            ("false_positive", False, 2),
            ("fixed", True, 1),
            ("false_positive", True, 1),
        ],
    )
    def test_suppressed_findings_still_count_in_strict_channels(
        self, status: str, scan_verified: bool | None, expected_strict_failing: int
    ) -> None:
        suppressed = _scored_issue("b.py", status=status, suppressed=True)
        if scan_verified is not None:
            suppressed["resolution_attestation"] = _attestation(
                scan_verified=scan_verified
            )
        bundle = _bundle(_scored_issue("a.py"), suppressed)
        assert compute_health_score(
            bundle.strict_dimension_scores
        ) == compute_health_score(bundle.verified_strict_dimension_scores)
        stats = detector_stats_by_mode(
            "unused", {"a": _scored_issue("a.py"), "b": suppressed}, 10
        )
        assert stats["strict"][1] == expected_strict_failing
        assert stats["verified_strict"][1] == expected_strict_failing
        assert stats["lenient"][1] == 1
        assert compute_health_score(bundle.dimension_scores) == 90.0

    def test_strict_attribution_tracks_the_strict_score(self) -> None:
        def item(status="open", *, suppressed=False, scan_verified=False):
            return {
                "id": "a",
                "detector": "cycles",
                "status": status,
                "file": "a.py",
                "zone": "production",
                "confidence": "medium",
                "suppressed": suppressed,
                "resolution_kind": None,
                "resolution_attestation": {"scan_verified": scan_verified},
                "detail": {},
            }

        potentials = {"cycles": 10}
        for mode in ("strict", "verified_strict"):
            suppressed = compute_score_attribution(
                {"a": item()}, {"a": item(suppressed=True)}, potentials, potentials, mode=mode
            )
            assert suppressed.score_after == suppressed.score_before
            assert suppressed.failing_delta_by_detector == {}
            assert suppressed.resolved_findings == 0
            assert suppressed.suppressed == 1

            unverified = compute_score_attribution(
                {"a": item()}, {"a": item(status="fixed")}, potentials, potentials, mode=mode
            )
            assert unverified.score_after == unverified.score_before
            assert unverified.failing_delta_by_detector == {}
            assert unverified.resolved_findings == 0
            assert unverified.transitions == {("open", "fixed_unverified"): 1}

            corroborated = compute_score_attribution(
                {"a": item(suppressed=True)},
                {"a": item(status="fixed", suppressed=True, scan_verified=True)},
                potentials,
                potentials,
                mode=mode,
            )
            assert corroborated.score_after > corroborated.score_before
            assert corroborated.failing_delta_by_detector["cycles"].delta == -1
            assert corroborated.resolved_findings == 1

        lenient = compute_score_attribution(
            {"a": item()}, {"a": item(suppressed=True)}, potentials, potentials
        )
        assert lenient.score_after > lenient.score_before

    def test_confirmed_detector_absence_stops_charging_scores(self) -> None:
        """A confirmed detector that ran and no longer reports the finding
        stamps ``scan_absent``; strict and verified both stop charging it."""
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
            assert issue["resolution_kind"] == "scan_absent"
        assert state["strict_score"] == 100.0
        assert state["verified_strict_score"] == state["strict_score"]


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
        assert is_failure(issue, "strict") is True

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
        assert is_failure(issue, "strict") is True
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

        assert resolved == 1
        assert out_of_scope == 0
        assert issue["resolution_kind"] == "scan_corroborated"
        assert issue["resolution_attestation"]["scan_verified"] is True
        assert is_failure(issue, "verified_strict") is False
        assert is_failure(issue, "strict") is False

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
    assert record.get("resolution_kind") is None
    assert "resolution_attestation" not in record
    assert is_failure(record, "verified_strict") is True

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
    assert issue["resolution_kind"] is None
    assert issue["resolution_attestation"]["scan_verified"] is False
    assert is_failure(issue, "verified_strict") is True
