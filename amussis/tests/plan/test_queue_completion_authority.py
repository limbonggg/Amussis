"""Queue completion-authority regression pins .

Spec: docs/development/QUEUE_LIFECYCLE.md — only explicit user actions (plan resolve,
plan skip --permanent, plan reopen) complete queue-tracked work. Scans,
imports, autofix, and positioning verbs may add/reopen/corroborate, never
silently complete or resurrect disposed state.
"""

from __future__ import annotations

import argparse
import copy

import pytest

from amussis import state as state_mod
from amussis.app.commands.autofix.apply_retro import _resolve_fixer_results
from amussis.app.commands.resolve.living_plan import _step_ref_sets
from amussis.app.commands.plan.triage.lifecycle import ensure_triage_started
from amussis.engine._plan.operations.cluster_ops import (
    add_to_cluster,
    create_cluster,
    merge_clusters,
    move_cluster,
    sync_manual_cluster_statuses,
)
from amussis.engine._plan.operations.queue import move_items
from amussis.engine._plan.operations.skip import skip_items, unskip_items
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine._plan.schema import (
    ensure_plan_defaults,
    validate_plan,
)
from amussis.engine._plan.operations.steps import auto_complete_steps
from amussis.engine._plan.sync.phase_cleanup import prune_synthetic_for_phase
from amussis.engine._plan.sync.review_import import sync_plan_after_review_import
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine._plan.triage.snapshot import coverage_open_ids
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_state import empty_plan

_ATTEST = "I have actually reviewed this and I am not gaming the score."


def _state_with(entries: dict[str, str]) -> dict:
    """State keyed by exact id (``make_issue`` prefixes compound ids)."""
    state = empty_state()
    for fid, status in entries.items():
        detector = fid.split("::")[0] if "::" in fid else "test"
        issue = state_mod.make_issue(
            detector, "test.py", fid, tier=1, confidence="high", summary=fid
        )
        issue["id"] = fid
        issue["status"] = status
        if fid.startswith(("review::", "concerns::")):
            issue["work_item_kind"] = "review_defect"
        state["work_items"][fid] = issue
    return state


def _plan_with_cluster(members: list[str], name: str = "c") -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(members)
    ensure_plan_defaults(plan)
    create_cluster(plan, name)
    add_to_cluster(plan, name, list(members))
    plan["clusters"][name]["execution_status"] = "active"
    return plan


# --- Backlog respawn loop -------------------------------------


def test_small_new_batch_after_completed_triage_defers_not_injects() -> None:
    from amussis.engine._plan.policy.stale import triage_review_issue_snapshot_hash
    from amussis.engine._plan.sync.triage import sync_triage_needed

    state = _state_with({"review::a": "open", "review::b": "open"})
    state["last_scan"] = "2024-01-01"
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"] = {
        "issue_snapshot_hash": "stale-hash",
        "last_completed_at": "2026-01-01T00:00:00Z",
        "triaged_ids": [],
    }
    result = sync_triage_needed(plan, state)
    assert not result.injected
    assert bool(plan["epic_triage_meta"].get("triage_recommended"))


def test_stable_deferred_batch_escalates_after_three_scans() -> None:
    from amussis.engine._plan.sync.triage import sync_triage_needed

    state = _state_with({f"review::{c}": "open" for c in "abcd"})
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"] = {
        "issue_snapshot_hash": "stale-hash",
        "last_completed_at": "2026-01-01T00:00:00Z",
        "triaged_ids": [],
    }
    def _advance(count: int, last_scan: str) -> None:
        entry = state["scan_metadata"].setdefault("python", {})
        entry.update(
            {
                "scan_path": ".",
                "last_scan": last_scan,
                "scan_count": count,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            }
        )

    _advance(10, "2026-06-01T00:00:00Z")
    first = sync_triage_needed(plan, state)
    assert not first.injected
    _advance(11, "2026-06-01T00:00:00Z")
    second = sync_triage_needed(plan, state)
    assert not second.injected
    _advance(12, "2026-06-03T00:00:00Z")
    third = sync_triage_needed(plan, state)
    assert third.injected


def test_large_new_batch_after_completed_triage_still_injects() -> None:
    from amussis.engine._plan.sync.triage import sync_triage_needed

    entries = {f"review::{c}": "open" for c in "abcdefg"}
    state = _state_with(entries)
    state["last_scan"] = "2024-01-01"
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"] = {
        "issue_snapshot_hash": "stale-hash",
        "last_completed_at": "2026-01-01T00:00:00Z",
        "triaged_ids": [],
    }
    result = sync_triage_needed(plan, state)
    assert result.injected


def test_backlog_never_reopens_already_resolved_ids(monkeypatch) -> None:
    import argparse
    from types import SimpleNamespace

    import amussis.app.commands.plan.override.skip as override_skip_mod

    runtime_state = {
        "work_items": {
            "i1": {"status": "deferred"},
            "i2": {"status": "fixed"},
        }
    }
    runtime = SimpleNamespace(state=runtime_state, state_path=None)
    state_data = {
        "work_items": {
            "i1": {"status": "deferred"},
            "i2": {"status": "fixed"},
        },
        "subjective_integrity": {"target_score": 93.0},
    }
    plan = {
        "queue_order": ["i1", "i2"],
        "skipped": {"i1": {"kind": "temporary"}, "i2": {"kind": "temporary"}},
    }
    captured: dict[str, object] = {}

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(
        override_skip_mod, "load_plan", lambda _plan_file=None: plan
    )
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1", "i2"],
    )

    def _fake_backlog(plan_arg, ids):
        captured["ids"] = list(ids)
        return ["i1"]

    monkeypatch.setattr(override_skip_mod, "backlog_items", _fake_backlog)
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(
        override_skip_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(state_data, plan),
    )
    monkeypatch.setattr(
        override_skip_mod, "sync_manual_cluster_statuses", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        override_skip_mod, "clusters_holding", lambda *_a, **_k: set()
    )

    override_skip_mod.cmd_plan_backlog(argparse.Namespace(patterns=["*"]))

    assert captured["ids"] == ["i1"]


# --- Log-replay resurrection -------------------------------------------


