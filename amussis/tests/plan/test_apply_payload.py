"""Tests for bulk plan-apply payload validation and materialization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from amussis import state as state_mod
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.engine import plan_ops as plan_ops_module
from amussis.engine._plan.sync import pipeline as pipeline_module
from amussis.engine._plan.operations.apply_payload import (
    apply_plan_payload,
    payload_schema_document,
    validate_apply_payload,
)
from amussis.engine._plan.operations.apply_payload_schema import (
    MAX_ACTIONS,
    MAX_IDS_PER_ACTION,
    MAX_PAYLOAD_BYTES,
    MAX_TOTAL_IDS,
)
from amussis.engine._plan.operations.cluster_ops import create_cluster
from amussis.engine._plan.operations.skip import unskip_items
from amussis.engine._plan.persistence import load_plan, mutate_plan, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_ops import (
    APPLY_ACTIONS,
    APPLY_PAYLOAD_SCHEMA_VERSION,
)

REPO_ROOT = Path("repo-root")


def _plan_with_queue(*ids: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(ids)
    return plan


def _cluster_payload(ids: list[str], cluster: str = "group-1") -> dict:
    return {
        "schema_version": 1,
        "actions": [{"action": "cluster", "ids": ids, "cluster": cluster}],
    }


def _defer_payload(
    ids: list[str],
    note: str | None = None,
    *,
    confirm: bool | None = None,
    reason: str | None = None,
    attestation: str | None = None,
) -> dict:
    action: dict[str, Any] = {"action": "defer", "ids": ids}
    if note is not None:
        action["note"] = note
    if confirm is not None:
        action["confirm"] = confirm
    if reason is not None:
        action["reason"] = reason
    if attestation is not None:
        action["attestation"] = attestation
    return {"schema_version": 1, "actions": [action]}


def _queue_payload(ids: list[str]) -> dict:
    return {
        "schema_version": 1,
        "actions": [{"action": "queue", "ids": ids, "position": "top"}],
    }


def _state_with_open(ids: list[str], *, scan_count: int = 7) -> dict:
    """A real state document with open work items and a scan ledger."""
    state = empty_state()
    for fid in ids:
        issue = state_mod.make_issue(
            "test", "test.py", fid, tier=1, confidence="high", summary=fid
        )
        issue["id"] = fid
        issue["status"] = "open"
        state["work_items"][fid] = issue
    entry = state["scan_metadata"].setdefault("python", {})
    entry.update(
        {
            "scan_count": scan_count,
            "scan_path": ".",
            "last_scan": "2026-01-01T00:00:00Z",
        }
    )
    return state


class TestValidateApplyPayload:
    def test_valid_payload_has_no_violations(self):
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "cluster", "ids": ["a"], "cluster": "g"},
                {"action": "defer", "ids": ["b"], "note": "later"},
                {"action": "queue", "ids": ["c"], "position": "top"},
            ],
        }

        violations = validate_apply_payload(payload)

        assert violations == []

    @pytest.mark.parametrize(
        "version", [2, "1", 1.0, True, None],
    )
    def test_wrong_schema_version_is_violation(self, version):
        payload = {"schema_version": version, "actions": []}

        violations = validate_apply_payload(payload)

        assert any("schema_version" in item for item in violations)

    def test_missing_schema_version_is_violation(self):
        violations = validate_apply_payload({"actions": []})

        assert any("schema_version" in item for item in violations)

    def test_actions_not_a_list_is_violation(self):
        payload = {"schema_version": 1, "actions": {"action": "defer"}}

        violations = validate_apply_payload(payload)

        assert any("actions must be a list" in item for item in violations)

    def test_action_entry_not_an_object_is_violation(self):
        payload = {"schema_version": 1, "actions": ["defer"]}

        violations = validate_apply_payload(payload)

        assert any("must be an object" in item for item in violations)

    def test_unknown_action_is_collected_violation(self):
        payload = {
            "schema_version": 1,
            "actions": [{"action": "skip", "ids": ["a"]}],
        }

        violations = validate_apply_payload(payload)

        assert any("unknown" in item and "skip" in item for item in violations)

    @pytest.mark.parametrize(
        "ids", ["a", [], [""], ["a", 7], None],
    )
    def test_ids_must_be_non_empty_strings(self, ids):
        payload = {
            "schema_version": 1,
            "actions": [{"action": "defer", "ids": ids}],
        }

        violations = validate_apply_payload(payload)

        assert any(".ids" in item for item in violations)

    @pytest.mark.parametrize("cluster", ["", "   ", 9, None])
    def test_cluster_action_requires_cluster_name(self, cluster):
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "cluster", "ids": ["a"], "cluster": cluster}
            ],
        }

        violations = validate_apply_payload(payload)

        assert any(".cluster" in item for item in violations)

    @pytest.mark.parametrize("position", ["bottom", "after:a", "", None])
    def test_queue_action_requires_top_position(self, position):
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "queue", "ids": ["a"], "position": position}
            ],
        }

        violations = validate_apply_payload(payload)

        assert any(".position" in item for item in violations)

    def test_optional_fields_must_be_strings_when_present(self):
        payload = {
            "schema_version": 1,
            "actions": [
                {
                    "action": "cluster",
                    "ids": ["a"],
                    "cluster": "g",
                    "attestation": 3,
                },
                {"action": "defer", "ids": ["b"], "note": ["x"]},
            ],
        }

        violations = validate_apply_payload(payload)

        assert any(".attestation" in item for item in violations)
        assert any(".note" in item for item in violations)

    def test_defer_confirm_reason_attestation_must_be_typed(self):
        payload = {
            "schema_version": 1,
            "actions": [
                {
                    "action": "defer",
                    "ids": ["a"],
                    "confirm": "yes",
                    "reason": 3,
                    "attestation": ["x"],
                }
            ],
        }

        violations = validate_apply_payload(payload)

        assert any(".confirm" in item for item in violations)
        assert any(".reason" in item for item in violations)
        assert any(".attestation" in item for item in violations)

    def test_all_violations_collected_in_one_pass(self):
        payload = {
            "schema_version": 9,
            "actions": [
                {"action": "bogus", "ids": []},
                {"action": "queue", "ids": ["a"], "position": "bottom"},
            ],
        }

        violations = validate_apply_payload(payload)

        assert len(violations) >= 3
        assert any("schema_version" in item for item in violations)
        assert any("unknown" in item for item in violations)
        assert any(".position" in item for item in violations)

    def test_actions_cap_is_enforced(self):
        actions = [
            {"action": "queue", "ids": ["a"], "position": "top"}
            for _ in range(MAX_ACTIONS + 1)
        ]

        violations = validate_apply_payload(
            {"schema_version": 1, "actions": actions}
        )

        assert any(
            f"at most {MAX_ACTIONS} entries" in item for item in violations
        )

    def test_ids_per_action_cap_is_enforced(self):
        ids = [f"id-{index}" for index in range(MAX_IDS_PER_ACTION + 1)]

        violations = validate_apply_payload(_queue_payload(ids))

        assert any(
            f"at most {MAX_IDS_PER_ACTION} ids" in item for item in violations
        )

    def test_total_ids_cap_is_enforced(self):
        per_action = MAX_IDS_PER_ACTION
        action_count = MAX_TOTAL_IDS // per_action + 1
        actions = [
            {
                "action": "queue",
                "ids": [f"id-{index}" for index in range(per_action)],
                "position": "top",
            }
            for _ in range(action_count)
        ]

        violations = validate_apply_payload(
            {"schema_version": 1, "actions": actions}
        )

        assert any(
            f"at most {MAX_TOTAL_IDS} ids in total" in item
            for item in violations
        )


class TestPayloadSchemaDocument:
    def test_document_describes_the_frozen_contract(self):
        document = payload_schema_document()

        assert document["schema_version"] == 1
        assert document["actions"] == ["cluster", "defer", "queue"]
        examples = document["payload"]["actions"]
        assert [entry["action"] for entry in examples] == [
            "cluster",
            "defer",
            "queue",
        ]
        assert examples[2]["position"] == "top"
        assert document["action_fields"]["queue"]["position_values"] == ["top"]

    def test_document_advertises_defer_confirm_fields(self):
        """The additive v1 defer fields are part of the emitted contract
        so payload producers can discover the bulk-defer guard."""
        document = payload_schema_document()

        optional = document["action_fields"]["defer"]["optional"]
        assert {"note", "reason", "attestation", "confirm"} <= set(optional)

    def test_document_publishes_limits_and_contract_decisions(self):
        document = payload_schema_document()

        assert document["limits"] == {
            "payload_bytes": MAX_PAYLOAD_BYTES,
            "actions": MAX_ACTIONS,
            "ids_per_action": MAX_IDS_PER_ACTION,
            "total_ids": MAX_TOTAL_IDS,
        }
        assert document["known_ids"]["source"].startswith("plan document")
        assert document["known_ids"]["state_only_ids"].startswith("unknown")
        assert document["known_ids"]["cluster_only_ids"].startswith("known")
        assert document["extra_fields"].startswith("ignored")
        assert "defer+cluster" in document["duplicates"]
        assert "integer 1" in document["version_coercion"]
        assert document["dry_run"]["writes_state_or_plan"] is False
        assert "pre-repair copy" in document["dry_run"]["loader_side_effects"]
        assert document["refusals"]["malformed_exit_2"]
        assert document["refusals"]["blocked_exit_3"]

    def test_document_is_json_serializable(self):
        rendered = json.dumps(payload_schema_document())

        assert isinstance(rendered, str)
        assert len(rendered) > 0

    def test_facade_reexports_the_owned_constants(self):
        assert APPLY_PAYLOAD_SCHEMA_VERSION == 1
        assert APPLY_ACTIONS == ("cluster", "defer", "queue")
        assert plan_ops_module.apply_plan_payload is apply_plan_payload
        assert plan_ops_module.validate_apply_payload is validate_apply_payload
        assert plan_ops_module.payload_schema_document is payload_schema_document


class TestApplyPlanPayloadMaterialization:
    def test_cluster_only_id_is_known_and_queueable(self):
        plan = empty_plan()
        create_cluster(plan, "ghost")
        plan["clusters"]["ghost"]["issue_ids"] = ["ghost-id"]

        summary = apply_plan_payload(
            plan, _queue_payload(["ghost-id"]), repo_root=REPO_ROOT
        )

        assert summary["actions"]["queue"] == 1
        assert plan["queue_order"][0] == "ghost-id"

    def test_state_only_id_is_unknown_to_plan_apply(self):
        plan = empty_plan()
        state = _state_with_open(["state-only"])

        with pytest.raises(UsageError, match="Unknown plan id"):
            apply_plan_payload(
                plan,
                _queue_payload(["state-only"]),
                repo_root=REPO_ROOT,
                state=state,
                target_strict=50.0,
            )

    def test_defer_note_lands_in_the_persisted_skip_entry(self):
        """The schema advertises `defer.note`; materialization carries it.

        The payload-noted deferral lands as a temporary skip carrying the
        note, instead of riding the deferred list whose save-time
        migration hard-drops it.
        """
        plan = _plan_with_queue("a")

        apply_plan_payload(plan, _defer_payload(["a"], note="parked for 0.2"), repo_root=REPO_ROOT)

        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["kind"] == "temporary"
        assert entry["note"] == "parked for 0.2"
        assert coerce_sequence(plan.get("deferred")) == []

    def test_cluster_attestation_lands_in_the_execution_log(self):
        """The schema advertises `cluster.attestation`; materialization
        records it instead of dropping the field on the floor."""
        plan = _plan_with_queue("a")

        apply_plan_payload(
            plan,
            {
                "schema_version": 1,
                "actions": [
                    {
                        "action": "cluster",
                        "ids": ["a"],
                        "cluster": "cleanup",
                        "attestation": "one open finding blocking the cut",
                    }
                ],
            },
            repo_root=REPO_ROOT,
        )

        log = coerce_sequence(plan.get("execution_log"))
        entries = [e for e in log if isinstance(e, dict) and e.get("action") == "apply_cluster"]
        assert len(entries) == 1
        assert entries[0]["cluster_name"] == "cleanup"
        assert entries[0]["note"] == "one open finding blocking the cut"
        assert entries[0]["issue_ids"] == ["a"]

    def test_cluster_action_creates_cluster_with_members(self):
        plan = _plan_with_queue("a", "b", "c")

        summary = apply_plan_payload(
            plan, _cluster_payload(["a", "b"]), repo_root=REPO_ROOT
        )

        assert summary == {
            "applied": 1,
            "actions": {"cluster": 1, "defer": 0, "queue": 0},
        }
        assert plan["clusters"]["group-1"]["issue_ids"] == ["a", "b"]

    def test_cluster_action_adds_to_existing_cluster(self):
        plan = _plan_with_queue("a", "b", "c")
        create_cluster(plan, "group-1")

        summary = apply_plan_payload(
            plan, _cluster_payload(["c"]), repo_root=REPO_ROOT
        )

        assert summary["actions"]["cluster"] == 1
        assert plan["clusters"]["group-1"]["issue_ids"] == ["c"]

    def test_defer_action_parks_ids_out_of_the_queue(self):
        plan = _plan_with_queue("a", "b", "c")

        summary = apply_plan_payload(
            plan, _defer_payload(["b"]), repo_root=REPO_ROOT
        )

        assert summary["actions"]["defer"] == 1
        assert plan["queue_order"] == ["a", "c"]
        # A payload deferral lands as a temporary skip (the interactive
        # temporary-skip shape), not as a deferred-list entry.
        assert plan["deferred"] == []
        assert plan["skipped"]["b"]["kind"] == "temporary"

    def test_preexisting_deferred_ids_survive_an_unrelated_payload(self):
        plan = _plan_with_queue("a", "b")
        plan["deferred"] = ["legacy"]

        apply_plan_payload(plan, _queue_payload(["b"]), repo_root=REPO_ROOT)

        assert plan["queue_order"] == ["b", "a"]
        assert plan["deferred"] == ["legacy"]

    def test_preexisting_deferred_id_leaves_deferred_when_queued(self):
        plan = _plan_with_queue("a")
        plan["deferred"] = ["legacy"]

        apply_plan_payload(
            plan, _queue_payload(["legacy"]), repo_root=REPO_ROOT
        )

        assert plan["queue_order"] == ["legacy", "a"]
        assert plan["deferred"] == []

    def test_queue_action_moves_ids_to_the_top(self):
        plan = _plan_with_queue("a", "b", "c")

        summary = apply_plan_payload(
            plan, _queue_payload(["c"]), repo_root=REPO_ROOT
        )

        assert summary["actions"]["queue"] == 1
        assert plan["queue_order"] == ["c", "a", "b"]

    def test_queue_action_unskips_a_temporarily_skipped_id(self):
        plan = _plan_with_queue("a")
        plan["skipped"] = {"b": {"issue_id": "b", "kind": "temporary"}}

        apply_plan_payload(plan, _queue_payload(["b"]), repo_root=REPO_ROOT)

        assert plan["queue_order"] == ["b", "a"]
        assert "b" not in plan["skipped"]

    def test_combined_payload_counts_each_action_kind(self):
        plan = _plan_with_queue("a", "b", "c", "d")
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "cluster", "ids": ["a"], "cluster": "group-1"},
                {"action": "defer", "ids": ["b"]},
                {"action": "queue", "ids": ["d"], "position": "top"},
            ],
        }

        summary = apply_plan_payload(plan, payload, repo_root=REPO_ROOT)

        assert summary == {
            "applied": 3,
            "actions": {"cluster": 1, "defer": 1, "queue": 1},
        }
        assert plan["clusters"]["group-1"]["issue_ids"] == ["a"]
        assert plan["deferred"] == []
        assert plan["skipped"]["b"]["kind"] == "temporary"
        assert plan["queue_order"] == ["d", "a", "c"]

    def test_later_queue_action_undoes_an_earlier_defer(self):
        plan = _plan_with_queue("a", "b", "c")
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "defer", "ids": ["b"]},
                {"action": "queue", "ids": ["b"], "position": "top"},
            ],
        }

        apply_plan_payload(plan, payload, repo_root=REPO_ROOT)

        assert plan["queue_order"] == ["b", "a", "c"]
        assert plan["deferred"] == []

    def test_ids_known_only_through_a_cluster_resolve(self):
        plan = _plan_with_queue("a")
        create_cluster(plan, "group-1")
        plan["clusters"]["group-1"]["issue_ids"] = ["cluster-only"]

        summary = apply_plan_payload(
            plan, _defer_payload(["cluster-only"]), repo_root=REPO_ROOT
        )

        assert summary["actions"]["defer"] == 1
        assert plan["deferred"] == []
        assert plan["skipped"]["cluster-only"]["kind"] == "temporary"


class TestApplyDeferBulkGuard:
    """Bulk defer mirrors the interactive ``plan skip`` guard.

    Interactive skip refuses more than 5 items without ``--confirm``
    (plus reason/attest on the confirmed temporary path). Apply's
    ``defer`` must refuse the same bulk shape instead of silently
    parking the whole queue.
    """

    def test_bulk_defer_without_confirm_is_refused_exit3(self):
        ids = [f"i{n}" for n in range(6)]
        plan = _plan_with_queue(*ids)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan, _defer_payload(ids, note="later"), repo_root=REPO_ROOT
            )

        assert excinfo.value.default_exit_code == 3
        message = str(excinfo.value)
        assert "confirm" in message and "reason" in message
        assert plan["queue_order"] == ids
        assert plan["skipped"] == {}
        assert coerce_sequence(plan.get("deferred")) == []

    def test_bulk_defer_confirm_without_reason_is_refused(self):
        ids = [f"i{n}" for n in range(6)]
        plan = _plan_with_queue(*ids)

        with pytest.raises(PlanGateBlockedError):
            apply_plan_payload(
                plan,
                _defer_payload(ids, note="later", confirm=True),
                repo_root=REPO_ROOT,
            )

        assert plan["queue_order"] == ids
        assert plan["skipped"] == {}

    def test_bulk_defer_with_confirm_and_reason_applies(self):
        ids = [f"i{n}" for n in range(6)]
        plan = _plan_with_queue(*ids)

        summary = apply_plan_payload(
            plan,
            _defer_payload(
                ids, note="later", confirm=True, reason="parked for next cycle"
            ),
            repo_root=REPO_ROOT,
        )

        assert summary["actions"]["defer"] == 1
        for fid in ids:
            entry = coerce_mapping(plan.get("skipped"))[fid]
            assert entry["kind"] == "temporary"
            assert entry["reason"] == "parked for next cycle"
        assert plan["queue_order"] == []

    def test_bulk_defer_across_actions_without_confirm_is_refused(self):
        plan = _plan_with_queue("a", "b", "c", "d", "e", "f")
        payload = {
            "schema_version": 1,
            "actions": [
                {"action": "defer", "ids": ["a", "b", "c"]},
                {"action": "defer", "ids": ["d", "e", "f"]},
            ],
        }

        with pytest.raises(PlanGateBlockedError):
            apply_plan_payload(plan, payload, repo_root=REPO_ROOT)

        assert plan["queue_order"] == ["a", "b", "c", "d", "e", "f"]

    def test_defer_at_threshold_without_confirm_still_applies(self):
        ids = [f"i{n}" for n in range(5)]
        plan = _plan_with_queue(*ids)

        apply_plan_payload(
            plan, _defer_payload(ids, note="later"), repo_root=REPO_ROOT
        )

        skipped = coerce_mapping(plan.get("skipped"))
        assert sorted(skipped) == sorted(ids)
        assert all(skipped[fid]["kind"] == "temporary" for fid in ids)


class TestApplyDeferClusterConflict:
    """Defer + cluster on the same id is refused, never silently
    resolved by whichever action happened to run last."""

    @pytest.mark.parametrize("order", ["defer-first", "cluster-first"])
    def test_defer_and_cluster_same_id_is_refused_both_orders(self, order):
        plan = _plan_with_queue("a", "b")
        defer = {"action": "defer", "ids": ["a"], "note": "parked for 0.2"}
        cluster = {"action": "cluster", "ids": ["a"], "cluster": "group-1"}
        actions = [defer, cluster] if order == "defer-first" else [cluster, defer]

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan,
                {"schema_version": 1, "actions": actions},
                repo_root=REPO_ROOT,
            )

        message = str(excinfo.value)
        assert "a" in message
        assert "defer" in message and "cluster" in message
        assert excinfo.value.default_exit_code == 3
        assert plan["queue_order"] == ["a", "b"]
        assert plan["clusters"] == {}
        assert plan["skipped"] == {}
        assert coerce_sequence(plan.get("deferred")) == []


class TestApplyDeferStateParity:
    """Apply defer is the interactive temporary skip in state too:
    the work item flips to ``deferred``, the skip entry is stamped at
    the current scan, and an existing entry's reason/attestation
    survive unless the payload supplies new ones."""

    def test_apply_defer_flips_state_item_to_deferred_at_current_scan(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(pipeline_module, "reconcile_plan", lambda *a, **k: None)
        plan = _plan_with_queue("a", "b")
        state = _state_with_open(["a", "b"], scan_count=7)

        apply_plan_payload(
            plan,
            _defer_payload(["a"], note="parked"),
            repo_root=REPO_ROOT,
            state=state,  # type: ignore[arg-type]
            target_strict=95.0,
        )

        assert state["work_items"]["a"]["status"] == "deferred"
        assert state["work_items"]["b"]["status"] == "open"
        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["kind"] == "temporary"
        assert entry["skipped_at_scan"] == 7

    def test_apply_defer_stamps_the_folded_lifecycle_count(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(pipeline_module, "reconcile_plan", lambda *a, **k: None)
        plan = _plan_with_queue("a")
        state = _state_with_open(["a"], scan_count=5)
        state["scan_metadata"]["python"]["deferred_scans_since_boundary"] = 2

        apply_plan_payload(
            plan,
            _defer_payload(["a"], note="parked"),
            repo_root=REPO_ROOT,
            state=state,  # type: ignore[arg-type]
            target_strict=95.0,
        )

        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["skipped_at_scan"] == 3

    def test_apply_defer_preserves_existing_reason_attestation(self):
        plan = _plan_with_queue("b")
        plan["skipped"] = {
            "a": {
                "issue_id": "a",
                "kind": "temporary",
                "reason": "orig reason",
                "note": "orig note",
                "attestation": "orig attest",
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 3,
                "skipped_at_scan": 2,
            }
        }

        apply_plan_payload(
            plan, _defer_payload(["a"], note="new note"), repo_root=REPO_ROOT
        )

        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["reason"] == "orig reason"
        assert entry["attestation"] == "orig attest"
        assert entry["note"] == "new note"
        assert entry["review_after"] == 3
        # No state document supplied, so no current scan is known: the
        # existing stamp is preserved rather than zeroed.
        assert entry["skipped_at_scan"] == 2

    def test_apply_defer_payload_reason_attestation_replace_existing(self):
        plan = _plan_with_queue("b")
        plan["skipped"] = {
            "a": {
                "issue_id": "a",
                "kind": "temporary",
                "reason": "orig reason",
                "note": "orig note",
                "attestation": "orig attest",
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 3,
                "skipped_at_scan": 2,
            }
        }

        apply_plan_payload(
            plan,
            _defer_payload(
                ["a"], note="new note", reason="new reason",
                attestation="new attest",
            ),
            repo_root=REPO_ROOT,
        )

        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["reason"] == "new reason"
        assert entry["attestation"] == "new attest"

    def test_unskip_reopens_apply_deferred_state_item(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(pipeline_module, "reconcile_plan", lambda *a, **k: None)
        plan = _plan_with_queue("a", "b")
        state = _state_with_open(["a", "b"])

        apply_plan_payload(
            plan,
            _defer_payload(["a"], note="parked"),
            repo_root=REPO_ROOT,
            state=state,  # type: ignore[arg-type]
            target_strict=95.0,
        )
        assert state["work_items"]["a"]["status"] == "deferred"

        # The interactive unskip door, step for step: unskip_items
        # reports which ids need their state status reopened, and the
        # door resolves exactly those back to open.
        count, need_reopen, protected_kept = unskip_items(plan, ["a"])
        assert (count, need_reopen, protected_kept) == (1, ["a"], [])
        reopened = state_mod.resolve_issue_ids(state, need_reopen, Status.OPEN)  # type: ignore[arg-type]

        assert reopened == ["a"]
        assert state["work_items"]["a"]["status"] == Status.OPEN
        assert "a" in plan["queue_order"]
        assert "a" not in coerce_mapping(plan.get("skipped"))

    def test_redefer_of_already_deferred_item_preserves_both_entries(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Re-defer with no payload text preserves plan AND state text.

        Plan-side: the existing entry's reason/attestation survive.
        State-side: the item is already ``deferred``, so the flip is
        an eligibility-gated no-op (``resolve_issue_ids`` only flips
        open items, exactly like the interactive door) — its note and
        resolution attestation are untouched, not overwritten with
        ``""``/None. The stamp still refreshes to the current scan
        because a state document was supplied.
        """
        monkeypatch.setattr(pipeline_module, "reconcile_plan", lambda *a, **k: None)
        plan = _plan_with_queue("b")
        plan["skipped"] = {
            "a": {
                "issue_id": "a",
                "kind": "temporary",
                "reason": "orig reason",
                "note": "orig note",
                "attestation": "orig attest",
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 3,
                "skipped_at_scan": 2,
            }
        }
        state = _state_with_open(["a", "b"], scan_count=7)
        item = state["work_items"]["a"]
        item["status"] = "deferred"
        item["note"] = "orig state note"
        item["resolution_attestation"] = {
            "kind": "manual",
            "text": "orig state attest",
            "attested_at": "2026-01-01T00:00:00Z",
            "scan_verified": False,
        }

        apply_plan_payload(
            plan,
            _defer_payload(["a"]),
            repo_root=REPO_ROOT,
            state=state,  # type: ignore[arg-type]
            target_strict=95.0,
        )

        entry = coerce_mapping(plan.get("skipped"))["a"]
        assert entry["reason"] == "orig reason"
        assert entry["attestation"] == "orig attest"
        assert entry["note"] == "orig note"
        assert entry["review_after"] == 3
        assert entry["skipped_at_scan"] == 7
        assert item["status"] == "deferred"
        assert item["note"] == "orig state note"
        assert item["resolution_attestation"]["text"] == "orig state attest"

    def test_defer_of_durable_skipped_id_is_refused_exit3(self):
        plan = _plan_with_queue("b")
        plan["skipped"] = {
            "a": {"issue_id": "a", "kind": "permanent", "note": "deliberate"}
        }

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan, _defer_payload(["a"]), repo_root=REPO_ROOT
            )

        assert excinfo.value.default_exit_code == 3
        assert "a" in str(excinfo.value)
        assert plan["skipped"]["a"]["kind"] == "permanent"
        assert coerce_sequence(plan.get("deferred")) == []


