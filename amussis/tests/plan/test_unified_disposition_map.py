"""Tests for the unified triage disposition map (IssueDisposition)."""

from __future__ import annotations

from copy import deepcopy

from amussis.app.commands.plan.triage.confirmations.basic import (
    _AUTO_SKIP_VERDICTS,
    _apply_observe_auto_skips,
    _undo_observe_auto_skips,
)
from amussis.engine._plan.triage.stage_queue import cascade_clear_dispositions
from amussis.engine._plan.triage.stages.evidence_parsing import (
    resolve_short_hash_to_full_id,
)
import pytest

from amussis.engine._plan.triage.validation.organize_policy import (
    UnknownDispositionDecision,
    validate_organize_against_dispositions,
)
from amussis.engine.contracts.plan_types import IssueDisposition
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.skip_policy import (
    VALID_SKIP_KINDS,
    skip_kind_requires_attestation,
    skip_kind_state_status,
)


def test_issue_disposition_type_exists():
    """IssueDisposition is importable and has expected fields."""
    d: IssueDisposition = {
        "verdict": "genuine",
        "verdict_reasoning": "confirmed real",
        "files_read": ["src/foo.ts"],
        "recommendation": "fix it",
        "decision": "cluster",
        "target": "my-cluster",
        "decision_source": "reflect",
    }
    assert d["verdict"] == "genuine"
    assert d["decision_source"] == "reflect"


class TestResolveShortHash:
    def test_direct_match(self):
        valid = {"review::complexity::abcd1234"}
        assert resolve_short_hash_to_full_id("review::complexity::abcd1234", valid) == "review::complexity::abcd1234"

    def test_short_hash_resolves(self):
        valid = {"review::complexity::abcd1234"}
        assert resolve_short_hash_to_full_id("abcd1234", valid) == "review::complexity::abcd1234"

    def test_ambiguous_short_hash_returns_none(self):
        valid = {
            "review::complexity::abcd1234",
            "review::naming::abcd1234",
        }
        assert resolve_short_hash_to_full_id("abcd1234", valid) is None

    def test_unknown_hash_returns_none(self):
        valid = {"review::complexity::abcd1234"}
        assert resolve_short_hash_to_full_id("deadbeef", valid) is None


class TestCascadeClearDispositions:
    def test_observe_clears_all(self):
        meta = {
            "issue_dispositions": {
                "id1": {"verdict": "genuine", "decision": "cluster", "target": "c1", "decision_source": "reflect"},
                "id2": {"verdict": "false positive", "decision": "skip", "target": "fp", "decision_source": "observe_auto"},
            }
        }
        cascade_clear_dispositions(meta, "observe")
        assert meta["issue_dispositions"] == {}

    def test_reflect_clears_only_decisions(self):
        meta = {
            "issue_dispositions": {
                "id1": {
                    "verdict": "genuine",
                    "verdict_reasoning": "real",
                    "decision": "cluster",
                    "target": "c1",
                    "decision_source": "reflect",
                },
                "id2": {
                    "verdict": "false positive",
                    "decision": "skip",
                    "target": "fp",
                    "decision_source": "observe_auto",
                },
            }
        }
        cascade_clear_dispositions(meta, "reflect")
        assert meta["issue_dispositions"]["id1"]["verdict"] == "genuine"
        assert meta["issue_dispositions"]["id1"]["verdict_reasoning"] == "real"
        assert "decision" not in meta["issue_dispositions"]["id1"]
        assert "target" not in meta["issue_dispositions"]["id1"]
        assert "decision_source" not in meta["issue_dispositions"]["id1"]
        assert meta["issue_dispositions"]["id2"]["verdict"] == "false positive"
        assert meta["issue_dispositions"]["id2"]["decision"] == "skip"
        assert meta["issue_dispositions"]["id2"]["target"] == "fp"
        assert meta["issue_dispositions"]["id2"]["decision_source"] == "observe_auto"

    def test_no_dispositions_is_noop(self):
        meta = {}
        cascade_clear_dispositions(meta, "observe")
        assert "issue_dispositions" not in meta

    def test_other_stage_is_noop(self):
        meta = {"issue_dispositions": {"id1": {"verdict": "genuine"}}}
        cascade_clear_dispositions(meta, "organize")
        assert meta["issue_dispositions"]["id1"]["verdict"] == "genuine"

    def test_observe_clears_protected_disposition_entries(self):
        held = {"verdict": "genuine", "decision": "cluster", "target": "hold"}
        meta = {
            "protected_review_issue_ids": ["held"],
            "issue_dispositions": {
                "held": held,
                "other": {"verdict": "genuine"},
            },
        }

        cascade_clear_dispositions(meta, "observe")

        assert meta["issue_dispositions"] == {}


class _FakeServices:
    def __init__(self):
        self.saved = False

    def save_plan(self, plan):
        self.saved = True