def test_superseded_member_not_resurrected_by_normalization() -> None:
    plan = _plan_with_cluster(["x"])
    # Resolve-style history: add then system restore-add (net verdict member).
    plan["execution_log"].append(
        {"action": "cluster_add", "cluster_name": "c", "issue_ids": ["x"],
         "actor": "user", "detail": {}}
    )
    plan["execution_log"].append(
        {"action": "cluster_remove", "cluster_name": "c", "issue_ids": ["x"],
         "actor": "system", "detail": {}}
    )
    plan["execution_log"].append(
        {"action": "cluster_add", "cluster_name": "c", "issue_ids": ["x"],
         "actor": "system", "detail": {}}
    )
    plan["superseded"]["x"] = {"original_id": "x", "status": "superseded"}
    plan["clusters"]["c"]["issue_ids"] = []
    ensure_plan_defaults(plan)
    assert plan["clusters"]["c"]["issue_ids"] == []
    assert plan["superseded"]["x"]["status"] == "superseded"


def test_scan_supersede_writes_cluster_remove_and_reconcile_idempotent() -> None:
    plan = _plan_with_cluster(["x"])
    state = _state_with({"x": "fixed"})
    first = reconcile_plan_after_scan(plan, state)
    assert "x" in first.superseded
    assert plan["clusters"]["c"]["issue_ids"] == []
    # Log gained a system cluster_remove so replay cannot resurrect it.
    removes = [
        e for e in plan["execution_log"]
        if e.get("action") == "cluster_remove"
        and e.get("cluster_name") == "c"
        and e.get("actor") == "system"
        and "x" in (e.get("issue_ids") or [])
    ]
    assert removes, "scan supersede must append a system cluster_remove entry"
    snapshot = copy.deepcopy(plan)
    second = reconcile_plan_after_scan(plan, state)
    assert second.superseded == []
    assert plan["clusters"] == snapshot["clusters"]
    assert plan["queue_order"] == snapshot["queue_order"]
    assert plan["superseded"] == snapshot["superseded"]


# --- Autofix routes through living-plan resolve ------------------------


def test_autofix_resolution_purges_plan_and_completes_steps(tmp_path) -> None:
    from amussis.base.discovery.file_paths import rel
    from pathlib import Path

    plan = _plan_with_cluster(["unused::src/a.py::foo"])
    plan["clusters"]["c"]["action_steps"] = [
        {"title": "fix foo", "done": False,
         "issue_refs": ["unused::src/a.py::foo"]}
    ]
    state = _state_with({"unused::src/a.py::foo": "open"})
    state["scan_count"] = 1
    state.setdefault("last_scan", "2024-01-01")
    from amussis.engine._plan.operations.meta import append_log_entry

    append_log_entry(
        plan, "cluster_add", issue_ids=["unused::src/a.py::foo"],
        cluster_name="c", actor="user",
    )
    results = [{"file": str(Path("src/a.py")), "removed": ["foo"]}]
    ids, _unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
    assert ids == ["unused::src/a.py::foo"]
    assert state["work_items"]["unused::src/a.py::foo"]["status"] == "fixed"

    from amussis.app.commands.autofix.apply_flow import _apply_resolution_to_plan

    _apply_resolution_to_plan(plan, ids, actor="autofix", state=state)

    assert "unused::src/a.py::foo" not in plan["queue_order"]
    assert plan["clusters"]["c"]["action_steps"][0]["done"] is True
    assert plan["clusters"]["c"]["execution_status"] == "done"
    assert "unused::src/a.py::foo" in plan["uncommitted_issues"]
    assert plan["clusters"]["c"]["issue_ids"] == ["unused::src/a.py::foo"]
    resolve_entries = [
        e for e in plan["execution_log"]
        if e.get("action") == "resolve" and e.get("actor") == "autofix"
        and "unused::src/a.py::foo" in (e.get("issue_ids") or [])
    ]
    assert resolve_entries


# --- add_to_cluster guards skipped -------------------------------------


def test_add_to_cluster_never_queues_skipped_issue() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    create_cluster(plan, "c")
    skip_items(plan, ["x"], kind="temporary")
    add_to_cluster(plan, "c", ["x"])
    assert "x" in plan["clusters"]["c"]["issue_ids"]
    assert "x" not in plan["queue_order"]
    validate_plan(plan)  # must not raise


# --- move_items skip semantics + promoted demotion ---------------------


def test_reorder_refuses_protected_skip_and_never_pops_it() -> None:
    plan = _plan_with_cluster(["a", "b"])
    skip_items(plan, ["b"], kind="permanent", note="deliberate",
               attestation=_ATTEST)
    assert "b" in plan["skipped"]
    with pytest.raises(ValueError, match="protected skip"):
        move_items(plan, ["b"], "top")
    assert "b" in plan["skipped"]
    assert plan["skipped"]["b"]["kind"] == "permanent"
    assert "b" not in plan["queue_order"]


def test_promote_unskips_temporary_and_marks_promoted() -> None:
    plan = _plan_with_cluster(["a", "b"])
    skip_items(plan, ["b"], kind="temporary")
    count = move_items(plan, ["b"], "top")
    assert count == 1
    assert "b" not in plan["skipped"]
    assert "b" in plan["promoted_ids"]
    assert plan["queue_order"][0] == "b"


def test_reorder_bottom_demotes_promoted() -> None:
    plan = _plan_with_cluster(["a", "b"])
    move_items(plan, ["b"], "top")
    assert "b" in plan["promoted_ids"]
    move_items(plan, ["b"], "bottom")
    assert "b" not in plan["promoted_ids"]


def test_move_cluster_skips_durable_members() -> None:
    plan = _plan_with_cluster(["a", "b"])
    skip_items(plan, ["b"], kind="false_positive", attestation=_ATTEST)
    count = move_cluster(plan, "c", "top")
    assert count == 1
    assert plan["skipped"]["b"]["kind"] == "false_positive"


# --- Durable downgrade refusal + _supersede_id honors durable ----------


def test_reskip_refuses_durable_downgrade_without_force() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    skip_items(plan, ["x"], kind="permanent", note="deliberate",
               attestation=_ATTEST)
    with pytest.raises(ValueError, match="durable"):
        skip_items(plan, ["x"], kind="temporary")
    assert plan["skipped"]["x"]["kind"] == "permanent"
    assert plan["skipped"]["x"]["note"] == "deliberate"


def test_reskip_with_downgrade_flag_replaces() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    skip_items(plan, ["x"], kind="permanent", note="deliberate",
               attestation=_ATTEST)
    count = skip_items(plan, ["x"], kind="temporary", allow_downgrade=True)
    assert count == 1
    assert plan["skipped"]["x"]["kind"] == "temporary"