class TestApplyPlanPayloadRefusals:
    def test_malformed_payload_raises_usage_error_with_all_violations(self):
        plan = _plan_with_queue("a")
        payload = {
            "schema_version": 9,
            "actions": [{"action": "bogus", "ids": ["a"]}],
        }

        with pytest.raises(UsageError) as excinfo:
            apply_plan_payload(plan, payload, repo_root=REPO_ROOT)

        assert excinfo.value.default_exit_code == 2
        assert "schema_version" in str(excinfo.value)
        assert "bogus" in str(excinfo.value)
        assert plan["queue_order"] == ["a"]

    def test_unknown_id_raises_usage_error_naming_it(self):
        plan = _plan_with_queue("a")

        with pytest.raises(UsageError) as excinfo:
            apply_plan_payload(
                plan, _defer_payload(["missing-id"]), repo_root=REPO_ROOT
            )

        assert "missing-id" in str(excinfo.value)
        assert plan["queue_order"] == ["a"]
        assert plan["deferred"] == []

    def test_synthetic_id_is_refused_as_blocked(self):
        plan = _plan_with_queue("triage::observe", "a")

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan, _queue_payload(["triage::observe"]), repo_root=REPO_ROOT
            )

        assert excinfo.value.default_exit_code == 3
        assert "triage::observe" in str(excinfo.value)
        assert plan["queue_order"] == ["triage::observe", "a"]

    def test_protected_review_id_is_refused_as_blocked(self):
        plan = _plan_with_queue("review::held", "a")
        plan["epic_triage_meta"] = {
            "protected_review_issue_ids": ["review::held"]
        }

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan, _defer_payload(["review::held"]), repo_root=REPO_ROOT
            )

        assert "review::held" in str(excinfo.value)
        assert plan["queue_order"] == ["review::held", "a"]
        assert plan["deferred"] == []

    def test_unreadable_protection_record_is_refused_as_blocked(self):
        plan = _plan_with_queue("a")
        plan["epic_triage_meta"] = "broken"

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(plan, _defer_payload(["a"]), repo_root=REPO_ROOT)

        assert "unreadable" in str(excinfo.value)
        assert plan["queue_order"] == ["a"]

    @pytest.mark.parametrize("kind", ["permanent", "false_positive"])
    def test_queue_action_refuses_durable_skip_without_note(self, kind):
        plan = _plan_with_queue("a")
        plan["skipped"] = {"held": {"issue_id": "held", "kind": kind}}

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan, _queue_payload(["held"]), repo_root=REPO_ROOT
            )

        assert excinfo.value.default_exit_code == 3
        assert "held" in str(excinfo.value)
        assert plan["queue_order"] == ["a"]
        assert plan["skipped"]["held"]["kind"] == kind

    def test_queue_action_refuses_mixed_payload_naming_durable_id(self):
        plan = _plan_with_queue("a", "b")
        plan["skipped"] = {
            "durable-id": {"issue_id": "durable-id", "kind": "permanent"}
        }

        with pytest.raises(PlanGateBlockedError) as excinfo:
            apply_plan_payload(
                plan,
                _queue_payload(["durable-id", "b"]),
                repo_root=REPO_ROOT,
            )

        assert "durable-id" in str(excinfo.value)
        assert plan["queue_order"] == ["a", "b"]

    def test_reserved_cluster_prefix_is_usage_error(self):
        plan = _plan_with_queue("a")

        with pytest.raises(UsageError) as excinfo:
            apply_plan_payload(
                plan,
                _cluster_payload(["a"], cluster="auto/group"),
                repo_root=REPO_ROOT,
            )

        assert "auto/group" in str(excinfo.value)
        assert "auto/group" not in plan["clusters"]

    def test_state_without_target_is_caller_error(self):
        plan = _plan_with_queue("a")

        with pytest.raises(UsageError) as excinfo:
            apply_plan_payload(
                plan,
                _queue_payload(["a"]),
                repo_root=REPO_ROOT,
                state={"issues": {}},  # type: ignore[arg-type]
            )

        assert "together" in str(excinfo.value)


