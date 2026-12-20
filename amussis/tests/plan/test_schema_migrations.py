"""Focused tests for plan schema migration helpers."""

from __future__ import annotations

import json
from pathlib import Path

from amussis.engine.plan_state import load_plan
from amussis.engine._plan.schema.normalize import (
    ensure_container_types,
    normalize_cluster_defaults,
)
from amussis.engine._plan.schema.version_upgrades import (
    V7_SCHEMA_VERSION,
    migrate_synthesis_to_triage,
    upgrade_plan_to_v7,
)


def _write_plan_file(tmp_path: Path, payload: dict) -> Path:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(payload))
    return plan_file


def test_legacy_completed_clusters_is_dropped_on_load(tmp_path) -> None:
    plan_file = _write_plan_file(
        tmp_path,
        {
            "version": 8,
            "completed_clusters": [
                {"name": "old", "issue_ids": ["review::a"], "thesis": "done"}
            ],
            "queue_order": ["review::a"],
        },
    )

    plan = load_plan(plan_file, read_only=True)

    assert "completed_clusters" not in plan
    assert plan["queue_order"] == ["review::a"]


def test_legacy_force_visible_fields_load_without_error(tmp_path) -> None:
    plan_file = _write_plan_file(
        tmp_path,
        {
            "version": 8,
            "epic_triage_meta": {
                "triage_force_visible": True,
                "triage_recommended": True,
            },
            "subjective_defer_meta": {
                "force_visible_ids": ["subjective::naming_quality"],
            },
        },
    )

    plan = load_plan(plan_file, read_only=True)

    assert plan["epic_triage_meta"]["triage_recommended"] is True
    assert "triage_force_visible" not in plan["epic_triage_meta"]
    assert "force_visible_ids" not in plan["subjective_defer_meta"]
    assert plan["version"] == 8


def test_ensure_container_types_sets_defaults_and_renames_keys() -> None:
    plan = {
        "queue_order": "bad",
        "deferred": None,
        "skipped": [],
        "clusters": [],
        "epic_triage_meta": {"finding_snapshot_hash": "abc"},
        "uncommitted_findings": ["x"],
    }

    ensure_container_types(plan)

    assert isinstance(plan["queue_order"], list)
    assert isinstance(plan["deferred"], list)
    assert isinstance(plan["skipped"], dict)
    assert isinstance(plan["clusters"], dict)
    assert plan["epic_triage_meta"]["issue_snapshot_hash"] == "abc"
    assert "finding_snapshot_hash" not in plan["epic_triage_meta"]
    assert plan["uncommitted_issues"] == ["x"]
    assert plan["commit_tracking_branch"] is None


def test_ensure_container_types_rename_promotes_into_an_empty_target_key() -> None:
    plan = {
        "epic_triage_meta": {"finding_snapshot_hash": "abc", "issue_snapshot_hash": ""},
        "uncommitted_findings": ["x"],
        "uncommitted_issues": [],
    }

    ensure_container_types(plan)

    assert plan["epic_triage_meta"]["issue_snapshot_hash"] == "abc"
    assert "finding_snapshot_hash" not in plan["epic_triage_meta"]
    assert plan["uncommitted_issues"] == ["x"]
    assert "uncommitted_findings" not in plan


def test_ensure_container_types_rename_never_overwrites_real_canonical_data() -> None:
    """A non-empty canonical value wins; the stale legacy key is dropped."""
    plan = {
        "epic_triage_meta": {
            "finding_snapshot_hash": "stale",
            "issue_snapshot_hash": "canonical",
        },
        "uncommitted_findings": ["stale-id"],
        "uncommitted_issues": ["canonical-id"],
    }

    ensure_container_types(plan)

    assert plan["epic_triage_meta"]["issue_snapshot_hash"] == "canonical"
    assert "finding_snapshot_hash" not in plan["epic_triage_meta"]
    assert plan["uncommitted_issues"] == ["canonical-id"]
    assert "uncommitted_findings" not in plan