def test_scan_never_supersedes_durable_skip() -> None:
    plan = _plan_with_cluster(["x"])
    skip_items(plan, ["x"], kind="permanent", note="deliberate",
               attestation=_ATTEST)
    state = _state_with({"x": "wontfix"})
    result = reconcile_plan_after_scan(plan, state)
    assert result.superseded == []
    assert plan["skipped"]["x"]["kind"] == "permanent"
    assert "x" not in plan["superseded"]
    assert plan["clusters"]["c"].get("execution_status") == "done"


# --- Unified resolved set + absent member -------------------------------


def test_false_positive_completes_at_scan_boundary() -> None:
    plan = _plan_with_cluster(["a"])
    state = _state_with({"a": "false_positive"})
    reconcile_plan_after_scan(plan, state)
    assert plan["clusters"]["c"]["execution_status"] == "done"


def test_absent_member_superseded_and_cluster_completes_same_scan() -> None:
    plan = _plan_with_cluster(["a", "b"])
    state = _state_with({"a": "fixed"})
    reconcile_plan_after_scan(plan, state, known_ids=set())
    # b absent from every state -> superseded; a fixed -> superseded as
    # nonactionable action reference. Cluster completes this scan.
    assert "b" in plan["superseded"]
    assert plan["clusters"]["c"]["execution_status"] == "done"


def test_sibling_known_member_absence_not_evidenced_by_local_state() -> None:
    from amussis.engine._plan.sync.reconcile import _member_absence_evidenced

    plan = _plan_with_cluster(["a", "b"])
    state = _state_with({"a": "fixed"})
    # b is in the cross-state union (sibling-owned) but absent from this
    # state: local absence alone is not scan evidence for b.
    assert (
        _member_absence_evidenced(
            plan, state, "b", known_ids={"a", "b"}, has_unreadable_sibling=False
        )
        is False
    )
    # b absent from every readable state: the union vouches its absence.
    assert (
        _member_absence_evidenced(
            plan, state, "b", known_ids={"a"}, has_unreadable_sibling=False
        )
        is True
    )


def test_sibling_owned_member_keeps_cluster_active() -> None:
    plan = _plan_with_cluster(["a", "b"])
    state = _state_with({"a": "fixed"})
    result = reconcile_plan_after_scan(plan, state, known_ids={"a", "b"})
    # b is owned by a sibling language state, so supersession keeps it
    # in-cluster and the cluster cannot complete on a's resolution alone.
    assert "b" in plan["clusters"]["c"]["issue_ids"]
    assert "b" not in plan["superseded"]
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert result.clusters_completed == []


def test_pre_tombstoned_sibling_member_not_stripped_before_completion(tmp_path) -> None:
    """A migrated tombstone must not strip a sibling-owned cluster member.

    ``known_ids`` comes from the real cross-state collector over a
    sibling state file, not a hand-passed set: the sibling fid is
    pre-tombstoned in the plan and absent from the scanned state, the
    dead fid is absent everywhere. The prune strip runs before
    ``pre_members`` is snapshot, so stripping the sibling first would
    let the dead member's evidenced absence complete the cluster.
    """
    import json

    from amussis.engine._plan.sync.post_scan import collect_known_issue_ids

    sibling = "complexity::src/auth/session.ts::12"
    dead = "complexity::src/removed_module.py::3"
    (tmp_path / "state-typescript.json").write_text(
        json.dumps({"work_items": {sibling: {"id": sibling, "status": "open"}}}),
        encoding="utf-8",
    )
    state = _state_with({})
    known_ids, unreadable = collect_known_issue_ids(tmp_path / "state.json", state)
    assert sibling in (known_ids or set())
    assert unreadable is False

    plan = _plan_with_cluster([sibling, dead])
    plan["superseded"][sibling] = {
        "original_id": sibling,
        "original_detector": "complexity",
        "original_file": "src/auth/session.ts",
        "original_summary": "",
        "status": "superseded",
        "superseded_at": "2026-11-01T00:00:00Z",
        "remapped_to": None,
        "candidates": [],
    }
    result = reconcile_plan_after_scan(
        plan, state, known_ids=known_ids, has_unreadable_sibling=unreadable
    )
    assert sibling in plan["clusters"]["c"]["issue_ids"]
    assert dead in plan["superseded"]
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert result.clusters_completed == []


