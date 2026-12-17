"""Only canonical false-positive reopen cycles are excluded from freshness."""

import argparse
import json
from copy import deepcopy
from types import SimpleNamespace

from amussis.base.config import ConfigView

import pytest

from amussis.app.commands.scan import workflow
from amussis.app.commands.scan import workflow_reporting
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.schema import empty_state


def orphan(file="src/cli.py"):
    issue = make_issue(
        "orphaned",
        file,
        "no_importers",
        tier=3,
        confidence="high",
        summary="No static importers",
        detail={},
    )
    # ``make_issue`` does not stamp lang; production scan records do.
    # The runtime merge below is lang-scoped (``python``), so the fixture
    # must name its owning language or it is skipped as other-lang work.
    issue["lang"] = "python"
    return issue


@pytest.fixture
def run_app_merge(monkeypatch, tmp_path):
    state = empty_state()
    state["last_scan"] = "2026-01-01T10:00:00+00:00"
    state["scan_count"] = 10
    state["subjective_assessments"] = {
        "design_coherence": {
            "score": 90,
            "source": "holistic",
            "assessed_at": "2026-01-01T11:00:00+00:00",
        }
    }
    issue = orphan()
    issue.update(status="false_positive", resolved_at="2026-01-01T09:00:00+00:00")
    state["work_items"][issue["id"]] = issue
    plan = empty_plan()
    plan["skipped"][issue["id"]] = {
        "issue_id": issue["id"],
        "kind": "false_positive",
        "note": "Executable has dynamic callers",
        "attestation": "Reviewed fixture",
        "created_at": "2026-01-01T09:00:00+00:00",
        "review_after": None,
        "skipped_at_scan": 1,
    }
    state_path = tmp_path / "state.json"
    runtime = workflow.ScanRuntime(
        args=argparse.Namespace(force_resolve=True),
        state_path=state_path,
        state=state,
        path=tmp_path,
        config={},
        settings=ConfigView.from_mapping(),
        lang=SimpleNamespace(name="python", zone_map=None),
        lang_label="Python",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
    monkeypatch.setattr(workflow_reporting, "rel", lambda path: ".")
    monkeypatch.setattr(workflow_reporting, "get_exclusions", lambda: ())
    monkeypatch.setattr(workflow_reporting, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(workflow_reporting, "_persist_scan_coverage", lambda *args: None)
    monkeypatch.setattr(workflow_reporting, "mark_stale_holistic", lambda *args: None)
    monkeypatch.setattr(workflow_reporting, "save_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(workflow_reporting, "mutate_state", lambda fn, path, **kwargs: fn(state))
    monkeypatch.setattr(
        workflow_reporting,
        "_reconcile_plan_post_scan",
        lambda rt, **kwargs: reconcile_plan_after_scan(plan, rt.state),
    )

    def run(current):
        (tmp_path / "plan.json").write_text(json.dumps(plan))
        return workflow.merge_scan_results(
            runtime, deepcopy(current), {"orphaned": 10}, None
        )

    return state, plan, deepcopy(issue), run


def test_active_canonical_false_positive_stays_fresh_and_reopen_count_retained(
    run_app_merge,
):
    state, plan, current, run = run_app_merge
    for count in (1, 2):
        result = run([current])
        assert result.diff["reopened"] == 1
        assert state["work_items"][current["id"]]["status"] == "false_positive"
        assert state["work_items"][current["id"]]["reopen_count"] == count
        assert not state["subjective_assessments"]["design_coherence"].get(
            "needs_review_refresh"
        )


def test_canonical_false_positive_reappearance_revokes_verification_until_absence(
    run_app_merge,
):
    state, plan, current, run = run_app_merge
    issue = state["work_items"][current["id"]]
    issue["resolution_attestation"] = {
        "kind": "manual",
        "text": "Reviewed fixture",
        "attested_at": "2026-01-01T09:00:00+00:00",
        "scan_verified": True,
        "scan_verified_at": "2026-01-01T10:00:00+00:00",
        "scan_verification_text": "Absent from detector output in latest scan",
    }
    result = run([current])
    assert result.diff["reopened"] == 1
    # Status agreement: canonical disposition keeps the record resolved
    # at save and final, matching the queue exclusion.
    assert issue["status"] == "false_positive"
    # Evidence honesty: the detector re-reported the finding, so the
    # absence corroboration is revoked (operator attestation kept);
    # strict charges the now-unverified FP until a confirmed absence
    # re-verifies it.
    attestation = issue["resolution_attestation"]
    assert attestation["scan_verified"] is False
    assert "scan_verified_at" not in attestation
    assert "scan_verification_text" not in attestation
    assert attestation["kind"] == "manual"
    assert state["strict_score"] == 90.0
    assert not state["subjective_assessments"]["design_coherence"].get(
        "needs_review_refresh"
    )
    run([])
    assert issue["status"] == "false_positive"
    assert issue["resolution_attestation"]["scan_verified"] is True
    assert state["strict_score"] == pytest.approx(99.4)
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


def test_direct_merge_without_app_policy_keeps_reopening_semantics(run_app_merge):
    state, plan, current, run = run_app_merge
    result = merge_scan(state, [current], MergeScanOptions(potentials={"orphaned": 10}))
    assert result["reopened"] == 1
    assert state["work_items"][current["id"]]["status"] == "open"
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


def test_new_issue_same_detector_stales_even_with_canonical_false_positive(
    run_app_merge,
):
    state, plan, current, run = run_app_merge
    new = orphan("src/unreachable.py")
    run([current, new])
    assert state["work_items"][current["id"]]["status"] == "false_positive"
    assert state["work_items"][new["id"]]["status"] == "open"
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


@pytest.mark.parametrize(
    "kind", [None, "permanent", "temporary", "triage_observe_auto"]
)
def test_removed_changed_or_expired_skip_does_not_protect(run_app_merge, kind):
    state, plan, current, run = run_app_merge
    if kind is None:
        plan["skipped"].clear()
    else:
        plan["skipped"][current["id"]].update(
            kind=kind, review_after=1, skipped_at_scan=1
        )
    run([current])
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]
    if kind == "temporary":
        assert current["id"] not in plan["skipped"]
        assert state["work_items"][current["id"]]["status"] == "open"


def test_superseded_false_positive_skip_does_not_protect(run_app_merge):
    state, plan, current, run = run_app_merge
    plan["superseded"][current["id"]] = {
        "original_id": current["id"],
        "status": "superseded",
        "superseded_at": "2026-01-01T09:00:00+00:00",
        "candidates": [],
    }
    run([current])
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


def test_existing_refresh_reason_survives_canonical_reappearance(run_app_merge):
    state, plan, current, run = run_app_merge
    assessment = state["subjective_assessments"]["design_coherence"]
    assessment.update(
        needs_review_refresh=True,
        refresh_reason="review_issue_fixed",
        stale_since="2026-01-01T09:00:00+00:00",
    )
    before = deepcopy(assessment)
    run([current])
    assert assessment == before


def test_first_absence_verification_stales_despite_canonical_skip(run_app_merge):
    state, plan, current, run = run_app_merge
    run([])
    assert state["work_items"][current["id"]]["resolution_attestation"]["scan_verified"]
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


def test_absence_after_same_second_reappearance_still_adds_evidence(run_app_merge):
    state, plan, current, run = run_app_merge
    issue = state["work_items"][current["id"]]
    issue["resolution_attestation"] = {
        "scan_verified": True,
        "scan_verified_at": "2026-01-01T10:00:00+00:00",
        "scan_verification_text": "Absent from detector output in latest scan",
    }
    run([current])
    # Raw false-positive reappearance revokes the old verification
    # (status stays false_positive under the canonical disposition).
    assert issue["status"] == "false_positive"
    assert not issue.get("resolution_attestation", {}).get("scan_verified")
    assert not state["subjective_assessments"]["design_coherence"].get(
        "needs_review_refresh"
    )
    run([])
    assert issue["resolution_attestation"]["scan_verified"]
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]


def test_explicit_false_positive_does_not_expire_like_temporary_skip(run_app_merge):
    state, plan, current, run = run_app_merge
    plan["skipped"][current["id"]].update(review_after=1, skipped_at_scan=1)
    run([current])
    assert current["id"] in plan["skipped"]
    assert not state["subjective_assessments"]["design_coherence"].get(
        "needs_review_refresh"
    )


def test_canonical_reappearance_never_leaves_open_at_save(
    run_app_merge, monkeypatch
):
    state, plan, current, run = run_app_merge
    saved = []
    monkeypatch.setattr(
        workflow_reporting,
        "save_state",
        lambda state, *args, **kwargs: saved.append(deepcopy(state)),
    )
    run([current])
    assert saved[0]["work_items"][current["id"]]["status"] == "false_positive"
    assert saved[0]["work_items"][current["id"]]["reopen_count"] == 1
    assert state["work_items"][current["id"]]["status"] == "false_positive"
    assert not state["subjective_assessments"]["design_coherence"].get(
        "needs_review_refresh"
    )


def test_plan_read_failure_defaults_to_original_freshness_semantics(
    run_app_merge, monkeypatch
):
    from amussis.app.commands.scan import plan_reconcile

    state, plan, current, run = run_app_merge

    def failed_load(path):
        raise ValueError("Synthetic unreadable plan")

    monkeypatch.setattr(plan_reconcile, "load_plan", failed_load)
    run([current])
    assert state["subjective_assessments"]["design_coherence"]["needs_review_refresh"]