def test_migrate_synthesis_to_triage_keeps_a_real_zero_version() -> None:
    """``triage_version: 0`` is canonical data, not an empty slot."""
    plan = {
        "queue_order": [],
        "skipped": {},
        "epic_synthesis_meta": {"synthesis_stages": {}, "synthesized_ids": []},
        "clusters": {"c": {"synthesis_version": 4, "triage_version": 0}},
    }

    migrate_synthesis_to_triage(plan)

    assert plan["clusters"]["c"]["triage_version"] == 0
    assert "synthesis_version" not in plan["clusters"]["c"]
    assert plan["epic_triage_meta"]["triage_stages"] == {}
    assert plan["epic_triage_meta"]["triaged_ids"] == []


def test_migrate_synthesis_to_triage_renames_ids_meta_and_cluster_fields() -> None:
    plan = {
        "queue_order": ["synthesis::a", "other"],
        "skipped": {
            "synthesis::b": {"issue_id": "synthesis::b", "kind": "synthesized_out"}
        },
        "epic_synthesis_meta": {
            "synthesis_stages": {"observe": {}},
            "synthesized_ids": ["id1"],
        },
        "clusters": {
            "c": {"synthesis_version": 4},
        },
    }

    migrate_synthesis_to_triage(plan)

    assert plan["queue_order"][0] == "triage::a"
    assert "triage::b" in plan["skipped"]
    assert plan["skipped"]["triage::b"]["kind"] == "triaged_out"
    assert "epic_synthesis_meta" not in plan
    assert plan["epic_triage_meta"]["triage_stages"] == {"observe": {}}
    assert plan["epic_triage_meta"]["triaged_ids"] == ["id1"]
    assert plan["clusters"]["c"]["triage_version"] == 4


def test_upgrade_plan_to_v7_runs_legacy_cleanup() -> None:
    plan = {
        "version": 5,
        "queue_order": ["synthesis::legacy"],
        "deferred": ["issue-1"],
        "skipped": {},
        "clusters": {"c": {"synthesis_version": 1}},
        "epics": {},
        "epic_synthesis_meta": {"synthesized_ids": ["x"]},
        "pending_plan_gate": True,
        "uncommitted_findings": ["x"],
    }
    changed = upgrade_plan_to_v7(plan)

    assert changed is True
    assert plan["version"] == V7_SCHEMA_VERSION
    assert "epics" not in plan
    assert "epic_synthesis_meta" not in plan
    assert "pending_plan_gate" not in plan
    assert "uncommitted_findings" not in plan
    assert "deferred" in plan and plan["deferred"] == []


def test_normalize_cluster_defaults_restores_issue_ids_from_execution_log() -> None:
    plan = {
        "clusters": {
            "manual": {
                "name": "manual",
                "issue_ids": [
                    "review::.::holistic::authorization_consistency::decrypted_api_key_rpc_not_restricted::07c3759c",
                    "review::.::holistic::test_strategy::untested_shared_request_guards::1d016b7e",
                ],
                "action_steps": [
                    {"title": "fix", "issue_refs": ["07c3759c"]},
                ],
            }
        },
        "overrides": {
            "review::.::holistic::test_strategy::untested_shared_request_guards::1d016b7e": {
                "cluster": "manual",
            },
        },
        "execution_log": [
            {
                "action": "cluster_add",
                "cluster_name": "manual",
                "issue_ids": [
                    "review::.::holistic::authorization_consistency::decrypted_api_key_rpc_not_restricted::07c3759c",
                    "review::.::holistic::test_strategy::untested_shared_request_guards::1d016b7e",
                ],
            },
            {
                "action": "cluster_remove",
                "cluster_name": "manual",
                "issue_ids": [
                    "review::.::holistic::test_strategy::untested_shared_request_guards::1d016b7e",
                ],
            },
        ],
    }

    normalize_cluster_defaults(plan)

    assert plan["clusters"]["manual"]["issue_ids"] == [
        "review::.::holistic::authorization_consistency::decrypted_api_key_rpc_not_restricted",
    ]