def test_loaded_plan_restores_sibling_member_stripped_by_normalization(tmp_path) -> None:
    import json

    from amussis.engine._plan.persistence import resolve_plan_load_status
    from amussis.engine._plan.sync.post_scan import collect_known_issue_ids

    sibling = "complexity::src/auth/session.ts::12"
    dead = "complexity::src/removed_module.py::3"
    (tmp_path / "state-typescript.json").write_text(
        json.dumps({"work_items": {sibling: {"id": sibling, "status": "open"}}}),
        encoding="utf-8",
    )
    state = _state_with({})
    known_ids, unreadable = collect_known_issue_ids(tmp_path / "state.json", state)
    assert sibling in (known_ids or set())
    plan = _plan_with_cluster([sibling, dead])
    plan["superseded"][sibling] = {
        "original_id": sibling,
        "original_detector": "complexity",
        "original_file": "src/auth/session.ts",
        "original_summary": "",
        "status": "superseded",
        "superseded_at": "2026-11-01T00:00:00Z",
        "remapped_to": None,
        "candidates": [],
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    status = resolve_plan_load_status(plan_path)
    raw = status.raw_members
    loaded = status.plan
    assert loaded is not None
    assert raw is not None
    assert sibling in raw["c"]
    assert sibling not in loaded["clusters"]["c"]["issue_ids"]

    result = reconcile_plan_after_scan(
        loaded,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=unreadable,
        raw_members=raw,
    )
    assert sibling in loaded["clusters"]["c"]["issue_ids"]
    assert sibling not in loaded["superseded"]
    assert dead in loaded["superseded"]
    assert loaded["clusters"]["c"]["execution_status"] == "active"
    assert result.clusters_completed == []


def test_resolve_plan_load_status_ignores_backup_raw_for_repaired_primary(
    tmp_path,
) -> None:
    import json

    from amussis.base.discovery.backup_rotation import backup_path
    from amussis.engine._plan.persistence import resolve_plan_load_status

    sibling = "complexity::src/auth/session.ts::12"
    plan_path = tmp_path / "plan.json"
    backup_path(plan_path).write_text(
        json.dumps(_plan_with_cluster([sibling])), encoding="utf-8"
    )
    primary = empty_plan()
    primary["clusters"] = []  # type: ignore[assignment]
    plan_path.write_text(json.dumps(primary), encoding="utf-8")

    status = resolve_plan_load_status(plan_path)

    assert status.recovery is None
    assert status.plan is not None
    assert status.plan["clusters"] == {}
    assert status.raw_members is None


def test_resolve_plan_load_status_carries_backup_raw_after_primary_validation_failure(
    tmp_path,
) -> None:
    import json

    from amussis.base.discovery.backup_rotation import backup_path
    from amussis.engine._plan.persistence import resolve_plan_load_status

    sibling = "complexity::src/auth/session.ts::12"
    plan_path = tmp_path / "plan.json"
    backup_path(plan_path).write_text(
        json.dumps(_plan_with_cluster([sibling])), encoding="utf-8"
    )
    plan_path.write_text(
        json.dumps(
            {
                "version": 8,
                "clusters": [],
                "queue_order": ["review::a.py::x"],
                "skipped": {"review::a.py::x": {"kind": "temporary"}},
            }
        ),
        encoding="utf-8",
    )

    status = resolve_plan_load_status(plan_path)

    assert status.recovery == "backup"
    assert status.raw_members == {"c": [sibling]}
    assert status.plan is not None
    assert status.plan["clusters"]["c"]["issue_ids"] == [sibling]


def test_resolve_plan_load_status_backup_raw_overrides_parseable_primary_clusters(
    tmp_path,
) -> None:
    import json

    from amussis.base.discovery.backup_rotation import backup_path
    from amussis.engine._plan.persistence import resolve_plan_load_status

    sibling = "complexity::src/auth/session.ts::12"
    other = "complexity::src/other.py::7"
    plan_path = tmp_path / "plan.json"
    backup_path(plan_path).write_text(
        json.dumps(_plan_with_cluster([sibling])), encoding="utf-8"
    )
    primary = _plan_with_cluster([other])
    primary["queue_order"] = ["review::a.py::x"]
    primary["skipped"] = {"review::a.py::x": {"kind": "temporary"}}
    plan_path.write_text(json.dumps(primary), encoding="utf-8")

    status = resolve_plan_load_status(plan_path)

    assert status.recovery == "backup"
    assert status.raw_members == {"c": [sibling]}
    assert status.plan is not None
    assert status.plan["clusters"]["c"]["issue_ids"] == [sibling]


def test_reconcile_seeds_origin_cluster_from_tombstone_without_raw(tmp_path) -> None:
    import json

    from amussis.engine._plan.sync.post_scan import collect_known_issue_ids

    sibling = "complexity::src/auth/session.ts::12"
    dead = "complexity::src/removed_module.py::3"
    (tmp_path / "state-typescript.json").write_text(
        json.dumps({"work_items": {sibling: {"id": sibling, "status": "open"}}}),
        encoding="utf-8",
    )
    state = _state_with({})
    known_ids, unreadable = collect_known_issue_ids(tmp_path / "state.json", state)
    plan = _plan_with_cluster([sibling, dead])
    plan["clusters"]["c"]["issue_ids"] = [dead]
    plan["superseded"][sibling] = {
        "original_id": sibling,
        "original_detector": "complexity",
        "original_file": "src/auth/session.ts",
        "original_summary": "",
        "status": "superseded",
        "superseded_at": "2026-11-01T00:00:00Z",
        "remapped_to": None,
        "candidates": [],
        "origin_cluster": "c",
    }

    result = reconcile_plan_after_scan(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=unreadable,
    )
    assert sibling in plan["clusters"]["c"]["issue_ids"]
    assert sibling not in plan["superseded"]
    assert dead in plan["superseded"]
    assert result.clusters_completed == []


def test_auto_cluster_protected_sibling_member_stays_stripped(tmp_path) -> None:
    """Restore must not fight protection sanitation in auto clusters.

    Protection strips protected ids from auto (automation-owned)
    clusters every pass; re-attaching the sibling-kept member there
    would re-strip/re-restore forever, appending a ``cluster_add``
    log entry per reconcile.
    """
    import json

    from amussis.engine._plan.sync.post_scan import collect_known_issue_ids

    sibling = "review::src/auth/session.ts::12"
    dead = "review::src/removed_module.py::3"
    (tmp_path / "state-typescript.json").write_text(
        json.dumps({"work_items": {sibling: {"id": sibling, "status": "open"}}}),
        encoding="utf-8",
    )
    state = _state_with({})
    known_ids, unreadable = collect_known_issue_ids(tmp_path / "state.json", state)
    assert sibling in (known_ids or set())

    plan = _plan_with_cluster([sibling, dead], name="autoc")
    plan["clusters"]["autoc"]["auto"] = True
    plan["epic_triage_meta"]["protected_review_issue_ids"] = [sibling]
    plan["superseded"][sibling] = {
        "original_id": sibling,
        "original_detector": "review",
        "original_file": "src/auth/session.ts",
        "original_summary": "",
        "status": "superseded",
        "superseded_at": "2026-11-01T00:00:00Z",
        "remapped_to": None,
        "candidates": [],
    }
    for _ in range(2):
        result = reconcile_plan_after_scan(
            plan, state, known_ids=known_ids, has_unreadable_sibling=unreadable
        )
    assert sibling not in plan["clusters"]["autoc"]["issue_ids"]
    assert result.clusters_completed == []
    kept_logs = [
        entry
        for entry in plan.get("execution_log", [])
        if isinstance(entry, dict)
        and entry.get("action") == "cluster_add"
        and sibling in (entry.get("issue_ids") or [])
        and (entry.get("detail") or {}).get("reason") == "sibling-owned member kept"
    ]
    assert kept_logs == []


def test_repair_dropped_member_blocks_cluster_completion() -> None:
    plan = _plan_with_cluster(["a", "b"])
    state = _state_with({"a": "fixed"})
    result = reconcile_plan_after_scan(plan, state)
    # Engine-direct dialect (known_ids=None): b dropped by load-repair is
    # absent from state with no resolution evidence and no cross-state
    # union vouching its absence. Supersession still records it, but the
    # scan must not complete the cluster on repair evidence alone.
    assert "b" in plan["superseded"]
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert result.clusters_completed == []


def test_unverified_kind_member_blocks_cluster_completion() -> None:
    plan = _plan_with_cluster(["a"])
    state = _state_with({"a": "auto_resolved"})
    state["work_items"]["a"]["resolution_kind"] = "scan_excluded"
    result = reconcile_plan_after_scan(plan, state)
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert result.clusters_completed == []


def test_scan_evidenced_kind_member_completes_cluster() -> None:
    plan = _plan_with_cluster(["a"])
    state = _state_with({"a": "auto_resolved"})
    state["work_items"]["a"]["resolution_kind"] = "lang_absent"
    reconcile_plan_after_scan(plan, state)
    assert plan["clusters"]["c"]["execution_status"] == "done"


def test_zone_policy_member_completes_cluster() -> None:
    plan = _plan_with_cluster(["a"])
    state = _state_with({"a": "auto_resolved"})
    state["work_items"]["a"]["resolution_kind"] = "zone_policy"
    reconcile_plan_after_scan(plan, state)
    assert plan["clusters"]["c"]["execution_status"] == "done"


# --- Frozen scope corrupt / empty / overwrite ---------------------------


def test_corrupt_frozen_scope_fails_closed() -> None:
    from amussis.engine._plan.triage.snapshot import TriageScopeCorrupt
    from amussis.engine._plan.triage.stages.helpers import active_triage_issue_scope

    plan = empty_plan()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = "oops"
    with pytest.raises(TriageScopeCorrupt):
        active_triage_issue_scope(plan, None)


def test_empty_freeze_never_readiness_true_with_live_open() -> None:
    from amussis.engine._plan.triage.validation.completion_decisions import (
        evaluate_completion_readiness,
    )
    from amussis.base.output.terminal import colorize  # noqa: F401

    plan, state = _frozen_scope_plan()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = []
    seen: list[str] = []

    def _emit(message) -> None:  # completion_decisions DecisionMessage
        seen.append(getattr(message, "text", str(message)))

    readiness = evaluate_completion_readiness(plan, state, emit=_emit)
    assert readiness.ok is False


def _frozen_scope_plan() -> tuple[dict, dict]:
    plan = empty_plan()
    state = _state_with({"review::a": "open"})
    state["last_scan"] = "2024-01-01"
    return plan, state


def test_ensure_freeze_does_not_overwrite_mid_run() -> None:
    from amussis.engine._plan.triage.lifecycle import (
        ensure_active_triage_issue_ids,
    )

    plan, state = _frozen_scope_plan()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = ["review::a"]
    plan["epic_triage_meta"]["triage_stages"] = {"reflect": {"confirmed": True}}
    ensure_active_triage_issue_ids(plan, state)
    assert plan["epic_triage_meta"]["active_triage_issue_ids"] == ["review::a"]


def test_empty_freeze_written_on_clean_tree_unifies_to_no_freeze() -> None:
    from amussis.engine._plan.triage.lifecycle import (
        ensure_active_triage_issue_ids,
    )
    from amussis.engine._plan.triage.snapshot import live_active_triage_issue_ids

    plan, state = _frozen_scope_plan()
    # No review issues open in state -> freeze writes [].
    empty_state_doc = empty_state()
    empty_state_doc["last_scan"] = "2024-01-01"
    ensure_active_triage_issue_ids(plan, empty_state_doc)
    assert "active_triage_issue_ids" not in plan["epic_triage_meta"]
    assert live_active_triage_issue_ids(plan, empty_state_doc) == set()


# --- Step completion ----------------------------------------------------


def _plan_with_step(refs: list[str]) -> dict:
    plan = _plan_with_cluster(["a"])
    plan["clusters"]["c"]["action_steps"] = [
        {"title": "s", "done": False, "issue_refs": list(refs)}
    ]
    return plan


def test_deferred_member_blocks_step_completion() -> None:
    plan = _plan_with_step(["a", "b"])
    resolved, open_refs = _step_ref_sets(
        _state_with({"b": "deferred"}), ["a"]
    )
    messages = auto_complete_steps(plan, resolved_refs=resolved, open_refs=open_refs)
    assert messages == []
    assert plan["clusters"]["c"]["action_steps"][0].get("done") in (None, False)


def test_suffix_match_must_land_on_segment_boundary() -> None:
    # Tightening: suffix matching survives only at a ``::`` boundary.
    # ``c/a.py::x`` is a mid-segment substring of the fixed id — no match.
    plan = _plan_with_step(["c/a.py::x"])
    plan["execution_log"].append(
        {"action": "resolve", "issue_ids": ["detector::src/a.py::x"],
         "actor": "user", "detail": {"status": "fixed"}}
    )
    assert auto_complete_steps(plan) == []
    assert not plan["clusters"]["c"]["action_steps"][0].get("done")


def test_boundary_suffix_still_matches() -> None:
    plan = _plan_with_step(["src/a.py::x"])
    plan["execution_log"].append(
        {"action": "resolve", "issue_ids": ["detector::src/a.py::x"],
         "actor": "user", "detail": {"status": "fixed"}}
    )
    messages = auto_complete_steps(plan)
    assert len(messages) == 1
    assert plan["clusters"]["c"]["action_steps"][0]["done"] is True


def test_exact_id_completes_step() -> None:
    plan = _plan_with_step(["detector::src/a.py::x"])
    plan["execution_log"].append(
        {"action": "resolve", "issue_ids": ["detector::src/a.py::x"],
         "actor": "user", "detail": {"status": "fixed"}}
    )
    assert auto_complete_steps(plan)
    assert plan["clusters"]["c"]["action_steps"][0]["done"] is True


def test_legacy_detail_empty_counts_as_fixed() -> None:
    plan = _plan_with_step(["legacy::x"])
    plan["execution_log"].append(
        {"action": "resolve", "issue_ids": ["legacy::x"], "actor": "user",
         "detail": {}}
    )
    assert auto_complete_steps(plan)
    assert plan["clusters"]["c"]["action_steps"][0]["done"] is True


def test_wontfixed_resolve_does_not_complete_step() -> None:
    plan = _plan_with_step(["w::x"])
    plan["execution_log"].append(
        {"action": "resolve", "issue_ids": ["w::x"], "actor": "user",
         "detail": {"status": "wontfix"}}
    )
    assert auto_complete_steps(plan) == []
    assert not plan["clusters"]["c"]["action_steps"][0].get("done")


# --- Cluster ops guard done; focus normalization; no hijack ------------


def test_add_to_done_cluster_reactivates() -> None:
    plan = _plan_with_cluster(["a"])
    plan["clusters"]["c"]["execution_status"] = "done"
    add_to_cluster(plan, "c", ["b"])
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert "b" in plan["queue_order"]


def test_merge_into_done_target_reactivates() -> None:
    plan = _plan_with_cluster(["a"], name="target")
    plan["clusters"]["target"]["execution_status"] = "done"
    create_cluster(plan, "source")
    add_to_cluster(plan, "source", ["b"])
    added, source_ids = merge_clusters(plan, "source", "target")
    assert added == 1
    assert source_ids == ["b"]
    assert plan["clusters"]["target"]["execution_status"] == "active"


def test_set_focus_normalizes_done_casing() -> None:
    from amussis.engine._plan.operations.lifecycle import set_focus

    plan = _plan_with_cluster(["a"])
    plan["clusters"]["c"]["execution_status"] = "Done"
    with pytest.raises(ValueError, match="completed"):
        set_focus(plan, "c")


def test_set_focus_refuses_review_and_deferred() -> None:
    from amussis.engine._plan.operations.lifecycle import set_focus

    for status in ("review", "deferred"):
        plan = _plan_with_cluster(["a"])
        plan["clusters"]["c"]["execution_status"] = status
        set_focus(plan, "c")
        assert plan["active_cluster"] == "c"


def test_clear_focus_when_all_members_skipped() -> None:
    plan = _plan_with_cluster(["a", "b"])
    skip_items(plan, ["a", "b"], kind="temporary")
    plan["active_cluster"] = "c"
    from amussis.engine._plan.operations.lifecycle import (
        clear_focus_if_cluster_empty,
    )

    clear_focus_if_cluster_empty(plan)
    assert plan["active_cluster"] is None


# --- Review-import prune authority ------------------------------------


def test_import_prune_writes_superseded_and_respects_durable() -> None:
    from amussis.engine._plan.schema import validate_plan

    plan = _plan_with_cluster(["review::a", "review::b"])
    plan["skipped"]["review::b"] = {
        "issue_id": "review::b", "kind": "permanent", "note": "deliberate",
    }
    # Both stale (auto_resolved in state): a gets the full supersede
    # strip; b's durable skip is inert — never superseded/popped —
    # but queue/promoted placement still strips so the plan never
    # carries queue_order∩skipped overlap (validate_plan refuses it).
    state = _state_with({"review::a": "auto_resolved", "review::b": "auto_resolved"})
    state["last_scan"] = "2024-01-01"
    sync_plan_after_review_import(plan, state)
    assert "review::a" in plan["superseded"]
    assert plan["superseded"]["review::a"].get("origin_cluster") == "c"
    assert "review::a" not in plan["clusters"]["c"]["issue_ids"]
    assert "review::b" not in plan["superseded"]
    assert plan["skipped"]["review::b"]["kind"] == "permanent"
    assert "review::b" in plan["clusters"]["c"]["issue_ids"]
    assert "review::b" not in plan["queue_order"]
    validate_plan(plan)


# --- user_modified propagation + membership sync ----------------------


def test_add_merge_promote_user_modified() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    create_cluster(plan, "manual")
    plan["clusters"]["manual"]["auto"] = True
    add_to_cluster(plan, "manual", ["a"])
    assert plan["clusters"]["manual"].get("user_modified") is True

    plan2 = empty_plan()
    ensure_plan_defaults(plan2)
    create_cluster(plan2, "src")
    plan2["clusters"]["src"]["auto"] = True
    add_to_cluster(plan2, "src", ["a"])
    create_cluster(plan2, "dst")
    plan2["clusters"]["dst"]["auto"] = True
    merge_clusters(plan2, "src", "dst")
    assert plan2["clusters"]["dst"].get("user_modified") is True


def test_user_modified_members_sync_prunes_and_promotes() -> None:
    from amussis.engine._plan.operations.cluster.issue_sync import (
        _sync_user_modified_cluster_members,
    )

    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["clusters"]["auto/x"] = {
        "name": "auto/x", "auto": True, "user_modified": True,
        "issue_ids": ["a", "gone"],
    }
    changes = _sync_user_modified_cluster_members(
        plan,
        clusters=plan["clusters"],
        existing_name="auto/x",
        member_ids=["a", "b"],
        now="2024-01-01T00:00:00Z",
    )
    assert changes > 0
    assert plan["clusters"]["auto/x"]["issue_ids"] == ["a", "b"]
    assert plan["clusters"]["auto/x"]["execution_status"] == "active"


def test_promoted_before_detector_loss_not_evicted() -> None:
    from amussis.engine._plan.operations.cluster.auto import _evictable_auto_cluster_issue_ids

    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["queue_order"] = ["m1"]
    plan["clusters"]["auto/x"] = {
        "name": "auto/x", "auto": True, "user_modified": True,
        "issue_ids": ["m1"], "execution_status": "review",
    }
    assert "m1" not in _evictable_auto_cluster_issue_ids(plan)


# --- Phase cleanup prunes promoted + focus ----------------------------


def test_phase_cleanup_prunes_promoted_and_focus() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["queue_order"] = ["workflow::x", "a"]
    plan["promoted_ids"] = ["workflow::x", "a"]
    plan["clusters"]["wf"] = {
        "name": "wf", "auto": False, "issue_ids": ["workflow::x"],
        "execution_status": "active",
    }
    plan["active_cluster"] = "wf"
    pruned = prune_synthetic_for_phase(plan, "execute")
    assert "workflow::x" in pruned
    assert plan["promoted_ids"] == ["a"]
    assert plan["active_cluster"] is None


# --- Protection sanitation scope --------------------------------------


def test_protection_keeps_manual_membership_and_override_prose() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"]["protected_review_issue_ids"] = ["review::p"]
    plan["queue_order"] = ["review::p", "z"]
    plan["promoted_ids"] = ["review::p"]
    plan["overrides"]["review::p"] = {"issue_id": "review::p",
                                       "cluster": "manual",
                                       "description": "keep me"}
    plan["clusters"]["manual"] = {
        "name": "manual", "auto": False, "issue_ids": ["review::p"],
        "execution_status": "active",
    }
    plan["clusters"]["auto/x"] = {
        "name": "auto/x", "auto": True, "issue_ids": ["review::p"],
        "execution_status": "active",
    }
    state = _state_with({"review::p": "triaged_out"})
    clear_protected_triage_artifacts(plan, state)
    # Manual membership and user override prose survive;
    # queue/promoted placement is stripped for every protected id (no
    # provenance is recorded for hand placement); auto membership strips.
    assert "review::p" in plan["clusters"]["manual"]["issue_ids"]
    assert "review::p" not in plan["clusters"]["auto/x"]["issue_ids"]
    assert "review::p" not in plan["queue_order"]
    assert "review::p" not in plan["promoted_ids"]
    assert plan["overrides"]["review::p"]["cluster"] is None
    assert plan["overrides"]["review::p"]["description"] == "keep me"
    assert state["work_items"]["review::p"]["status"] == "open"


def test_protection_strips_automation_owned_placement() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"]["protected_review_issue_ids"] = ["review::p"]
    plan["epic_triage_meta"]["issue_dispositions"] = {
        "review::p": {"decision_source": "observe_auto"}
    }
    plan["queue_order"] = ["review::p", "z"]
    plan["promoted_ids"] = ["review::p"]
    plan["overrides"]["review::p"] = {
        "issue_id": "review::p", "cluster": "auto/x",
        "description": "user wrote this",
    }
    plan["clusters"]["auto/x"] = {
        "name": "auto/x", "auto": True, "issue_ids": ["review::p"],
        "execution_status": "active",
    }
    state = _state_with({"review::p": "false_positive"})
    clear_protected_triage_artifacts(plan, state)
    assert "review::p" not in plan["queue_order"]
    assert "review::p" not in plan["promoted_ids"]
    assert "review::p" not in plan["clusters"]["auto/x"]["issue_ids"]
    assert plan["overrides"]["review::p"]["cluster"] is None
    assert plan["overrides"]["review::p"]["description"] == "user wrote this"
    assert state["work_items"]["review::p"]["status"] == "open"


# --- move_items duplicates + non-contiguous up/down -------------------


def test_noncontiguous_up_shifts_one_slot_only() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["a", "b", "c", "d", "e"]
    move_items(plan, ["b", "d"], "up", offset=1)
    # Each item swaps exactly one slot (not a block jump to the front).
    assert plan["queue_order"] == ["b", "a", "d", "c", "e"]


def test_duplicate_queue_entry_collapsed_on_offset_move() -> None:
    # Offset path must dedupe too (not just block moves): restoring the
    # original order verbatim would re-insert one copy per occurrence.
    plan = empty_plan()
    plan["queue_order"] = ["b", "c", "a", "a"]
    move_items(plan, ["a"], "up", offset=1)
    assert plan["queue_order"].count("a") == 1
    assert plan["queue_order"] == ["b", "a", "c"]

    plan = empty_plan()
    plan["queue_order"] = ["b", "c", "a", "a"]
    move_items(plan, ["a"], "down", offset=1)
    assert plan["queue_order"].count("a") == 1
    assert plan["queue_order"] == ["b", "c", "a"]


def test_corrupt_freeze_survives_load_and_snapshot_degrades() -> None:
    # Load path: disk corruption must reach the validated readers
    # (no silent repair to []), while display snapshots degrade.
    import json

    from amussis.engine._plan.persistence import load_plan as _load
    from amussis.engine._plan.sync.triage import sync_triage_needed
    from amussis.engine._plan.triage.snapshot import (
        TriageScopeCorrupt,
        build_triage_snapshot,
        coverage_open_ids,
    )

    state = _state_with({"review::a": "open"})
    state["last_scan"] = "2024-01-01"
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["epic_triage_meta"]["active_triage_issue_ids"] = "oops"  # type: ignore[assignment]

    # Validated reader refuses fail-closed.
    try:
        coverage_open_ids(plan, state)  # type: ignore[arg-type]
        raise AssertionError("expected TriageScopeCorrupt")
    except TriageScopeCorrupt:
        pass

    # Snapshot degrades (stale, not raising) for queue serving/display.
    snap = build_triage_snapshot(plan, state)  # type: ignore[arg-type]
    assert snap.is_triage_stale is True
    assert snap.cycle_active is False

    # Reconcile sync degrades to deferred instead of raising.
    result = sync_triage_needed(plan, state)  # type: ignore[arg-type]
    assert result.deferred is True
    assert not result.injected


def test_corrupt_freeze_round_trips_through_disk(tmp_path) -> None:
    import json

    from amussis.engine._plan.persistence import load_plan as _load
    from amussis.engine._plan.triage.snapshot import (
        TriageScopeCorrupt,
        coverage_open_ids,
    )

    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["queue_order"] = ["review::a"]
    plan["epic_triage_meta"]["active_triage_issue_ids"] = "oops"  # type: ignore[assignment]
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")

    loaded = _load(path)
    state = _state_with({"review::a": "open"})
    state["last_scan"] = "2024-01-01"
    with pytest.raises(TriageScopeCorrupt):
        coverage_open_ids(loaded, state)  # type: ignore[arg-type]


def test_absent_member_blocks_focus_completion() -> None:
    # Focus retention follows incompletion: absent member = unresolved
    # (blocks completion, matching the shared sync rule); all-resolved
    # = complete. (Pre-existing sequential-resolve contract pins the
    # absent-only batch case.)
    from amussis.app.commands.resolve.living_plan import _cluster_has_open_member

    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["clusters"]["c"] = {
        "name": "c", "auto": False, "execution_status": "done",
        "issue_ids": ["a", "ghost"],
    }
    state = _state_with({"a": "deferred"})
    assert _cluster_has_open_member(plan, state, "c") is True  # type: ignore[arg-type]
    state2 = _state_with({"a": "fixed", "ghost": "fixed"})
    assert _cluster_has_open_member(plan, state2, "c") is False  # type: ignore[arg-type]


def test_duplicate_queue_entry_collapsed_on_move() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["a", "b", "a", "c"]
    move_items(plan, ["a"], "bottom")
    assert plan["queue_order"].count("a") == 1
    assert plan["queue_order"] == ["b", "c", "a"]


def test_down_one_shifts_one_slot() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["a", "b", "c", "d", "e"]
    move_items(plan, ["b", "d"], "down", offset=1)
    # Each item swaps one slot: b past c, then d past e.
    assert plan["queue_order"] == ["a", "c", "b", "e", "d"]


# --- Epic audit record -------------------------------------------------


def test_epic_wontfix_member_superseded_with_origin() -> None:
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["queue_order"] = ["epic-member"]
    plan["clusters"]["epic/one"] = {
        "name": "epic/one", "auto": False, "issue_ids": ["epic-member"],
        "execution_status": "active",
    }
    state = _state_with({"epic-member": "wontfix"})
    reconcile_plan_after_scan(plan, state)
    assert "epic-member" in plan["superseded"]
    assert plan["superseded"]["epic-member"].get("origin_cluster") == "epic/one"


# --- Reactivation same scan as resurface -------------------------------


def test_resurfaced_member_reactivates_done_cluster_same_scan() -> None:
    plan = _plan_with_cluster(["a"])
    plan["clusters"]["c"]["execution_status"] = "done"
    state = _state_with({"a": "deferred"})
    state["scan_count"] = 5
    plan["skipped"]["a"] = {
        "issue_id": "a", "kind": "temporary", "review_after": 1,
        "skipped_at_scan": 0,
    }
    result = reconcile_plan_after_scan(plan, state)
    assert "a" in result.resurfaced
    assert plan["clusters"]["c"]["execution_status"] == "active"
    assert state["work_items"]["a"]["status"] == "open"


def test_supersede_skips_durable_skip_records_unchanged() -> None:
    plan = _plan_with_cluster(["a"])
    plan["skipped"]["a"] = {"issue_id": "a", "kind": "temporary"}
    state = _state_with({"a": "wontfix"})
    result = reconcile_plan_after_scan(plan, state)
    assert result.superseded == ["a"]
    assert "a" not in plan["skipped"]


# --- Frozen-scope protected divergence ---------------------------------


def test_coverage_open_ids_excludes_protected() -> None:
    plan, state = _frozen_scope_plan()
    plan["epic_triage_meta"]["active_triage_issue_ids"] = ["review::a"]
    plan["epic_triage_meta"]["protected_review_issue_ids"] = ["review::a"]
    assert coverage_open_ids(plan, state) == set()


def test_sync_unified_resolved_set_includes_false_positive() -> None:
    plan = _plan_with_cluster(["a"])
    state = _state_with({"a": "false_positive"})
    completed, _ = sync_manual_cluster_statuses(plan, state)
    assert completed == ["c"]


def test_bare_observe_auto_verdict_does_not_complete_work() -> None:
    """A bare observe-auto verdict is pending, not a completing FP.

    The skip entry mirrors what ``_apply_observe_auto_skips`` writes from a
    single observe-report verdict. Without detector corroboration or an
    explicit operator false-positive skip, reconcile must keep the issue
    open and must not complete its cluster.
    """
    plan = _plan_with_cluster(["review::a"])
    state = _state_with({"review::a": "open"})
    plan["queue_order"] = []
    plan["skipped"]["review::a"] = {
        "issue_id": "review::a",
        "kind": "triage_observe_auto",
        "reason": "false positive",
        "note": "observe verdict alone",
        "created_at": "2026-01-01T00:00:00Z",
        "skipped_at_scan": 0,
    }

    reconcile_plan_after_scan(plan, state)

    assert state["work_items"]["review::a"]["status"] == "open"
    assert plan["clusters"]["c"]["execution_status"] == "active"


def test_bare_observe_auto_does_not_satisfy_triage_coverage() -> None:
    """Pending observe-auto must not complete triage coverage.

    Only the explicit operator ``false_positive`` skip counts as a final
    disposition; the bare observe verdict stays outstanding (unclustered)
    until re-verified, so completion cannot pass over it.
    """
    from amussis.engine._plan.triage.snapshot import triage_coverage
    from amussis.engine._plan.triage.stages.helpers import unclustered_review_issues

    plan = empty_plan()
    ensure_plan_defaults(plan)
    state = _state_with({"review::a": "open", "review::b": "open"})
    plan["queue_order"] = []
    plan["skipped"]["review::a"] = {
        "issue_id": "review::a",
        "kind": "triage_observe_auto",
        "reason": "false positive",
        "note": "observe verdict alone",
        "created_at": "2026-01-01T00:00:00Z",
        "skipped_at_scan": 0,
    }
    plan["skipped"]["review::b"] = {
        "issue_id": "review::b",
        "kind": "false_positive",
        "reason": "operator confirmed",
        "attestation": "explicit operator false-positive confirmation",
        "created_at": "2026-01-01T00:00:00Z",
        "skipped_at_scan": 0,
    }

    reconcile_plan_after_scan(plan, state)

    assert state["work_items"]["review::a"]["status"] == "open"
    assert state["work_items"]["review::b"]["status"] == "false_positive"
    organized, total, _ = triage_coverage(
        plan, open_review_ids={"review::a", "review::b"}
    )
    assert (organized, total) == (1, 2)
    assert unclustered_review_issues(plan, state) == ["review::a"]


def test_clustering_pending_observe_auto_requeues_as_genuine_work() -> None:
    """Clustering re-verifies a pending observe-auto issue as work.

    Adding it to a manual cluster must pop the pending skip entry and
    queue it — not leave it OPEN, pending-skipped, and unqueued while
    coverage counts it organized via membership alone.
    """
    from amussis.engine._plan.triage.snapshot import triage_coverage
    from amussis.engine._plan.triage.stages.helpers import unclustered_review_issues
    from amussis.engine._plan.triage.validation.organize_policy import (
        validate_organize_against_dispositions,
    )

    plan = _plan_with_cluster([])
    state = _state_with({"review::a": "open"})
    plan["queue_order"] = []
    plan["skipped"]["review::a"] = {
        "issue_id": "review::a",
        "kind": "triage_observe_auto",
        "reason": "false positive",
        "note": "observe verdict alone",
        "created_at": "2026-01-01T00:00:00Z",
        "skipped_at_scan": 0,
    }
    plan["epic_triage_meta"]["issue_dispositions"] = {
        "review::a": {
            "decision": "skip",
            "target": "false positive",
            "decision_source": "observe_auto",
        }
    }

    add_to_cluster(plan, "c", ["review::a"])
    reconcile_plan_after_scan(plan, state)

    assert "review::a" not in plan["skipped"]
    assert "review::a" in plan["queue_order"]
    assert "review::a" in plan["clusters"]["c"]["issue_ids"]
    assert state["work_items"]["review::a"]["status"] == "open"
    organized, total, _ = triage_coverage(plan, open_review_ids={"review::a"})
    assert (organized, total) == (1, 1)
    assert unclustered_review_issues(plan, state) == []
    assert validate_organize_against_dispositions(plan=plan) == []