class TestApplyPlanPayloadReconcile:
    def test_reconcile_runs_exactly_once_when_state_supplied(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        calls: list[tuple[Any, Any, float]] = []

        def spy(plan: Any, state: Any, *, target_strict: float) -> None:
            calls.append((plan, state, target_strict))

        monkeypatch.setattr(pipeline_module, "reconcile_plan", spy)
        plan = _plan_with_queue("a", "b")
        state: Any = {"issues": {}}

        apply_plan_payload(
            plan,
            _queue_payload(["b"]),
            repo_root=REPO_ROOT,
            state=state,
            target_strict=95.0,
        )

        assert len(calls) == 1
        assert calls[0][1] is state
        assert calls[0][2] == 95.0
        assert plan["queue_order"] == ["b", "a"]

    def test_reconcile_is_skipped_when_state_omitted(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        calls: list[Any] = []

        def spy(*args: Any, **kwargs: Any) -> None:
            calls.append((args, kwargs))

        monkeypatch.setattr(pipeline_module, "reconcile_plan", spy)
        plan = _plan_with_queue("a", "b")

        apply_plan_payload(
            plan, _queue_payload(["b"]), repo_root=REPO_ROOT
        )

        assert calls == []
        assert plan["queue_order"] == ["b", "a"]


class TestApplyPlanPayloadAtomicity:
    def test_raising_mutator_persists_nothing(self, tmp_path: Path):
        plan_path = tmp_path / "plan.json"
        plan = _plan_with_queue("a", "b", "c")
        save_plan(plan, plan_path)

        def mutate(loaded: Any) -> None:
            apply_plan_payload(
                loaded, _cluster_payload(["a"]), repo_root=tmp_path
            )
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            mutate_plan(mutate, plan_path)

        persisted = load_plan(plan_path)
        assert persisted["queue_order"] == ["a", "b", "c"]
        assert persisted["clusters"] == {}

    def test_successful_mutator_persists_the_materialization(
        self, tmp_path: Path
    ):
        plan_path = tmp_path / "plan.json"
        save_plan(_plan_with_queue("a", "b", "c"), plan_path)
        captured: dict[str, Any] = {}

        def mutate(loaded: Any) -> None:
            # mutate_plan treats a dict return as a replacement plan
            # document, so the summary is captured, not returned.
            captured.update(
                apply_plan_payload(
                    loaded, _queue_payload(["c"]), repo_root=tmp_path
                )
            )

        mutate_plan(mutate, plan_path)

        assert captured == {
            "applied": 1,
            "actions": {"cluster": 0, "defer": 0, "queue": 1},
        }
        persisted = load_plan(plan_path)
        assert persisted["queue_order"] == ["c", "a", "b"]

    def test_defer_persisted_through_save_lands_as_temporary_skip(
        self, tmp_path: Path
    ):
        # save_plan re-runs the schema upgrade, which migrates the
        # deferred list into temporary skips. This pins the persisted
        # shape so the in-memory deferred result is never mistaken
        # for what survives a save.
        plan_path = tmp_path / "plan.json"
        save_plan(_plan_with_queue("a", "b", "c"), plan_path)

        def mutate(loaded: Any) -> None:
            apply_plan_payload(
                loaded, _defer_payload(["b"]), repo_root=tmp_path
            )

        mutate_plan(mutate, plan_path)

        persisted = load_plan(plan_path)
        assert persisted["queue_order"] == ["a", "c"]
        assert persisted["deferred"] == []
        assert persisted["skipped"]["b"]["kind"] == "temporary"