def test_normalize_cluster_defaults_later_add_clears_remove_tombstone() -> None:
    issue_id = "review::.::holistic::test_strategy::untested_shared_request_guards"
    plan = {
        "clusters": {
            "manual": {
                "name": "manual",
                "issue_ids": [issue_id],
            }
        },
        "execution_log": [
            {
                "action": "cluster_remove",
                "cluster_name": "manual",
                "issue_ids": [issue_id],
            },
            {
                "action": "cluster_add",
                "cluster_name": "manual",
                "issue_ids": [issue_id],
            },
        ],
    }

    normalize_cluster_defaults(plan)

    assert plan["clusters"]["manual"]["issue_ids"] == [issue_id]


def test_normalize_cluster_defaults_remove_tombstone_filters_stale_members() -> None:
    issue_id = "review::.::holistic::test_strategy::untested_shared_request_guards"
    plan = {
        "clusters": {
            "manual": {
                "name": "manual",
                "issue_ids": [issue_id],
            }
        },
        "overrides": {issue_id: {"cluster": "manual"}},
        "execution_log": [
            {
                "action": "cluster_remove",
                "cluster_name": "manual",
                "issue_ids": [issue_id],
            },
        ],
    }

    normalize_cluster_defaults(plan)

    assert plan["clusters"]["manual"]["issue_ids"] == []


def test_normalize_cluster_defaults_preserves_non_review_ids_and_recovers_overrides() -> (
    None
):
    plan = {
        "clusters": {
            "auto/initial-review": {
                "name": "auto/initial-review",
                "issue_ids": [],
                "auto": True,
                "cluster_key": "subjective::unscored",
            },
            "auto/security": {
                "name": "auto/security",
                "issue_ids": [
                    "security::pkg/mod.py::security::B101::pkg/mod.py::12",
                ],
                "auto": True,
                "cluster_key": "detector::security",
            },
        },
        "overrides": {
            "subjective::abstraction_fitness": {"cluster": "auto/initial-review"},
            "subjective::type_safety": {"cluster": "auto/initial-review"},
        },
        "execution_log": [],
    }

    normalize_cluster_defaults(plan)

    assert plan["clusters"]["auto/initial-review"]["issue_ids"] == [
        "subjective::abstraction_fitness",
        "subjective::type_safety",
    ]
    assert plan["clusters"]["auto/security"]["issue_ids"] == [
        "security::pkg/mod.py::security::B101::pkg/mod.py::12",
    ]


def test_ensure_container_types_drops_non_object_override_entries() -> None:
    """One non-object override value must not crash the reconcile hot path.

    ``auto_cluster._clear_missing_cluster_override`` calls ``.get`` on every
    override value, so ``overrides: {"i1": "x"}`` raised AttributeError on
    every plan-touching command. The entry is dropped and reported.
    """
    plan = {"overrides": {"i1": "x", "i2": {"cluster": None}}}

    report = ensure_container_types(plan)

    assert plan["overrides"] == {"i2": {"cluster": None}}
    assert report.dropped["overrides"] == ["1 non-object entry"]


def test_ensure_container_types_drops_non_object_disposition_values() -> None:
    """One non-object disposition value must not crash triage after a clean load.

    ``validate_organize_against_dispositions`` calls ``.get`` on every
    ``issue_dispositions`` value, so ``{"review::x": "clustered"}`` raised
    AttributeError when triage validated, cascaded, or applied auto-skips.
    The entry is dropped and reported.
    """
    plan = {
        "epic_triage_meta": {
            "issue_dispositions": {
                "review::x": "clustered",
                "review::y": {"decision": "cluster", "target": "auth"},
            }
        }
    }

    report = ensure_container_types(plan)

    assert plan["epic_triage_meta"]["issue_dispositions"] == {
        "review::y": {"decision": "cluster", "target": "auth"}
    }
    assert report.dropped["epic_triage_meta[issue_dispositions]"] == [
        "1 non-object entry"
    ]