class TestAutoSkip:
    def test_auto_skip_false_positive(self):
        plan = empty_plan()
        plan["queue_order"] = ["id1", "id2"]
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "false positive", "verdict_reasoning": "not real"},
            "id2": {"verdict": "genuine", "verdict_reasoning": "confirmed"},
        }

        services = _FakeServices()
        count = _apply_observe_auto_skips(plan, meta, services)

        assert count == 1
        assert "id1" in plan["skipped"]
        assert plan["skipped"]["id1"]["kind"] == "triage_observe_auto"
        assert plan["skipped"]["id1"]["reason"] == "false positive"
        assert "id2" not in plan["skipped"]
        assert "id1" not in plan["queue_order"]
        assert "id2" in plan["queue_order"]
        assert meta["issue_dispositions"]["id1"]["decision"] == "skip"
        assert meta["issue_dispositions"]["id1"]["decision_source"] == "observe_auto"

    def test_auto_skip_exaggerated(self):
        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "exaggerated", "verdict_reasoning": "overstated"},
        }

        services = _FakeServices()
        count = _apply_observe_auto_skips(plan, meta, services)
        assert count == 1
        assert plan["skipped"]["id1"]["kind"] == "triage_observe_auto"

    def test_no_double_skip(self):
        plan = empty_plan()
        plan["skipped"]["id1"] = {"issue_id": "id1", "kind": "permanent"}
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "false positive", "verdict_reasoning": "not real"},
        }

        services = _FakeServices()
        count = _apply_observe_auto_skips(plan, meta, services)
        assert count == 0

    def test_actionability_verdicts_not_auto_skipped(self):
        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "over engineering", "verdict_reasoning": "overkill"},
            "id2": {"verdict": "not worth it", "verdict_reasoning": "marginal"},
        }

        services = _FakeServices()
        count = _apply_observe_auto_skips(plan, meta, services)
        assert count == 0

    def test_undo_auto_skips(self):
        plan = empty_plan()
        plan["skipped"]["id1"] = {"issue_id": "id1", "kind": "triage_observe_auto"}
        plan["skipped"]["id2"] = {"issue_id": "id2", "kind": "permanent"}
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "false positive", "decision_source": "observe_auto"},
        }

        count = _undo_observe_auto_skips(plan, meta)
        assert count == 1
        assert "id1" not in plan["skipped"]
        assert "id2" in plan["skipped"]


def test_triage_observe_auto_in_valid_kinds():
    assert "triage_observe_auto" in VALID_SKIP_KINDS


def test_triage_observe_auto_no_attestation():
    assert skip_kind_requires_attestation("triage_observe_auto") is False


def test_triage_observe_auto_state_status():
    """Observe-auto is pending, not completing: no state status."""
    assert skip_kind_state_status("triage_observe_auto") is None


class TestOrganizeDispositionValidation:
    def test_no_dispositions_returns_empty(self):
        plan = empty_plan()
        assert validate_organize_against_dispositions(plan=plan) == []

    def test_matching_cluster_disposition(self):
        plan = empty_plan()
        plan["clusters"]["my-cluster"] = {
            "name": "my-cluster",
            "issue_ids": ["id1"],
        }
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "genuine", "decision": "cluster", "target": "my-cluster", "decision_source": "reflect"},
        }
        assert validate_organize_against_dispositions(plan=plan) == []

    def test_matching_skip_disposition(self):
        plan = empty_plan()
        plan["skipped"]["id1"] = {"issue_id": "id1", "kind": "triage_observe_auto"}
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "false positive", "decision": "skip", "target": "false positive", "decision_source": "observe_auto"},
        }
        assert validate_organize_against_dispositions(plan=plan) == []

    def test_mismatch_detected(self):
        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "genuine", "decision": "cluster", "target": "my-cluster", "decision_source": "reflect"},
        }
        mismatches = validate_organize_against_dispositions(plan=plan)
        assert len(mismatches) == 1
        assert mismatches[0].issue_id == "id1"

    def test_entries_without_decision_ignored(self):
        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id1": {"verdict": "genuine"},
        }
        assert validate_organize_against_dispositions(plan=plan) == []

    def test_unknown_decision_refuses_fail_closed(self, caplog):
        # Packet D item 3: an unknown persisted decision can never match, so
        # the validator refuses (fail-closed) instead of casting it through.
        import logging

        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "id-bogus": {"decision": "bogus", "target": "nowhere"},
        }
        with caplog.at_level(logging.WARNING), pytest.raises(UnknownDispositionDecision) as excinfo:
            validate_organize_against_dispositions(plan=plan)
        assert excinfo.value.issue_id == "id-bogus"
        assert excinfo.value.raw_decision == "bogus"
        assert "unknown decision" in caplog.text
        assert "id-bogus" in caplog.text

    def test_mismatches_preserve_disposition_insertion_order_without_mutation(self):
        plan = empty_plan()
        meta = plan["epic_triage_meta"]
        meta["issue_dispositions"] = {
            "review::z-last": {"decision": "cluster", "target": "cluster-z"},
            "review::a-first": {"decision": "cluster", "target": "cluster-a"},
            "review::m-middle": {"decision": "cluster", "target": "cluster-m"},
        }
        before = deepcopy(plan)

        mismatches = validate_organize_against_dispositions(plan=plan)

        assert [mismatch.issue_id for mismatch in mismatches] == [
            "review::z-last",
            "review::a-first",
            "review::m-middle",
        ]
        assert plan == before


def test_auto_skip_verdicts_are_validity_only():
    """Only validity verdicts (false positive, exaggerated) trigger auto-skip."""
    assert _AUTO_SKIP_VERDICTS == frozenset({"false positive", "exaggerated"})
    assert "over engineering" not in _AUTO_SKIP_VERDICTS
    assert "not worth it" not in _AUTO_SKIP_VERDICTS
    assert "genuine" not in _AUTO_SKIP_VERDICTS
